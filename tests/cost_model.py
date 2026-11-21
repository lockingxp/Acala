# -*- coding: utf-8 -*-
"""r424：测试成本表——机器本地化 + 自动测量 + 最优分片分配。

设计背景（r423/r424 实测）：
  * 旧 `_TEST_COST` 硬编码在 run.py 里，是**一台机器**（协作机 2 核）的实测值。
    换机器后失真：LPT 按失真权重分片，负载不均，实测全量 448s 而理论仅 107s。
  * 同一份测试代码在不同机器（4 核 i3 vs 2 核 i5）上耗时差异可达 3 倍
    （r199 跨进程测试实测 26s vs 50s）。
  * 因此成本表必须**每台机自己测自己的**，且**不进 tests 包**（tests 包是共享物，
    带机器相关数据会导致另一台机拿到别人的失真值）。

本模块职责（单一）：
  1. 成本持久化：本地 JSON（tests/_cost_local.json，不入 tests 包）
  2. 优先级合并：本地实测 > 内置默认（run.py 的 _TEST_COST）> 缺省 1.0s
  3. 自动测量：新测试（本地无记录）首次运行时计时并写回本地
  4. 最优分片：基于本地成本做搜索式分配（LPT 起点 + 局部搜索改进 makespan）

纯标准库，无新依赖；不改产品代码。
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Callable, Dict, List, Sequence, Tuple

# 本地成本文件：与 run.py 同目录。命名以下划线开头 + 明确不入包。
# tests 工具链打包时只收受管清单内的文件，本文件不在清单内 → 天然不入包。
COST_FILE = Path(__file__).resolve().parent / "_cost_local.json"

# 缺省成本：本地无记录且未内置时的兜底权重（秒）。取 1.0 与历史一致。
DEFAULT_COST = 1.0

# 本地成本文件格式版本，便于将来迁移。
COST_SCHEMA = 2


def _read_local() -> Dict[str, float]:
    """读本地成本表；文件缺失/损坏时返回空表（不抛异常——测试环境优先可用）。"""
    try:
        raw = json.loads(COST_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    costs = raw.get("costs")
    if not isinstance(costs, dict):
        return {}
    out: Dict[str, float] = {}
    for k, v in costs.items():
        try:
            out[str(k)] = float(v)
        except (TypeError, ValueError):
            continue
    return out


def _write_local(costs: Dict[str, float], machine: str = "") -> bool:
    """原子写本地成本表（先写临时文件再替换，避免半截文件）。"""
    payload = {
        "schema": COST_SCHEMA,
        "machine": machine or _machine_tag(),
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "costs": {k: round(float(v), 3) for k, v in sorted(costs.items())},
    }
    try:
        tmp = COST_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1),
                       encoding="utf-8", newline="\n")
        os.replace(tmp, COST_FILE)
        return True
    except OSError:
        return False


def _machine_tag() -> str:
    """机器标签（用于成本表自证，不含敏感信息）。"""
    import socket
    try:
        return socket.gethostname()
    except OSError:
        return "unknown"


def load_costs(defaults: Dict[str, float] | None = None,
               seq: Sequence[str] | None = None) -> Dict[str, float]:
    """合并成本：本地实测优先 > 内置默认 > 缺省 1.0。

    Args:
        defaults: run.py 内置的默认成本表（其他机器的实测值，仅作兜底）。
        seq: 待测序列；用于识别「新增未测量」的测试。

    Returns:
        测试名 -> 成本秒数。
    """
    merged: Dict[str, float] = dict(defaults or {})
    merged.update(_read_local())
    if seq:
        for n in seq:
            merged.setdefault(n, DEFAULT_COST)
    return merged


def missing_measured(costs: Dict[str, float], seq: Sequence[str],
                     local: Dict[str, float] | None = None) -> List[str]:
    """列出「本机尚未实测过」的测试（本地成本表里没有的）。

    r427 修复：不能只看传入的 merged costs——那里面含内置默认值，
    对「_TEST_COST 已登记但本机没测过」的测试会误判为已测，导致
    --measure-costs 永远跳过它们，本地表永远补不全。
    """
    loc = _read_local() if local is None else local
    return [n for n in seq if n not in loc]


def record_cost(name: str, seconds: float) -> bool:
    """记录单个测试的实测耗时到本地成本表（写时合并，不丢旧记录）。"""
    if seconds < 0:
        return False
    costs = _read_local()
    costs[name] = float(seconds)
    return _write_local(costs)


def measure_missing(seq: Sequence[str],
                    runner: Callable[[str], None],
                    skip: Sequence[str] = (),
                    progress: Callable[[str, float], None] | None = None,
                    ) -> Dict[str, float]:
    """自动测量未在本机记录过的测试：逐个运行并计时，写回本地成本表。

    Args:
        seq: 待测序列。
        runner: 执行单个测试的回调（通常调用 run.py 里的测试函数）。
        skip: 跳过的测试名（如内嵌子进程的重测试——它们内部再起进程，测量
            结果会失真，用内置默认即可）。
        progress: 进度回调 (测试名, 秒数)。

    Returns:
        本次新测得的 {测试名: 秒数}。
    """
    local = _read_local()
    todo = [n for n in seq if n not in local and n not in skip]
    measured: Dict[str, float] = {}
    for n in todo:
        t0 = time.perf_counter()
        try:
            runner(n)
        except Exception:  # noqa: BLE001 — 测量失败不阻断，记 0 成本占位
            pass
        dt = time.perf_counter() - t0
        measured[n] = dt
        local[n] = dt
        if progress:
            progress(n, dt)
    if measured:
        _write_local(local)
    return measured


def assign_shards(seq: Sequence[str], costs: Dict[str, float], jobs: int,
                  serial_first: Sequence[str] = ()) -> List[List[str]]:
    """最优分片分配：LPT 贪心起点 + 局部搜索改进 makespan。

    动机：LPT（最长处理时间优先）对「同一台机实测成本」已较好，但仍是启发式。
    本函数在其基础上做一轮**成对交换 + 移动**的局部搜索，把最大分片负载
    尽量压低——新测试加入后能自动重新分配，无需人工调表。

    Args:
        seq: 待测序列（保持原顺序用于片内排序）。
        costs: 测试名 -> 成本秒数。
        jobs: 分片数。
        serial_first: 需要**先串行跑完**的测试（内嵌子进程的重测试）——
            这些必须聚在同一组串行执行，不能与并发分片同时开工（否则
            嵌套进程风暴，实测 448s → 597s）。

    Returns:
        jobs 个分片的测试名列表（片内保持原序）。
    """
    jobs = max(1, min(jobs, (len(seq) + 1) // 2))
    if jobs == 1:
        return [list(seq)]
    c = {n: float(costs.get(n, DEFAULT_COST)) for n in seq}

    # 内嵌并发测试：整体放进第 0 片（串行优先），其余按 LPT 分配到 jobs-1 片。
    # 依据：这些测试内部各起 6-7 个真实子进程；让它们与并行分片同时开工会
    # 形成嵌套风暴（实测三片各放一个时全量 448s → 597s）。
    serial_set = set(serial_first) & set(seq)
    assign: List[List[str]] = [[] for _ in range(jobs)]
    loads: List[float] = [0.0] * jobs
    if serial_set:
        assign[0].extend(n for n in seq if n in serial_set)
        loads[0] = sum(c[n] for n in assign[0])

    rest = [n for n in seq if n not in serial_set]
    # LPT 起点
    order = sorted(rest, key=lambda n: -c[n])
    for n in order:
        k = loads.index(min(loads))
        assign[k].append(n)
        loads[k] += c[n]

    # 局部搜索：反复把「最大片」里的项移动/交换到较轻的片，降低 makespan。
    # 判定口径：只要**新的最大片负载下降**就接受（不必让目标片变得更轻——
    # makespan 是关键指标；过严的 new_hi <= new_lo 条件会让优化提前终止，
    # 实测导致负载停在 [88.6, 73.0, 57.4] 而非均衡 [73,73,73]）。
    for _ in range(min(600, len(seq) * 3)):
        hi = loads.index(max(loads))
        lo = loads.index(min(loads))
        if hi == lo or loads[hi] - loads[lo] < 1e-9:
            break
        cur_max = loads[hi]
        best = None
        for i, n in enumerate(assign[hi]):
            for j, m in enumerate(assign[lo]):
                delta = c[n] - c[m]
                if delta >= 0:
                    continue
                new_hi = loads[hi] - delta
                new_lo = loads[lo] + delta
                if max(new_hi, new_lo) < cur_max - 1e-9:
                    gain = cur_max - max(new_hi, new_lo)
                    if best is None or gain > best[0]:
                        best = (gain, hi, lo, i, j, "swap")
            # 移动（不交换）
            new_hi = loads[hi] - c[n]
            new_lo = loads[lo] + c[n]
            if max(new_hi, new_lo) < cur_max - 1e-9:
                gain = cur_max - max(new_hi, new_lo)
                if best is None or gain > best[0]:
                    best = (gain, hi, lo, i, None, "move")
        if best is None:
            break
        _, hi, lo, i, j, kind = best
        n = assign[hi][i]
        if kind == "swap":
            m = assign[lo][j]
            assign[hi][i] = m
            assign[lo][j] = n
        else:
            assign[hi].pop(i)
            assign[lo].append(n)
        loads[hi] = sum(c[x] for x in assign[hi])
        loads[lo] = sum(c[x] for x in assign[lo])

    pos = {n: i for i, n in enumerate(seq)}
    return [sorted(a, key=lambda x: pos[x]) for a in assign]


def plan(seq: Sequence[str], defaults: Dict[str, float], jobs: int,
         serial_first: Sequence[str] = ()) -> Tuple[List[List[str]], Dict[str, float]]:
    """一步到位：加载本地成本 + 最优分片。返回 (分片, 生效成本表)。"""
    costs = load_costs(defaults, seq)
    return assign_shards(seq, costs, jobs, serial_first), costs


if __name__ == "__main__":
    # 简易 CLI：显示本地成本表概况
    loc = _read_local()
    print("本地成本文件:", COST_FILE, "存在" if COST_FILE.exists() else "（尚未生成）")
    print("本机已测测试数:", len(loc))
    if loc:
        top = sorted(loc.items(), key=lambda kv: -kv[1])[:10]
        print("最耗时的本机测试:")
        for k, v in top:
            print("  %7.2fs %s" % (v, k))

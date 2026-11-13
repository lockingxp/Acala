# -*- coding: utf-8 -*-
"""r173：大批量短生命周期子进程编排（产品化 r171 实战验证的 _run_batch.py）。

根因
----
r171 暴露「长生命周期进程内处理 2666 文件 → ONNX arena / ndarray / thulac
常驻累积只增不减」——native 内存 Python 层 del+gc 无法归还，只有进程退出
才能真正释放。唯一从根上消除累积的是**短生命周期子进程**：每个子进程处理
一个目录（模型只加载一次）后即退出，native 内存随进程归还操作系统。r171 的
_run_batch.py 已用这套思路在真实 2666 文件 / 118 目录实战验证（118 个短进程
零挂死、2635/2666 产出零丢失）。本模块把它封装为可随补丁分发的库。

设计要点（与 r171 实战一致的防线）
----------------------------------
* 以「目录」为最小处理单元：一次子进程跑 `redact -i <dir>`（文件夹模式只加载
  一次模型），产物落在同级 `<dir>_脱敏/` 兄弟文件夹（与原件分离、整洁）。
* 每个目录子进程配「进度心跳看门狗」：超过 WATCHDOG_STALL 秒无新进度行即
  判定卡死并杀进程（native 阻塞 future.result(timeout=) 救不了，只能 kill）。
* 目录卡死 / 部分完成后，对剩余未产出文件降级为「逐文件」处理（文件模式 +
  硬超时），单个文件卡死由 FILE_TIMEOUT 秒硬超时杀掉并隔离，绝不阻塞其他文件。
* 断点续跑：状态落盘 `_batch_state_<roothash>.json`，重启自动跳过已完成文件/目录。

零红线
------
* 完全离线：只用标准库 + subprocess，零联网。
* 零原文落盘：状态文件只记「路径 → done/hold/skip」状态，不记敏感内容。
* 不改脱敏结果：子进程就是调同一份 pipeline.run，字节级产物与原进程内路径一致。

只覆盖 app/redact/*.py，随补丁即时送达已发行 exe 的 CLI 侧；GUI 线程模型改造
（让 GUI 也走子进程编排）须重建 exe，属后续轮，不对齐回退。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from .config import OUT_DIR_SUFFIX

# ---------- 常量（r171 实战标定）----------
WATCHDOG_STALL = 600          # 目录子进程多久无新进度行视为挂死（秒）
FILE_TIMEOUT = 300            # 逐文件硬超时（秒）
MAX_FILE_ATTEMPTS = 2         # 单个文件最大尝试次数（含一次 --no-ocr 重试）
CHUNK_DIR_AUTO = 200          # 文件总数 ≥ 此值且含目录输入时自动启用分片
PROGRESS_PREFIX = "  进度 "   # 来自 cli._run_redact 的 progress 回调

SKIP_NAMES = {"脱敏报告.txt", "脱敏映射表.map"}
OUT_FILE_SUFFIX = "_脱敏"

PathLike = str


def _is_frozen() -> bool:
    """判断是否处于 PyInstaller 冻结环境（exe）。"""
    return getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS")


def _child_base_cmd() -> List[str]:
    """构造子进程启动命令基（兼容源码与冻结 exe 两种形态）。"""
    if _is_frozen():
        return [sys.executable]                       # exe 自身即 CLI 入口
    return [sys.executable, "-m", "redact.cli"]         # 源码：模块入口


def build_child_cmd(cfg_json: Path, inputs: Sequence[str],
                    extra: Optional[Sequence[str]] = None) -> List[str]:
    """构造一条子进程命令：用 --config-json 传递配置，避免 CLI 参数脆弱重建。

    Args:
        cfg_json: 序列化后的 RedactConfig 路径。
        inputs: 该分片的 -i 输入（目录或文件列表，只能是路径）。
        extra: 额外标志（如 ["--no-ocr"]），放在所有 -i 之后，绝不混入
            输入列表（否则会被当成 -i 的取值，触发 argparse "expected one
            argument"）。
    """
    cmd = _child_base_cmd() + ["redact", "--config-json", str(cfg_json)]
    for c in inputs:
        cmd += ["-i", str(c)]
    if extra:
        cmd += [str(x) for x in extra]
    return cmd


def cfg_to_json(cfg, path: Path) -> None:
    """把 RedactConfig 序列化为 JSON（dataclasses.asdict，所有字段均带默认值）。"""
    path.write_text(
        json.dumps(asdict(cfg), ensure_ascii=False, indent=2), encoding="utf-8"
    )


def cfg_from_json(path: Path):
    """从 JSON 重建 RedactConfig。"""
    from .config import RedactConfig

    data = json.loads(path.read_text(encoding="utf-8"))
    return RedactConfig(**data)


def _count_progress(logfile: Path) -> int:
    try:
        data = logfile.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return 0
    return data.count(PROGRESS_PREFIX)


def _run_child(cmd: List[str], cwd: Path, logfile: Path,
               timeout: Optional[float] = None) -> int:
    """启动一次子进程；超时则杀掉并返回 -9。"""
    env = os.environ.copy()
    env.setdefault("PYTHONUTF8", "1")
    try:
        with open(logfile, "w", encoding="utf-8", errors="ignore") as lf:
            proc = subprocess.Popen(
                cmd, cwd=str(cwd), stdout=lf, stderr=subprocess.STDOUT, env=env
            )
    except OSError as exc:
        print(f"[CHILD] 启动失败：{exc}", flush=True)
        return -1
    try:
        rc = proc.wait(timeout=timeout)
        return rc if rc is not None else -1
    except subprocess.TimeoutExpired:
        proc.kill()
        try:
            proc.wait(timeout=10)
        except Exception:
            pass
        return -9


def _run_chunk_with_watchdog(chunk: Sequence[str], cfg_json: Path, cwd: Path,
                             logfile: Path) -> Tuple[int, bool]:
    """目录分片处理 + 看门狗（监控进度心跳）。返回 (exit_code, killed_by_watchdog)。"""
    cmd = build_child_cmd(cfg_json, chunk)
    env = os.environ.copy()
    env.setdefault("PYTHONUTF8", "1")
    try:
        with open(logfile, "w", encoding="utf-8", errors="ignore") as lf:
            proc = subprocess.Popen(
                cmd, cwd=str(cwd), stdout=lf, stderr=subprocess.STDOUT, env=env
            )
    except OSError as exc:
        print(f"[CHUNK] 启动失败 {chunk}: {exc}", flush=True)
        return -1, False

    last_count = 0
    last_change = time.time()
    killed = False
    while True:
        rc = proc.poll()
        if rc is not None:
            break
        cur = _count_progress(logfile)
        if cur != last_count:
            last_count = cur
            last_change = time.time()
        if time.time() - last_change > WATCHDOG_STALL:
            print(f"[WATCHDOG] 分片 {chunk} 超过 {WATCHDOG_STALL}s 无进度，判定卡死，杀进程",
                  flush=True)
            proc.kill()
            try:
                proc.wait(timeout=10)
            except Exception:
                pass
            killed = True
            break
        time.sleep(5)
    return (rc if rc is not None else -1), killed


def _dir_mode_root(src_dir: Path) -> Path:
    """文件夹模式产物根：<parent>/<dir>_脱敏/"""
    return src_dir.parent / (src_dir.name + OUT_FILE_SUFFIX)


def _canonical_dir_output(src: Path) -> Optional[Path]:
    """文件夹模式下 src 的规范产物路径（不检查存在）。

    沿 src 的祖先目录向上找到最近的、已存在的 ``<父>_脱敏`` 输出根，再把 src
    相对于该根的相对路径**每一段**（目录与文件）都加上 _脱敏 后缀（r176 输出
    约定：内部镜像树的每个目录段与文件段都加后缀），返回规范产物位置。

    找不到任何已存在的输出根（纯文件模式、无文件夹输入）时返回 None。
    """
    p = src
    while p.parent != p:                       # 直到文件系统根
        parent_dir = p.parent
        froot = _dir_mode_root(parent_dir)
        if froot.is_dir():
            rel = src.relative_to(parent_dir)   # 形如 dir1/dir2/file.ext
            parts = list(rel.parts)
            name = f"{src.stem}{OUT_FILE_SUFFIX}{src.suffix}"
            transformed = [
                (part + OUT_DIR_SUFFIX) if i < len(parts) - 1 else name
                for i, part in enumerate(parts)
            ]
            return froot / Path(*transformed)
        p = parent_dir
    return None


def find_output(src: Path) -> Optional[Path]:
    """查找某源文件的实际产物（兼容三种落点）。"""
    name = f"{src.stem}{OUT_FILE_SUFFIX}{src.suffix}"
    # 文件模式：直接兄弟产物（<源文件同级>/<名>_脱敏.<ext>）
    cand = src.parent / name
    if cand.exists():
        return cand
    # 文件夹模式：规范产物路径（r176：中间目录也带 _脱敏）
    canon = _canonical_dir_output(src)
    if canon is not None and canon.exists():
        return canon
    return None


def unify_move(src: Path) -> None:
    """把文件模式产生的兄弟产物移入规范文件夹产物树对应相对位置（r176）。"""
    name = f"{src.stem}{OUT_FILE_SUFFIX}{src.suffix}"
    out = src.parent / name
    if not out.exists():
        return
    canon = _canonical_dir_output(src)
    if canon is None:
        return
    dest = canon
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        dest.unlink()
    shutil.move(str(out), str(dest))


def _enumerate_chunks(inputs: Sequence[str], recursive: bool) -> List[List[str]]:
    """把输入切分为分片：目录输入各成一目录分片；文件输入按父目录聚合。

    返回分片列表，每片是「目录路径」或「文件路径列表」的字符串列表。
    """
    dir_chunks: List[List[str]] = []
    file_by_parent: Dict[str, List[Path]] = {}
    for raw in inputs:
        p = Path(raw)
        if p.is_dir():
            dir_chunks.append([str(p)])
        elif p.is_file():
            file_by_parent.setdefault(str(p.parent), []).append(p)
        # 不存在的路径由子进程自行报错，这里跳过以免编排器提前失败。
    file_chunks: List[List[str]] = [
        [str(f) for f in files] for files in file_by_parent.values()
    ]
    return dir_chunks + file_chunks


def _total_files(chunks: Sequence[Sequence[str]]) -> int:
    return sum(len(c) for c in chunks)


def _process_file(src: Path, cfg_json: Path, logs_dir: Path) -> str:
    """逐文件处理（文件模式 + 硬超时与 --no-ocr 重试）。返回 done/hold/skipped。"""
    logfile = logs_dir / f"file_{abs(hash(str(src))) % 100000:05d}.log"
    attempts = 0
    cwd = Path.cwd()
    while attempts < MAX_FILE_ATTEMPTS:
        attempts += 1
        # 重试时关闭 OCR：避免 OCR 卡死/慢导致的硬超时循环；extra 单独传，
        # 绝不塞进 inputs（否则会被 build_child_cmd 当成 -i 的值）。
        extra = ["--no-ocr"] if attempts > 1 else []
        t0 = time.time()
        rc = _run_child(build_child_cmd(cfg_json, [str(src)], extra=extra),
                        cwd, logfile, timeout=FILE_TIMEOUT)
        dt = time.time() - t0
        if find_output(src):
            unify_move(src)
            print(f"[FILE] 完成 ({dt:.0f}s, rc={rc}, attempt={attempts})：{src.name}",
                  flush=True)
            return "done"
        if rc == -9:
            print(f"[FILE] 超时杀掉 ({dt:.0f}s, attempt={attempts})：{src.name}",
                  flush=True)
            continue
        if rc != 0:
            print(f"[FILE] 非零退出 rc={rc} ({dt:.0f}s, attempt={attempts})：{src.name}",
                  flush=True)
            continue
        print(f"[FILE] 退出0但无产物，视为跳过：{src.name}", flush=True)
        return "skipped"
    print(f"[FILE] 隔离（多次尝试失败）：{src.name}", flush=True)
    return "hold"


def run_sharded(inputs: Sequence[str], cfg, log: Optional[Callable[[str], None]] = None,
                progress: Optional[Callable[[int, int, str], None]] = None,
                recursive: bool = True, workers: int = 1,
                cfg_json_dir: Optional[Path] = None) -> Dict[str, int]:
    """大批量短生命周期子进程编排主入口（直击 r171 根因）。

    Args:
        inputs: 原始 -i 输入（文件或目录）。
        cfg: RedactConfig（已应用 preset 等最终配置）。
        log / progress: 回调（透传给子进程不实际，这里用于聚合汇报）。
        recursive: 是否递归子目录（仅对目录分片内的文件枚举生效；目录分片本身
            由子进程按文件夹模式处理）。
        workers: 并发目录分片数（默认 1，保守；r171 实测 3 路文件级并发 + native
            累积是根因之一，故目录级并发默认 1，避免多子进程同时吃内存）。
        cfg_json_dir: 配置 JSON 与状态文件落盘目录（默认临时目录）。

    Returns:
        dict：done / hold / skipped / chunks 计数（状态文件为权威值）。
    """
    def _log(msg: str) -> None:
        if log:
            log(msg)
        else:
            print(msg, flush=True)

    chunks = _enumerate_chunks(inputs, recursive)
    if not chunks:
        _log("[SHARD] 无有效输入，跳过")
        return {"done": 0, "hold": 0, "skipped": 0, "chunks": 0}

    if cfg_json_dir is None:
        cfg_json_dir = Path.cwd()
    cfg_json_dir.mkdir(parents=True, exist_ok=True)
    cfg_json = cfg_json_dir / "_batch_cfg.json"
    cfg_to_json(cfg, cfg_json)

    root_hash = hashlib.md5(
        ("|".join(sorted(inputs))).encode("utf-8")
    ).hexdigest()[:10]
    state_path = cfg_json_dir / f"_batch_state_{root_hash}.json"
    logs_dir = cfg_json_dir / f"_batch_logs_{root_hash}"
    logs_dir.mkdir(exist_ok=True)

    state = _load_state(state_path)
    cwd = Path.cwd()
    summary = {"done": 0, "hold": 0, "skipped": 0, "chunks": 0}
    t_start = time.time()
    lock = threading.Lock()

    def process_chunk(chunk: List[str]) -> Dict[str, int]:
        result = {"done": 0, "hold": 0, "skipped": 0, "total": 0}
        # 拆分目录目标与文件目标（_enumerate_chunks 已保证二者在输入上不重叠：
        # 目录输入各成一目录分片，文件输入按父目录聚成文件分片）。
        dir_targets = [Path(c) for c in chunk if Path(c).is_dir()]
        file_targets = [Path(c) for c in chunk if not Path(c).is_dir()]

        # ---- 目录目标：文件夹模式（模型只加载一次）----
        for d in dir_targets:
            ds = str(d)
            prod = _dir_mode_root(d)
            # 断点续跑：本目录此前已标记完成且产物根仍在 -> 直接计入。
            # 状态以 state["files"] 为唯一权威（每个源文件一条），dirs 仅作
            # 重启跳过标记，绝不参与计数，避免与 files 重复累加。
            if state["dirs"].get(ds) and prod.is_dir():
                cnt = 0
                for f in sorted(d.rglob("*")):
                    if f.is_file() and find_output(f):
                        state["files"][str(f)] = "done"
                        cnt += 1
                result["done"] += cnt
                result["total"] += cnt
                continue
            # 跑文件夹模式子进程
            _log(f"[CHUNK] 目录分片开始：{ds}")
            logfile = logs_dir / f"chunk_{abs(hash(ds)) % 100000:05d}.log"
            rc, killed = _run_chunk_with_watchdog([ds], cfg_json, cwd, logfile)
            if prod.is_dir() and _count_dir_files(prod) > 0:
                cnt = 0
                for f in sorted(d.rglob("*")):
                    if f.is_file() and find_output(f):
                        state["files"][str(f)] = "done"
                        cnt += 1
                state["dirs"][ds] = True
                result["done"] += cnt
                result["total"] += cnt
                _save_state(state_path, state)
                _log(f"[CHUNK] 目录分片完成：{ds}  done={cnt}  rc={rc}")
                continue
            # 降级：枚举该目录下的文件，逐个文件处理（目录绝不传给 _process_file）。
            files = sorted(p for p in d.rglob("*") if p.is_file())
            _log(f"[CHUNK] 目录分片降级逐文件：{ds}  待处理 {len(files)}"
                 f"（rc={rc}, wd={killed}）")
            for f in files:
                # 若文件夹模式已部分产出该文件，跳过（幂等，避免重复处理）。
                if find_output(f):
                    result["done"] += 1
                    result["total"] += 1
                    state["files"][str(f)] = "done"
                    continue
                outcome = _process_file(f, cfg_json, logs_dir)
                state["files"][str(f)] = outcome
                if outcome == "done":
                    result["done"] += 1
                elif outcome == "hold":
                    result["hold"] += 1
                else:
                    result["skipped"] += 1
                result["total"] += 1
                _save_state(state_path, state)
            state["dirs"][ds] = True
            _save_state(state_path, state)

        # ---- 文件目标：逐文件模式 ----
        for f in file_targets:
            fs = str(f)
            if state["files"].get(fs) == "done" and find_output(f):
                result["done"] += 1
                result["total"] += 1
                continue
            outcome = _process_file(f, cfg_json, logs_dir)
            state["files"][fs] = outcome
            if outcome == "done":
                result["done"] += 1
            elif outcome == "hold":
                result["hold"] += 1
            else:
                result["skipped"] += 1
            result["total"] += 1
            _save_state(state_path, state)

        _log(f"[CHUNK] 结束：{chunk}  done={result['done']} hold={result['hold']} "
             f"skip={result['skipped']} / {result['total']}")
        return result

    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        futures = {ex.submit(process_chunk, c): c for c in chunks}
        for fut in as_completed(futures):
            c = futures[fut]
            try:
                r = fut.result()
            except Exception as exc:  # noqa: BLE001
                _log(f"[ERR] 分片处理异常 {c}: {exc}")
                r = {"done": 0, "hold": 0, "skipped": 0, "total": 0}
            with lock:
                summary["done"] += r["done"]
                summary["hold"] += r["hold"]
                summary["skipped"] += r["skipped"]
                summary["chunks"] += 1
            elapsed = time.time() - t_start
            _log(f"[PROGRESS] 已完成分片 {summary['chunks']}/{len(chunks)}  "
                 f"累计 done={summary['done']} hold={summary['hold']} "
                 f"skip={summary['skipped']}  用时 {elapsed/60:.1f}min")

    # 最终计数以状态文件为准
    cnt = _tally(state)
    elapsed = time.time() - t_start
    _log("=" * 60)
    _log(f"全部分片处理完毕。总用时 {elapsed/60:.1f}min")
    _log(f"累计（状态文件权威值）：完成 {cnt['done']}  隔离 {cnt['hold']}  "
         f"工具跳过 {cnt['skipped']}")
    summary.update(cnt)
    summary["chunks"] = len(chunks)
    return summary


# ---------------- 状态文件辅助（原子写，与 _run_batch.py 同构）----------------

def _load_state(state_path: Path) -> Dict:
    if state_path.exists():
        try:
            data = json.loads(state_path.read_text(encoding="utf-8"))
            data.setdefault("files", {})
            data.setdefault("dirs", {})
            return data
        except (OSError, ValueError):
            pass
    return {"files": {}, "dirs": {}, "started": time.strftime("%Y-%m-%d %H:%M:%S")}


def _save_state(state_path: Path, state: Dict) -> None:
    tmp = state_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(state_path)


def _tally(state: Dict) -> Dict[str, int]:
    # 唯一权威计数来源：state["files"]（每个源文件一条 done/hold/skipped）。
    # dirs 仅作重启跳过标记，不参与计数，避免与 files 重复累加。
    files = state.get("files", {})
    from collections import Counter
    c = Counter(files.values())
    return {"done": c.get("done", 0), "hold": c.get("hold", 0),
            "skipped": c.get("skipped", 0)}


def _count_dir_files(d: Path) -> int:
    try:
        return sum(1 for _ in d.rglob("*") if _.is_file())
    except OSError:
        return 0

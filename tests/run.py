"""不动脱敏测试套件——调度器（r483 拆分后）。

用法不变（零依赖，直接用 `python tests/run.py` 运行）：
    python tests/run.py                # 3 分片并行（默认，LPT 按实测成本均衡）
    python tests/run.py --serial       # 原串行模式（调试用）
    python tests/run.py --only=r407    # 聚焦回归
    python tests/run.py --tier fast    # 快速层
    python tests/run.py --list         # 列出全部测试名

架构（r483）：
    run.py      本文件——纯调度：参数解析 / 分片 / 成本模型 / 子分片入口
    _harness.py 共享基座：断言计数器 / 17 夹具 / 注册表 / LPT 分片
    _tests_*.py 用例模块（8 个，233 个测试按行数均衡切分）
新增测试：写进对应 _tests 模块 → 在 _TEST_SEQUENCE 注册 → 补 _TEST_COST。
globals() 分发依赖 `import *` 带入的全部测试名，模块内 __all__ 必须全量。
"""

from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import _harness as _H  # noqa: E402
from _harness import *  # noqa: E402,F401,F403
from _tests_core import *  # noqa: F401,F403
from _tests_review_gui import *  # noqa: F401,F403
from _tests_ocr_material import *  # noqa: F401,F403
from _tests_shards_formats import *  # noqa: F401,F403
from _tests_hardening import *  # noqa: F401,F403
from _tests_ole_shard import *  # noqa: F401,F403
from _tests_audit_r005 import *  # noqa: F401,F403
from _tests_audit_r450 import *  # noqa: F401,F403
from _tests_pii_bench import *  # noqa: F401,F403
from _tests_public_figures import *  # noqa: F401,F403

# r633 教训守卫：WorkBuddy 应用更新会重置 python 环境（site-packages 是
# 指向应用 vendor 的 junction，应用侧事件会干净替换、已装依赖全部失效）。
# 信息性预检——只报告不安装：套件设计为零依赖直跑，PySide6 刻意不装
# （GUI 测试靠静态守卫硬跳过），自动安装会破坏该设计。
try:
    import importlib as _il
    _MISSING = []
    for _m in ("PIL", "lxml", "cryptography", "cv2", "pypdfium2",
               "reportlab", "jieba", "numpy", "win32com"):
        try:
            _il.import_module(_m)
        except ImportError:
            _MISSING.append(_m)
    if _MISSING:
        print("[dep_guard] 环境缺失依赖（相关用例将失败）：%s"
              % ", ".join(_MISSING))
except Exception:  # noqa: BLE001
    pass


def _shard_entry(names: List[str], q: Any) -> None:
    """子进程入口：按名执行测试分片，计数与输出经队列回传主进程。

    单测试抛异常不再中断整轮（原串行模式会崩掉全部后续测试），
    统一记 FAIL 并继续——fail-closed 语义不变，定位信息更完整。
    """
    import contextlib
    import io
    import traceback as _tb
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        for name in names:
            fn = globals().get(name)
            if fn is None:
                check(f"{name} 存在", False, "main 序列引用了未定义的测试函数")
                continue
            try:
                fn()
            except Exception:
                check(f"{name} 未抛异常", False, _tb.format_exc()[-300:])
    # r416：载荷带分片标签——结果按完成序回传，父进程按标签归位（原按启动序 zip 会错位）
    # r419：空分片在 LPT 收缩后不应出现，但要补干燥屏障
    q.put((names and names[0] or None, _H._PASS, _H._FAIL, _H._SKIP, buf.getvalue()))


def main(argv: Optional[List[str]] = None) -> int:
    """回归入口。

    用法：
        python tests/run.py                # 3 分片并行（默认，LPT 按实测成本均衡）
        python tests/run.py --serial       # 原串行模式（调试用）
        python tests/run.py --only=r407    # 聚焦回归：只跑名字含 r407 的测试
        python tests/run.py --tier fast    # 快速层：跳过 20 个重测试（分片
                                          # 跨进程/OCR 真实推理/多页位图），
                                          # 低配机日常验证约 30s，发版前跑完整层
        python tests/run.py --measure-costs   # 测轻测试成本（本机未测的）
        python tests/run.py --measure-cpu-bound  # r427：测 CPU 密集项成本（串行）
        python tests/run.py --list         # 列出全部测试名
    """
    args = list(sys.argv[1:] if argv is None else argv)
    only = None
    serial = False
    tier = "full"
    jobs = 3
    measure_costs = False
    measure_cpu_bound = False
    for a in args:
        if a == "--serial":
            serial = True
        elif a == "--measure-costs":
            measure_costs = True
        elif a == "--measure-cpu-bound":
            # r427：CPU 密集项本地化入口（原 --measure-costs 永久跳过这 20 项，
            # 新机器无法本地化占 84.6% 成本的重测试）。串行实测，与 Phase 1 同构。
            measure_cpu_bound = True
        elif a.startswith("--jobs="):
            jobs = max(1, int(a.split("=", 1)[1]))
        elif a.startswith("--only="):
            only = a.split("=", 1)[1].strip()
        elif a == "--list":
            for n in _TEST_SEQUENCE:
                print(n)
            return 0
        elif a.startswith("--tier="):
            tier = a.split("=", 1)[1].strip().lower()
            if tier not in ("fast", "full"):
                print(f"未知层级：{tier}（支持 fast / full）")
                return 2
        else:
            print(f"未知参数：{a}（支持 --serial / --jobs=N / --only=关键词 / "
                  f"--tier=fast / --list / --measure-costs / --measure-cpu-bound）")
            return 2
    seq = list(_TEST_SEQUENCE)
    if only:
        seq = [n for n in seq if only in n]
        if not seq:
            print(f"--only={only} 无匹配测试")
            return 2
    if tier == "fast":
        skipped = [n for n in seq if n in _HEAVY_TESTS]
        seq = [n for n in seq if n not in _HEAVY_TESTS]
        print("----- fast 层：跳过 %d 个重测试（分片跨进程/OCR/多页位图）-----"
              % len(skipped))

    import time
    t0 = time.perf_counter()

    # r424：成本表机器本地化 + 混合架构 + 自动测成本。
    #   ① 成本优先用本机实测（tests/_cost_local.json，各机私有、不入 tests 包）；
    #      本机没测过的用内置默认值兜底。
    #   ② 内嵌子进程的重测试（r199/r197/r174）先**串行**跑完，再并行其余，
    #      避免嵌套进程风暴（实测三片各放一个：全量 448s → 597s）。
    #   ③ 测量是**独立动作**（--measure-costs）：测量本身要跑一遍测试，
    #      混进回归等于双倍耗时（实测 156 项未测量时混跑 → 全量 14min）。
    #      日常回归只读取本地成本表；新增测试的成本由测量命令补齐。
    try:
        import cost_model as _CM
    except ImportError:  # pragma: no cover — 兜底：模块缺失时用内置表
        _CM = None
    costs = dict(_TEST_COST)
    if _CM is not None:
        costs = _CM.load_costs(_TEST_COST, seq)

    if measure_costs or measure_cpu_bound:
        # 独立测量模式：只测本机未记录的测试并写回本地表，不做回归。
        # r427：--measure-cpu-bound 专测 CPU 密集项（串行），补齐 --measure-costs
        # 永久跳过这 20 项的缺口；两者可组合（等价于测全部 181 项）。
        unmeasured = _CM.missing_measured(costs, seq) if _CM else []
        if measure_cpu_bound:
            targets = [n for n in unmeasured if n in _CPU_BOUND]
            print("----- r427：CPU 密集项测量模式，本机待测 %d 项（串行）-----" % len(targets))
        else:
            targets = [n for n in unmeasured if n not in _CPU_BOUND]
            print("----- r424：测量模式，本机待测 %d 项（内嵌并发测试跳过）-----" % len(targets))

        def _measure_one(n: str) -> None:
            fn = globals().get(n)
            if fn is not None:
                fn()

        def _progress(n: str, dt: float) -> None:
            print("  [测量] %-52s %7.2fs" % (n, dt), flush=True)

        if _CM is not None:
            # r427 修正：skip 集合由开关组合唯一决定，一次调用到位。
            #   --measure-costs 单用       -> 只测轻项（跳过 CPU）
            #   --measure-cpu-bound 单用   -> 只测 CPU 项（跳过轻项）
            #   两者都给                   -> 全测（skip 为空）
            # 切勿在 if targets 内无条件再调一次 CPU 测量——会让单用
            # --measure-costs 时轻项永远测不到（r427 审计轮自查抓到）。
            if measure_costs and measure_cpu_bound:
                skip: list[str] = []
            elif measure_cpu_bound:
                skip = [n for n in seq if n not in _CPU_BOUND]
            else:
                skip = [n for n in seq if n in _CPU_BOUND]
            _CM.measure_missing(seq, _measure_one, skip=skip, progress=_progress)
            print("----- 本地成本表已更新：%s -----" % _CM.COST_FILE)
        return 0

    # 混合架构（r424 实测定案，r450 按逐项并发比实测修订）：
    #   * Phase 1 串行跑**真·核独占**项（并发加速比 ≥1.0，且内部起子进程），
    #     避免与并行分片同时开工造成嵌套进程风暴；
    #   * Phase 2 并行跑其余全部测试（含原「CPU 密集」20 项中的 17 项）——
    #     r450 逐项实测显示其中 8 项并行反而快 26%~34%。
    #   * 依据（r450 本机实测，「单跑 vs 与一路并发」之比，<1 = 并行更快）：
    #     ocr_advanced_preprocess 0.74、gif_multipage 0.70、
    #     ocr_low_quality_gate 0.70、r174_shard_byte_equality 0.66、
    #     r119_ocr_sidecar 0.60、neg_fuzz_ner 0.41 —— 并行明显更快；
    #     r199_shard_crossproc 1.01、r197_shard_split_equality 1.03、
    #     tiff_multipage 1.07、ofd_image 1.22 —— 并行无益或更慢，保留串行。
    #   * 成本表已按实测重标（r450：Phase2 原预估 302s vs 实测 55s，
    #     高估 5.5 倍，导致 LPT 假均衡），否则分片仍会失衡。
    if _LEGACY_SCHED:
        # r451 AB/BA：旧调度（r449）——_CPU_BOUND 全部串行
        cpu_bound = [n for n in seq if n in _CPU_BOUND]
    else:
        cpu_bound = [n for n in seq if n in _KERNEL_EXCLUSIVE]
    parallel_set = [n for n in seq if n not in set(cpu_bound)]

    if serial or len(seq) < 30:
        for name in seq:
            fn = globals().get(name)
            if fn is None:
                check(f"{name} 存在", False, "main 序列引用了未定义的测试函数")
                continue
            fn()
    else:
        # Phase 1：真·核独占项串行（不与并行分片同时开工，避免嵌套进程风暴）
        if cpu_bound:
            print("----- Phase 1：核独占重测试串行执行（%d 项）-----" % len(cpu_bound))
            for name in cpu_bound:
                fn = globals().get(name)
                if fn is None:
                    check(f"{name} 存在", False, "main 序列引用了未定义的测试函数")
                    continue
                fn()
        # Phase 2：轻测试按最优分片并行
        shards = (_CM.assign_shards(parallel_set, costs, jobs, serial_first=())
                  if _CM is not None else _balance_shards(parallel_set, jobs))
        shards = [sh for sh in shards if sh]
        if _CM is not None:
            loads = [round(sum(costs.get(n, 1.0) for n in sh), 1) for sh in shards]
            print("----- Phase 2：%d 项轻测试并行分片 %d 片（预估负载 %s 秒）-----"
                  % (len(parallel_set), len(shards), loads))
        import multiprocessing as _mp
        q = _mp.Queue()
        procs = [_mp.Process(target=_shard_entry, args=(sh, q))
                 for sh in shards]
        for p in procs:
            p.start()
        # r416：q.get 带超时 + exitcode 检查。子分片硬崩（native 段错误/
        # os._exit/OOM）时 q.put 不执行，原实现父进程 q.get 永久阻塞——
        # 表现为整轮挂死且无任何输出。现单分片 30 分钟兜底，超时/崩溃
        # 分片计 FAIL 并提示用 --serial 复现，整轮保证退出。
        # r419：每分片按索引归位，一个分片超时不丢其余分片的回传结果
        # （原实现 q.get 一断 Fin 断全 体），一个分片 crash 不拖死整轮。
        import queue as _queue
        by_index: dict = {}
        for i, p in enumerate(procs):
            try:
                tag, p_, f_, s_, out = q.get(timeout=1800)
                by_index[i] = (tag, p_, f_, s_, out)
            except _queue.Empty:
                # 本分片卡死标 None，不断链、不吞其余结果
                by_index[i] = None
        for p in procs:
            p.join(timeout=60)
            if p.is_alive():
                p.terminate()
                p.join(timeout=10)
        acc = [_H._PASS, _H._FAIL, _H._SKIP]
        for i, (sh, p) in enumerate(zip(shards, procs)):
            res = by_index.get(i)
            head = sh[0] if sh else None
            if res is None:
                print(f"\n----- 分片（头 {head}）异常终止，未回结果"
                      f"（exitcode={p.exitcode}）-----")
                print("  定位：python tests/run.py --only="
                      f"{(head or '').split('test_')[-1]} --serial")
                acc[1] += 1
                continue
            tag, p_, f_, s_, out = res
            if p.exitcode != 0:
                print(f"\n[WARN] 分片（头 {tag}）退出码 {p.exitcode}，"
                      "结果以其自身计数为准")
            print(f"\n----- 分片头 {tag} … 尾 {sh[-1] if sh else None} -----")
            print(out, end="")
            acc[0] += p_
            acc[1] += f_
            acc[2] += s_
        # r451：Phase 1 串行项在父进程内 check() 的计数必须保留——原实现
        # acc 从 0 起算后整体覆盖 _H._PASS/_H._FAIL/_H._SKIP，串行项的断言数被静默
        # 丢弃（r449 时代 20 项串行少报约 634 次断言，表现为「通过数」随
        # 调度变化；AB/BA 终验时两臂 2474 vs 3093 暴露此问题）。
        _H._PASS, _H._FAIL, _H._SKIP = acc

    dt = time.perf_counter() - t0
    print(f"\n==== 结果：{_H._PASS} 通过 / {_H._FAIL} 失败 / {_H._SKIP} 跳过（{dt:.0f}s） ====")
    return 1 if _H._FAIL else 0


# r483：_tests 模块内嵌调用 main（r427 行为断言）——main 属调度器，
# 不进 harness；用模块属性回填避免循环导入。
_H.main = main

if __name__ == "__main__":
    raise SystemExit(main())

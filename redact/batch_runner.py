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

r178：GUI 大批量也走短生命周期子进程分片。GUI 是 windowed exe（子进程 stdout→
devnull 会让看门狗失效），故分片子进程强制用同目录 console 兄弟 exe
（走马楼_CLI.exe，通过 override_exe 注入）。纯 app/redact 源码改动随补丁即时
送达已发行 exe，无需重建 exe（_AppPackageFinder 优先磁盘源码覆盖）。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from .atomic import atomic_write
from .config import (IMAGE_EXT, OUT_DIR_SUFFIX, OUTPUT_EXT_MAP,
                     report_path_for)

# ---------- 常量（r171 实战标定）----------
WATCHDOG_STALL = 600          # 目录子进程多久无新进度行视为挂死（秒）
FILE_TIMEOUT = 300            # 逐文件硬超时（秒）
MAX_FILE_ATTEMPTS = 2         # 单个文件最大尝试次数（含一次 --no-ocr 重试）
CHUNK_DIR_AUTO = 200          # 文件总数 ≥ 此值且含目录输入时自动启用分片
CHUNK_SIZE_AUTO_MB = 1024      # 总字节 ≥ 此值（MB）也自动启用分片（尺寸维度，r197）
MB = 1024 * 1024               # r197：MB 换算字节
PROGRESS_PREFIX = "  进度 "   # 来自 cli._run_redact 的 progress 回调
# r407：cli 逐页进度行（「    [页 d/t] …」，cli.py 的 pdf/ofd 页级回调）。
# 大 PDF/OFD 单件 OCR 超过 WATCHDOG_STALL 很常见，文件级完成行迟迟不出现，
# 但页级行持续刷新——心跳必须计入，否则正常子进程被误杀、降级后再次
# 超时、最终隔离，扫描件系统性产不出脱敏稿。
PAGE_PROGRESS_PREFIX = "    [页 "

SKIP_NAMES = {"脱敏报告.txt", "脱敏映射表.map"}
OUT_FILE_SUFFIX = "_脱敏"

# r352：GUI（windowed exe）批量会反复启动 console 兄弟 exe，Windows 下每次
# Popen 都弹一个黑窗并抢占焦点（批次越大弹得越多，用户几乎无法操作电脑）。
# 子进程 stdout/stderr 均已重定向到日志文件，控制台无实际用途；
# CREATE_NO_WINDOW 创建隐藏控制台，日志照常可读（看门狗不受影响）。
# 非 Windows 平台为 0（无此 flag，保持原语义）。
_PROC_CREATIONFLAGS = (subprocess.CREATE_NO_WINDOW
                       if sys.platform == "win32" else 0)


# ---------- r352：暂停（挂起子进程，方便用户临时用电脑） ----------

def _suspend_process(proc: subprocess.Popen) -> bool:
    """Windows：挂起子进程（ntdll NtSuspendProcess）。失败/非 Windows 返回 False。

    不引入 psutil（供应链锁定，不新增依赖）；ctypes 直调 ntdll 即可。
    仅挂起主子进程本身——CLI 子进程内模型/OCR/PDFium 均在进程内，无孙进程。
    """
    if sys.platform != "win32" or proc is None:
        return False
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32")
        nt = ctypes.WinDLL("ntdll")
        PROCESS_SUSPEND_RESUME = 0x0800
        # r357：必须显式声明签名——WinDLL 默认 restype=c_int（32 位），
        # 而 OpenProcess 返回 64 位 HANDLE，截断后 NtSuspendProcess 收到坏句柄
        # 会静默失败，表现为「以为暂停了其实没暂停」。
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        nt.NtSuspendProcess.argtypes = [wintypes.HANDLE]
        nt.NtSuspendProcess.restype = ctypes.c_long
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        h = k32.OpenProcess(PROCESS_SUSPEND_RESUME, False, proc.pid)
        if not h:
            return False
        try:
            return int(nt.NtSuspendProcess(h)) == 0
        finally:
            k32.CloseHandle(h)
    except Exception:
        return False


def _resume_process(proc: subprocess.Popen) -> bool:
    """Windows：恢复子进程（ntdll NtResumeProcess）。失败/非 Windows 返回 False。"""
    if sys.platform != "win32" or proc is None:
        return False
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32")
        nt = ctypes.WinDLL("ntdll")
        PROCESS_SUSPEND_RESUME = 0x0800
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        nt.NtResumeProcess.argtypes = [wintypes.HANDLE]
        nt.NtResumeProcess.restype = ctypes.c_long
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        h = k32.OpenProcess(PROCESS_SUSPEND_RESUME, False, proc.pid)
        if not h:
            return False
        try:
            return int(nt.NtResumeProcess(h)) == 0
        finally:
            k32.CloseHandle(h)
    except Exception:
        return False


def _wait_unpaused(pause_cb: Optional[Callable[[], bool]],
                   cancel: Optional[Callable[[], bool]],
                   tag: str) -> None:
    """启动前等待：暂停期间不启动新子进程，直到恢复或取消。"""
    while pause_cb and pause_cb() and not (cancel and cancel()):
        time.sleep(2)

PathLike = str


def _is_frozen() -> bool:
    """判断是否处于 PyInstaller 冻结环境（exe）。"""
    return getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS")


def _child_base_cmd(override_exe: Optional[str] = None) -> List[str]:
    """构造子进程启动命令基（兼容源码与冻结 exe 两种形态）。

    override_exe：GUI 场景专用。GUI 自身是 windowed exe（stdout→devnull），
    若用它做子进程，batch_runner 的进度心跳读取/看门狗会失效。故 GUI 分片
    必须改用同目录的 console 兄弟 exe（走马楼_CLI.exe）。仅冻结态生效，
    源码态忽略（源码态子进程走 ``-m redact.cli``，stdout 正常）。
    """
    if override_exe and _is_frozen():
        return [override_exe]
    if _is_frozen():
        return [sys.executable]                       # exe 自身即 CLI 入口
    return [sys.executable, "-m", "redact.cli"]         # 源码：模块入口


def build_child_cmd(cfg_json: Path, inputs: Sequence[str],
                    extra: Optional[Sequence[str]] = None,
                    override_exe: Optional[str] = None) -> List[str]:
    """构造一条子进程命令：用 --config-json 传递配置，避免 CLI 参数脆弱重建。

    Args:
        cfg_json: 序列化后的 RedactConfig 路径。
        inputs: 该分片的 -i 输入（目录或文件列表，只能是路径）。
        extra: 额外标志（如 ["--no-ocr"]），放在所有 -i 之后，绝不混入
            输入列表（否则会被当成 -i 的取值，触发 argparse "expected one
            argument"）。
        override_exe: GUI 分片专用，强制子进程走同目录 console 兄弟 exe。
    """
    cmd = _child_base_cmd(override_exe) + ["redact", "--config-json", str(cfg_json)]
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


# ---------------- 跨进程标量汇总（零原文：只整数/路径）----------------

def default_batch_workers() -> int:
    """分片并发子进程数的自动档（r444；0=自动时由这里决定）。

    实测依据（r444，本机 4 逻辑核/2c4t 同档，8 案卷纯 docx，AB/BA 5~7 配对，
    固定盐逐字节等价）：batch_workers 1/2/3 中位耗时 31.64/31.42/32.17s，
    差异 <2.5%、符号置换 p=0.20~0.81 均不显著。原因：分片是**目录级**，
    每片内部 pipeline.run 已按 max_workers 自动分档（2c4t→3 线程）并发，
    再加进程数只会争抢同一批物理核、并多占 NER 模型内存。

    故分档原则：**进程数不叠乘文件级并发**，按逻辑核与内存保守取值——
      ・≤4 核：1（含 2c4t；实测无收益，保持最省内存）
      ・5~8 核：2（内存 ≤16GB 时仍 1，避免模型实例挤爆）
      ・>8 核：4（内存 ≤16GB 时 2）
    内存探测失败按 16GB 归档（与 pipeline._default_workers 同口径）。
    用户可用 batch_workers>0 显式覆盖（如大案卷独享机器时调高）。
    """
    cpu = os.cpu_count() or 1
    total_gb = 16.0
    try:
        import ctypes

        class _MEMSTATUSEX(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong),
                        ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong),
                        ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong),
                        ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong),
                        ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

        stat = _MEMSTATUSEX()
        stat.dwLength = ctypes.sizeof(stat)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat))
        total_gb = stat.ullTotalPhys / (2**30)
    except Exception:
        pass
    if cpu <= 4:
        return 1
    base = 2 if cpu <= 8 else 4
    # r446：内存保守档按核数降一档，而非一律 1——注释承诺的「5-8 核 1、
    # >8 核 2」才与实现一致（子代理审计发现的实现/注释不符）。
    if total_gb <= 16:
        w = 1 if cpu <= 8 else 2
    else:
        w = base
    # 信创国产 CPU 算力弱于同核数 x86（调研 2026-12），按性能分缩放；
    # x86 基准机型 score=1.0 原样返回，历史行为不变。
    from .cpu_tier import scale_workers

    return scale_workers(w)


def _input_key(inputs: Sequence[str]) -> str:
    """跨进程稳定命名：必须用 md5（hash() 进程间不稳定），父编排器与子进程
    才能对上同一份报告文件。"""
    return hashlib.md5(
        ("|".join(sorted(inputs))).encode("utf-8")
    ).hexdigest()[:16]


def report_path_for_inputs(inputs: Sequence[str], cfg_json: Path) -> Path:
    """子进程报告落点（与 cfg_json 同级）；父子双方用同一 _input_key 对齐。"""
    return cfg_json.parent / f"_batch_report_{_input_key(inputs)}.json"


def _read_child_report(path: Path) -> Dict[str, object]:
    """读子进程写的标量汇总；缺失/损坏返回空字典（不阻断主流程）。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {
        "replaced_total": int(data.get("replaced_total", 0) or 0),
        "ok_count": int(data.get("ok_count", 0) or 0),
        "mapping_files": list(data.get("mapping_files", []) or []),
        # r354：各输出根计数（只含路径与整数，零原文），供父侧聚合批次报告。
        "root_stats": dict(data.get("root_stats", {}) or {}),
        # r443：子进程回传的实际产物路径（源绝对路径 → 产物绝对路径）。
        "outputs": dict(data.get("outputs", {}) or {}),
    }


def _merge_root_stats(dst: Dict[str, Dict[str, object]],
                      root_stats: Optional[Dict[str, object]], mode: str
                      ) -> None:
    """r354：把子进程上报的各输出根计数累进父侧聚合表（线程不安全，调用方持锁）。"""
    for root, st in (root_stats or {}).items():
        agg = dst.setdefault(root, {
            "files": 0, "ok": 0, "skipped": 0, "replaced": 0,
            "audit_pass": 0, "audit_residual": 0, "audit_suspect": 0,
            "audit_skipped": 0, "audit_errors": 0, "audit_no_text": 0,
            # r450：未脱敏扫描页数（整数，零原文）
            "scan_unredacted": 0,
            "modes": set(), "contribs": 0,
        })
        for k in ("files", "ok", "skipped", "replaced", "audit_pass",
                  "audit_residual", "audit_suspect", "audit_skipped",
                  "audit_errors", "audit_no_text", "scan_unredacted"):
            try:
                agg[k] += int((st or {}).get(k, 0) or 0)
            except (TypeError, ValueError):
                pass
        if mode:
            agg["modes"].add(mode)
        agg["contribs"] += 1


def _snapshot_dir_report(root_stats: Dict[str, object], logs_dir: Path) -> None:
    """r354：目录分片子进程的报告是完整覆盖该目录的，立即快照到 logs_dir，
    防止同输出根后续文件分片子进程覆盖它（聚合时按需恢复）。"""
    for root in (root_stats or {}):
        try:
            # r412：报告移出产物目录（report_path_for），快照读新路径。
            rp = Path(report_path_for(str(root)))
            if rp.is_file():
                dst = logs_dir / (
                    "dir_report_" + hashlib.md5(root.encode("utf-8")).hexdigest()[:10]
                    + ".txt")
                shutil.copyfile(rp, dst)
        except OSError:
            continue


def _write_batch_reports(summary: Dict[str, object], logs_dir: Path,
                         log: Callable[[str], None], write_report: bool = True) -> None:
    """r354 核心修复：批次结束后按输出根写聚合版脱敏报告。

    r362：write_report=False 时跳过落盘（报告仍汇总但不写文件）。

    根因：文件模式下每个文件是独立子进程，每个子进程都会在输出根写一份
    ``脱敏报告.txt``——几千个文件互相覆盖，最终报告只剩**最后一个文件**的
    统计（用户实测：报告统计数远小于文件夹实际文件数）。

    规则：
    - 输出根只被 1 个目录分片子进程贡献 → 子报告天然完整，保留不动；
    - 其余情况（文件分片、混合、多贡献）→ 父侧写聚合报告覆盖，逐文件明细
      来自父侧状态与子进程标量；目录分片子报告若有快照则以
      ``<输出根名>_目录明细.txt`` 保留在旁路「脱敏报告」目录（r450 起
      与汇总报告同址，不再落进产物目录）。
    """
    if not write_report:
        return
    from . import __version__
    roots: Dict[str, Dict[str, object]] = summary.get("root_stats") or {}
    if not roots:
        return
    lines_by_root: Dict[str, List[Tuple[str, str, int]]] = {}
    for root, rel, outcome, replaced in summary.get("file_lines") or []:
        lines_by_root.setdefault(root, []).append((rel, outcome, replaced))
    written = 0
    for root, agg in roots.items():
        modes = agg.get("modes") or set()
        if modes == {"dir"} and int(agg.get("contribs", 0)) == 1:
            continue                       # 单目录分片贡献：子报告完整，保留
        rootp = Path(root)
        if not rootp.is_dir():
            continue
        if "dir" in modes:
            snap = logs_dir / (
                "dir_report_" + hashlib.md5(root.encode("utf-8")).hexdigest()[:10]
                + ".txt")
            if snap.is_file():
                try:
                    # r450（r412 红线）：目录明细同样移出产物目录，
                    # 落旁路「脱敏报告」目录，与汇总报告同址。
                    rp0 = Path(report_path_for(str(rootp)))
                    detail = rp0.parent / (rp0.stem + "_目录明细.txt")
                    rp0.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(snap, detail)
                except OSError:
                    pass
        files = int(agg.get("files", 0))
        ok = int(agg.get("ok", 0))
        replaced = int(agg.get("replaced", 0))
        out: List[str] = [
            f"走马楼 批次汇总报告（v{__version__}）",
            f"生成时间：{time.strftime('%Y-%m-%d %H:%M:%S')}    输出根：{root}",
            f"本报告由批次编排器汇总 {int(agg.get('contribs', 0))} 个子进程分片生成，"
            "覆盖本输出根全部已处理文件（r354 修复前仅保留最后一个分片的统计）。",
            "",
            f"处理文件：{files} 个（成功 {ok}，其余为跳过/隔离/失败）",
            f"替换实体：{replaced} 处",
        ]
        audits = [("通过", "audit_pass"), ("残留", "audit_residual"),
                  ("疑似", "audit_suspect"), ("自检跳过", "audit_skipped"),
                  ("错误", "audit_errors"), ("无文本", "audit_no_text")]
        audit_sums = [(name, int(agg.get(key, 0))) for name, key in audits]
        if any(v for _, v in audit_sums):
            out.append("产物残留自检：" + " / ".join(
                f"{n} {v}" for n, v in audit_sums if v))
        # r450：未脱敏扫描页告警进落盘聚合报告（与 ShardedReport.render 口径一致）。
        scan_unred = int(agg.get("scan_unredacted", 0))
        if scan_unred:
            out.append(
                f"⚠ 警告：{scan_unred} 页扫描页未脱敏"
                "（原页含未脱敏信息已保留，产物禁止外发，需人工处理）")
        out.append("")
        flines = lines_by_root.get(root) or []
        if flines:
            out.append(f"逐文件明细（{len(flines)} 项）：")
            for rel, outcome, rep in flines:
                if outcome == "done":
                    mark = f"完成（替换 {rep} 处）" if rep else "完成"
                elif outcome == "hold":
                    mark = "隔离"
                else:
                    mark = "跳过"
                out.append(f"  {rel} —— {mark}")
            out.append("")
        try:
            # r412：报告移出产物目录，汇总报告写旁路「脱敏报告」目录。
            rp = Path(report_path_for(str(rootp)))
            rp.parent.mkdir(parents=True, exist_ok=True)
            rp.write_text("\n".join(out) + "\n", encoding="utf-8")
            written += 1
        except OSError as exc:
            log(f"[RPT] 聚合报告写入失败 {rootp}: {exc}")
    if written:
        log(f"[RPT] 已写 {written} 份批次汇总报告（各输出根旁路脱敏报告目录）")


def should_shard(inputs: Sequence[str],
                 threshold: int = CHUNK_DIR_AUTO,
                 size_mb: float = CHUNK_SIZE_AUTO_MB) -> bool:
    """r173/r178/r196/r197：自动分片总开关（数量维度「或」尺寸维度）。

    满足以下任一即启用短生命周期子进程分片（直击 r171 长驻进程 native
    内存累积根因）：
      - 文件总数 ≥ threshold（数量维度，r196 起可配置，默认 100）；
      - 总字节 ≥ size_mb（尺寸维度，r197 新增，默认 1024MB）。
    尺寸维度专治「少数巨型扫描件按数量不触发分片、却留在父进程内累积内存」
    的退化（例：3 个 500MB PDF = 1.5GB OCR 负载，文件数仅 3 < 100）。
    threshold / size_mb 实际来自 RedactConfig（batch_shard_threshold /
    batch_shard_size_mb）。
    """
    total = 0
    total_bytes = 0
    limit_bytes = int(size_mb * MB) if size_mb and size_mb > 0 else 0
    for raw in inputs:
        p = Path(raw)
        if p.is_dir():
            try:
                for _root, _dirs, files in os.walk(p):
                    for f in files:
                        total += 1
                        try:
                            total_bytes += os.path.getsize(os.path.join(_root, f))
                        except OSError:
                            pass
                        if total >= threshold or (
                                limit_bytes and total_bytes >= limit_bytes):
                            return True
            except OSError:
                continue
        elif p.is_file():
            total += 1
            try:
                total_bytes += os.path.getsize(p)
            except OSError:
                pass
            if total >= threshold or (
                    limit_bytes and total_bytes >= limit_bytes):
                return True
    return False


@dataclass(frozen=True)
class ShardPlan:
    """r409：分片执行计划（自 GUI 下沉的决策结果，View 只消费不决策）。

    use_shard    —— 是否走子进程分片；
    override_exe —— windowed exe 下 console 兄弟 exe 路径（源码态为 None）；
    cfg_json_dir —— 本批次临时配置目录（r265 唯一名；进程内模式为 None）。
    """
    use_shard: bool
    override_exe: Optional[str]
    cfg_json_dir: Optional[Path]


def plan_shard(inputs: Sequence[str], cfg) -> ShardPlan:
    """r409：分片决策收敛（GUI `_run` 内联的 30 行业务逻辑下沉至此）。

    决策链：should_shard（数量/尺寸阈值）→ 冻结态找 console 兄弟 exe
    （找不到降级进程内，避免 windowed 子进程看门狗失效）→ r265 唯一批次
    临时目录。GUI 拿到 ShardPlan 后只负责执行与暂停按钮状态。
    """
    import sys as _sys
    import tempfile as _tempfile

    use_shard = should_shard(inputs,
                             getattr(cfg, "batch_shard_threshold", 100),
                             getattr(cfg, "batch_shard_size_mb", 1024.0))
    override_exe: Optional[str] = None
    cfg_json_dir: Optional[Path] = None
    if use_shard:
        frozen = getattr(_sys, "frozen", False) and hasattr(_sys, "_MEIPASS")
        if frozen:
            cli_exe = Path(_sys.executable).with_name("走马楼_CLI.exe")
            if cli_exe.exists():
                override_exe = str(cli_exe)
            else:
                # 无 console 兄弟 exe：退化为进程内处理，避免 windowed 子进程
                # 看门狗失效导致卡死无反馈。
                use_shard = False
        # 源码态：子进程走 -m redact.cli，stdout 正常，无需 override_exe。
        # r265：批次目录按「进程号 + 毫秒时间戳」唯一化，多实例不互踩。
        if use_shard:
            cfg_json_dir = (Path(_tempfile.gettempdir()) / "zoumalou_batch"
                            / f"run_{os.getpid()}_{int(time.time() * 1000)}")
    return ShardPlan(use_shard=use_shard, override_exe=override_exe,
                     cfg_json_dir=cfg_json_dir)


def cleanup_batch_dir(cfg_json_dir: Optional[Path]) -> bool:
    """r265：清理一次分片批次产生的临时目录。

    ``cfg_json_dir`` 内落有三类文件：``_batch_cfg.json``（含输入输出路径与
    officers 黑名单等配置）、``_batch_state_<hash>.json``（进度状态）与
    ``_batch_logs_<hash>/``（分片子进程日志）。批次全部子进程结束后调用本
    函数整目录删除，避免这些信息长期残留在系统临时目录。

    约定：

    - 传 ``None``（进程内模式）或目录不存在 → 返回 False，不做任何事。
    - 只删传入目录自身，不触碰父级，避免误删共用的父目录。
    - 删除失败（文件被占用等）不抛异常，返回 False；调用方不应据此中断流程。
    """
    if cfg_json_dir is None:
        return False
    try:
        target = Path(cfg_json_dir)
    except (TypeError, ValueError):
        return False
    if not target.exists():
        return False
    # r350：删除前对小文件单遍零字节覆写（反恢复纵深防御），语义与返回值不变。
    from .secure_cleanup import secure_rmtree
    return secure_rmtree(target)


def _count_input_files(inputs: Sequence[str], recursive: bool) -> int:
    """分片前预估输入文件总数（用于驱动 GUI 进度条）。"""
    total = 0
    for raw in inputs:
        p = Path(raw)
        if p.is_dir():
            try:
                if recursive:
                    total += sum(1 for _ in p.rglob("*") if _.is_file())
                else:
                    total += sum(1 for _ in p.iterdir() if _.is_file())
            except OSError:
                continue
        elif p.is_file():
            total += 1
    return total


def _state_processed(state: Dict) -> int:
    """状态文件中已处理（done/hold/skipped）的文件数，用于进度条基准。"""
    return sum(1 for v in state.get("files", {}).values()
               if v in ("done", "hold", "skipped"))


_PROG_RE = re.compile(r"  进度 (\d+)/(\d+)\s*(.*)")


def _read_progress_state(logfile: Path):
    """返回 (心跳行数, 最近一条进度元组 or None)，供看门狗与进度回传。

    r407：心跳行数同时计文件级「  进度 d/t」与页级「    [页 d/t」——
    后者是大单件（扫描件 PDF/OFD）处理时唯一持续刷新的进度信号。
    """
    try:
        data = logfile.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return 0, None
    count = data.count(PROGRESS_PREFIX) + data.count(PAGE_PROGRESS_PREFIX)
    last = None
    for m in _PROG_RE.finditer(data):
        last = (int(m.group(1)), int(m.group(2)), m.group(3).strip())
    return count, last


def _count_progress(logfile: Path) -> int:
    try:
        data = logfile.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return 0
    return data.count(PROGRESS_PREFIX) + data.count(PAGE_PROGRESS_PREFIX)


def _run_child(cmd: List[str], cwd: Path, logfile: Path,
               timeout: Optional[float] = None,
               pause_cb: Optional[Callable[[], bool]] = None,
               cancel: Optional[Callable[[], bool]] = None) -> int:
    """启动一次子进程；超时则杀掉并返回 -9。"""
    # r352：暂停期间不启动新子进程（文件边界粒度等待）。
    _wait_unpaused(pause_cb, cancel, "file")
    env = os.environ.copy()
    env.setdefault("PYTHONUTF8", "1")
    try:
        with open(logfile, "w", encoding="utf-8", errors="ignore") as lf:
            proc = subprocess.Popen(
                cmd, cwd=str(cwd), stdout=lf, stderr=subprocess.STDOUT, env=env,
                creationflags=_PROC_CREATIONFLAGS,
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
                             logfile: Path,
                             progress_cb: Optional[Callable] = None,
                             cancel: Optional[Callable[[], bool]] = None,
                             override_exe: Optional[str] = None,
                             pause_cb: Optional[Callable[[], bool]] = None
                             ) -> Tuple[int, bool, Dict[str, object]]:
    """目录分片处理 + 看门狗（监控进度心跳）。

    返回 (exit_code, killed_by_watchdog, child_scalars)。child_scalars 为子进程
    写回的标量汇总（replaced_total/ok_count/mapping_files），缺失时为空字典。
    """
    # r352：暂停期间不启动新分片子进程。
    _wait_unpaused(pause_cb, cancel, "chunk")
    cmd = build_child_cmd(cfg_json, chunk, override_exe=override_exe)
    env = os.environ.copy()
    env.setdefault("PYTHONUTF8", "1")
    try:
        with open(logfile, "w", encoding="utf-8", errors="ignore") as lf:
            proc = subprocess.Popen(
                cmd, cwd=str(cwd), stdout=lf, stderr=subprocess.STDOUT, env=env,
                creationflags=_PROC_CREATIONFLAGS,
            )
    except OSError as exc:
        print(f"[CHUNK] 启动失败 {chunk}: {exc}", flush=True)
        return -1, False, {}

    last_count = 0
    last_change = time.time()
    killed = False
    suspended = False   # r352：暂停状态（挂起子进程 + 看门狗停表）

    def _kill_child() -> None:
        """统一 kill+wait 回收，避免残留僵尸/孤儿。"""
        try:
            proc.kill()
            proc.wait(timeout=10)
        except Exception:
            pass

    try:
        while True:
            rc = proc.poll()
            if rc is not None:
                break
            # 取消：尽快杀掉运行中的子进程（不产出当前未完成文件），主流程随后停止。
            # 挂起态的进程同样可被 TerminateProcess 杀掉，取消语义不受暂停影响。
            if cancel and cancel():
                print(f"[CANCEL] 收到取消，杀掉分片子进程 {chunk}", flush=True)
                _kill_child()
                killed = True
                break
            # r352：暂停——挂起运行中子进程，看门狗停表；恢复时继续计时。
            # r357：pause_cb 可能抛异常（GUI 线程提前销毁 pause_flag），故整段
            # 由外层 try/finally 兜底，异常穿出时保证恢复或终止挂起子进程。
            want_pause = bool(pause_cb()) if pause_cb else False
            if want_pause and not suspended:
                if _suspend_process(proc):
                    suspended = True
                    last_change = time.time()
                    print(f"[PAUSE] 分片 {chunk} 已挂起（临时让出电脑）", flush=True)
                else:
                    # 挂起失败：不置 suspended（否则看门狗停表 + 子进程其实在跑，
                    # 会掩盖真实进度）。打印警告后按正常流程继续轮询。
                    print(f"[PAUSE] 分片 {chunk} 挂起失败，保持运行", flush=True)
            elif not want_pause and suspended:
                # r357：恢复失败就升级为 kill——绝不带着「以为恢复了」的假状态
                # 继续跑（子进程仍挂起 + 看门狗恢复计时 = 误杀/孤儿）。
                if _resume_process(proc):
                    suspended = False
                    last_change = time.time()
                    print(f"[PAUSE] 分片 {chunk} 已恢复", flush=True)
                else:
                    print(f"[PAUSE] 分片 {chunk} 恢复失败，终止子进程", flush=True)
                    _kill_child()
                    killed = True
                    break
            if suspended:
                time.sleep(2)
                continue
            cur, last = _read_progress_state(logfile)
            if cur != last_count:
                last_count = cur
                last_change = time.time()
            if last is not None and progress_cb:
                progress_cb(last[0], last[1], last[2])
            if time.time() - last_change > WATCHDOG_STALL:
                print(f"[WATCHDOG] 分片 {chunk} 超过 {WATCHDOG_STALL}s 无进度，判定卡死，杀进程",
                      flush=True)
                _kill_child()
                killed = True
                break
            time.sleep(5)
    finally:
        # r357 核心兜底：任何路径退出（正常/取消/异常/恢复失败）都不允许留下
        # 挂起的子进程。若仍在挂起态且未 kill：先恢复，再终止并回收。
        try:
            still_alive = proc.poll() is None
        except Exception:
            still_alive = False
        if suspended and still_alive:
            _resume_process(proc)
            if not killed:
                _kill_child()
                killed = True
    rc = rc if rc is not None else (proc.poll() or -1)
    scalars = _read_child_report(report_path_for_inputs(chunk, cfg_json))
    return rc, killed, scalars


def _dir_mode_root(src_dir: Path) -> Path:
    """文件夹模式产物根：<parent>/<dir>_脱敏/"""
    return src_dir.parent / (src_dir.name + OUT_FILE_SUFFIX)


def _find_output_root(src: Path) -> Optional[Path]:
    """沿 src 祖先向上找最近的已存在 ``<父>_脱敏`` 输出根（r354 聚合报告用）。"""
    p = src
    while p.parent != p:                       # 直到文件系统根
        froot = _dir_mode_root(p.parent)
        if froot.is_dir():
            return froot
        p = p.parent
    return None


def _canonical_dir_output(src: Path) -> Optional[Path]:
    """文件夹模式下 src 的规范产物路径（不检查存在）。

    沿 src 的祖先目录向上找到最近的、已存在的 ``<父>_脱敏`` 输出根，再把 src
    相对于该根的相对路径**每一段**（目录与文件）都加上 _脱敏 后缀（r176 输出
    约定：内部镜像树的每个目录段与文件段都加后缀），返回规范产物位置。

    找不到任何已存在的输出根（纯文件模式、无文件夹输入）时返回 None。
    """
    froot = _find_output_root(src)
    if froot is None:
        return None
    # r359：相对基准必须是「源目录」本身，不是 froot.parent。froot 形如
    # <parent>/<源目录名>_脱敏，若从 froot.parent 起算，rel 首段就是源目录名，
    # 会被再次加上 _脱敏 变成双层（case_脱敏/case_脱敏/a_脱敏.txt），导致
    # find_output 永久落空 → 分片 done=0 返回 1、r197 unify_move 归位失败。
    src_root = froot.parent / froot.name[:-len(OUT_FILE_SUFFIX)]
    rel = src.relative_to(src_root)   # 形如 dir1/dir2/file.ext（相对源目录）
    parts = list(rel.parts)
    # r355：产物扩展名按 OUTPUT_EXT_MAP 映射（.msg -> .eml）。
    out_ext = OUTPUT_EXT_MAP.get(src.suffix.lower(), src.suffix)
    name = f"{src.stem}{OUT_FILE_SUFFIX}{out_ext}"
    transformed = [
        (part + OUT_DIR_SUFFIX) if i < len(parts) - 1 else name
        for i, part in enumerate(parts)
    ]
    return froot / Path(*transformed)


# r443：子进程回传的「源绝对路径 → 实际产物绝对路径」。r015 起文件名脱敏
# 会改产物名（郝维兴询问笔录.docx → 杨武刚询问笔录_脱敏.docx），父侧按源名
# 拼「_脱敏」找不到，误判隔离（桌面 673 文件漏产实测）。子进程写标量报告时
# 带 outputs，父侧 merge 到这里，find_output 优先精确取值——零模糊猜测。
# r446 P1：每批开始时清空——GUI 连续处理多批时，上一批登记（尤其源路径
# 相同、假名不同）会串味到本批，命中旧产物误判已完成。
_REPORTED_OUTPUTS: Dict[str, str] = {}


def reset_reported_outputs() -> None:
    """批次开始时清空登记（r446，防跨批次串味）。"""
    _REPORTED_OUTPUTS.clear()


def merge_reported_outputs(scalars: Optional[Dict[str, object]]) -> None:
    """累计子进程报告里的实际产物路径（只含路径，零原文）。"""
    if not scalars:
        return
    outs = scalars.get("outputs")
    if isinstance(outs, dict):
        for k, v in outs.items():
            if isinstance(k, str) and isinstance(v, str) and k and v:
                _REPORTED_OUTPUTS[os.path.normcase(os.path.abspath(k))] = v


def _is_valid_output(path: str) -> bool:
    """产物有效性判据（r446 P1）：存在且非空，杜绝 0 字节半成品 fail-open。"""
    try:
        return os.path.isfile(path) and os.path.getsize(path) > 0
    except OSError:
        return False


def find_output(src: Path) -> Optional[Path]:
    """查找某源文件的实际产物（兼容三种落点）。

    r355：产物扩展名按 OUTPUT_EXT_MAP 映射（.msg -> .eml），先查映射名，
    再查同名扩展（兼容旧产物）。
    r443：优先用子进程报告回传的实际落点（文件名脱敏改名后的真实产物），
    精确按源路径取值；无登记时回退旧的名称拼接逻辑。
    """
    key = os.path.normcase(os.path.abspath(str(src)))
    reported = _REPORTED_OUTPUTS.get(key)
    if reported and _is_valid_output(reported):
        return Path(reported)
    out_ext = OUTPUT_EXT_MAP.get(src.suffix.lower(), src.suffix)
    for ext in dict.fromkeys((out_ext, src.suffix)):   # 去重保序
        name = f"{src.stem}{OUT_FILE_SUFFIX}{ext}"
        # 文件模式：直接兄弟产物（<源文件同级>/<名>_脱敏.<ext>）
        cand = src.parent / name
        if _is_valid_output(str(cand)):
            return cand
        # 文件夹模式：规范产物路径（r176：中间目录也带 _脱敏）
        canon = _canonical_dir_output(src)
        if canon is not None and _is_valid_output(str(canon)):
            return canon
    return None


def unify_move(src: Path) -> None:
    """把文件模式产生的兄弟产物移入规范文件夹产物树对应相对位置（r176）。

    r407：产物扩展名与 find_output/_canonical_dir_output 同口径走
    OUTPUT_EXT_MAP（.msg -> .eml）——旧实现仍用 src.suffix 拼
    ``x_脱敏.msg``，.msg 产物实际叫 ``x_脱敏.eml``，out.exists() 恒
    False、静默 return，.msg 脱敏稿滞留原件同级目录、不进 _脱敏 树。
    """
    out_ext = OUTPUT_EXT_MAP.get(src.suffix.lower(), src.suffix)
    out: Optional[Path] = None
    for ext in dict.fromkeys((out_ext, src.suffix)):   # 去重保序
        cand = src.parent / f"{src.stem}{OUT_FILE_SUFFIX}{ext}"
        if cand.exists():
            out = cand
            break
    if out is None:
        return
    canon = _canonical_dir_output(src)
    if canon is None:
        return
    dest = canon
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        # r416：产物树里同名路径意外是目录时 unlink 抛 IsADirectoryError
        # 穿出 _process_file 整分片标异常——目录用 rmtree、文件用 unlink。
        if dest.is_dir():
            shutil.rmtree(dest)
        else:
            dest.unlink()
    shutil.move(str(out), str(dest))


def _walk_dir_files(d: Path, recursive: bool) -> Tuple[List[Path], List[int]]:
    """递归枚举目录内文件并取其字节大小（r197）。

    返回 (路径列表, 对应字节大小列表)，OSError 跳过；字节取不到记 0。
    """
    paths: List[Path] = []
    sizes: List[int] = []
    try:
        gen = d.rglob("*") if recursive else (
            x for x in d.iterdir() if x.is_file())
        for f in gen:
            if f.is_file():
                paths.append(f)
                try:
                    sizes.append(f.stat().st_size)
                except OSError:
                    sizes.append(0)
    except OSError:
        pass
    return paths, sizes


def _split_by_budget(paths: Sequence[Path], sizes: Sequence[int],
                    max_files: int, max_bytes: int) -> List[List[str]]:
    """r197：按「文件数预算 + 字节预算」把 (路径, 字节) 序列打包成分片。

    任一分片不超过 max_files 个文件且不超过 max_bytes 字节；单文件本身超
    max_bytes 时独占一片（避免死循环）。返回分片列表（字符串路径）。
    """
    chunks: List[List[str]] = []
    cur: List[str] = []
    cur_n = 0
    cur_b = 0
    for p, sz in zip(paths, sizes):
        # 当前片非空且再加本文件会超任一预算 → 先 flush，本文件另起一片。
        if cur and (cur_n + 1 > max_files or cur_b + sz > max_bytes):
            chunks.append(cur)
            cur, cur_n, cur_b = [], 0, 0
        cur.append(str(p))
        cur_n += 1
        cur_b += sz
    if cur:
        chunks.append(cur)
    return chunks


def _enumerate_chunks(inputs: Sequence[str], recursive: bool,
                     max_files: int = 10**9,
                     max_bytes: int = 10**12) -> List[List[str]]:
    """把输入切分为分片（r173/r178/r197）。

    - 目录输入：递归枚举文件。若总数与总字节都在预算内 → 整目录作为一片
      （文件夹模式，模型只加载一次）；否则按预算切分为多片文件列表
      （文件模式，每片内存有界、失败隔离；修 r196 暴露的「单巨型目录 =
      1 个长驻子进程」问题）。
    - 文件输入：按父目录聚合；每组若超预算再切分。
    返回分片列表，每片是「目录路径」或「文件路径列表」。
    """
    dir_chunks: List[List[str]] = []
    file_paths: List[Path] = []
    file_sizes: List[int] = []

    for raw in inputs:
        p = Path(raw)
        if p.is_dir():
            paths, sizes = _walk_dir_files(p, recursive)
            if not paths:
                continue
            total_n = len(paths)
            total_b = sum(sizes)
            if total_n <= max_files and total_b <= max_bytes:
                dir_chunks.append([str(p)])          # 文件夹模式整目录一片
            else:
                dir_chunks.extend(                    # 超预算：文件模式多片
                    _split_by_budget(paths, sizes, max_files, max_bytes))
        elif p.is_file():
            file_paths.append(p)
            try:
                file_sizes.append(p.stat().st_size)
            except OSError:
                file_sizes.append(0)
        # 不存在的路径由子进程自行报错，这里跳过以免编排器提前失败。

    # 文件输入按父目录聚合后再按预算切分（与目录输入同口径）。
    by_parent: Dict[str, List[Path]] = {}
    by_parent_size: Dict[str, List[int]] = {}
    for p, sz in zip(file_paths, file_sizes):
        key = str(p.parent)
        by_parent.setdefault(key, []).append(p)
        by_parent_size.setdefault(key, []).append(sz)

    file_chunks: List[List[str]] = []
    for key in by_parent:
        paths = by_parent[key]
        sizes = by_parent_size[key]
        total_n = len(paths)
        total_b = sum(sizes)
        if total_n <= max_files and total_b <= max_bytes:
            file_chunks.append([str(x) for x in paths])
        else:
            file_chunks.extend(
                _split_by_budget(paths, sizes, max_files, max_bytes))

    return dir_chunks + file_chunks


def _total_files(chunks: Sequence[Sequence[str]]) -> int:
    return sum(len(c) for c in chunks)


def _process_file(src: Path, cfg_json: Path, logs_dir: Path,
                  cancel: Optional[Callable[[], bool]] = None,
                  override_exe: Optional[str] = None,
                  pause_cb: Optional[Callable[[], bool]] = None,
                  skip_images: bool = False
                  ) -> Tuple[str, Dict[str, object]]:
    """逐文件处理（文件模式 + 硬超时与 --no-ocr 重试）。

    返回 (outcome, child_scalars)。outcome ∈ done/hold/skipped。
    child_scalars 为子进程写回的标量汇总（缺失时为空字典）。
    """
    # r354：图片开关关闭时父侧直接跳过——否则每张图仍要启动一个完整子进程
    # （模型加载耗时，逐图卡顿几秒）。判定口径与子进程 classify 一致。
    if skip_images and src.suffix.lower() in IMAGE_EXT:
        return "skipped", {}
    # 跨进程稳定命名：用 md5 而非 hash()（后者进程间不稳定，父编排器读不到）。
    logfile = logs_dir / f"file_{_input_key([str(src)])}.log"
    attempts = 0
    cwd = Path.cwd()
    while attempts < MAX_FILE_ATTEMPTS:
        # 取消：未开始的逐文件直接隔离（不产出），由主流程停止后续。
        if cancel and cancel():
            print(f"[CANCEL] 取消，逐文件跳过：{src.name}", flush=True)
            return "skipped", {}
        attempts += 1
        # 重试时关闭 OCR：避免 OCR 卡死/慢导致的硬超时循环；extra 单独传，
        # 绝不塞进 inputs（否则会被 build_child_cmd 当成 -i 的值）。
        extra = ["--no-ocr"] if attempts > 1 else []
        t0 = time.time()
        rc = _run_child(build_child_cmd(cfg_json, [str(src)], extra=extra,
                                        override_exe=override_exe),
                        cwd, logfile, timeout=FILE_TIMEOUT,
                        pause_cb=pause_cb, cancel=cancel)
        dt = time.time() - t0
        # r443：先读子进程标量报告并登记实际产物落点，再判产物存在——
        # 文件名脱敏改名后按源名拼的旧名不存在，必须用报告里的真实落点判定。
        report = _read_child_report(
            report_path_for_inputs([str(src)], cfg_json))
        merge_reported_outputs(report)
        if find_output(src):
            unify_move(src)
            print(f"[FILE] 完成 ({dt:.0f}s, rc={rc}, attempt={attempts})：{src.name}",
                  flush=True)
            if attempts > 1:
                # r417：超时/卡死后重试走 --no-ocr 秒级产出——扫描页被跳过、
                # 可能残留未脱敏敏感信息。文件级计 done 但必须强披露，
                # 不能让用户误以为整件已干净。
                warn = (f"⚠ [FILE] {src.name} 经第 {attempts} 次尝试（--no-ocr）"
                        f"才产出：扫描件页可能未脱敏，禁止外发，需人工复核")
                print(warn, flush=True)
                report["no_ocr_retry"] = True
            return "done", report
        if rc == -9:
            print(f"[FILE] 超时杀掉 ({dt:.0f}s, attempt={attempts})：{src.name}",
                  flush=True)
            continue
        if rc != 0:
            print(f"[FILE] 非零退出 rc={rc} ({dt:.0f}s, attempt={attempts})：{src.name}",
                  flush=True)
            continue
        # r407：「rc=0 但无产物」不再静默判 skipped——子进程声称成功却没产出
        # 脱敏稿（内部静默跳过/异常被吞/未来回归），fail-closed 口径下须重试
        # 一次（--no-ocr），仍无产物则隔离待人工确认，绝不混进「工具跳过」
        # 列表无声放过。
        print(f"[FILE] 退出0但无产物，将重试（{dt:.0f}s, attempt={attempts}）"
              f"：{src.name}", flush=True)
        continue
    print(f"[FILE] 隔离（多次尝试均无产物）：{src.name}", flush=True)
    return "hold", {}


def _file_line(src: Path, fscalars: Dict[str, object],
               outcome: str) -> List[Tuple[str, str, str, int]]:
    """r354：构造聚合报告的逐文件明细行 (root, 相对路径, 结果, 替换数)。

    root 优先取子进程上报的输出根；子进程失败无上报时回退到
    _find_output_root 找到的最近已存在输出根；都拿不到则不归属（该文件
    仍会体现在状态文件的权威合计里）。
    """
    roots = list((fscalars.get("root_stats") or {}).keys())
    root = roots[0] if roots else None
    if not root:
        froot = _find_output_root(src)
        root = str(froot) if froot else None
    if not root:
        return []
    try:
        prod = _canonical_dir_output(src)
        rel = str(prod.relative_to(root)) if prod else src.name
    except (ValueError, OSError):
        rel = src.name
    try:
        rep = int(fscalars.get("replaced_total", 0) or 0)
    except (TypeError, ValueError):
        rep = 0
    return [(root, rel, outcome, rep)]


def run_sharded(inputs: Sequence[str], cfg, log: Optional[Callable[[str], None]] = None,
                progress: Optional[Callable[[int, int, str], None]] = None,
                cancel: Optional[Callable[[], bool]] = None,
                recursive: bool = True, workers: int = 1,
                cfg_json_dir: Optional[Path] = None,
                override_exe: Optional[str] = None,
                pause_cb: Optional[Callable[[], bool]] = None) -> Dict[str, object]:
    """大批量短生命周期子进程编排主入口（直击 r171 根因）。

    Args:
        inputs: 原始 -i 输入（文件或目录）。
        cfg: RedactConfig（已应用 preset 等最终配置）。
        log / progress: 回调。progress(done, total, name) 驱动 GUI 进度条。
        cancel: 回调，返回 True 时尽快中断（杀运行中子进程 + 停止后续分片）。
        recursive: 是否递归子目录（仅对目录分片内的文件枚举生效；目录分片本身
            由子进程按文件夹模式处理）。
        workers: 并发目录分片数（默认 1，保守；r171 实测 3 路文件级并发 + native
            累积是根因之一，故目录级并发默认 1，避免多子进程同时吃内存）。
        max_files / max_bytes: r197 单分片预算（来自 RedactConfig.batch_shard_
            threshold / batch_shard_size_mb）。超预算的目录/文件组被切分为多片
            （文件模式），每片内存有界、失败隔离。
        cfg_json_dir: 配置 JSON 与状态文件落盘目录（默认临时目录）。
        override_exe: GUI 分片专用，强制子进程走同目录 console 兄弟 exe。
        pause_cb: r352 暂停回调（返回 True=暂停）。运行中子进程被挂起
            （Windows NtSuspendProcess）、看门狗停表；启动前等待恢复。

    Returns:
        dict：done / hold / skipped / chunks 计数（状态文件为权威值）+ 跨进程
            回收标量 replaced_total / ok_count / mapping_files / elapsed。
    """
    def _log(msg: str) -> None:
        if log:
            log(msg)
        else:
            print(msg, flush=True)

    # r446 P1：每批清空产物登记，杜绝跨批次/连续处理串味。
    reset_reported_outputs()

    # r444：workers<=0 → 自动分档（见 default_batch_workers）。默认 cfg 仍为 1，
    # 用户显式设 0（GUI「分片并发进程数」填 0 / CLI --batch-workers 0）才启用。
    if workers <= 0:
        workers = default_batch_workers()
        _log(f"[CHUNK] 分片并发自动档：{workers} 路"
             f"（逻辑核 {os.cpu_count() or 1}）")

    # r334：任务级随机盐必须在父编排器生成一次，再经 asdict(cfg) → --config-json
    # 透传给每个子进程，否则各子进程在 pipeline.run 里各自生成不同盐 → 同一实体
    # 跨分片脱成不同假名（破坏批内一致性）。已带盐（子进程重入）则不覆盖。
    if not getattr(cfg, "session_salt", ""):
        import secrets as _secrets
        # 与 pipeline.run 同口径（r341）：关闭批次随机化 → 明确无盐 ""。
        if getattr(cfg, "pseudonym_randomize", True):
            cfg.session_salt = (os.environ.get("ZOUMALOU_SESSION_SALT")
                                or _secrets.token_hex(16))
        else:
            cfg.session_salt = ""

    # r197：单分片预算（文件数 + 字节），来自 RedactConfig；超预算的目录/
    # 文件组被切分为多片文件模式分片，内存有界、失败隔离。
    max_files = int(getattr(cfg, "batch_shard_threshold", CHUNK_DIR_AUTO)
                    or CHUNK_DIR_AUTO)
    size_mb = getattr(cfg, "batch_shard_size_mb", CHUNK_SIZE_AUTO_MB)
    max_bytes = int((size_mb or CHUNK_SIZE_AUTO_MB) * MB)

    # r197：为「会被切分为文件模式的巨型目录」预建 <dir>_脱敏 输出根，确保
    # 文件模式子进程产生的兄弟产物经 unify_move 能归位到规范的文件夹树
    # （_canonical_dir_output 要求根已存在）。普通小目录保持文件夹模式，预建
    # 根对其无害（exist_ok）；纯文件输入无目录根，不受影响。
    for raw in inputs:
        p = Path(raw)
        if p.is_dir():
            try:
                _dir_mode_root(p).mkdir(parents=True, exist_ok=True)
            except OSError:
                pass

    chunks = _enumerate_chunks(inputs, recursive, max_files, max_bytes)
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
    total = _count_input_files(inputs, recursive)
    # r354：图片开关关闭 → 父侧预跳过（不启动子进程）；root_stats/file_lines
    # 为聚合报告的数据源。
    skip_images = bool(getattr(cfg, "skip_images", False))
    summary = {"done": 0, "hold": 0, "skipped": 0, "chunks": 0,
               "replaced_total": 0, "ok_count": 0, "mapping_files": [],
               "root_stats": {}, "file_lines": []}
    t_start = time.time()

    # r269：进度状态字典被多个分片线程共享。此前读改写与落盘均无同步，且落盘
    # 用固定临时名，两者叠加会互相破坏（详见 _save_state 与 Z-0023）。这里用
    # 独立于 summary 的 state_lock：summary 只在汇总循环里短临界区内改，把两者
    # 分开可避免长耗时的状态序列化阻塞汇总统计。
    state_lock = threading.Lock()
    # r407：累计「分片级异常」次数，供最终日志显式提示（旧实现异常分片
    # 计数全置 0，用户只看到「全部分片处理完毕」）。
    chunk_errors = 0

    def _state_mark(key: str, value: str) -> None:
        """线程安全地写入单个源文件的处理结果。"""
        with state_lock:
            state["files"][key] = value

    def _state_mark_dir(key: str) -> None:
        """线程安全地标记某目录分片已完成。"""
        with state_lock:
            state["dirs"][key] = True

    def _state_is_done(key: str) -> bool:
        """线程安全地查询某源文件是否已处理完成（用于幂等跳过）。"""
        with state_lock:
            return state["files"].get(key) == "done"
    lock = threading.Lock()

    def _emit(name: str = "") -> None:
        if progress:
            # r416：_state_processed 迭代 state["files"].values()，与
            # _state_mark 的持锁写并发时抛 "dictionary changed size during
            # iteration"（workers>1 时真实发生，异常穿出 process_chunk
            # 整分片标异常）。读侧同锁。
            with state_lock:
                d = _state_processed(state)
            progress(min(d, total) if total else 0, total, name)

    def process_chunk(chunk: List[str]) -> Dict[str, object]:
        result = {"done": 0, "hold": 0, "skipped": 0, "total": 0,
                  "replaced_total": 0, "ok_count": 0, "mapping_files": [],
                  "root_stats": {}, "file_lines": []}
        # r417 提速：批状态原子落盘含 fsync + 全量 json.dumps，逐文件调用
        # n 个文件 = n 次全量序列化 + n 次磁盘同步（O(n²) 写放大）。
        # 状态文件只是进度辅助件，重启有产物存在检查兜底，故逐文件节流到
        # 每 16 个落盘一次；所有边界（目录结束/分片结束/异常/函数返回）
        # 仍强制落盘——崩溃最多丢 15 个进度标记，重启重处理有幂等兜底，
        # 不会重演 r269 的「界面完成实际漏脱敏」。
        _since_save = 0
        _SAVE_EVERY = 16

        def _save_throttled(force: bool = False) -> None:
            nonlocal _since_save
            _since_save += 1
            if force or _since_save >= _SAVE_EVERY:
                _save_state(state_path, state, state_lock, _log)
                _since_save = 0
        # 拆分目录目标与文件目标（_enumerate_chunks 已保证二者在输入上不重叠：
        # 目录输入各成一目录分片，文件输入按父目录聚成文件分片）。
        dir_targets = [Path(c) for c in chunk if Path(c).is_dir()]
        file_targets = [Path(c) for c in chunk if not Path(c).is_dir()]

        # ---- 目录目标：文件夹模式（模型只加载一次）----
        for d in dir_targets:
            # 取消：未开始的目录分片直接跳过。
            if cancel and cancel():
                _log(f"[CANCEL] 跳过待处理目录分片：{d}")
                continue
            ds = str(d)
            prod = _dir_mode_root(d)
            # 断点续跑：本目录此前已标记完成且产物根仍在 -> 直接计入。
            # 状态以 state["files"] 为唯一权威（每个源文件一条），dirs 仅作
            # 重启跳过标记，绝不参与计数，避免与 files 重复累加。
            if state["dirs"].get(ds) and prod.is_dir():
                cnt = 0
                for f in sorted(d.rglob("*")):
                    if f.is_file() and find_output(f):
                        _state_mark(str(f), "done")
                        cnt += 1
                result["done"] += cnt
                result["total"] += cnt
                _emit(d.name)
                continue
            # 跑文件夹模式子进程（模型只加载一次）；进度回传以 base+局部进度映射。
            _log(f"[CHUNK] 目录分片开始：{ds}")
            logfile = logs_dir / f"chunk_{_input_key([ds])}.log"
            with state_lock:  # r416：与 _emit 同口径，读侧持锁
                base = _state_processed(state)

            def _chunk_prog(ld: int, lt: int, nm: str) -> None:
                if progress:
                    progress(min(base + ld, total) if total else 0, total,
                             nm or d.name)

            rc, killed, scalars = _run_chunk_with_watchdog(
                [ds], cfg_json, cwd, logfile,
                progress_cb=_chunk_prog, cancel=cancel, override_exe=override_exe,
                pause_cb=pause_cb)
            result["replaced_total"] += scalars.get("replaced_total", 0)
            result["ok_count"] += scalars.get("ok_count", 0)
            # r443：登记分片内各源文件的实际产物落点（文件名脱敏改名）
            merge_reported_outputs(scalars)
            # r354：目录分片子报告完整覆盖本目录——快照防后续文件分片覆盖；
            # root_stats 以目录模式并入聚合表。
            _merge_root_stats(result["root_stats"], scalars.get("root_stats"),
                              "dir")
            _snapshot_dir_report(scalars.get("root_stats") or {}, logs_dir)
            result["mapping_files"].extend(scalars.get("mapping_files", []) or [])
            if prod.is_dir() and _count_dir_files(prod) > 0:
                cnt = 0
                for f in sorted(d.rglob("*")):
                    if f.is_file() and find_output(f):
                        _state_mark(str(f), "done")
                        cnt += 1
                _state_mark_dir(ds)
                result["done"] += cnt
                result["total"] += cnt
                _save_throttled(force=True)  # r417：目录边界强制落盘
                _emit(d.name)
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
                    _state_mark(str(f), "done")
                    continue
                if cancel and cancel():
                    _log(f"[CANCEL] 降级逐文件中止：{f.name}")
                    break
                outcome, fscalars = _process_file(
                    f, cfg_json, logs_dir, cancel=cancel, override_exe=override_exe,
                    pause_cb=pause_cb, skip_images=skip_images)
                _state_mark(str(f), outcome)
                result["replaced_total"] += fscalars.get("replaced_total", 0)
                result["ok_count"] += fscalars.get("ok_count", 0)
                result["mapping_files"].extend(
                    fscalars.get("mapping_files", []) or [])
                _merge_root_stats(result["root_stats"], fscalars.get("root_stats"),
                                  "file")
                result["file_lines"].extend(_file_line(f, fscalars, outcome))
                if outcome == "done":
                    result["done"] += 1
                elif outcome == "hold":
                    result["hold"] += 1
                else:
                    result["skipped"] += 1
                result["total"] += 1
                _save_throttled()
                _emit(f.name)
            _state_mark_dir(ds)
            _save_throttled(force=True)  # r417：目录边界强制落盘

        # ---- 文件目标：逐文件模式 ----
        for f in file_targets:
            # 取消：未开始的文件目标直接跳过。
            if cancel and cancel():
                _log(f"[CANCEL] 跳过待处理文件：{f.name}")
                break
            fs = str(f)
            if _state_is_done(fs) and find_output(f):
                result["done"] += 1
                result["total"] += 1
                _emit(f.name)
                continue
            outcome, fscalars = _process_file(
                f, cfg_json, logs_dir, cancel=cancel, override_exe=override_exe,
                pause_cb=pause_cb, skip_images=skip_images)
            _state_mark(fs, outcome)
            result["replaced_total"] += fscalars.get("replaced_total", 0)
            result["ok_count"] += fscalars.get("ok_count", 0)
            result["mapping_files"].extend(fscalars.get("mapping_files", []) or [])
            _merge_root_stats(result["root_stats"], fscalars.get("root_stats"),
                              "file")
            result["file_lines"].extend(_file_line(f, fscalars, outcome))
            if outcome == "done":
                result["done"] += 1
            elif outcome == "hold":
                result["hold"] += 1
            else:
                result["skipped"] += 1
            result["total"] += 1
            _save_throttled()
            _emit(f.name)

        _save_throttled(force=True)  # r417：文件目标循环收尾强制落盘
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
                # r407：分片内尚未登记结果的文件一律标 hold（隔离）——
                # 旧实现把该分片计数全置 0，未处理文件既不进状态文件也不
                # 进汇总，最终日志仍打印「全部分片处理完毕」，静默漏脱敏
                # 且在批次输出里完全隐形（违反 fail-closed）。
                held = 0
                with state_lock:
                    for e in c:
                        ep = Path(e)
                        targets = (sorted(p for p in ep.rglob("*") if p.is_file())
                                   if ep.is_dir() else [ep])
                        for f in targets:
                            fs = str(f)
                            if fs not in state["files"]:
                                state["files"][fs] = "hold"
                                held += 1
                if held:
                    _save_state(state_path, state, state_lock, _log)
                    _log(f"[ERR] 分片异常兜底：{held} 个未处理文件已标记隔离")
                r = {"done": 0, "hold": held, "skipped": 0, "total": held,
                     "replaced_total": 0, "ok_count": 0, "mapping_files": []}
                chunk_errors += 1
            with lock:
                summary["done"] += r["done"]
                summary["hold"] += r["hold"]
                summary["skipped"] += r["skipped"]
                summary["replaced_total"] += r.get("replaced_total", 0)
                summary["ok_count"] += r.get("ok_count", 0)
                summary["mapping_files"].extend(r.get("mapping_files", []) or [])
                # r354：聚合报告数据（root_stats 累计 + 逐文件明细）。
                _merge_root_stats(summary["root_stats"],
                                  r.get("root_stats") or {}, "")
                summary["file_lines"].extend(r.get("file_lines", []) or [])
                summary["chunks"] += 1
            elapsed = time.time() - t_start
            _log(f"[PROGRESS] 已完成分片 {summary['chunks']}/{len(chunks)}  "
                 f"累计 done={summary['done']} hold={summary['hold']} "
                 f"skip={summary['skipped']}  用时 {elapsed/60:.1f}min")

    # 最终计数以状态文件为准
    cnt = _tally(state)
    elapsed = time.time() - t_start
    _log("=" * 60)
    # r407：异常分片显式提示，不再只报「全部分片处理完毕」。
    if chunk_errors:
        _log(f"⚠ 有 {chunk_errors} 个分片处理异常（其中未处理文件已标记隔离，"
             f"见「隔离」合计与需人工确认清单）")
    _log(f"全部分片处理完毕。总用时 {elapsed/60:.1f}min")
    _log(f"累计（状态文件权威值）：完成 {cnt['done']}  隔离 {cnt['hold']}  "
         f"工具跳过 {cnt['skipped']}  替换实体 {summary['replaced_total']}")
    if progress:
        progress(total, total, "完成")
    summary.update(cnt)
    summary["chunks"] = len(chunks)
    summary["chunk_errors"] = chunk_errors
    summary["elapsed"] = elapsed
    # r354 核心修复：按输出根写聚合版脱敏报告（否则文件模式下报告互相
    # 覆盖，只剩最后一个文件的统计）。异常不阻断主流程。
    try:
        _write_batch_reports(summary, logs_dir, _log,
                             write_report=getattr(cfg, "write_report", True))
    except Exception as exc:  # noqa: BLE001
        _log(f"[RPT] 批次聚合报告异常：{type(exc).__name__}: {exc}")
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


def _save_state(state_path: Path, state: Dict,
                lock: Optional[threading.Lock] = None,
                log: Optional[Callable[[str], None]] = None) -> bool:
    """把批次进度状态原子落盘（r269 重写，见 Z-0023）。

    修复两处并发缺陷：

    1. 旧实现用 ``state_path.with_suffix(".json.tmp")`` 这一**固定临时名**，
       多个分片线程并发调用时争用同一临时文件，写一半被另一线程截断重写，
       随后任一方的 ``replace`` 都可能把对方的半成品搬成正式状态文件。现改走
       ``atomic.atomic_write``：同目录 ``mkstemp`` 唯一名 + 可选 fsync +
       ``os.replace`` 原子替换，与 r133 建立的原子写统一信源收口。
    2. 旧实现直接在锁外对共享 ``state`` 做 ``json.dumps``，期间其他线程插入
       新条目会抛 ``RuntimeError: dictionary changed size during iteration``；
       该异常从分片线程冒出后被汇总循环的 except 吞掉，导致该分片计数归零且
       剩余文件不再处理（界面显示完成、实际漏脱敏）。现在「快照 + 写入 +
       原子替换」整段在 ``lock`` 内串行化：既消除字典尺寸变化异常，也消除
       Windows 上两线程同时对同一目标 replace 触发的 WinError 5。

    状态文件只是进度辅助件：任何写入失败都只记一条日志并返回 False，绝不向
    上抛异常，避免把「状态落盘失败」升级成「批次中断」。

    Args:
        state_path: 状态文件路径。
        state: 共享进度状态字典。
        lock: 保护 ``state`` 的互斥锁；为 None 时按单线程语义直接快照。
        log: 可选日志回调，仅在失败时用于留痕（不提供则静默降级）。

    Returns:
        写入成功返回 True；失败返回 False。
    """
    def _snapshot() -> str:
        return json.dumps(state, ensure_ascii=False, indent=2)

    try:
        if lock is None:
            atomic_write(str(state_path), _snapshot(),
                         prefix=".batch_state_", fsync=True)
            return True
        # 注意：整个「快照 + 写入 + 原子替换」必须在同一临界区内。仅把快照加锁
        # 还不够——Windows 上两个线程同时对同一目标做 os.replace 会抛
        # WinError 5（拒绝访问）：目标正被另一方的替换占用。串行化后既消除
        # 字典尺寸变化异常，也消除替换冲突。
        with lock:
            atomic_write(str(state_path), _snapshot(),
                         prefix=".batch_state_", fsync=True)
        return True
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        if log is not None:
            log(f"[WARN] 批次进度状态落盘跳过（不影响脱敏结果）："
                f"{type(exc).__name__}: {exc}")
        return False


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


# ---------------- 适配器：把分片汇总喂给现有 GUI 弹窗/摘要 ----------------

class ShardedReport:
    """r178：把 run_sharded 的标量汇总包装成「看起来像 pipeline.Report」的适配器。

    目的：GUI 的大批量分片路径复用现有 ``_on_done`` / ``_show_summary``，无需改动
    弹窗与进度条代码。只暴露这两个方法实际消费的字段/方法：

    * ``results``（长度 = 已处理文件总数，仅用于 len）
    * ``ok_count`` / ``replaced_total`` / ``elapsed`` / ``write_mapping``
    * ``stats``（跨进程不聚合类型分布，留空） / ``mapping_files``

    零红线：所有数据均为整数/路径，绝不携带任何原文。
    """

    def __init__(self, done: int, hold: int, skipped: int,
                 replaced_total: int, ok_count: int,
                 mapping_files: Sequence[str], elapsed: float,
                 write_mapping: bool = True,
                 mapping_password: str = "") -> None:
        self._processed = int(done) + int(hold) + int(skipped)
        # len(report.results) 显示「处理文件数」；与 ok_count 区分成功数。
        self.results = list(range(self._processed))
        self.ok_count = int(ok_count) if ok_count is not None else int(done)
        self.replaced_total = int(replaced_total or 0)
        self.elapsed = float(elapsed or 0.0)
        self.write_mapping = bool(write_mapping)
        self.stats: Dict[str, int] = {}
        self.mapping_files = list(mapping_files or [])
        # r450：未脱敏扫描页数（来自子进程 root_stats 聚合）
        self.scan_unredacted: int = 0
        # r144：批次级 k-匿名审计结果（counts 与 risky）；空=未审计
        self.k_anonymity: dict = {}
        # r145：重识别风险综合评估结果；空=未评估
        self.risk_assessment: dict = {}
        # r147：合规报告文本；空=未生成
        self.compliance_text: str = ""

    @classmethod
    def from_summary(cls, summary, write_mapping: bool = True,
                     mapping_password: str = "",
                     cfg=None) -> "ShardedReport":
        """r436（r408 红线 P1）：从 run_sharded 的标量 summary 装配报告。

        r144：mapping_password 非空时读映射表做 k-匿名审计（风险类型标注）。
        """
        rep = cls(
            done=summary["done"], hold=summary["hold"],
            skipped=summary["skipped"],
            replaced_total=summary["replaced_total"],
            ok_count=summary["ok_count"],
            mapping_files=summary["mapping_files"],
            elapsed=summary.get("elapsed", 0.0),
            write_mapping=write_mapping,
            mapping_password=mapping_password,
        )
        # r144：k-匿名审计——读映射表统计各类型独立实体数
        if mapping_password and rep.mapping_files:
            try:
                from .mapping import MappingStore
                all_entries: dict = {}
                for mf in rep.mapping_files:
                    try:
                        ms = MappingStore.load(mf, password=mapping_password)
                    except Exception:
                        continue
                    for (etype, key) in ms.entries:
                        all_entries.setdefault(
                            etype, set()).add(key)
                counts = {t: len(s) for t, s in all_entries.items()}
                k = 5  # 默认 k=5
                risky = {t: n for t, n in counts.items() if n < k}
                rep.k_anonymity = {"counts": counts, "risky": risky, "k": k}
                # r145：重识别风险综合评估
                from .formats.output_audit import reidentification_risk
                # 构造临时 mapping 用于风险评估
                class _TmpMapping:
                    pass
                tmp = _TmpMapping()
                tmp.entries = all_entries
                rep.risk_assessment = reidentification_risk(tmp, k)
                # r147：合规报告
                if getattr(cfg, "compliance_report", False):
                    from .compliance_report import generate_compliance_report
                    rep.compliance_text = generate_compliance_report(
                        tmp, cfg)
            except Exception:
                pass  # 审计失败不影响报告
        # r450：未脱敏扫描页数（只整数，零原文）——分片子进程里的告警原先
        # 只落在 notes，父侧看不到；经 root_stats 回传后在此汇总并呈现，
        # 确保用户批量跑完能知道产物含未脱敏扫描页、禁止外发。
        for _st in (summary.get("root_stats") or {}).values():
            try:
                rep.scan_unredacted += int((_st or {}).get("scan_unredacted", 0) or 0)
            except (TypeError, ValueError):
                pass
        return rep

    def render(self) -> str:
        total = self._processed
        if self.mapping_files:
            mapping_line = f"映射表：{len(self.mapping_files)} 个（请本机妥善保管）"
        else:
            mapping_line = "映射表：未生成（默认，产物不可还原）"
        lines = [
            "脱敏（大批量分片子进程）完成",
            "=" * 50,
            f"处理文件：{total} 个（成功 {self.ok_count}）",
            f"替换实体：{self.replaced_total} 处",
            f"耗时：{self.elapsed:.1f} 秒",
            mapping_line,
        ]
        if self.scan_unredacted:
            lines.append(
                f"⚠ 警告：{self.scan_unredacted} 页扫描页未脱敏"
                f"（原页含未脱敏信息已保留，产物禁止外发，需人工处理）")
        # r144：k-匿名风险审计
        if self.k_anonymity and self.k_anonymity.get("risky"):
            k = self.k_anonymity.get("k", 5)
            risky = self.k_anonymity["risky"]
            risky_txt = "、".join(f"{t}({n}个小于{k})" for t, n in risky.items())
            lines.append(
                f"⚠ k-匿名风险：以下类型独立实体数少于 {k}，"
                f"假名映射可被重识别：{risky_txt}")
        # r145：重识别风险综合评估
        if self.risk_assessment:
            level = self.risk_assessment.get("risk_level", "未知")
            total = self.risk_assessment.get("total_entities", 0)
            if level == "高":
                lines.append(
                    f"⚠ 重识别风险等级：高（{total} 个实体，"
                    f"存在 k-匿名风险或批次规模不足）")
            elif level == "中":
                lines.append(
                    f"⚠ 重识别风险等级：中（{total} 个实体，"
                    f"部分假名与原文字符串重叠较高）")
            else:
                lines.append(
                    f"重识别风险等级：低（{total} 个实体，"
                    f"k-匿名满足且假名唯一性良好）")
        # r147：合规报告
        if self.compliance_text:
            lines.append("")
            lines.append(self.compliance_text)
        return "\n".join(lines)

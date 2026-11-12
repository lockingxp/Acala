# -*- coding: utf-8 -*-
"""r171 可靠性门禁（复盘 C）：内存水位曲线断言，专抓「累积型退化」。

为什么需要这一条
----------------
2026-11-12 的 exe 卡死不是任何一行的逻辑错误，而是「连续处理第 220 个
文件后 ONNX arena / ndarray / thulac 常驻只增不减」的**状态累积**。此前
1093 条断言里没有一条断言「跑得久、跑得多之后内存不单调上涨」——最大
资源实测只到 16 个文件。本脚本补上「规模 × 时间」这一维。

做法（分钟级、可进 CI，零产品侵入）
------------------------------------
  1. 合成 N 个小文本文件（假数据，不含任何真实案卷内容）；
  2. 逐个走真实 pipeline.redact；每处理 K 个文件采一次进程 commit 值；
  3. 丢弃前 20% 预热段（模型/缓存首次加载本就会涨）；
  4. 断言「后半段 commit 中位数 ≤ 前半段中位数 × (1 + tolerance)」，
     另加一条「后半段创新高点不超过采样点 1/3」的单调性护栏。

它抓的是「越跑越涨」的形态，而不是绝对内存大小，因此不依赖机器内存
配置，也不会因为机器差异 flaky。

零红线
------
  * 完全离线：只用标准库 + ctypes，零联网；
  * 零原文：合成文本为固定假数据；产物写进临时目录，跑完自动清理；
  * 不改产品代码：只读调用 pipeline，不 patch 任何内部状态。

用法
----
    python tests/soak_memory.py                 # 默认 120 文件
    python tests/soak_memory.py --files 300    # 更大规模
    python -c "from tests.soak_memory import run_soak; print(run_soak(60))"
"""
from __future__ import annotations

import argparse
import ctypes
import gc
import os
import statistics
import sys
import tempfile
from pathlib import Path
from typing import List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from redact.config import RedactConfig  # noqa: E402
from redact import pipeline  # noqa: E402

# 合成样本：固定假数据（姓名/电话均为编造，不来自任何真实案卷）
_TEMPLATE = (
    "询问笔录（合成样本 {idx}）\n"
    "被询问人：张三，联系电话：13800000001，身份证号：110101199001011234。\n"
    "记录内容：本机为可靠性门禁合成数据，用于检测长时程处理的内存累积。\n"
    "经办人：李四；单位：某某农业农村局；日期：2026年11月12日。\n"
)


class _PMC(ctypes.Structure):
    """PROCESS_MEMORY_COUNTERS（Windows psapi）。"""
    _fields_ = [
        ("cb", ctypes.c_ulong),
        ("PageFaultCount", ctypes.c_ulong),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def process_commit_bytes() -> Optional[int]:
    """返回当前进程 commit 字节数；取不到时返回 None（非 Windows 降级）。"""
    if os.name != "nt":
        try:
            import resource
            usage = resource.getrusage(resource.RUSAGE_SELF)
            return int(usage.ru_maxrss) * 1024
        except (ImportError, OSError, ValueError):
            return None
    try:
        pmc = _PMC()
        pmc.cb = ctypes.sizeof(pmc)
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        # 64 位 Windows 必须显式声明，否则伪句柄被按 c_int 截断、调用返回 0。
        k32.GetCurrentProcess.restype = ctypes.c_void_p
        psapi.GetProcessMemoryInfo.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(_PMC), ctypes.c_ulong
        ]
        psapi.GetProcessMemoryInfo.restype = ctypes.c_bool
        if not psapi.GetProcessMemoryInfo(
            k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb
        ):
            return None
        return int(pmc.PagefileUsage)
    except (OSError, AttributeError, ValueError):
        return None


def _write_samples(root: Path, count: int) -> Path:
    src = root / "case_files"
    src.mkdir(parents=True, exist_ok=True)
    for i in range(count):
        (src / ("case_%04d.txt" % i)).write_text(
            _TEMPLATE.format(idx=i), encoding="utf-8"
        )
    return src


def run_soak(n_files: int = 120, tolerance: float = 0.35,
             sample_every: int = 5) -> dict:
    """跑一次内存水位曲线检测，返回结构化结果（不抛异常，便于门禁读取）。

    Args:
        n_files: 合成文件数。
        tolerance: 后半段中位数相对前半段允许的最大增幅（0.35 = 35%）。
        sample_every: 每处理多少个文件采一次。

    Returns:
        dict：passed / reason / samples / first_half_median_mb /
        second_half_median_mb / growth / new_high_ratio / n_files。
    """
    result = {
        "passed": False, "reason": "", "samples": [],
        "first_half_median_mb": 0.0, "second_half_median_mb": 0.0,
        "growth": 0.0, "new_high_ratio": 0.0, "n_files": n_files,
    }
    if process_commit_bytes() is None:
        result["reason"] = "当前环境无法读取进程 commit，跳过"
        result["passed"] = True   # 环境不支持时按 skip 处理，不算失败
        result["skipped"] = True
        return result
    result["skipped"] = False

    with tempfile.TemporaryDirectory(prefix="r171_soak_") as tmp:
        root = Path(tmp)
        src = _write_samples(root, n_files)
        samples: List[int] = []

        def _on_progress(done: int, total: int, _name: str) -> None:
            if done % sample_every == 0 or done == total:
                value = process_commit_bytes()
                if value is not None:
                    samples.append(value)

        cfg = RedactConfig()
        # 显式单 worker：让采样曲线只反映「处理累积」，不受并发调度噪声干扰。
        pipeline.run([str(src)], cfg, log=None, progress=_on_progress,
                     max_workers=1)
        gc.collect()
        value = process_commit_bytes()
        if value is not None:
            samples.append(value)

        result["samples"] = [round(s / 1048576, 2) for s in samples]
        if len(samples) < 8:
            result["reason"] = f"采样点不足（{len(samples)} < 8），无法判定"
            return result

        # 前 20% 为预热段（模型/缓存首次加载），丢弃后再分半。
        warm = max(1, len(samples) // 5)
        steady = samples[warm:]
        mid = len(steady) // 2
        first, second = steady[:mid], steady[mid:]
        med_first = statistics.median(first)
        med_second = statistics.median(second)
        growth = (med_second - med_first) / med_first if med_first else 0.0

        # 单调性护栏：后半段「创历史新高」的点占比不应过高。
        peak_before = max(steady[:mid]) if mid else med_first
        new_high = sum(1 for v in second if v > peak_before * 1.02)
        ratio = new_high / len(second) if second else 0.0

        result["first_half_median_mb"] = round(med_first / 1048576, 2)
        result["second_half_median_mb"] = round(med_second / 1048576, 2)
        result["growth"] = round(growth, 4)
        result["new_high_ratio"] = round(ratio, 4)

        if growth > tolerance:
            result["reason"] = (
                f"后半段 commit 中位数较前半段上涨 {growth:.1%} "
                f"> 阈值 {tolerance:.0%}，疑似累积型泄漏"
            )
            return result
        if ratio > 1 / 3:
            result["reason"] = (
                f"后半段创新高点占比 {ratio:.1%} > 33%，内存呈单调上涨"
            )
            return result
        result["passed"] = True
        result["reason"] = (
            f"水位平稳：前半 {med_first / 1048576:.1f}MB → "
            f"后半 {med_second / 1048576:.1f}MB（{growth:+.1%}）"
        )
        return result


def main() -> int:
    ap = argparse.ArgumentParser(description="r171 内存水位曲线门禁")
    ap.add_argument("--files", type=int, default=120, help="合成文件数")
    ap.add_argument("--tolerance", type=float, default=0.35,
                    help="允许的后半段相对增幅（默认 0.35）")
    args = ap.parse_args()
    out = run_soak(n_files=args.files, tolerance=args.tolerance)
    print(f"合成 {out['n_files']} 文件，采样 {len(out['samples'])} 点")
    print(f"采样曲线(MB): {out['samples']}")
    print(f"前半中位数 {out['first_half_median_mb']}MB / "
          f"后半中位数 {out['second_half_median_mb']}MB / "
          f"增幅 {out['growth']:+.1%} / 创新高占比 {out['new_high_ratio']:.1%}")
    print(("[PASS] " if out["passed"] else "[FAIL] ") + out["reason"])
    return 0 if out["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

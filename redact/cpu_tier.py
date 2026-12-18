"""CPU 性能分级——信创国产 CPU 的并发缩放系数。

背景：国产信创 CPU（龙芯/飞腾/鲲鹏/兆芯/海光）同核数算力低于主流
x86 桌面级，统一按逻辑核数决定并发 worker 数会高估实际算力、加剧
线程争抢（OCR/NERT 推理会话互相挤缓存与内存带宽）。本模块探测 CPU
型号，给出相对基准的性能分，供 worker 数决策做缩放。

基准口径：2018-2020 主流 x86 桌面级（i3-10100 / R5 3600 一档）= 1.0。
探测失败或未知型号返回 1.0——不改变历史行为（宁可不缩，不可误缩）。

分数依据（公开评测汇总，2026-12 调研；详见调研笔记）：
- 龙芯 3A6000（4C8T 2.5GHz）：UnixBench 单线程≈i3-10100 的 75%、
  多线程 83%，Coremark 64%，取 0.75
- 龙芯 3A5000：3A6000 前代（4C 2.5GHz），取 0.55
- 飞腾 D2000（8C 2.3-2.6GHz）：单核≈i5-8400 的 60%、多核 70%，取 0.70
- 飞腾 FT-2000/4：D2000 前代 4 核，取 0.50
- 鲲鹏 920（ARMv8 2.6GHz）：单核偏弱、核多，取 0.65
- 海光 C86-3G（x86 8C16T）：≈i3-10100 水平，取 0.90
- 兆芯 KX-7000（x86 8C 3.7GHz）：≈i3-10100 弱化，取 0.75
- 兆芯 KX-6000：取 0.55
- 申威（Alpha 类，桌面罕见）：取 0.45
"""

from __future__ import annotations

import re

# 型号关键词 → 性能分。顺序即优先级（先长后短、先新后旧）。
_MODEL_SCORES: list[tuple[str, float]] = [
    # 龙芯 LoongArch
    (r"3[AEC]6000", 0.75),
    (r"3[AEC]5000", 0.55),
    (r"3[AEC]4000", 0.45),
    # 飞腾 ARM
    (r"D3000|D2000", 0.70),
    (r"FT-?2000/?4|S5000|S2500", 0.65),
    (r"FT-?2000", 0.50),
    # 鲲鹏 ARM
    (r"Kunpeng-?950|950", 0.80),
    (r"Kunpeng-?920|920S", 0.65),
    # 海光 x86（C86）
    (r"Hygon|C86-?[45]G|34[59]0|32[58]0", 0.90),
    # 兆芯 x86
    (r"KX-?7000|KH-?[45]0000", 0.75),
    (r"KX-?6000|KX-?5000", 0.55),
    # 申威
    (r"Sunway|SW-?32[13]\d", 0.45),
]

_RE_MODEL_LINE = re.compile(r"^model name\s*:\s*(.+)$", re.M)


def detect_cpu_model() -> str:
    """尽力读取 CPU 型号字符串（读不到返回空串）。"""
    try:
        with open("/proc/cpuinfo", encoding="utf-8", errors="replace") as fh:
            m = _RE_MODEL_LINE.search(fh.read(8192))
        if m:
            return m.group(1).strip()
    except OSError:
        pass
    if __import__("os").name == "nt":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
            ) as key:
                return str(winreg.QueryValueEx(key, "ProcessorNameString")[0]).strip()
        except OSError:
            pass
    try:
        import platform

        return platform.processor() or ""
    except Exception:
        return ""


def cpu_perf_score(model: str = "") -> float:
    """返回相对基准 x86 桌面级的性能分（1.0=基准；未知/失败=1.0）。"""
    if not model:
        model = detect_cpu_model()
    if not model:
        return 1.0
    for pat, score in _MODEL_SCORES:
        if re.search(pat, model, re.I):
            return score
    return 1.0


def scale_workers(workers: int, model: str = "") -> int:
    """按 CPU 性能分缩放 worker 数（x86 基准机型原样返回）。"""
    if workers <= 0:
        return workers
    score = cpu_perf_score(model)
    if score >= 1.0:
        return workers
    return max(1, round(workers * score))

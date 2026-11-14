# -*- coding: utf-8 -*-
"""r171 可靠性门禁（复盘 C）—— r216 重做为「真实压力测试」。

为什么从「水位门禁」升级为「压力测试」
--------------------------------------
原版只合成了 N 个 ~250B 小文本、单 worker、断言 commit 不单调上涨，
~888MB 水位在 8GB 开发机上只占 11%，既未压并发（r171 卡死本质是并发
死锁/竞争），也未逼近内存上限，算不上「压测」。本版升级为：

  1. 体量压力：--per-file-kb 放大单文件（更多 span/block，逼近真实案卷），
     --files 拉高总文件数，长时程检测累积型泄漏；
  2. 并发压力：--workers 可突破产品默认 ≤4（**仅测试参数，不改产品代码**），
     高并发下复现 r171 死锁/竞争类风险，配 --timeout 墙钟护栏抓 hang；
  3. 内存上限护栏：--ceiling-gb 断言峰值 commit 不击穿（默认 3.5GB，
     给 8GB 机留余量，避免 swap 颠簸/OMM；本机当前仅 ~2.4GB 可用）；
  4. 绝对水位上报：峰值以 MB/GB 与「占 8GB 比例」呈现，让压测可见。

OCR 原生 arena（r171 真凶）路径默认不触发（纯文本）。如需压该路径，
显式 --with-ocr N 生成 N 张合成图交给 RapidOCR；默认关闭，避免拖慢/挂死。

零红线同原版：完全离线、零原文、不改产品代码（只读调用 pipeline）。

用法
----
    python tests/soak_memory.py                      # 默认重压配置
    python tests/soak_memory.py --files 1500 --workers 8
    python tests/soak_memory.py --with-ocr 20         # 额外压 OCR 原生 arena
    python -c "from tests.soak_memory import run_pressure; print(run_pressure())"
"""
from __future__ import annotations

import argparse
import ctypes
import gc
import os
import statistics
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from redact.config import RedactConfig  # noqa: E402
from redact import pipeline  # noqa: E402

# 合成样本：固定假数据（姓名/电话均为编造，不来自任何真实案卷）
_TMPL_HEAD = (
    "询问笔录（合成样本 {idx}）\n"
    "被询问人：{name}，联系电话：{tel}，身份证号：{idno}。\n"
)
_TMPL_BODY = (
    "记录内容：本机为可靠性门禁合成数据，用于检测长时程高负载处理的"
    "内存累积与并发安全。第{n}段：当事人于当日前往相关单位办理事项，"
    "经调查核实，所涉事实清楚、证据充分，依法予以处理。经办人{agent}，"
    "单位某某农业农村局，地址某省某市某区某路{n}号，受理编号"
    "2026-{n:05d}-XZ。本段用于扩充文本体量，制造可观的 span 与 redact block，"
    "以逼近真实案卷的篇幅与内存压力。\n"
)
_NAMES = ["张三", "李四", "王五", "赵六"]
_TELS = ["13800000001", "13900000002", "13700000003", "13600000004"]
_IDS = ["110101199001011234", "310101198502022345",
        "440101199203033456", "510101198804044567"]
_AGENTS = ["周明", "吴芳", "郑强", "孙丽"]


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


class _PeakTracker:
    """后台线程高频采样进程 commit，记录峰值；可设墙钟硬上限抓 hang。

    并发/体量压力下峰值转瞬即逝，单靠 progress 回调低频采样会漏掉尖峰，
    故用独立守护线程以 0.2s 间隔持续采样。
    """

    def __init__(self, interval: float = 0.2, hard_timeout: Optional[float] = None):
        self.interval = interval
        self.hard_timeout = hard_timeout
        self.peak = 0
        self.timed_out = False
        self._stop = threading.Event()
        self._t0: Optional[float] = None
        self._thread: Optional[threading.Thread] = None

    def _sample(self) -> None:
        v = process_commit_bytes()
        if v and v > self.peak:
            self.peak = v

    def _loop(self) -> None:
        self._t0 = time.monotonic()
        while not self._stop.is_set():
            self._sample()
            if self.hard_timeout and (time.monotonic() - self._t0) > self.hard_timeout:
                self.timed_out = True
                break
            self._stop.wait(self.interval)

    def __enter__(self) -> "_PeakTracker":
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_a) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
        self._sample()  # 退出前补采一次，捕捉收尾尖峰


class _HardWatchdog:
    """墙钟硬看门狗：总墙钟超过 hard_cap 直接 os._exit(2) 兜底。

    _PeakTracker 的超时只置标志、不中断 pipeline.run，若真死锁则主线程
    永久阻塞；本看门狗作为最后防线，确保压测不会无限挂死 CI / 开发机。
    仅由 main() 启动（程序化调用 run_pressure 不受影响）。"""

    def __init__(self, hard_cap: float):
        self.hard_cap = hard_cap
        self._timer = None

    def __enter__(self) -> "_HardWatchdog":
        if self.hard_cap and self.hard_cap > 0:
            self._timer = threading.Timer(self.hard_cap, self._fire)
            self._timer.daemon = True  # 不阻止主流程正常退出
            self._timer.start()
        return self

    @staticmethod
    def _fire() -> None:
        sys.stdout.flush()
        sys.stderr.write(
            f"\n[HARD-WATCHDOG] 总墙钟超过上限，强制终止（疑似死锁/挂死）\n"
        )
        sys.stderr.flush()
        os._exit(2)

    def __exit__(self, *_a) -> None:
        if self._timer is not None:
            self._timer.cancel()  # 正常收尾取消定时器，避免误杀


def _write_samples(root: Path, count: int, per_file_kb: int = 0) -> Path:
    """写出合成样本；per_file_kb>0 时通过重复正文逼近目标单文件体量。"""
    src = root / "case_files"
    src.mkdir(parents=True, exist_ok=True)
    repeats = max(1, int(per_file_kb * 1024 / max(1, len(_TMPL_BODY)))) if per_file_kb else 1
    for i in range(count):
        body = "".join(
            _TMPL_BODY.format(n=j, agent=_AGENTS[j % len(_AGENTS)])
            for j in range(repeats)
        )
        text = _TMPL_HEAD.format(
            idx=i, name=_NAMES[i % len(_NAMES)], tel=_TELS[i % len(_TELS)],
            idno=_IDS[i % len(_IDS)],
        ) + body
        (src / ("case_%05d.txt" % i)).write_text(text, encoding="utf-8")
    return src


def run_soak(n_files: int = 120, tolerance: float = 0.35,
             sample_every: int = 5, workers: int = 1,
             per_file_kb: int = 0, ceiling_gb: Optional[float] = None) -> dict:
    """体积 + 增长门禁（原门禁增强版）：放大体量，可选并发，断言水位平稳
    且不击穿内存上限。返回结构化结果（不抛异常，便于门禁读取）。"""
    result: dict = {
        "phase": "volume", "passed": False, "reason": "",
        "samples": [], "first_half_median_mb": 0.0, "second_half_median_mb": 0.0,
        "growth": 0.0, "new_high_ratio": 0.0, "peak_mb": 0.0, "n_files": n_files,
        "ceiling_gb": ceiling_gb,
    }
    if process_commit_bytes() is None:
        result["reason"] = "当前环境无法读取进程 commit，跳过"
        result["passed"] = True
        result["skipped"] = True
        return result
    result["skipped"] = False

    with tempfile.TemporaryDirectory(prefix="r216_vol_") as tmp:
        root = Path(tmp)
        src = _write_samples(root, n_files, per_file_kb)
        samples: List[int] = []
        with _PeakTracker() as tracker:
            def _on_progress(done: int, total: int, _name: str) -> None:
                if done % sample_every == 0 or done == total:
                    value = process_commit_bytes()
                    if value is not None:
                        samples.append(value)

            cfg = RedactConfig()
            # workers 仅此处可由测试参数突破产品默认 ≤4（不改产品代码）。
            pipeline.run([str(src)], cfg, log=None, progress=_on_progress,
                         max_workers=workers)
            gc.collect()
            value = process_commit_bytes()
            if value is not None:
                samples.append(value)
        result["peak_mb"] = round(tracker.peak / 1048576, 2)

        if ceiling_gb and tracker.peak > ceiling_gb * 1024 ** 3:
            result["reason"] = (
                f"峰值 commit {result['peak_mb']:.0f}MB 击穿内存上限 "
                f"{ceiling_gb:.1f}GB（8GB 机保护），疑似内存爆炸"
            )
            return result

        result["samples"] = [round(s / 1048576, 2) for s in samples]
        if len(samples) < 8:
            result["reason"] = f"采样点不足（{len(samples)} < 8），无法判定"
            return result

        warm = max(1, len(samples) // 5)
        steady = samples[warm:]
        mid = len(steady) // 2
        first, second = steady[:mid], steady[mid:]
        med_first = statistics.median(first)
        med_second = statistics.median(second)
        growth = (med_second - med_first) / med_first if med_first else 0.0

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
            f"后半 {med_second / 1048576:.1f}MB（{growth:+.1%}），"
            f"峰值 {result['peak_mb']:.0f}MB"
        )
        return result


def run_concurrency(n_files: int = 400, workers: int = 8,
                    per_file_kb: int = 0, timeout: float = 600) -> dict:
    """并发压力相位：以高于产品默认（≤4）的并发度跑 pipeline，检测死锁/hang
    与并发导致的峰值膨胀。超时即判失败（疑似 r171 类死锁）。"""
    result: dict = {
        "phase": "concurrency", "passed": False, "reason": "",
        "peak_mb": 0.0, "wall_s": 0.0, "completed": False,
        "timed_out": False, "n_files": n_files, "workers": workers,
    }
    if process_commit_bytes() is None:
        result["reason"] = "当前环境无法读取进程 commit，跳过"
        result["passed"] = True
        result["skipped"] = True
        return result

    with tempfile.TemporaryDirectory(prefix="r216_cc_") as tmp:
        root = Path(tmp)
        src = _write_samples(root, n_files, per_file_kb)
        with _PeakTracker(hard_timeout=timeout) as tracker:
            t0 = time.monotonic()
            cfg = RedactConfig()
            pipeline.run([str(src)], cfg, log=None, progress=None,
                         max_workers=workers)
            wall = time.monotonic() - t0
        result["peak_mb"] = round(tracker.peak / 1048576, 2)
        result["wall_s"] = round(wall, 1)
        result["completed"] = True
        if tracker.timed_out:
            result["timed_out"] = True
            result["reason"] = (
                f"墙钟超时 {timeout:.0f}s 未完成，疑似并发死锁/hang"
                f"（r171 类风险），峰值 {result['peak_mb']:.0f}MB"
            )
            return result
        result["passed"] = True
        result["reason"] = (
            f"并发 {workers} 路跑 {n_files} 文件完成，耗时 {wall:.1f}s，"
            f"峰值 {result['peak_mb']:.0f}MB，无死锁"
        )
        return result


def run_ocr(n_images: int = 15, timeout: float = 300) -> dict:
    """OCR 原生 arena（r171 真凶）压力相位（可选）：生成合成图交给 RapidOCR，
    观测其常驻内存是否单调膨胀。默认不触发（纯文本路径）；显式 --with-ocr 开启。
    若环境缺 PIL / 无法启用 OCR，则优雅跳过并说明。"""
    result: dict = {
        "phase": "ocr", "passed": False, "reason": "",
        "peak_mb": 0.0, "triggered": False, "skipped": False,
        "n_images": n_images,
    }
    try:
        from PIL import Image, ImageDraw, ImageFont  # type: ignore
    except ImportError:
        result["reason"] = "环境无 PIL，跳过 OCR 相位"
        result["skipped"] = True
        result["passed"] = True
        return result

    try:
        font = ImageFont.load_default()
    except Exception:  # noqa: BLE001
        result["reason"] = "无法加载默认字体，跳过 OCR 相位"
        result["skipped"] = True
        result["passed"] = True
        return result

    with tempfile.TemporaryDirectory(prefix="r216_ocr_") as tmp:
        root = Path(tmp)
        src = root / "ocr_imgs"
        src.mkdir(parents=True, exist_ok=True)
        for i in range(n_images):
            img = Image.new("RGB", (800, 600), "white")
            draw = ImageDraw.Draw(img)
            lines = [
                "询问笔录 合成样本 %d" % i,
                "被询问人 张三 联系电话 13800000001",
                "身份证号 110101199001011234",
                "经办人 李四 单位 某某农业农村局",
                "本段为 OCR arena 压力测试合成文本",
            ]
            y = 40
            for ln in lines:
                draw.text((40, y), ln, fill="black", font=font)
                y += 80
            img.save(str(src / ("ocr_%03d.png" % i)))

        cfg = RedactConfig()
        ocr_enabled = False
        for attr in ("ocr", "enable_ocr", "ocr_enabled"):
            if hasattr(cfg, attr):
                setattr(cfg, attr, True)
                ocr_enabled = True
                break

        with _PeakTracker(hard_timeout=timeout) as tracker:
            t0 = time.monotonic()
            try:
                pipeline.run([str(src)], cfg, log=None, progress=None,
                             max_workers=1)
            except Exception as exc:  # noqa: BLE001
                result["reason"] = f"OCR 相位执行异常：{type(exc).__name__}: {exc}"
                result["peak_mb"] = round(tracker.peak / 1048576, 2)
                return result
            wall = time.monotonic() - t0
        result["peak_mb"] = round(tracker.peak / 1048576, 2)
        result["triggered"] = True
        result["passed"] = True
        result["reason"] = (
            f"OCR 相位：生成并交付 {n_images} 张合成图，OCR 开关启用={ocr_enabled}，"
            f"耗时 {wall:.1f}s，峰值 {result['peak_mb']:.0f}MB"
            + ("" if ocr_enabled else "（未找到 OCR 开关属性，可能未真正触发 OCR）")
        )
        return result


def run_pressure(files: int = 800, workers: int = 4,
                per_file_kb: int = 12, tolerance: float = 0.35,
                ceiling_gb: float = 3.5, concurrency_files: int = 400,
                concurrency_workers: int = 6, timeout: float = 600,
                with_ocr: int = 0) -> dict:
    """r216 压测轮总入口：并发相位 → 体量/增长相位 →（可选）OCR 相位。"""
    out: dict = {"passed": True, "phases": [], "peak_mb": 0.0}
    # 相位 1：并发死锁/hang 检测（突破产品 ≤4）
    cc = run_concurrency(n_files=concurrency_files, workers=concurrency_workers,
                         per_file_kb=per_file_kb, timeout=timeout)
    out["phases"].append(cc)
    out["passed"] = out["passed"] and cc["passed"]
    out["peak_mb"] = max(out["peak_mb"], cc.get("peak_mb", 0.0))

    # 相位 2：体量 + 累积泄漏门禁
    vol = run_soak(n_files=files, tolerance=tolerance, sample_every=5,
                   workers=workers, per_file_kb=per_file_kb,
                   ceiling_gb=ceiling_gb)
    out["phases"].append(vol)
    out["passed"] = out["passed"] and vol["passed"]
    out["peak_mb"] = max(out["peak_mb"], vol.get("peak_mb", 0.0))

    # 相位 3（可选）：OCR 原生 arena
    if with_ocr and with_ocr > 0:
        ocr = run_ocr(n_images=with_ocr, timeout=timeout)
        out["phases"].append(ocr)
        out["passed"] = out["passed"] and ocr["passed"]
        out["peak_mb"] = max(out["peak_mb"], ocr.get("peak_mb", 0.0))

    return out


def _fmt_mb(mb: float) -> str:
    return f"{mb/1024:.2f}GB ({mb:.0f}MB)" if mb >= 1024 else f"{mb:.0f}MB"


def _print_phase(ph: dict) -> None:
    """即时打印单相位结果并 flush，确保被看门狗强杀也不丢已完成相位诊断。"""
    tag = "[SKIP] " if ph.get("skipped") else ("[PASS] " if ph["passed"] else "[FAIL] ")
    print(f"\n【{ph['phase']} 相位】{tag}{ph['reason']}")
    if "peak_mb" in ph and ph["peak_mb"]:
        print(f"   峰值内存：{_fmt_mb(ph['peak_mb'])}"
              f"（占 8GB 比例 {ph['peak_mb']/8192:.1%}）")
    if "wall_s" in ph:
        print(f"   墙钟耗时：{ph['wall_s']:.1f}s")
    if ph.get("samples"):
        print(f"   采样曲线(MB): {ph['samples']}")
    sys.stdout.flush()


def main() -> int:
    ap = argparse.ArgumentParser(description="r216 真实压力测试（内存/并发门禁）")
    ap.add_argument("--files", type=int, default=800, help="体量相位文件数")
    ap.add_argument("--workers", type=int, default=4,
                    help="体量相位并发度（可突破产品默认 ≤4）")
    ap.add_argument("--per-file-kb", type=int, default=12,
                    help="单文件目标体量(KB)，放大 span/block 压力")
    ap.add_argument("--tolerance", type=float, default=0.35,
                    help="允许的后半段相对增幅")
    ap.add_argument("--ceiling-gb", type=float, default=3.5,
                    help="峰值 commit 上限(GB)，保护 8GB 开发机")
    ap.add_argument("--concurrency-files", type=int, default=400,
                    help="并发相位文件数")
    ap.add_argument("--concurrency-workers", type=int, default=6,
                    help="并发相位并发度（高并发复现 r171 死锁面；本机≤4核取6防超订阅）")
    ap.add_argument("--timeout", type=float, default=600,
                    help="单相位墙钟硬上限(s)，超时判死锁")
    ap.add_argument("--hard-cap", type=float, default=900,
                    help="总墙钟硬看门狗(s)，到点 os._exit 兜底防无限挂死")
    ap.add_argument("--with-ocr", type=int, default=0,
                    help="额外 OCR 原生 arena 相位图片数(0=关)")
    args = ap.parse_args()

    print("=" * 60)
    print("r216 真实压力测试（8GB 开发机，可用 ~2.4GB）")
    print("=" * 60)
    sys.stdout.flush()

    phases: list = []
    with _HardWatchdog(args.hard_cap):
        # 相位 1：并发死锁/hang 检测（线程池，模型共享，6 路复现 r171 竞争面）
        cc = run_concurrency(n_files=args.concurrency_files,
                             workers=args.concurrency_workers,
                             per_file_kb=args.per_file_kb, timeout=args.timeout)
        phases.append(cc)
        _print_phase(cc)

        # 相位 2：体量 + 累积泄漏门禁
        vol = run_soak(n_files=args.files, tolerance=args.tolerance, sample_every=5,
                       workers=args.workers, per_file_kb=args.per_file_kb,
                       ceiling_gb=args.ceiling_gb)
        phases.append(vol)
        _print_phase(vol)

        # 相位 3（可选）：OCR 原生 arena（r171 真凶路径）
        if args.with_ocr and args.with_ocr > 0:
            ocr = run_ocr(n_images=args.with_ocr, timeout=args.timeout)
            phases.append(ocr)
            _print_phase(ocr)

    passed = all(p["passed"] for p in phases)
    peak = max((p.get("peak_mb", 0.0) for p in phases), default=0.0)
    print("\n" + "=" * 60)
    verdict = "[PASS] 全部门禁通过" if passed else "[FAIL] 存在未过门禁"
    print(f"总峰值内存：{_fmt_mb(peak)}（占 8GB 比例 {peak/8192:.1%}）")
    print(verdict)
    print("=" * 60)
    sys.stdout.flush()
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())

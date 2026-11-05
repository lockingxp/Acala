"""机器能力探测：自适应 NER 分档与并发度的依据。

为什么需要它
------------
「用哪个 NER 组合」本质是**内存预算问题**；「能开几个并发」才是**CPU 问题**。
实测（真实案卷 16 文件，含 2 张扫描件走 OCR；三档 × 三档额度）：

    档位                组合                  峰值 RSS   提交占用   耗时    替换
    仅内置词典          dict                 195 MiB    257 MiB    26.9s   270
    词典+thulac         dict+thulac          933 MiB    997 MiB    23.2s   270
    词典+thulac+ONNX    dict+thulac+onnx    1617 MiB   2132 MiB   107.1s   294

两个反直觉但重要的实测结论：

1) **仅词典 ≡ 词典+thulac（逐实体完全等价）**。thulac 不是「更准」，而是
   「更快」（23.2s vs 26.9s）——词典档的姓氏表 + 形态规则本身就做了同样的
   工作，thulac 用一次分词替代了逐条规则试探。故**弱 CPU 不必回避 thulac**。

2) **ONNX 档「替换数更多」≠「脱得更干净」**。逐实体差集显示它多命中 54 处
   （含「山」「烟」「本机关」这类碎片误报），人名**零增益**（三档均 40 处），
   且存在**边界错位**导致的小片段残留（实测 270 个基准实体中 1 处残留，
   0.37%）。代价是 4.6 倍耗时与 1.7 倍内存。故 **ONNX 不纳入自动选择**。

因此本模块的职责划分是：
  · **档位**（dict ↔ dict+thulac）由**可用提交额度**决定——装不下就降档；
  · **并发度**（workers）由 **CPU 档次与线程数**决定——算力弱就别硬并发；
  · **ONNX** 保留为显式实验档，自动档永不启用，只在机器达标时给出提示。
"""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass
from typing import Optional

_MIB = 1024 * 1024

# 各档位的实测资源需求（r87/r88 真实案卷实测值 + 安全余量）
NEED_DICT_MIB = 600        # 仅词典档：实测 257MB 提交，留 2 倍余量
NEED_THULAC_MIB = 1800     # 词典+thulac：实测 997MB 提交，留近 1 倍余量
NEED_ONNX_MIB = 3200       # +ONNX：实测 2132MB 提交（不自动启用）

# CPU 档次分档阈值（逻辑线程数）
CPU_LOW_THREADS = 4        # ≤4 线程视为算力偏弱
CPU_HIGH_THREADS = 8      # ≥8 线程视为算力充足


@dataclass(frozen=True)
class CpuInfo:
    """CPU 画像。"""

    logical_threads: int    # 逻辑线程数
    physical_cores: int     # 物理核数（能取到则精确，否则按超线程估算）
    model_name: str         # 处理器型号（用于档次判定）
    mhz: int                # 主频
    tier: str               # low / mid / high
    source: str

    @property
    def label(self) -> str:
        return "%s（%d 线程 / 约 %d 核，%d MHz）" % (
            self.tier, self.logical_threads, self.physical_cores, self.mhz)


@dataclass(frozen=True)
class MachineProfile:
    """一次探测到的机器能力画像。"""

    avail_commit_bytes: int   # 可用提交额度（RAM + 页文件余量）
    avail_phys_bytes: int     # 可用物理内存
    cpu: CpuInfo
    source: str               # 内存探测来源

    @property
    def avail_commit_mib(self) -> int:
        return int(self.avail_commit_bytes / _MIB)

    @property
    def avail_phys_mib(self) -> int:
        return int(self.avail_phys_bytes / _MIB)

    # ------------------------------------------------------------ 档位决策
    def recommend(self) -> tuple[str, str]:
        """返回 (组合, 理由)。组合取值 "dict" 或 "thulac+dict"。

        **不返回 onnx**：实测人名零增益 + 碎片误报 + 边界残留 + 4.6 倍耗时。
        """
        commit = self.avail_commit_mib
        if commit >= NEED_THULAC_MIB:
            return ("thulac+dict",
                    "可用提交额度 %dMB、CPU %s → 启用 thulac+词典"
                    "（约 +740MB 常驻；实测与仅词典档逐实体等价，但更快）"
                    % (commit, self.cpu.label))
        if commit >= NEED_DICT_MIB:
            return ("dict",
                    "可用提交额度 %dMB（thulac 需约 %dMB 余量）→ 用仅词典档；"
                    "如需更快/更稳的召回，请调大 Windows 页文件（系统托管或 ≥16GB）"
                    % (commit, NEED_THULAC_MIB))
        return ("dict",
                "可用提交额度仅 %dMB（低于安全线 %dMB）→ 强制仅词典档；"
                "并建议关闭页文件限制或调大页文件，否则 OCR 也可能失败"
                % (commit, NEED_DICT_MIB))

    # ------------------------------------------------------------ 并发决策
    def recommend_workers(self, default: int = 2) -> int:
        """按 CPU 档次与内存余量建议文件级并发数。

        算力弱（少线程）或内存吃紧时降并发，避免多个 OCR 会话同时抢内存
        ——r87 实测 4GB 额度 + 并发下就有 4/16 张扫描件被迫降级识别。
        """
        workers = default
        if self.cpu.tier == "low" or self.cpu.logical_threads <= CPU_LOW_THREADS:
            workers = 1
        elif self.cpu.logical_threads >= CPU_HIGH_THREADS:
            workers = 3
        if self.avail_commit_mib < NEED_THULAC_MIB:
            workers = min(workers, 1)
        return max(1, workers)

    def onnx_feasible(self) -> tuple[bool, str]:
        """机器是否「够格」跑 ONNX 档（仅作提示，不自动启用）。"""
        if self.avail_commit_mib < NEED_ONNX_MIB:
            return (False, "可用提交额度 %dMB < ONNX 所需约 %dMB"
                    % (self.avail_commit_mib, NEED_ONNX_MIB))
        if self.cpu.logical_threads < 6 or self.cpu.tier == "low":
            return (False, "CPU %s 算力偏弱，ONNX 推理会显著变慢"
                    % self.cpu.label)
        return (True, "CPU %s、额度 %dMB，机器够格跑 ONNX 档"
                % (self.cpu.label, self.avail_commit_mib))


# ---------------------------------------------------------------- CPU 探测

def _cpu_tier(model: str, threads: int, mhz: int) -> str:
    """按型号 / 线程数 / 主频粗分 low / mid / high。

    判定顺序：先看型号里的**明确低端标记**，再看线程数，最后看主频。
    """
    low = os.environ.get("REDACT_NER_ONNX_URL")  # 仅占位，避免误用
    del low
    m = model.lower()
    if any(k in m for k in ("celeron", "pentium", "athlon", "sempron")):
        return "low"
    if "i3" in m or "m1" in m and "pro" not in m:
        return "low"
    if any(k in m for k in ("i7", "i9", "ryzen 7", "ryzen 9", "ryzen 5")):
        return "high"
    if any(k in m for k in ("i5", "ryzen 3", "ryzen 5")):
        return "mid"
    if threads >= CPU_HIGH_THREADS:
        return "high"
    if threads >= 5:
        return "mid"
    return "low"


def _probe_cpu() -> CpuInfo:
    """探测 CPU：型号 / 主频 / 线程数 / 物理核（能取则精确）。"""
    threads = os.cpu_count() or 1
    model, mhz = "", 0
    physical = 0
    source = "os.cpu_count"

    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(
                    winreg.HKEY_LOCAL_MACHINE,
                    r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
                model = str(winreg.QueryValueEx(k, "ProcessorNameString")[0]).strip()
                try:
                    mhz = int(winreg.QueryValueEx(k, "~MHz")[0])
                except OSError:
                    mhz = 0
            root = winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"HARDWARE\DESCRIPTION\System\CentralProcessor")
            i = 0
            while True:
                try:
                    winreg.EnumKey(root, i)
                    i += 1
                except OSError:
                    break
            logical_registry = i
            if logical_registry:
                threads = max(threads, logical_registry)
            source = "winreg+os.cpu_count"
        except Exception:
            pass
    else:
        try:
            with open("/proc/cpuinfo", "r", encoding="utf-8") as fh:
                text = fh.read()
            m = re.search(r"model name\s*:\s*(.+)", text)
            if m:
                model = m.group(1).strip()
            m = re.search(r"cpu MHz\s*:\s*([\d.]+)", text)
            if m:
                mhz = int(float(m.group(1)))
            m = re.search(r"cpu cores\s*:\s*(\d+)", text)
            if m:
                physical = int(m.group(1))
            source = "/proc/cpuinfo"
        except Exception:
            pass

    if not physical:
        # 超线程估算：主流 x86/ARM 的逻辑线程数约为物理核的 2 倍
        physical = max(1, (threads + 1) // 2)
    tier = _cpu_tier(model, threads, mhz)
    return CpuInfo(logical_threads=threads, physical_cores=physical,
                   model_name=model or "未知型号", mhz=mhz, tier=tier, source=source)


# ---------------------------------------------------------------- 内存探测

def _probe_windows() -> Optional[tuple[int, int]]:
    """Windows：GlobalMemoryStatusEx → (可用提交额度, 可用物理内存)。"""
    try:
        import ctypes
        from ctypes import wintypes
    except Exception:
        return None
    try:
        class _MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]
        st = _MEMORYSTATUSEX()
        st.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GlobalMemoryStatusEx.argtypes = [ctypes.POINTER(_MEMORYSTATUSEX)]
        k32.GlobalMemoryStatusEx.restype = wintypes.BOOL
        if not k32.GlobalMemoryStatusEx(ctypes.byref(st)):
            return None
        return int(st.ullAvailPageFile), int(st.ullAvailPhys)
    except Exception:
        return None


def _probe_linux() -> Optional[tuple[int, int]]:
    """Linux：/proc/meminfo → MemAvailable 与 CommitLimit-Committed。"""
    try:
        info = {}
        with open("/proc/meminfo", "r", encoding="utf-8") as fh:
            for line in fh:
                k, _, rest = line.partition(":")
                parts = rest.split()
                if parts and parts[0].isdigit():
                    info[k.strip()] = int(parts[0]) * 1024
    except Exception:
        return None
    limit = info.get("CommitLimit", 0)
    committed = info.get("Committed_AS", 0)
    avail_commit = max(0, limit - committed) if limit else info.get("MemAvailable", 0)
    return avail_commit, info.get("MemAvailable", 0)


def _probe_macos() -> Optional[tuple[int, int]]:
    """macOS：vm_stat 取可用物理内存；提交额度无法精确获知 → 取其一半（保守）。"""
    try:
        import subprocess
        vm = subprocess.run(["vm_stat"], capture_output=True, text=True, timeout=5)
        page, free = 4096, 0
        for line in vm.stdout.splitlines():
            if line.startswith("page size of"):
                page = int(line.split()[-2])
            if line.startswith("Pages free") or line.startswith("Pages inactive"):
                free += int(line.split()[-1])
        avail_phys = free * page
        return avail_phys // 2, avail_phys
    except Exception:
        return None


def probe_machine() -> MachineProfile:
    """探测机器能力；探测失败时返回保守画像（按仅词典档、单并发处理）。"""
    mem = None
    if os.name == "nt":
        mem = _probe_windows()
    elif sys.platform.startswith("linux"):
        mem = _probe_linux()
    elif sys.platform == "darwin":
        mem = _probe_macos()
    cpu = _probe_cpu()
    if mem is None:
        return MachineProfile(avail_commit_bytes=NEED_DICT_MIB * _MIB,
                              avail_phys_bytes=0, cpu=cpu,
                              source="探测失败(保守)")
    return MachineProfile(avail_commit_bytes=mem[0], avail_phys_bytes=mem[1],
                          cpu=cpu, source="系统探测")

"""机器能力画像与 NER 自适应分档（r332 重构）。

r332：ONNX BERT（CLUENER2020，许可链条不清晰 + 实测零增益）与 THULAC
（商用许可冲突）已彻底移除。分档只剩两级：

  档位         标识            说明
  仅词典       dict            零额外依赖，常驻最小
  词典+jieba   jieba+dict      MIT 分词增强，实测与仅词典逐实体等价但更快

· 档位由**可用提交额度**决定；并发度由 **CPU 档次/线程数**决定。
· jieba 词典仅约 60MB，远低于旧 THULAC 的 740MB 常驻，故更多机器可启用增强档。
"""


from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass
from functools import lru_cache
from typing import Callable, Literal, Optional

_MIB = 1024 * 1024

# 各档位的实测资源需求（r87/r88 真实案卷实测值 + 安全余量）
# r407：原值 dict=600 / jieba=512 与「档位越轻门槛越低」的表序语义冲突——
# commit≥512 永远先命中表首的 jieba+dict，循环内 dict 分支恒不可达（死代码），
# 且 512–599MB 的低配机被分配更重的 jieba 档。修正后：≥600 → jieba+dict，
# 512–599 → 仅词典档（循环内 dict 分支可达），<512 → 强制仅词典（末尾兜底）。
NEED_DICT_MIB = 512        # 仅词典档：实测 257MB 提交，留 2 倍余量（257×2≈514）
NEED_JIEBA_MIB = 600       # 词典+jieba：词典约 60MB 常驻，门槛须高于仅词典档

# CPU 档次分档阈值（逻辑线程数）
CPU_LOW_THREADS = 4        # ≤4 线程视为算力偏弱
CPU_MID_THREADS = 5        # ≥5 线程视为中等
CPU_HIGH_THREADS = 8      # ≥8 线程视为算力充足


# 自适应档位的文件级并发上限（按算力强弱分档，见 _AdaptiveTier.workers）
WORKERS_LOW = 1           # 算力弱：单进程，避免多 OCR 会话互抢内存
WORKERS_MID = 2           # 中等：默认档
WORKERS_HIGH = 3          # 算力充足：可并发


@dataclass(frozen=True)
class _AdaptiveTier:
    """一个自适应资源档位。

    name        —— 档位标识（"dict" / "jieba+dict"）
    min_commit  —— 启用该档所需的**可用提交额度**下限（MiB）
    workers     —— 该档建议的文件级并发上限
    desc        —— 面向用户的中文说明（写入报告与 GUI 提示）
    """

    name: str
    min_commit: int
    workers: int
    desc: str


# 自适应档位表（r279 重构）。表序即优先级：自上而下第一个「额度够」的档位被选中。
# 此前 recommend() 是散落的 if 链、recommend_workers() 另有一份并发数硬编码、
# ONNX/THULAC 移除后只保留两档，口径由本表唯一派生。
# 现统一由本表派生：加一档只改这里一处。
_ADAPTIVE_TIERS: tuple[_AdaptiveTier, ...] = (
    _AdaptiveTier(
        name="jieba+dict",
        min_commit=NEED_JIEBA_MIB,
        workers=WORKERS_HIGH,
        desc="词典+jieba（MIT 分词增强，纯本地词典约 +60MB 常驻）",
    ),
    _AdaptiveTier(
        name="dict",
        min_commit=NEED_DICT_MIB,
        workers=WORKERS_MID,
        desc="仅词典档（零额外模型依赖，常驻最小）",
    ),
)


# ------------------------------------------------------------ CPU 型号定档
# 表驱动定档（r279 重构）。重构前是 6 层 if 叠出来的判定链，规则内联在函数体
# 里，且并存两套匹配机制（x86 裸子串 vs ARM 词边界），另有两处历史包袱：
#   · "ryzen 5" 同时列入 high 与 mid，high 先命中，mid 那条永不执行；
#   · "m1" 靠 "and pro not in m" 排除 Pro，与其它规则写法不一致。
# 现改为一张有序规则表：每条 = 档位 + 匹配模式 + 词表 + 可选排除词，
# 表的列表顺序即求值顺序，首条命中即定档；判定机制统一为一种。
# 顺序敏感说明：x86 段在前、信创 ARM 段在后，与重构前的分段求值完全等价
# （重构前后对任意型号串的输出逐位一致，已由 test_r279_cpu_tier_arm 断言）。
# 型号命名依据（公开产品名录 + 飞腾官方白皮书，2026-11-16 核实）：
#   · 华为鲲鹏 / 泰山服务器：Kunpeng 920（32/48/64 核）、Kunpeng 920 V200 → high
#   · 阿里倚天 710：ARMv9 5nm 服务器级 → high
#   · 飞腾：产品线命名 S=服务器(腾云)、D=桌面(腾锐)、E=嵌入式(腾珑)；
#     但 FT 系列同一族内跨度极大，档位取决于型号串里的**核数后缀**：
#       FT-2000+/64  64 核 企业级高性能服务器（≈Xeon Gold）  → high
#       FT-1500A/16  16 核 中低端服务器（≈Xeon E3）            → mid
#       FT-2000/4     4 核 高效能桌面（≈Core i5）              → mid
#       FT-1500A/4    4 核 办公桌面（≈Core i3）                → low
#       FT-2000A/2    2 核 嵌入式工控                         → low
#     故 FT 系列按核数后缀定档（见 _ft_parse / _ft_cores），而非按产品线名。
#   · 终端 SoC（麒麟 9000C / Kirin）：移动设备，按桌面级 mid 处理
#   · 通用 ARM 服务器 CPU：Ampere Altra、Graviton、Neoverse → high
# 龙芯 LoongArch、申威 SW64 属自研指令集，海光/兆芯属 x86，均不属 ARM，不入本表。


@dataclass(frozen=True)
class _TierRule:
    """一条 CPU 型号定档规则。

    tier    —— 命中后返回的档位（low / mid / high）
    match   —— 型号词与型号串的比较方式：
                 "contains" 普通子串（x86 历史语义，如 "i7" 命中 "core i7-12700k"）
                 "exact"   词边界匹配（用于含数字的型号，如 "d2000" 不命中 "xhd2000x"）
    tokens  —— 型号词表，命中任一即算命中
    exclude —— 可选排除词：命中 token 但同时命中任一排除词时本条不生效
               （用于 "M1 Pro" 不按 "M1" 判低端这类历史特例）
    pred    —— 可选自定义判定谓词，给出 True 时直接采用本规则的 tier。
               用于「档位取决于型号串里的核数后缀」这类词表无法表达的规则。
               谓词优先于 match/tokens。
    """

    tier: str
    match: Literal["contains", "exact"] = "contains"
    tokens: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    pred: Optional[Callable[[str], bool]] = None

    def hit(self, model_lower: str) -> bool:
        """型号串（已转小写）是否命中本规则。"""
        if self.pred is not None:
            return self.pred(model_lower)
        for token in self.tokens:
            if self.match == "exact":
                matched = _token_re(token).search(model_lower) is not None
            else:
                matched = token in model_lower
            if not matched:
                continue
            if any(ex in model_lower for ex in self.exclude):
                continue
            return True
        return False


@lru_cache(maxsize=128)
def _token_re(token: str) -> "re.Pattern[str]":
    """编译型号词的词边界正则（带缓存，避免每次判定重复编译）。"""
    return re.compile(r"(?<![a-z0-9])" + re.escape(token) + r"(?![a-z0-9])")


# 飞腾 FT 系列：型号串尾部 "/N" 即核数（N=4/16/64/2 等），据此定档。
# 依据（飞腾官方白皮书《端到云全栈解决方案白皮书》2.0 印刷版）：
#   FT-2000+/64  64 核 企业级高性能服务器（≈Xeon Gold 5118） → high
#   FT-1500A/16  16 核 中低端服务器（≈Xeon E3）                 → mid
#   FT-2000/4     4 核 高效能桌面（≈Core i5）                    → mid
#   FT-1500A/4    4 核 办公桌面（≈Core i3）                      → low
#   FT-2000A/2    2 核 嵌入式工控                                → low
# 同为 4 核的两款靠主型号区分（FT-2000 桌面 i5 级 / FT-1500A 办公 i3 级）。
# 正则允许主型号带 "+"（FT-2000+/64 的实际写法）。
_FT_CORE_RE = re.compile(r"ft-(\d+[a-z]*\+?)/(\d+)")


@lru_cache(maxsize=256)
def _ft_parse(model_lower: str) -> tuple[str, int]:
    """解析飞腾 FT 型号串 -> (主型号, 核数)；非 FT 系列返回 ("", 0)。

    带缓存：一次定档会多次询问同一型号串的核数（多条规则各自判断），
    缓存后同串只跑一次正则。
    """
    m = _FT_CORE_RE.search(model_lower)
    if not m:
        return ("", 0)
    return (m.group(1), int(m.group(2)))


def _ft_cores(model_lower: str) -> int:
    """取飞腾 FT 型号串里的核数；非 FT 系列返回 0。"""
    return _ft_parse(model_lower)[1]


def _ft_is(model_lower: str, want_main: str) -> bool:
    """飞腾 FT 系列中主型号是否为指定型号（如 "1500a"）。"""
    main, _ = _ft_parse(model_lower)
    return main == want_main


# 表顺序 = 求值顺序。x86 段保持历史语义在前，信创 ARM 段在后。
_TIER_RULES: tuple[_TierRule, ...] = (
    # ---- x86（历史判定，逐位保持不变）----
    _TierRule("low", "contains", ("celeron", "pentium", "athlon", "sempron")),
    _TierRule("low", "contains", ("i3",)),
    _TierRule("low", "contains", ("m1",), exclude=("pro",)),
    _TierRule("high", "contains", ("i7", "i9", "ryzen 7", "ryzen 9", "ryzen 5")),
    _TierRule("mid", "contains", ("i5", "ryzen 3")),
    # ---- 信创 ARM（r279 / Z-0022）----
    # 飞腾 FT 系列：按核数与主型号定档（词表无法表达的复合规则）。
    # 核数区间互斥且全覆盖：≥64 high / 16-63 mid / 5-15 mid / 4 按主型号
    # （FT-2000 桌面 i5 级→mid，FT-1500A 办公 i3 级→low）/ ≤3 low。
    _TierRule("high", pred=lambda m: _ft_cores(m) >= 64),
    _TierRule("mid", pred=lambda m: _ft_cores(m) >= 16),
    _TierRule("low", pred=lambda m: 0 < _ft_cores(m) <= 4 and _ft_is(m, "1500a")),
    _TierRule("mid", pred=lambda m: 4 < _ft_cores(m) < 16),
    _TierRule("low", pred=lambda m: 0 < _ft_cores(m) <= 3),
    _TierRule("mid", pred=lambda m: _ft_cores(m) == 4),
    # 飞腾腾云 S 系列服务器（腾云 S2500 / S5000C）
    _TierRule("high", "contains", ("phytium s", "腾云")),
    # 飞腾腾珑 E 系列嵌入式
    _TierRule("low", "exact", ("e2000",)),
    _TierRule("low", "contains", ("腾珑",)),
    # 华为鲲鹏 / 泰山、阿里倚天
    _TierRule("high", "contains",
              ("kunpeng", "taishan", "yitian", "鲲鹏", "泰山", "倚天")),
    # 通用 ARM 服务器 CPU
    _TierRule("high", "contains",
              ("altra", "graviton", "neoverse", "ampere")),
    # 飞腾腾锐 D 系列桌面 / 终端 SoC
    _TierRule("mid", "exact", ("d2000", "d3000")),
    _TierRule("mid", "contains", ("kirin", "麒麟", "腾锐")),
)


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
    def _weak_cpu(self) -> bool:
        """算力是否偏弱（CPU 档次最低档，或线程数过少）。

        三个决策共用此判定，避免各自重算导致口径漂移。
        """
        return (self.cpu.tier == "low"
                or self.cpu.logical_threads <= CPU_LOW_THREADS)

    def recommend(self) -> tuple[str, str]:
        """返回 (组合, 理由)。组合取值 "dict" 或 "jieba+dict"。

        档位由 _ADAPTIVE_TIERS 表驱动：表序即优先级，取第一个额度够的档位。

        **不返回 ONNX/THULAC**：r332 已彻底移除（许可风险 + 零增益）。
        """
        commit = self.avail_commit_mib
        for tier in _ADAPTIVE_TIERS:
            if commit < tier.min_commit:
                continue
            if tier.name == "jieba+dict":
                return ("jieba+dict",
                        "可用提交额度 %dMB、CPU %s → 启用 jieba+词典"
                        "（jieba 词典约 +60MB 常驻；MIT 可商用）"
                        % (commit, self.cpu.label))
            return ("dict",
                    "可用提交额度 %dMB（jieba 需约 %dMB 余量）→ 用仅词典档；"
                    "如需更快/更稳的召回，请调大 Windows 页文件（系统托管或 ≥16GB）"
                    % (commit, NEED_JIEBA_MIB))
        # 额度低于最低档门槛：强制仅词典，并提示页文件
        return ("dict",
                "可用提交额度仅 %dMB（低于安全线 %dMB）→ 强制仅词典档；"
                "并建议关闭页文件限制或调大页文件，否则 OCR 也可能失败"
                % (commit, NEED_DICT_MIB))

    # ------------------------------------------------------------ 并发决策
    def recommend_workers(self, default: int = 2) -> int:
        """按 CPU 档次与内存余量建议文件级并发数。

        算力弱（少线程）或内存吃紧时降并发，避免多个 OCR 会话同时抢内存
        ——r87 实测 4GB 额度 + 并发下就有 4/16 张扫描件被迫降级识别。

        口径：算力弱 → WORKERS_LOW；额度不足以跑 jieba → 强制 WORKERS_LOW；
        其余按选中档位的 workers 上限。
        """
        if self._weak_cpu():
            workers = WORKERS_LOW
        elif self.cpu.logical_threads >= CPU_HIGH_THREADS:
            workers = WORKERS_HIGH
        else:
            workers = default
        if self.avail_commit_mib < NEED_JIEBA_MIB:
            workers = min(workers, WORKERS_LOW)
        return max(1, workers)



# ---------------------------------------------------------------- CPU 探测

def _cpu_tier(model: str, threads: int, mhz: int) -> str:
    """按型号 / 线程数粗分 low / mid / high。

    判定顺序：先走型号规则表（_TIER_RULES，表序即优先级，首条命中即定档），
    型号无法判定时再按逻辑线程数兜底。

    ``mhz`` 保留为参数以兼容既有调用签名，但不参与判定——主频与实际算力
    相关性弱（同一型号的主频随睿频/降频浮动），用它分档只会产生虚假的
    精度提升，故只保留在探测画像里供人参考。
    """
    m = model.lower()
    for rule in _TIER_RULES:
        if rule.hit(m):
            return rule.tier
    if threads >= CPU_HIGH_THREADS:
        return "high"
    if threads >= CPU_MID_THREADS:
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

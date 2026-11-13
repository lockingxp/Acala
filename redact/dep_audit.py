"""r128/r143/r144：随包 PDFium 安全基线运行时自检；r167 增补 pypdf 版本下限自检（纯只读、零联网、零新依赖）。

背景
----
r123 发现随包 ``pypdfium2 5.14.0`` 捆绑的 PDFium（内嵌 chromium/8076）命中
若干已公开 CVE，而 pip-audit / OSV 因公告未与 PyPI 包绑定至今仍报 clean。
本模块把「当前这台机器到底跑的是哪个 PDFium build、对每个已知 CVE 是否已含
修复」变成用户可见的事实，避免后续轮次再靠人工翻上游议题判断。

r143 双 CVE 基线 + r144 更正（实测随包 version.json = 156/8076/pdfium-binaries）：
* ``CVE-2026-110155``（AGG 光栅化器堆溢出，CVSS 8.8）修复**首现 chromium/8100**
  （PDFium 157.0.8100.0，修复提交 58e11305；据 PyPA #401 与上游 #487 维护者确认）。
  r143 误将基线从正确值 8100 改为 8059，导致对 8076（<8100）**误报「已含修复」**
  （false negative，静默隐藏真实漏洞）；r144 修正回 8100，如实暴露缺口。
* ``CVE-2026-118345``（PDFium Use-after-free，CWE-416，CVSS 8.8）修复首现
  chromium/**8078.73**（非 prior 误记的 OpenJPEG / 8125；NVD、GHSA-j9vf-mqj6-cvh8、
  INCIBE 多源一致）；随包 8076 早于 8078.73，**真实受影响**，r143 起已检测并如实暴露。
* r144 补正披露：pypdfium2 **5.15.0(2026-11-06)/5.15.1(2026-11-07) 已发布，5.15.1 实测
  内嵌 PDFium build 8149（≥8100 且 ≥8078.73），两个 CVE 均已修复**（此前误记捆绑号 8138，
  以随包 version.json 的 build 字段 8149 为准）；r143 称「PyPI 最新即 5.14.0 无修复」已过时。
  冻结 dist 仍停留 5.14.0/8076，需重建（升级到 5.15.2，5.15.1 已上游撤回）才能关闭。

* ``CVE-2026-113022``（PDFium 内存损坏，CWE-119/CWE-863，CVSS 8.8
  ``AV:N/AC:L/PR:N/UI:R/S:U/C:H/I:H/A:H``）修复首现 chromium/**8078.47**
  （Chrome 156.0.8078.47）；**已在 r148 后卫生轮经 NVD 直连核实**
  （``nvd.nist.gov/vuln/detail/CVE-2026-113022``，GHSA-hjj4-c52h-9746，
  发布 2026-10-20），现**已纳入下方运行时 ``CVE_BASELINES``**（基线 8078.47）。
  运行副本 8149 > 8078.47，已含修复；此前因仅二手来源（Aelira）引用而暂挂，核实后补入。

* r148 后卫生轮复查 PyPA advisory-database **#401**（提案 issue，非合并 GHSA）：
  提交者自述「无法开 PR，故以 issue 形式提交」，仅覆盖 CVE-2026-110155 单条，
  仍为开放提案状态；pip-audit/OSV 至今不会报 pypdfium2。本项目运行副本已 5.15.2(8149)，
  纵使该提案合并也无影响。复查中另发现**新发 CVE-2026-121113**（GHSA-fgw3-2p4p-p68m，
  PDFium 堆溢出 CWE-122，CVSS 8.8，2026-11-03 发布，修复首现 chromium/**8103.38**），
  已纳入下方运行时基线（基线 8103.38）；运行副本 8149 > 8103.38，已含修复。

硬口径
------
* 只读本地 ``pypdfium2_raw/version.json``，不联网、不下载、不写文件；
* 任何异常（缺包、缺文件、非法 JSON、字段类型错误）都回退 ``unknown``，
  绝不抛出、绝不阻断主链路；
* 只报告版本号与 build 号，绝不携带任何案卷原文；
* 不进 ``pipeline._dispatch`` 热路径，只在关于页展示时调用一次。
* r180 新增 origin 校验：读取 ``version.json`` 的 ``origin`` 字段，按已知合法
  PDFium 源构建标记（pdfium / sourcebuild / chromium / toolchained / pdfium-binaries）
  做启发式来源确认，结果进 ``PdfiumStatus.provenance`` / ``provenance_ok``，仅诊断提示、
  不阻断主链路、不据此改变 CVE 判定。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

# 已知 CVE 的修复首现 build 号。build >= fix_first_build 视为已含该修复。
# 这是针对各自 CVE 的单一基线，不代表对其它漏洞或恶意输入的免疫。
@dataclass(frozen=True)
class CveBaseline:
    """单个 CVE 的修复基线与处置提示（纯本地措辞，不联网）。"""

    cve_id: str
    # 基线可为小数（如 8078.47 表示 Chrome 156.0.8078.47 的 PDFium 修复点），
    # 故用 float 以容纳精确修复版本；build（int）与 float 比较在 Python 中天然成立。
    fix_first_build: float
    hint: str


# 顺序无关；遍历求和判断「是否全部已含」。
CVE_BASELINES = (
    CveBaseline(
        "CVE-2026-110155", 8100,
        "随包 8076 早于 8100 未含修复（AGG 光栅化器堆溢出，CVSS 8.8）；"
        "升级 pypdfium2 ≥5.15.2(实测内嵌 8149，5.15.1 已上游撤回) 或离线升级包可关闭",
    ),
    CveBaseline(
        "CVE-2026-118345", 8078.73,
        "随包 8076 早于 8078.73 未含修复（PDFium UAF，CWE-416，CVSS 8.8）；"
        "升级 pypdfium2 ≥5.15.2(实测内嵌 8149，5.15.1 已上游撤回) 或离线升级包可关闭；"
        "本工具沙箱内渲染、不加载远程内容，处理外部交换来的 PDF 前保持警惕",
    ),
    CveBaseline(
        "CVE-2026-113022", 8078.47,
        "随包 8076 早于 8078.47 未含修复（PDFium 内存损坏，CVSS 8.8，"
        "CWE-119/CWE-863）；NVD 已核实（GHSA-hjj4-c52h-9746，Chrome 156.0.8078.47 修复）；"
        "升级 pypdfium2 ≥5.15.2(实测内嵌 8149，5.15.1 已上游撤回) 或离线升级包可关闭",
    ),
    CveBaseline(
        "CVE-2026-121113", 8103.38,
        "随包 ≤8103.37 未含修复（PDFium 堆溢出 CWE-122，CVSS 8.8，"
        "GHSA-fgw3-2p4p-p68m，Chrome 157.0.8103.38 修复）；"
        "升级 pypdfium2 ≥5.15.2(实测内嵌 8149，5.15.1 已上游撤回) 或离线升级包可关闭",
    ),
)

# 向后兼容别名（旧外部引用 / 测试可能用到，指向首个 CVE 的基线）。
CVE_ID = CVE_BASELINES[0].cve_id
CVE_FIX_FIRST_BUILD = CVE_BASELINES[0].fix_first_build
OFFLINE_UPGRADE_HINT = "pypdfium2 ≥5.15.2（实测内嵌 8149，含 110155+118345+113022+121113 修复；5.15.1 已上游撤回）离线升级包"

# 已知合法的 PDFium 源构建 origin 标记（启发式，非安全硬闸门）。
# 真实随包 version.json 的 origin 字段形如 "sourcebuild-toolchained"；
# 官方 pypdfium2 wheel 历史上为 "pdfium-binaries"。只要 origin 含下列任一子串，
# 即认为来自合法 PDFium 源构建；空 / None / 无匹配则来源存疑（仅诊断提示，不阻断主链路）。
_KNOWN_ORIGIN_TOKENS = ("pdfium", "sourcebuild", "chromium", "toolchained", "pdfium-binaries")


def _origin_ok(origin) -> bool:
    """version.json 的 origin 字段是否指向合法 PDFium 源构建（启发式）。"""
    if not origin:
        return False
    low = str(origin).lower()
    return any(tok in low for tok in _KNOWN_ORIGIN_TOKENS)


# ============================================================================
# pypdf 版本下限自检（r167 新增；r168 修正 CVE 口径）
# ----------------------------------------------------------------------------
# pypdf 与 pypdfium2 不同：它不走 PDFium build 号，而是用 PyPI 版本号。
# 安全下限取 6.21.0：本工具解析外部交换来的不可信 PDF，pypdf 历史 DoS 类 CVE
# 集中在 6.14.0~6.21.0 之间修复，截至 2026-11-12 核实到的集群（编号均取自
# 红帽 / NVD / GHSA 官方公告，非内部追踪号）：
#   CVE-2026-59937  (恶意交叉引用流，过度处理时间 DoS，修于 6.14.0)
#   CVE-2026-71870  (超大 /ToUnicode CMap 内存耗尽 DoS，修于 6.15.0)
#   CVE-2026-102997 (FlateDecode 慢解压长时间 DoS，修于 6.18.1)
#   CVE-2026-103000 (恶意 page labels 内存耗尽 DoS，修于 6.19.0)
#   CVE-2026-113793 (循环 outline 树无限循环 DoS，CWE-835，修于 6.20.1)
#   CVE-2026-113791 (内容流大内存 DoS，修于 6.21.0)
# 6.21.4 为 6.x 系列最新，已含上述全部修复；下限取 6.21.0 即覆盖全部已知 SEC 项。
# 不纳入 7.0.0：移除短过滤器名（/A85 等）为破坏性变更，会在不可信 PDF 上抛
# DeprecationError 并丢弃文件，且破坏「默认产物逐字节不变」红线，故冻结在 6.x。
# 硬口径同 PDFium：只读 importlib.metadata，不联网、不写文件、异常回退 unknown。
# ============================================================================
PYPDF_MIN_VERSION = (6, 21, 0)
PYPDF_MIN_VERSION_STR = "6.21.0"


@dataclass(frozen=True)
class PypdfStatus:
    """已安装 pypdf 的版本下限自检；``note`` 可直接展示给用户。"""

    available: bool
    version: str
    meets_floor: bool
    note: str

    @staticmethod
    def _parse(v: str) -> tuple:
        parts: list = []
        for seg in v.split("."):
            num = ""
            for ch in seg:
                if ch.isdigit():
                    num += ch
                else:
                    break
            parts.append(int(num) if num else 0)
        while len(parts) < 3:
            parts.append(0)
        return tuple(parts[:3])

    @property
    def has_safe_floor(self) -> bool:
        return self.meets_floor


def read_pypdf_status() -> PypdfStatus:
    """从已安装的 pypdf 推导版本并比对安全下限。异常一律回退 unknown。"""
    try:
        import importlib.metadata as _m
        ver = _m.version("pypdf")
    except Exception as exc:
        return PypdfStatus(
            False, "",
            False,
            f"pypdf 未安装或版本不可读（{type(exc).__name__}），无法判断安全下限",
        )
    vt = PypdfStatus._parse(ver)
    ok = vt >= PYPDF_MIN_VERSION
    if ok:
        note = (f"pypdf {ver}，已达安全下限 ≥{PYPDF_MIN_VERSION_STR}"
                "（已含 6.14.0~6.21.0 间全部已知 SEC 修复）")
    else:
        note = (f"pypdf {ver} 低于安全下限 ≥{PYPDF_MIN_VERSION_STR}，"
                "存在已知 DoS 类 CVE，须升级")
    return PypdfStatus(True, ver, ok, note)


def read_dependency_status() -> dict:
    """聚合所有依赖安全自检，供关于页 / CLI 单次调用。"""
    return {"pdfium": read_pdfium_status(), "pypdf": read_pypdf_status()}


@dataclass(frozen=True)
class PdfiumStatus:
    """随包 PDFium 的只读状态；``note`` 可直接展示给用户。"""

    available: bool
    build: Optional[int]
    version: str
    note: str
    # 逐 CVE 状态：(cve_id, fixed: bool, fix_first_build: int)，便于关于页分条展示。
    cve_status: tuple = ()
    # 来源校验（origin 校验，r180 新增）：version.json 的 origin 字段原始值 +
    # 是否命中已知合法 PDFium 源构建标记。仅诊断提示，不阻断主链路。
    provenance: str = ""
    provenance_ok: bool = False

    @property
    def has_all_cve_fixes(self) -> bool:
        return self.build is not None and all(
            self.build >= b.fix_first_build for b in CVE_BASELINES
        )

    @property
    def has_cve_fix(self) -> bool:
        # 向后兼容旧语义：随包 build 是否不低于「全部」已知 CVE 基线。
        # 8076 早于 110155(8100) 且早于 118345(8078.73) → 两者均受影响，
        # 本属性为 False（如实暴露缺口，r144 消除 r143 的误报「已含」）。
        return self.has_all_cve_fixes


def _build_cve_status(build: int) -> tuple:
    return tuple(
        (b.cve_id, build >= b.fix_first_build, b.fix_first_build)
        for b in CVE_BASELINES
    )


def _note_for(build: int, version: str, origin: str) -> str:
    # 坐标系澄清：CVE 基线均为 PDFium build 号（chromium 坐标系），
    # 与 pypdfium2 版本号（如 5.15.2）属两套坐标系，不可直接比较；
    # 本机随包 version.json 的 build 字段即在此坐标系内逐 CVE 比对。
    head = (f"随包 PDFium {version}（build={build}，来源 {origin}）："
            "CVE 基线采用 PDFium build 号（chromium 坐标系），"
            "与 pypdfium2 版本号属两套坐标系、不直接比较")
    parts: list[str] = []
    vulnerable: list[CveBaseline] = []
    for b in CVE_BASELINES:
        if build >= b.fix_first_build:
            parts.append(f"已含 {b.cve_id} 修复（≥{b.fix_first_build}）")
        else:
            vulnerable.append(b)
            parts.append(f"⚠ 早于 {b.fix_first_build}，未含 {b.cve_id} 修复")
    body = "；".join(parts)
    tail = ("；" + "；".join(b.hint for b in vulnerable)) if vulnerable else ""
    prov = "来源校验通过" if _origin_ok(origin) else "⚠ 来源存疑（version.json origin 非预期 PDFium 源构建）"
    return f"{head}；{body}{tail}；{prov}"


def status_from_version_json(path: Path) -> PdfiumStatus:
    """解析 ``version.json``；失败一律返回 unknown，不抛异常。

    ``path`` 显式暴露是为了让测试可以喂临时文件，不必动真实安装包。
    """
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("version.json 顶层不是对象")
        build = int(data["build"])
        major = int(data.get("major", 0))
        minor = int(data.get("minor", 0))
        patch = int(data.get("patch", 0))
        origin = str(data.get("origin") or "unknown")
        version = f"{major}.{minor}.{build}.{patch}"
    except (OSError, KeyError, TypeError, ValueError) as exc:
        return PdfiumStatus(
            False, None, "",
            f"随包 PDFium 版本不可读（{type(exc).__name__}），无法判断安全基线",
            (),
        )

    return PdfiumStatus(
        True, build, version,
        _note_for(build, version, origin),
        _build_cve_status(build),
        origin, _origin_ok(origin),
    )


def read_pdfium_status(version_json: Optional[Path] = None) -> PdfiumStatus:
    """从已安装的 pypdfium2 推导 ``version.json`` 并返回状态。

    ``version_json`` 仅供测试注入；生产路径不传，永远只读本机安装目录。
    """
    if version_json is not None:
        return status_from_version_json(version_json)
    try:
        import pypdfium2
    except ImportError as exc:
        return PdfiumStatus(
            False, None, "",
            f"pypdfium2 未安装（{type(exc).__name__}），无法判断安全基线",
            (),
        )
    raw = (Path(pypdfium2.__file__).resolve().parent.parent
           / "pypdfium2_raw" / "version.json")
    return status_from_version_json(raw)

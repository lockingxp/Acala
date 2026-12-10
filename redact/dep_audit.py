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
# pypdf 版本下限自检（r167 新增；r168 修正 CVE 口径；J761 收紧到 6.21.4）
# ----------------------------------------------------------------------------
# pypdf 与 pypdfium2 不同：它不走 PDFium build 号，而是用 PyPI 版本号。
# 安全下限取 6.21.4（J761 从 r259 的 6.21.3 上调）：本工具解析外部交换来的
# 不可信 PDF，pypdf 历史 DoS 类 CVE 集中在 6.14.0~6.21.4 之间修复（编号均取
# 自红帽 / NVD / GHSA 官方公告，非内部追踪号）：
#   CVE-2026-59937  (恶意交叉引用流，过度处理时间 DoS，修于 6.14.0)
#   CVE-2026-71870  (超大 /ToUnicode CMap 内存耗尽 DoS，修于 6.15.0)
#   CVE-2026-102997 (FlateDecode 慢解压长时间 DoS，修于 6.18.1)
#   CVE-2026-103000 (恶意 page labels 内存耗尽 DoS，修于 6.19.0)
#   CVE-2026-113793 (循环 outline 树无限循环 DoS，CWE-835，修于 6.20.1)
#   CVE-2026-113791 (内容流大内存 DoS，修于 6.21.0)
#   CVE-2026-115572 (重复引用缺失对象导致反复全文件恢复，修于 6.21.2)
#   CVE-2026-119203 (标准交叉引用表 trailer 搜索无限循环 DoS，CWE-835，
#                    修于 6.21.4；GHSA-5849-834g-hvw5——r258/r259 审计时
#                    与已收录的 119206~119209 同族相邻号被遗漏，J761 补入)
#   GHSA-mfr5-77xh-9j7h (克隆/复制 DictionaryObject 无限循环 DoS，
#                    修于 6.21.4；J761 搜索轮发现，同属 r258 清单遗漏)
#   CVE-2026-119206 (page label 检索资源耗尽 DoS，修于 6.21.3)
#   CVE-2026-119207 (strict 模式异常字典内存放大，修于 6.21.3)
#   CVE-2026-119208 (加密 PDF 错误 /Count 页计数资源耗尽，修于 6.21.3)
#   CVE-2026-119209 (交叉引用流解析大内存 DoS，修于 6.21.3)
# r258 情报发现 11 月新公告 4 个 CVE（119206~119209）修于 6.21.3，旧下限 6.21.0
# 会对 6.21.0~6.21.2 误报安全。J761 搜索轮（2026-12-09）发现 r258 清单漏掉
# 同族相邻号 CVE-2026-119203（修于 6.21.4），旧下限 6.21.3 会对 6.21.3 本身
# 误报安全——本机环境曾实际运行 6.21.3（WorkBuddy 捆绑 Python 自带），已升级
# 6.21.4 并同步收紧下限声明，杜绝再次假阴性。
# 6.21.4 为 6.x 系列最新，已含上述全部修复。
# 不纳入 7.0.0：移除短过滤器名（/A85 等）为破坏性变更，会在不可信 PDF 上抛
# DeprecationError 并丢弃文件，且破坏「默认产物逐字节不变」红线，故冻结在 6.x。
# 硬口径同 PDFium：只读 importlib.metadata，不联网、不写文件、异常回退 unknown。
# ============================================================================
PYPDF_MIN_VERSION = (6, 21, 4)
PYPDF_MIN_VERSION_STR = "6.21.4"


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
                "（已含 6.14.0~6.21.4 间全部已知 SEC 修复）")
    else:
        note = (f"pypdf {ver} 低于安全下限 ≥{PYPDF_MIN_VERSION_STR}，"
                "存在已知 DoS 类 CVE，须升级")
    return PypdfStatus(True, ver, ok, note)


# ============================================================================
# ONNX / onnxruntime 生态 CVE 判定基线（r235 新增）
# ----------------------------------------------------------------------------
# 与 PDFium/pypdf 的「版本基线比对」不同：本产品完全离线（远程攻击向量
# AV:N 不成立），且 NER/OCR 只加载随包分发、哈希校验的**自带受信模型**
# （cluener_onnx 与 PP-OCRv3），从不解析用户上传的第三方 ONNX 模型。
# 下列已知 CVE 的触发前提无一例外都是「处理不可信/恶意构造的模型文件」
# 或 onnxruntime 的 Node.js 打包路径依赖（deepmerge / brace-expansion，
# Python 发行线不含）。故这里记录的是**产品侧判定「不受影响」+理由**，
# 而非升级基线——盲目升级 onnxruntime 需重建整个离线分卷并重跑 NER/OCR
# 回归（r145 式大工程），与实际威胁不匹配。
#
# 判定重新评估的触发条件（任一成立即需重审）：
# 1) 产品新增「加载用户提供的模型文件」能力；
# 2) onnxruntime 被用于解析非随包分发的模型；
# 3) 案件场景引入不可信文档内嵌的 ONNX 载荷。
# ============================================================================
@dataclass(frozen=True)
class OnnxCveNote:
    """ONNX 生态单条 CVE 的产品侧判定记录（纯本地措辞，不联网）。"""

    cve_id: str
    severity: str        # 公告评级（来源：NVD / GHSA / 发行版公告）
    trigger: str         # 触发前提
    product_verdict: str  # 本产品判定理由


ONNX_CVE_NOTES = (
    OnnxCveNote(
        "CVE-2026-0994", "medium",
        "onnxruntime DoS 类缺陷，需处理不可信输入",
        "本产品离线运行且只加载自带受信模型，触发前提不成立",
    ),
    OnnxCveNote(
        "CVE-2026-44512", "medium",
        "onnx version_converter 空指针解引用（onnx < 1.22.0），需转换恶意模型",
        "本产品不做版本转换、不加载外部模型，触发前提不成立",
    ),
    OnnxCveNote(
        "CVE-2026-14647", "medium",
        "onnx convPoolShapeInference_opset19 越界读，需解析恶意模型图",
        "本产品只推理自带模型，不解析外部模型图，触发前提不成立",
    ),
    OnnxCveNote(
        "CVE-2026-115922", "medium (CVSS 6.2)",
        "onnx 2/4-bit unpack 无界内存分配（onnx < 1.22.0），需加载恶意量化模型",
        "本产品模型随包分发且经哈希校验，触发前提不成立",
    ),
    OnnxCveNote(
        "CVE-2026-93753", "high",
        "onnxruntime 的 JS 依赖 deepmerge 原型污染，需合并不可信对象",
        "该 JS 依赖仅在 onnxruntime 的 Node.js 打包路径，Python 发行线不含",
    ),
    OnnxCveNote(
        "CVE-2026-102276", "high",
        "onnxruntime 的 JS 依赖 brace-expansion 栈耗尽 DoS，需解析恶意 brace 模式",
        "该 JS 依赖仅在 onnxruntime 的 Node.js 打包路径，Python 发行线不含",
    ),
)


@dataclass(frozen=True)
class OnnxStatus:
    """已安装 onnxruntime 的只读状态与 ONNX 生态 CVE 判定。"""

    available: bool
    version: str
    note: str
    # 逐 CVE 判定：(cve_id, verdict_text)，便于关于页分条展示。
    cve_status: tuple = ()

    @property
    def not_affected(self) -> bool:
        """所有已登记 CVE 按本产品威胁模型均判定不受影响。"""
        return self.available and bool(self.cve_status)


def _onnx_note(version: str, available: bool) -> str:
    if not available:
        # r347：原文案「中文 NER / OCR 可选组件缺失」已过时且误导——r332 已移除
        # ONNX 中文 NER（现为词典+jieba），OCR 用随包 onnxruntime+rapidocr；
        # 打包环境 importlib.metadata 常读不到内置依赖的元数据，并非组件缺失。
        return ("onnxruntime 版本元数据不可读（打包环境常见，非组件缺失）："
                "ONNX 中文 NER 已于 r332 移除，OCR 使用随包受信组件；"
                "按本产品威胁模型不存在 ONNX 攻击面")
    head = (f"onnxruntime {version}（随包受信模型，完全离线）："
            "ONNX 生态已知 CVE 按本产品威胁模型均判定不受影响")
    parts = [f"{n.cve_id}（{n.severity}）{n.product_verdict}" for n in ONNX_CVE_NOTES]
    return head + "；" + "；".join(parts)


def read_onnx_status() -> OnnxStatus:
    """读取已安装 onnxruntime 版本并给出 ONNX 生态 CVE 判定。异常一律回退。

    只读 importlib.metadata，不联网、不写文件、加载模型，与 dep_audit
    其余部分一致。
    """
    try:
        import importlib.metadata as _m
        ver = _m.version("onnxruntime")
    except Exception:
        # r347：不再拼接异常类型误导为「未安装」——PyInstaller 打包环境读不到
        # 内置依赖元数据是常态，OCR 随包组件仍在。统一走 _onnx_note 的准确措辞。
        return OnnxStatus(False, "", _onnx_note("", False), ())
    return OnnxStatus(
        True, ver, _onnx_note(ver, True),
        tuple((n.cve_id, n.product_verdict) for n in ONNX_CVE_NOTES),
    )


def read_dependency_status() -> dict:
    """聚合所有依赖安全自检，供关于页 / CLI 单次调用。"""
    return {
        "pdfium": read_pdfium_status(),
        "pypdf": read_pypdf_status(),
        "onnx": read_onnx_status(),
    }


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

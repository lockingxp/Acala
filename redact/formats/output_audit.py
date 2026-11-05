"""r97：产物残留自检（只读，零联网、零新增模型）。

设计前提
--------
r95 修好了「OFD 原文原样写回却显示替换 0 处」的静默失败，但整条链路仍
缺最后一道防线：**产物写盘之后，没有任何环节重新抽取文本、证明原文确实
不在了**。r96 搜索轮核实的行业共识（NSA / Adobe / 法院电子归档指引的二手
转述）也指向同一件事：黑框覆盖不等于删除内容流，必须用复制粘贴 /
Ctrl+F / 文本抽取去验证成品文件本身。

本模块只做只读校验，不改产物、不改 spans、不改 MappingStore：

  * 从产物重新抽取文本（PDF 走 pypdf；docx/xlsx/OFD 走 zip + XML；txt 直读）；
  * 与本批 MappingStore 里已经登记并归一化过的「原文键」比对；
  * 命中只返回**数量**，绝不把原文片段写进报告、日志或任何文件。

刻意不做的三件事（都是设计决定，不是遗漏）：

  1. 不对图片 / 扫描页做文本自检 —— 它们本来就是像素级涂黑，没有文本层；
  2. 不在 ``overlay`` 模式判定残留 —— 该模式底层文本按设计保留，判失败
     等于把已知行为当 bug；
  3. 不因自检结果把文件标记为失败 —— 产物仍按既有流程交付；高置信残留
     以醒目告警呈现，短键 / 结构词造成的低置信疑似单列计数，既不制造
     默认噪音，也不静默吞掉，16/16 的既有基线不变。
"""
from __future__ import annotations

import zipfile
from dataclasses import dataclass

from lxml import etree

from ..textnorm import normalize_for_key

# 只有能无损抽到文本层的格式才做文本自检；word_ole(.doc)/image 无文本层。
SUPPORTED_KINDS = frozenset({"word_zip", "sheet", "pdf", "ofd", "text"})

# 单字键（如姓氏）在正文里合法出现的概率太高，比对只会制造误报。
_MIN_KEY_LEN = 2
# 短键（地址片段、结构词）在正文里可能合法复现；长键（证件号、完整
# 地址）一旦复现基本就是真残留。只有「长键」或「对应假名并未出现在同一
# 产物」才升级为醒目告警，其余记为低置信疑似，避免默认每批都弹告警。
_HIGH_CONFIDENCE_KEY_LEN = 8


class OutputAuditError(RuntimeError):
    """产物文本抽取失败——自检边界必须写进报告，绝不静默算「通过」。"""


@dataclass(frozen=True)
class AuditResult:
    """一次自检的结论。

    status ∈ pass / residual / suspect / skipped / error / no_text_layer；
    residual = 高置信（醒目告警），suspect = 低置信疑似（只计数）。
    """

    status: str
    hits: int = 0
    note: str = ""


def _read_pdf(path: str) -> str:
    """抽取 PDF 文本层（pypdf 已是工程既有依赖，不新增依赖）。"""
    from pypdf import PdfReader

    try:
        reader = PdfReader(path)
        return "\n".join(page.extract_text() or "" for page in reader.pages)
    except Exception as exc:
        # 第三方解析器可能抛 PdfReadError / FileNotDecryptedError / ValueError
        # 等多种类型；统一转成**可见**的自检失败，不吞掉、不假装通过。
        raise OutputAuditError(f"PDF 解析失败：{type(exc).__name__}") from exc


def _read_zip_xml(path: str) -> str:
    """抽取 OOXML / OFD 容器内所有 XML 部件的文本节点（含 docProps 元数据）。

    元数据也一起查：作者、标题、修订记录里残留原文同样是泄漏。
    """
    parts: list[str] = []
    try:
        with zipfile.ZipFile(path) as zf:
            for name in zf.namelist():
                if not name.lower().endswith((".xml", ".rels")):
                    continue
                data = zf.read(name)
                try:
                    root = etree.fromstring(data)
                except etree.XMLSyntaxError as exc:
                    raise OutputAuditError(
                        f"XML 部件解析失败：{type(exc).__name__}") from exc
                parts.append("".join(root.itertext()))
    except (OSError, zipfile.BadZipFile, RuntimeError) as exc:
        if isinstance(exc, OutputAuditError):
            raise
        raise OutputAuditError(f"容器解析失败：{type(exc).__name__}") from exc
    return "\n".join(parts)


def _read_text(path: str) -> str:
    """读取纯文本产物，兼容 UTF-8 / GB18030，最后兜底忽略非法字节。"""
    with open(path, "rb") as fh:
        raw = fh.read()
    for enc in ("utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="ignore")


def extract_output_text(path: str, kind: str) -> str:
    """按格式抽取产物文本；不支持的格式直接抛 OutputAuditError。"""
    if kind == "pdf":
        return _read_pdf(path)
    if kind in ("word_zip", "sheet", "ofd"):
        return _read_zip_xml(path)
    if kind == "text":
        return _read_text(path)
    raise OutputAuditError(f"不支持自检的格式：{kind}")


def original_keys(mapping) -> tuple[str, ...]:
    """取出本批已登记并归一化过的原文键（长键优先，去重）。

    MappingStore.entries 的键是 (实体类型, 归一化原文)，归一化口径与
    ``normalize_for_key`` 完全一致，所以产物文本整体归一化后可直接子串比对。
    r92 的 ``surname`` 策略不写 MappingStore，此时返回空元组 → 自检明确
    记为「无可比对原文键」，绝不假装通过。
    """
    entries = getattr(mapping, "entries", {})
    keys = {
        key for (_etype, key) in entries
        if isinstance(key, str) and len(key) >= _MIN_KEY_LEN
    }
    return tuple(sorted(keys, key=len, reverse=True))


def audit_output(dst: str, kind: str, mapping, cfg) -> AuditResult:
    """对一个已写盘的产物做残留自检；任何失败都返回可见的 error/skipped。"""
    if not getattr(cfg, "verify_output", True):
        return AuditResult("skipped", 0, "已按设置关闭产物自检")
    if kind not in SUPPORTED_KINDS:
        return AuditResult("skipped", 0, "该格式无文本层，自检不适用")
    mode = (getattr(cfg, "pdf_mode", "clean") or "clean").lower()
    if kind == "pdf" and mode == "overlay":
        return AuditResult("skipped", 0, "覆盖层模式底层文本按设计保留，自检不判定")

    keys = original_keys(mapping)
    if not keys:
        return AuditResult(
            "skipped", 0,
            "本批无可比对的原文键（该策略不写映射表或尚无替换）")

    try:
        text = extract_output_text(dst, kind)
    except OutputAuditError as exc:
        return AuditResult("error", 0, f"产物文本抽取失败：{exc}")
    except (OSError, ValueError, RuntimeError) as exc:
        return AuditResult("error", 0, f"产物文本抽取失败：{type(exc).__name__}")

    if not text.strip():
        return AuditResult(
            "no_text_layer", 0,
            "产物未抽取到文本层（可能已光栅化），自检无法判定")

    folded = normalize_for_key(text)
    hits = [key for key in keys if key in folded]
    if not hits:
        return AuditResult("pass", 0, "未发现已替换原文残留")

    # 假名同在 = 该文件确实发生过该实体的替换，短键复现更可能是结构词
    # 保留 / 归一化拼接 / 同址另一处写法；长键或假名不在则优先当真残留。
    entries = getattr(mapping, "entries", {})
    pseudos = {
        key: normalize_for_key(value)
        for (_etype, key), value in entries.items()
        if isinstance(key, str) and isinstance(value, str) and value
    }
    high = [key for key in hits
            if len(key) >= _HIGH_CONFIDENCE_KEY_LEN
            or not pseudos.get(key) or pseudos[key] not in folded]
    if high:
        # 只回数量与固定文案：原文片段绝不进入报告 / 日志 / 映射表。
        return AuditResult("residual", len(high),
                           f"疑似残留 {len(high)} 处（仅计数，不记录原文）")
    return AuditResult(
        "suspect", len(hits),
        f"低置信疑似 {len(hits)} 处（短键 / 结构词可能误报，仅计数）")

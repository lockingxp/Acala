"""r156：PDF 取证级结构残留自检（只读，零联网、零新增依赖）。

设计前提
--------
r155 搜索轮核实：本工具现有 ``verify_output`` 只做「写盘后抽文本层比对」，
未覆盖结构级残留——Document Info / XMP 元数据、隐藏注释文本层（/Annots）、
嵌入对象（/EmbeddedFile）、增量更新（xref 多段追加，旧对象里的原文仍可被
恢复）。国际最佳实践（Adobe Sanitize / pdfid / ExifTool）把这类取证级残留
验证当作脱敏有效性的硬门槛。

本模块只做只读扫描，不改产物、不改 spans、不改 MappingStore。它与
``output_audit`` 的文本层比对（两者互补，都用 pypdf 只读打开）并列挂在
pipeline 写盘后的自检环节：

  * 检查 Document Info 里可能泄漏原文人名的字段（/Title /Author /Subject
    /Keywords，工具自填的 /Producer /Creator 不计）；
  * 检查 XMP 元数据是否存在（原始字节扫描 ``<x:xmpmeta`` / ``adobe:ns:meta/``
    / ``<?xpacket``，连 pypdf 解析失败的损坏 XMP 也能抓到）；
  * 检查每一页 /Annots 是否带文本（/FreeText /Text 等，隐藏注释层可在视觉
    黑块之外留存原文）；
  * 检查根 /Names /EmbeddedFiles 是否嵌入对象（附带原始字节 ``/EmbeddedFile``
    令牌兜底）；
  * 读取原始字节，统计 ``%%EOF`` 段数判定增量更新痕迹（旧修订里的原文对象
    可能仍可恢复）。

只返回计数与布尔标志、以及不含任何原文的人读摘要；绝不把任何原文内容写进
返回值 / 报告 / 日志。所有检测项都不改动文件，故默认链路产物逐字节不变、
e2e digest（仅哈希非 .txt 产物）不受影响。

API 真相（已在 pypdf 6.21.4 实测，非凭记忆）：
  * ``reader.metadata`` → DocumentInformation；``.get("/Title")`` 可读；
  * ``reader.xmp_metadata`` 解析失败时返回 None，故改用原始字节扫描更稳；
  * ``page.annotations`` 无注释时为 ``None``（必须判空，不能 len）；
  * ``reader.attachments`` → LazyDict，无嵌入文件时为 None / 空；
  * 增量更新 = 原始字节中 ``%%EOF`` 出现次数 >= 2。
"""
from __future__ import annotations

from dataclasses import dataclass

# 可能泄漏「人工录入原文」的 Document Info 字段；/Producer /Creator 属工具自填，
# 不计入，避免对正常产物制造噪音。
_LEAK_PRONE_INFO_FIELDS = ("/Title", "/Author", "/Subject", "/Keywords")

# 携带文本的注释子类型（隐藏注释文本层）。
_TEXT_ANNOT_SUBTYPES = frozenset({"/FreeText", "/Text", "/Stamp", "/Comment"})


@dataclass(frozen=True)
class ResidualScanResult:
    """一次 PDF 结构残留扫描的结论（只读，零原文内容）。"""

    status: str = "clean"            # clean | warn | error | skipped
    info_fields: tuple = ()          # 非空的可能泄漏 Info 字段名（去斜杠）
    xmp_present: bool = False
    annotation_count: int = 0
    embedded_file_count: int = 0
    incremental_sections: int = 0    # %%EOF 段数（>=2 表示增量更新）
    note: str = ""

    @property
    def has_residual(self) -> bool:
        """是否检出任何结构级残留（error 也视为需关注）。"""
        return bool(self.info_fields) or self.xmp_present \
            or self.annotation_count > 0 or self.embedded_file_count > 0 \
            or self.incremental_sections >= 2 or self.status == "error"

    def summary(self) -> str:
        """不含任何原文的人读摘要，用于报告 / 备注。"""
        if self.status == "skipped":
            return f"结构残留自检：skipped（{self.note or '关闭'}）"
        if self.status == "error":
            return f"结构残留自检：error（{self.note or '解析失败'}）"
        if not self.has_residual:
            return "结构残留自检：clean（无元数据/注释/嵌入文件/增量更新）"
        parts: list[str] = []
        if self.info_fields:
            parts.append("元数据:" + ",".join(self.info_fields))
        if self.xmp_present:
            parts.append("XMP")
        if self.annotation_count:
            parts.append(f"注释{self.annotation_count}处")
        if self.embedded_file_count:
            parts.append(f"嵌入文件{self.embedded_file_count}")
        if self.incremental_sections >= 2:
            parts.append(f"增量更新{self.incremental_sections}段")
        return "结构残留自检：warn（" + "；".join(parts) + "）"


def _leak_prone_info_fields(metadata) -> tuple:
    """取 Document Info 中非空的可能泄漏字段名（去斜杠，便于人读）。"""
    if metadata is None:
        return ()
    fields: list[str] = []
    for field in _LEAK_PRONE_INFO_FIELDS:
        try:
            value = metadata.get(field)
        except Exception:
            continue
        if value is None:
            continue
        if str(value).strip():
            fields.append(field[1:])  # 去前导斜杠
    return tuple(fields)


def _raw_has_xmp(raw: bytes) -> bool:
    """原始字节扫描 XMP 标记；比 reader.xmp_metadata 更稳（含解析失败场景）。"""
    return (b"<x:xmpmeta" in raw) or (b"adobe:ns:meta/" in raw) \
        or (b"<?xpacket" in raw)


def _count_text_annotations(reader) -> int:
    """统计带文本的注释（隐藏注释文本层）。page.annotations 为 None 时跳过。"""
    count = 0
    try:
        for page in reader.pages:
            annots = page.annotations
            if not annots:
                continue
            for annot in annots:
                try:
                    subtype = annot.get("/Subtype")
                    contents = annot.get("/Contents")
                except Exception:
                    continue
                if contents is not None and str(contents).strip():
                    count += 1
                elif subtype in _TEXT_ANNOT_SUBTYPES:
                    # 无显式文本但属文本型注释，仍记为潜在隐藏层（保守）。
                    count += 1
    except Exception:
        pass
    return count


def _count_embedded_files(reader, raw: bytes) -> int:
    """统计嵌入文件：优先 reader.attachments，原始令牌兜底。"""
    try:
        att = reader.attachments
        if att:
            return max(len(att), 1)
    except Exception:
        pass
    # 兜底：原始字节确实存在嵌入文件令牌（name tree 之外的情况）。
    return 1 if b"/EmbeddedFile" in raw else 0


def _count_incremental_updates(raw: bytes) -> int:
    """统计 %%EOF 段数；>=2 表示文件经历过增量更新（旧对象可能仍可恢复）。"""
    return raw.count(b"%%EOF")


def scan_pdf_residual(path: str, cfg=None) -> ResidualScanResult:
    """对写盘后的 PDF 产物做结构级残留只读扫描。

    cfg 仅用于尊重 ``verify_output`` 总开关与 overlay 模式（与文本层自检
    同口径）——overlay 模式底层文本按设计保留，其元数据/注释保留同属已知
    行为，不在此判失败。
    """
    if cfg is not None:
        if not getattr(cfg, "verify_output", True):
            return ResidualScanResult("skipped", note="已按设置关闭产物自检")
        if getattr(cfg, "pdf_mode", "clean") == "overlay":
            return ResidualScanResult("skipped", note="覆盖层模式结构保留，自检不判定")

    from pypdf import PdfReader

    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except (OSError, ValueError) as exc:
        return ResidualScanResult("error", note=f"读取失败：{type(exc).__name__}")

    xmp_present = _raw_has_xmp(raw)
    incremental = _count_incremental_updates(raw)

    try:
        with PdfReader(path) as reader:
            info_fields = _leak_prone_info_fields(reader.metadata)
            annotation_count = _count_text_annotations(reader)
            embedded_file_count = _count_embedded_files(reader, raw)
    except Exception as exc:
        # 解析失败的 PDF 不假装干净：明确标 error，交给上游写进报告。
        return ResidualScanResult(
            "error", xmp_present=xmp_present,
            incremental_sections=incremental,
            note=f"PDF 结构解析失败：{type(exc).__name__}")

    result = ResidualScanResult(
        status="clean",
        info_fields=info_fields,
        xmp_present=xmp_present,
        annotation_count=annotation_count,
        embedded_file_count=embedded_file_count,
        incremental_sections=incremental,
    )
    # 检出任一结构残留即升级为 warn（error 已在上方短路）；不改动文件，
    # 仅是「取证层面存在可进一步核查的结构」的提示，不阻断交付。
    if result.has_residual:
        result = ResidualScanResult(
            status="warn",
            info_fields=info_fields,
            xmp_present=xmp_present,
            annotation_count=annotation_count,
            embedded_file_count=embedded_file_count,
            incremental_sections=incremental,
        )
    return result

"""各文档格式的脱敏处理器。"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Dict, List

from ..config import (
    IMAGE_EXT,
    OFD_EXT,
    OOXML_SHEET_EXT,
    OOXML_WORD_EXT,
    OLE_EXT,
    PDF_EXT,
    RTF_EXT,
    TEXT_EXT,
)


@dataclass
class FileResult:
    """单个文件的处理结果。"""

    source: str
    output: str = ""
    ok: bool = False
    skipped: bool = False
    replaced: int = 0
    pages: int = 0
    notes: List[str] = field(default_factory=list)
    # r97：产物残留自检（全部写盘完成后回填，_dispatch 热路径不碰）。
    audit_status: str = ""
    audit_hits: int = 0
    audit_note: str = ""
    # r156：PDF 取证级结构残留自检摘要（不含原文），只计数与固定标识。
    audit_structural: str = ""


class CancelledByUser(Exception):
    """用户取消（r111）：长任务（PDF 逐页）在检查点抛出，_dispatch 捕获后
    将该文件标记为「已取消（未产出）」。dst 不会写盘（无半成品）。"""


def classify(path: str) -> str:
    """判断文件类型：word_zip / word_ole / sheet / pdf / image / text / ofd / unknown"""
    ext = os.path.splitext(path)[1].lower()

    # r89：OFD 是 ZIP 容器，必须**先于** ZIP 嗅探判定，否则会被当成 docx
    if ext in OFD_EXT:
        return "ofd"
    if ext in OLE_EXT or ext in OOXML_WORD_EXT or ext in PDF_EXT or ext in IMAGE_EXT:
        # .doc/.wps 可能是 OLE2，也可能是新版 WPS 的 OOXML；靠文件头判断
        if ext in OLE_EXT:
            return _sniff_ole_or_zip(path)
        if ext in OOXML_WORD_EXT:
            return "word_zip"
        return "pdf" if ext in PDF_EXT else "image"
    if ext in OOXML_SHEET_EXT:
        return "sheet"
    if ext in RTF_EXT:
        return "rtf"
    if ext in TEXT_EXT:
        return "text"
    return "unknown"


def _sniff_ole_or_zip(path: str) -> str:
    """读前 8 字节判断：OLE2(D0CF11E0) 还是 ZIP(PK)"""
    try:
        with open(path, "rb") as fh:
            head = fh.read(8)
    except Exception:
        return "unknown"
    if head[:4] == b"\xd0\xcf\x11\xe0":
        return "word_ole"
    if head[:2] == b"PK":
        return "word_zip"
    return "unknown"

"""各文档格式的脱敏处理器。"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import List

from ..config import (
    CSV_EXT,
    EML_EXT,
    HTML_EXT,
    IMAGE_EXT,
    MSG_EXT,
    OFD_EXT,
    OOXML_PRES_EXT,
    OOXML_SHEET_EXT,
    OOXML_WORD_EXT,
    OLE_EXT,
    OPENDOCUMENT_EXT,
    PDF_EXT,
    RTF_EXT,
    SQLITE_EXT,
    SVG_EXT,
    TEXT_EXT,
    XML_EXT,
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
    """判断文件类型：word_zip / word_ole / sheet / pdf / image / text / ofd /
    presentation / opendocument / html / eml / svg / xml / unknown"""
    ext = os.path.splitext(path)[1].lower()

    # r89：OFD 是 ZIP 容器，必须**先于** ZIP 嗅探判定，否则会被当成 docx
    if ext in OFD_EXT:
        return "ofd"
    # r176：PPTX 是 OOXML ZIP 容器（演示文稿），扩展名已唯一确定，直接归类，
    # 不必嗅探（与 .docx 同处理念，避免落入 unknown 被整份跳过）。
    if ext in OOXML_PRES_EXT:
        return "presentation"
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
    if ext in CSV_EXT:
        return "csv"
    if ext in SQLITE_EXT:
        return "sqlite"
    # r176 格式扩展：以下纯扩展名即可唯一确定（ZIP 容器或纯文本/纯 XML），
    # 无需嗅探，直接归类避免落入 unknown 被整份跳过。
    if ext in OPENDOCUMENT_EXT:
        return "opendocument"
    if ext in HTML_EXT:
        return "html"
    if ext in EML_EXT:
        return "eml"
    # r355（Z-0048）：MSG（Outlook OLE 邮件）—— 必须先于 OLE 嗅探判定，
    # 否则 .msg 会被当普通 OLE2 文档走 _sniff_ole_or_zip。
    if ext in MSG_EXT:
        return "msg"
    if ext in SVG_EXT:
        return "svg"
    if ext in XML_EXT:
        return "xml"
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


# r177：显式导出全部处理器。
#
# 必要性（实机崩溃 #366 复现）：目录版 exe 的 app/redact 由 main._AppPackageFinder
# 从磁盘加载，pipeline._dispatch 用 `from .formats import pptx_handler` 按「属性查找」
# 取子模块。源码态 Python 会在属性缺失时回退到「导入子模块」所以工作正常；但分发目录
# 一旦漏同步某个 handler 文件（r176 的 pptx_handler 就曾漏打），属性查找 + 子模块回退
# 双双失败 → ImportError → 顶层 import 崩溃 → 整批零产出。
#
# 在 __init__ 末尾把各 handler 显式绑定为包属性，使 `from .formats import X` 永远走
# 属性查找成功，彻底消除「漏同步即崩溃」的隐患；同时让本包对外契约明确。
# 各 handler 仅依赖 _common / config / image_handler / ooxml_text，不反向 import
# 本 __init__ 顶层名，故此处导入无循环依赖。
from . import (
    csv_handler,
    docx_handler,
    eml_handler,
    html_handler,
    image_handler,
    odf_handler,
    ofd_handler,
    ole_handler,
    pdf_handler,
    pptx_handler,
    rtf_handler,
    txt_handler,
    xlsx_handler,
    xml_handler,
)
# r682：handler 自身的依赖在打包环境缺失时（如 stdlib sqlite3 扩展未随 exe
# 分发）优雅降级——跳过该 handler 绑定而非让整包 import 崩溃；pipeline 侧
# 按属性查找缺失时走「格式不支持」降级路径，缺依赖的格式单文件失败可见。
for _mod_name in ("sqlite_handler",):
    try:
        from . import _mod_name as _mod
        globals()[_mod_name] = _mod
    except ImportError as _exc:
        import sys
        print("zh [formats] %s 不可用（%s）：sqlite 格式本次跳过" % (_mod_name, _exc),
              file=sys.stderr)

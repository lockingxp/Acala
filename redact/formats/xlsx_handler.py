"""
xlsx / xlsm 脱敏。

不用 openpyxl 读写整表（那样会丢图表、条件格式、透视缓存），
而是**直接改写包内 XML**：
  * xl/sharedStrings.xml —— 共享字符串（绝大多数单元格文本在这里）
  * xl/worksheets/sheet*.xml —— 内联字符串 <is><t> 与公式 <f>
其余部件（样式、图表、图片、透视表）原样搬运，格式零损失。
"""

from __future__ import annotations

import os
import zipfile
from typing import Callable

from ..config import RedactConfig
from .ooxml_text import process_xml

S = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_T = "{%s}t" % S
_SI = "{%s}si" % S
_IS = "{%s}is" % S
_F = "{%s}f" % S

_META_LOCAL = {"creator", "lastModifiedBy"}


def redact_xlsx(src: str, dst: str, engine, mapping, cfg: RedactConfig,
                log: Callable[[str], None] | None = None) -> int:
    """返回替换总数。"""
    os.makedirs(os.path.dirname(os.path.abspath(dst)) or ".", exist_ok=True)
    total = 0

    with zipfile.ZipFile(src, "r") as zin:
        names = zin.namelist()
        with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
            for name in names:
                info = zin.getinfo(name)
                data = zin.read(name)
                low = name.lower()

                if low.endswith(".xml"):
                    if low.startswith("xl/sharedstrings"):
                        data, count = process_xml(data, (_T,), (_SI,), engine, mapping)
                        total += count
                    elif low.startswith("xl/worksheets/") or low.startswith("xl/chartsheets/"):
                        data, count = _process_sheet(data, engine, mapping)
                        total += count
                    elif "docprops" in low and cfg.clean_metadata:
                        data = _clean_docprops(data)

                zout.writestr(info, data)
    return total


def _process_sheet(data: bytes, engine, mapping) -> tuple:
    """处理工作表：内联字符串块 + 公式文本 + 字符串型缓存值。"""
    from lxml import etree

    try:
        parser = etree.XMLParser(remove_blank_text=False, remove_comments=False)
        root = etree.fromstring(data, parser)
    except Exception:
        return data, 0

    count = 0

    # 1) 内联字符串 <is>...</is> 里的所有 <t>
    from .ooxml_text import collect_blocks, redact_blocks

    blocks = collect_blocks(root, (_T,), (_IS,))
    count += redact_blocks(blocks, engine, mapping)

    # 2) 公式 <f> 与字符串型缓存值 <v t="str">
    for tag in (_F, "{%s}v" % S):
        for el in root.iter(tag):
            text = el.text
            if not text or not text.strip():
                continue
            if tag.endswith("}v") and el.get("t") != "str":
                continue
            new_text, n = redact_plain_text(text, engine, mapping)
            if n:
                el.text = new_text
                count += n

    if not count:
        return data, 0
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True), count


def redact_plain_text(text: str, engine, mapping) -> tuple:
    """对一段纯文本跑识别并替换，返回 (新文本, 替换数)。"""
    from ..textnorm import FoldedText

    folded = FoldedText(text)
    spans = engine.find(folded, mapping)
    if not spans:
        return text, 0
    chars = list(text)
    from ..engine import apply_spans_to_chars

    n = apply_spans_to_chars(folded, spans, chars)
    return "".join(chars), n


def _clean_docprops(data: bytes) -> bytes:
    from lxml import etree

    try:
        parser = etree.XMLParser(remove_blank_text=False, remove_comments=False)
        root = etree.fromstring(data, parser)
    except Exception:
        return data

    changed = False
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        local = el.tag.rsplit("}", 1)[-1]
        if local in _META_LOCAL and el.text:
            el.text = ""
            changed = True
    if not changed:
        return data
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)

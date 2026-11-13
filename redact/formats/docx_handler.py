"""
docx / wps(OOXML) 脱敏。

覆盖：正文段落、表格（含嵌套表格）、**文本框**、页眉页脚、脚注尾注、批注、
      修订残留文本（w:delText）、域代码（w:instrText）。
做法：整个包里凡是含 w:t 的 XML 部件都过一遍，按「段落」分块、跨 run 拼接后识别。
因为替换串等长，字体/加粗/颜色/表格边框全部原样保留。
"""

from __future__ import annotations

import io
import os
import shutil
import zipfile
from typing import Callable, List

from PIL import Image
from ..config import RedactConfig
from . import image_handler
from .ooxml_text import process_xml

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_T = "{%s}t" % W
_DEL = "{%s}delText" % W
_INSTR = "{%s}instrText" % W
_P = "{%s}p" % W

# r175：OMML 公式文本。公式（m:oMath）内嵌在 w:p 里，其文本节点 m:t 走
# 与 w:t 完全相同的「块内拼接 -> 折叠识别 -> 等长替换 -> 按原长切回」路径；
# collect_blocks 会把 m:t 挂到最近的 w:p 块（或 orphan 桶），无需新增块标签。
M = "http://schemas.openxmlformats.org/officeDocument/2006/math"
_MT = "{%s}t" % M

TEXT_TAGS = (_T, _DEL, _INSTR, _MT)
BLOCK_TAGS = (_P,)

# 需要清空的文档属性标签（本地名）
_META_LOCAL = {
    "creator", "lastModifiedBy", "author", "Company", "Manager",
    "company", "lastAuthor", "modifier",
}


def redact_docx(src: str, dst: str, engine, mapping, cfg: RedactConfig,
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

                # r170：内嵌图片脱敏。docx 的图片全在 word/media/*，是独立的
                # 位图/照片，正好复用独立图片的 OCR 涂黑核心。等长约束不适用
                # （图片是独立二进制），但 docx 包结构不变（仅替换媒体部件字节），
                # 版式与文档其余部分不受影响。skip_images 时整类跳过。
                if (low.startswith("word/media/")
                        and not low.endswith(".xml")
                        and not getattr(cfg, "skip_images", False)):
                    try:
                        im = Image.open(io.BytesIO(data))
                        orig_fmt = (im.format or "PNG").upper()
                        obj, hits, im_notes, _ = image_handler._redact_image_obj(
                            im, engine, mapping, cfg, log, embedded=True)
                        if obj is not None:
                            buf = io.BytesIO()
                            if orig_fmt in ("JPEG", "JPG"):
                                obj.save(buf, format=orig_fmt, quality=95)
                            else:
                                obj.save(buf, format=orig_fmt)
                            data = buf.getvalue()
                            total += hits
                            if hits and log:
                                log(f"图片脱敏：{name} 命中 {hits} 处已像素级涂黑")
                        elif im_notes and log:
                            log(f"图片脱敏：{name} {im_notes[0]}")
                    except Exception as exc:
                        if log:
                            log(f"图片脱敏跳过 {name}：{type(exc).__name__}: {exc}")
                    zout.writestr(info, data)
                    continue

                if low.endswith(".xml") and _looks_like_wordprocessingml(data):
                    new_data, count = process_xml(data, TEXT_TAGS, BLOCK_TAGS, engine, mapping)
                    data = new_data
                    total += count
                elif low.endswith(".xml") and cfg.clean_metadata and "docprops" in low:
                    data = _clean_docprops(data)
                elif low.endswith((".xml", ".rels")) and cfg.clean_metadata:
                    data = _strip_comments_persons(data)

                zout.writestr(info, data)
    return total


def _looks_like_wordprocessingml(data: bytes) -> bool:
    """快速判断该 XML 是否含 wordprocessingml / OMML 文本节点（避免解析无关部件）。

    收口：标准 `<w:t>`、无命名空间变体 `<t>`、`<w:t `（属性前）；
    r175 增补 OMML 公式 `<m:t` / `<m:oMath`（公式所在的 document.xml 通常也含
    `<w:t`，但独立公式部件或仅含公式的页眉页脚也可能只有 `<m:t`，须一并识别）。"""
    return (b"<w:t" in data[:20000] or b"<w:t" in data[-20000:]
            or b"<w:t " in data
            or b"<t>" in data[:20000] or b"<t>" in data[-20000:]
            or b"<m:t" in data or b"<m:oMath" in data)


def _clean_docprops(data: bytes) -> bytes:
    """清空 docProps 里的作者/公司等隐私属性。"""
    from lxml import etree as _etree

    try:
        parser = _etree.XMLParser(remove_blank_text=False, remove_comments=False)
        root = _etree.fromstring(data, parser)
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
    return _etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _strip_comments_persons(data: bytes) -> bytes:
    """去掉 commentsExtended 里的作者 initials/person id 等（尽力而为）。"""
    if b"personId" not in data:
        return data
    from lxml import etree as _etree

    try:
        parser = _etree.XMLParser(remove_blank_text=False, remove_comments=False)
        root = _etree.fromstring(data, parser)
    except Exception:
        return data

    changed = False
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        for attr in list(el.attrib.keys()):
            local = attr.rsplit("}", 1)[-1]
            if local in ("personId", "initials", "userId", "providerId"):
                del el.attrib[attr]
                changed = True
    if not changed:
        return data
    return _etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def is_docx_zip(path: str) -> bool:
    """判断是不是 OOXML 的 zip 包（新版 .wps 也是）。"""
    try:
        with open(path, "rb") as fh:
            head = fh.read(4)
    except Exception:
        return False
    if head[:2] != b"PK":
        return False
    try:
        with zipfile.ZipFile(path) as zf:
            names = zf.namelist()
    except Exception:
        return False
    return any(n.startswith("word/") for n in names) or any(
        n.startswith("xl/") for n in names
    )


def list_text_parts(path: str) -> List[str]:
    """列出包内含 w:t 的部件名（诊断用）。"""
    out = []
    try:
        with zipfile.ZipFile(path) as zf:
            for name in zf.namelist():
                if name.lower().endswith(".xml"):
                    data = zf.read(name)
                    if b"<w:t" in data:
                        out.append(name)
    except Exception:
        pass
    return out

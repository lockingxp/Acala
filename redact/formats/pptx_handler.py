"""
pptx 脱敏（r176 格式扩展，价值最高）。

PPTX 与 docx/xlsx 同为 OOXML ZIP 容器，可直接复用既有成熟组件：
  * 文本层：``ppt/slides/*.xml``、``ppt/slideLayouts/*.xml``、``ppt/slideMasters/*.xml``、
    ``ppt/notesSlides/*.xml``（以及含 ``<a:t>`` 的图表部件）里的 DrawingML 文本节点
    ``<a:t>``，复用 ``ooxml_text.process_xml`` 做「块内拼接 -> 折叠识别 -> 等长替换」，
    字体/颜色/版式原样保留（字符数不变）。
  * 图片层：``ppt/media/*`` 内嵌位图/照片，复用 ``image_handler._redact_image_obj``
    像素级涂黑（等长约束不适用，仅替换媒体部件字节，包结构不变）。
  * 文档属性：``docProps/core.xml`` 的 creator/lastModifiedBy 等，按 ``cfg.clean_metadata`` 清空。

做法与 docx_handler 完全同构：整包遍历，文本部件过 process_xml，媒体部件过 image_handler，
属性部件按 clean_metadata 清理，其余部件原样回写。不引入任何新第三方依赖。
"""

from __future__ import annotations

import io
import zipfile
from ._common import ensure_dest_dir, local_name
from typing import Callable, List

from PIL import Image
from ..config import RedactConfig
from . import image_handler
from .ooxml_text import process_xml

DRAWINGML = "http://schemas.openxmlformats.org/drawingml/2006/main"
_A_T = "{%s}t" % DRAWINGML
_A_P = "{%s}p" % DRAWINGML

# 文本节点 <a:t>（DrawingML 文本），块边界用 <a:p>（段落/文本框）。
TEXT_TAGS = (_A_T,)
BLOCK_TAGS = (_A_P,)

# 需要清空的文档属性标签（本地名）
_META_LOCAL = {
    "creator", "lastModifiedBy", "author", "Company", "Manager",
    "company", "lastAuthor", "modifier",
}


def redact_pptx(src: str, dst: str, engine, mapping, cfg: RedactConfig,
                log: Callable[[str], None] | None = None) -> int:
    """返回替换总数。"""
    ensure_dest_dir(dst)

    total = 0
    with zipfile.ZipFile(src, "r") as zin:
        names = zin.namelist()
        with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
            for name in names:
                info = zin.getinfo(name)
                data = zin.read(name)
                low = name.lower()

                # r170/r176：内嵌图片脱敏。pptx 的图片全在 ppt/media/*，是独立的
                # 位图/照片，正好复用独立图片的 OCR 涂黑核心。等长约束不适用
                # （图片是独立二进制），但 pptx 包结构不变（仅替换媒体部件字节），
                # 版式与演示文稿其余部分不受影响。skip_images 时整类跳过。
                if (low.startswith("ppt/media/")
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

                if low.endswith(".xml") and _looks_like_presentationml(data):
                    new_data, count = process_xml(
                        data, TEXT_TAGS, BLOCK_TAGS, engine, mapping)
                    data = new_data
                    total += count
                elif low.endswith(".xml") and cfg.clean_metadata and "docprops" in low:
                    data = _clean_docprops(data)

                zout.writestr(info, data)
    return total


def _looks_like_presentationml(data: bytes) -> bool:
    """快速判断该 XML 是否含 DrawingML 文本节点（避免解析无关部件）。

    PPTX 文本统一用 ``<a:t>``；少数老式/无命名空间变体可能用裸 ``<t>``，
    一并识别（与 docx 的 ``<w:t>`` / 裸 ``<t>`` 启发式对齐）。"""
    return (b"<a:t" in data or b"<a:t " in data
            or b"<t>" in data[:20000] or b"<t>" in data[-20000:])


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
        local = local_name(el.tag)
        if local in _META_LOCAL and el.text:
            el.text = ""
            changed = True

    if not changed:
        return data
    return _etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)

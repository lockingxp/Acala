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
from ._common import (clean_custom_props, clean_docprops, ensure_dest_dir,
                      ensure_safe_part_name, strip_attached_template,
                      strip_identity_attrs, strip_local_relationships)
from typing import Callable

from PIL import Image
from ..config import RedactConfig
from . import image_handler
from .ooxml_text import process_xml
from .xml_text import redact_mixed_bytes

_CV = "{http://schemas.openxmlformats.org/drawingml/2006/chart}v"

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
    # J-0284：标题/主题/描述常含案卷名与当事人名，一并清空。
    "title", "subject", "description",
    # J899：模板路径可含内网服务器名/用户目录/人员组名（J-0302，与 docx
    # J-0298 同型推广）。
    "Template",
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
                # R881（R-0305）：部件名穿越校验——恶意 `../` 名不得进产物。
                ensure_safe_part_name(name)
                info = zin.getinfo(name)
                data = zin.read(name)
                low = name.lower()

                # J-0284：首页缩略图是原文档首页渲染的视觉信息，产物不保留。
                if low.startswith("docprops/thumbnail"):
                    continue

                # r170/r176：内嵌图片脱敏。pptx 的图片全在 ppt/media/*，是独立的
                # 位图/照片，正好复用独立图片的 OCR 涂黑核心。等长约束不适用
                # （图片是独立二进制），但 pptx 包结构不变（仅替换媒体部件字节），
                # 版式与演示文稿其余部分不受影响。r441 用户口径——skip_images
                # 只管独立图片文件，文档内嵌图片一律脱敏（见 docx_handler 注）。
                if (low.startswith("ppt/media/")
                        and not low.endswith(".xml")):
                    orig_fmt = "PNG"
                    try:
                        im = Image.open(io.BytesIO(data))
                        orig_fmt = (im.format or "PNG").upper()
                        obj, hits, im_notes, _ = image_handler._redact_image_obj(
                            im, engine, mapping, cfg, log, embedded=True,
                            fail_closed_on_no_ocr=True)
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
                        # r357 fail-closed：原始图片字节绝不进产物。
                        data = image_handler.fail_closed_image_bytes(
                            data, orig_fmt, log, name=name)
                    zout.writestr(info, data)
                    continue

                if low.endswith(".xml") and _looks_like_presentationml(data):
                    new_data, count = process_xml(
                        data, TEXT_TAGS, BLOCK_TAGS, engine, mapping)
                    data = new_data
                    total += count
                elif low.startswith("ppt/charts/"):
                    # R889：图表缓存独立 PII 副本（J-0043 同型），c:v
                    # 缓存值与正文同口径脱敏（探针实证）。
                    new_data, count = process_xml(data, (_CV,), (),
                                                  engine, mapping)
                    data = new_data
                    total += count
                elif low.startswith("ppt/customxml/"):
                    # R888：customXml 数据岛任意 XML 两面不沾（探针实证
                    # PII 穿透），全文本节点扫描脱敏（结构保留）。
                    new_data, count = redact_mixed_bytes(data, engine, mapping)
                    data = new_data
                    total += count
                elif low.endswith(".xml") and cfg.clean_metadata and "docprops" in low:
                    data = _clean_docprops(data)
                    # R882：custom.xml 的 <property name=..><vt:lpwstr>值
                    # </vt:lpwstr> 结构，clean_docprops 不覆盖——员工号/
                    # 案号等身份值残留（探针实证），清空值文本。
                    data = clean_custom_props(data)
                # R882：.rels 的 attachedTemplate 外链含本机用户名与模板
                # 路径（docx 专属类型，此处统一防线），整条关系移除。
                elif low.endswith(".rels") and cfg.clean_metadata:
                    data = strip_attached_template(data)
                    # R887：超链接 Target 指向本机路径（file:///、盘符、
                    # UNC）含用户名与目录结构（探针实证残留），删 Target。
                    data = strip_local_relationships(data)

                # J895：批注作者面按专属部件后置剥离（name/dt 是通用
                # local 名，作用域必须限本部件，否则误伤其他部件）。
                if cfg.clean_metadata and low.endswith(".xml"):
                    if low.startswith("ppt/commentauthors"):
                        # 作者表 name/initials/userId（id/lastIdx 数值键保留）
                        data = strip_identity_attrs(
                            data, ("name", "initials", "userId"))
                    elif low.startswith("ppt/comments/"):
                        # 批注体 dt 时间属性（authorId/idx 数值键保留；
                        # 批注文本已走上方 presentationml a:t 分支）
                        data = strip_identity_attrs(data, ("dt",))

                zout.writestr(info, data)
    return total


def _looks_like_presentationml(data: bytes) -> bool:
    """快速判断该 XML 是否含 DrawingML 文本节点（避免解析无关部件）。

    PPTX 文本统一用 ``<a:t>``；少数老式/无命名空间变体可能用裸 ``<t>``，
    一并识别（与 docx 的 ``<w:t>`` / 裸 ``<t>`` 启发式对齐）。"""
    return (b"<a:t" in data or b"<a:t " in data
            or b"<t>" in data[:20000] or b"<t>" in data[-20000:])


def _clean_docprops(data: bytes) -> bytes:
    """清空 docProps 里的作者/公司等隐私属性（r248 转调 _common 共用实现）。"""
    return clean_docprops(data, _META_LOCAL)

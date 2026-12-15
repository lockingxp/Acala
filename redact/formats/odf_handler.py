"""
OpenDocument（ODT 文本 / ODS 表格 / ODP 演示）脱敏（r176 格式扩展）。

ODF 是 ZIP 容器（与 docx / ofd 同构）：
  * 文本层：content.xml / styles.xml 的 ``<text:p>`` / ``<text:h>`` 等节点，文本
    跨 ``<text:span>`` 边界并用 ``.tail`` 衔接 -> 复用 xml_text.redact_mixed
    （混合内容核心）；
  * 图片层：Pictures/* 内嵌位图，复用 image_handler._redact_image_obj 像素涂黑；
  * 文档属性：meta.xml 的 dc:creator / meta:initial-creator 等，按 cfg.clean_metadata
    清空；J907 补齐 OOXML 口径（title/subject/description/keyword 文本面 +
    meta:template xlink:href 模板路径属性面）。
  * 修订身份：content.xml 的 office:change-info（编辑者/修订时间）——J907。
  * 缩略图：Thumbnails/thumbnail.* 首页渲染视觉信息，产物不保留——J907
    （与 OOXML J-0284 同口径），manifest 声明同步移除。

整包遍历，文本 / 图片 / 属性部件分别处理，其余部件原样回写；包结构不变，版式不跳。
零新增第三方依赖（仅 zipfile + lxml + PIL，均为项目既有依赖）。
"""

from __future__ import annotations

import io
import re
import zipfile
from typing import Callable, Set

from PIL import Image
from ..config import RedactConfig
from . import image_handler
from ._common import ensure_dest_dir, ensure_safe_part_name, local_name
from .xml_text import redact_mixed_bytes

# ODF 文本块边界：段落 / 标题（单元格内 <text:p> 会作为独立块被递归处理，
# 故不必把 table:table-cell 也列入，避免跨单元格拼接）。
ODF_BLOCK_TAGS: Set[str] = {"p", "h"}
# 不需要脱敏文本的 ODF 子树（修订注释等保留结构，避免误伤）。
ODF_SKIP_TAGS: Set[str] = set()

# 需清空的文档属性本地名（meta.xml）。作者类 PII 是脱敏重点。
ODF_META_LOCAL = {"creator", "initial-creator", "author", "company",
                  "title", "subject", "description", "keyword",
                  "user-defined"}

# J907：meta:template 的模板路径/显示名属性。xlink:href 可含内网服务器名/
# 用户目录/人员组名（J899 docProps/app.xml Template 同型面，属性承载），
# 删除属性、保留空元素（与 OOXML 清文本保结构口径等效）。
_TEMPLATE_ATTR_LOCALS = {"href", "title"}

# J907/J911：修订与批注身份面。office:change-info（修订）与
# office:annotation（批注）同构——作者在 dc:creator 子元素文本、时间在
# dc:date/meta:date 子元素文本（J879 docx w:author/w:date 同型面）。
# 作用域限子树，防误伤正文同名元素；批注正文 text:p 仍走混合内容管线。
_IDENTITY_SUBTREE_LOCALS = {"change-info", "annotation"}
_IDENTITY_TEXT_LOCALS = {"creator", "author", "initial-creator", "date"}

# R885：meta 命名空间（meta:name 属性的 namespace URI）。
_META_NS = "urn:oasis:names:tc:opendocument:xmlns:meta:1.0"


def redact_odf(src: str, dst: str, engine, mapping, cfg: RedactConfig,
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

                # J907：首页缩略图（Thumbnails/thumbnail.*）是原文档首页的
                # 渲染视觉信息，脱敏正文不改变它——产物不保留该部件
                # （与 OOXML J-0284 docProps/thumbnail 同口径）。
                if low.startswith("thumbnails/thumbnail"):
                    continue

                # J907：manifest 同步移除缩略图声明（ODF 规范要求 manifest
                # 与包内容一致，避免悬空 file-entry）。
                if low == "meta-inf/manifest.xml":
                    data = _clean_manifest(data)

                # 内嵌图片：Pictures/ 下的位图。r441 用户口径——skip_images
                # 只管独立图片文件，文档内嵌图片一律脱敏（见 docx_handler 注）。
                if (low.startswith("pictures/")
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

                if low.endswith(".xml") and low in ("content.xml", "styles.xml"):
                    # J907/J911：先清修订与批注身份面（change-info/annotation
                    # 子树内的编辑者/时间元素文本）、剥 file:// 链接目标，
                    # 再走混合内容文本管线。styles.xml 页眉页脚同样可含
                    # 批注与链接。门控与 J879 docx 修订剥离同口径
                    # （clean_metadata）。
                    if getattr(cfg, "clean_metadata", False):
                        data = _clean_identity_subtrees(data)
                        data = _strip_file_links(data)
                    new_data, count = redact_mixed_bytes(
                        data, engine, mapping,
                        block_tags=ODF_BLOCK_TAGS, skip_tags=ODF_SKIP_TAGS)
                    data = new_data
                    total += count
                    if cfg.clean_metadata:
                        # R883：批注作者面（office:annotation 的 dc:creator 真名
                        # 与 dc:date 时间）——文本层只走 text:p，annotation 的
                        # 身份元素不触碰（探针实证「李四（主办人）」残留）。
                        data = _strip_annotation_identity(data)
                        # R883：text:a 的本机链接路径（file:///、盘符、UNC）——
                        # 含用户名与目录结构，链接文字（内容）保留。
                        data = _strip_local_links(data)
                elif (low.endswith(".xml") and low == "meta.xml"
                      and getattr(cfg, "clean_metadata", False)):
                    data = _clean_meta(data)

                zout.writestr(info, data)
    return total


def _strip_annotation_identity(data: bytes) -> bytes:
    """清空 content.xml 批注（office:annotation）的作者与时间（R883）。

    批注正文在 text:p 里走文本层；dc:creator（作者真名）与 dc:date（时间）
    是 annotation 下的独立元素，文本层不触碰——探针实证「李四（主办人）」
    残留。作用域限 annotation 后代（content.xml 其余 creator 无此语义）。
    尽力而为：解析失败原样返回；无命中字节级原样返回。
    """
    if b"annotation" not in data:
        return data
    from lxml import etree as _etree

    try:
        parser = _etree.XMLParser(remove_blank_text=False, remove_comments=False)
        root = _etree.fromstring(data, parser)
    except Exception:  # noqa: BLE001 - 解析失败原样返回，不中断批处理
        return data
    changed = False
    for el in root.iter():
        if not isinstance(el.tag, str) or local_name(el.tag) != "annotation":
            continue
        for child in el.iter():
            if not isinstance(child.tag, str):
                continue
            cl = local_name(child.tag)
            if cl in ("creator", "date") and child.text:
                child.text = ""
                changed = True
    if not changed:
        return data
    return _etree.tostring(
        root, xml_declaration=True, encoding="UTF-8", standalone=True)


_LOCAL_LINK_RE = re.compile(r"^(?:file:|[A-Za-z]:|\\\\)")


def _strip_local_links(data: bytes) -> bytes:
    """删除 text:a 指向本机路径的 xlink:href 属性（R883）。

    file:///C:/Users/某人/... 与 UNC/盘符路径含用户名与目录结构（探针实证
    残留）；链接文字是内容，保留。http(s)/mailto 等内容性外链不受影响。
    尽力而为：解析失败原样返回；无命中字节级原样返回。
    """
    if b"href" not in data:
        return data
    from lxml import etree as _etree

    try:
        parser = _etree.XMLParser(remove_blank_text=False, remove_comments=False)
        root = _etree.fromstring(data, parser)
    except Exception:  # noqa: BLE001 - 解析失败原样返回，不中断批处理
        return data
    removed = 0
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        for attr in list(el.attrib.keys()):
            if local_name(attr) != "href":
                continue
            val = el.attrib[attr]
            if _LOCAL_LINK_RE.match(val):
                del el.attrib[attr]
                removed += 1
    if not removed:
        return data
    return _etree.tostring(
        root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _clean_meta(data: bytes) -> bytes:
    """清空 meta.xml 里的作者 / 公司等隐私属性。"""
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
        # R885：meta:name="AIGC" 的 user-defined 是 GB 45438-2025 规定的
        # AI 生成合成内容隐式标识，《标识办法》第十一条禁止隐匿——保留值。
        if local == "user-defined" and el.get("{%s}name" % _META_NS) == "AIGC":
            continue
        if local in ODF_META_LOCAL and el.text and el.text.strip():
            el.text = ""
            changed = True
        # J907：meta:template 的 xlink:href / xlink:title（模板路径/显示名）
        if local == "template":
            for attr in list(el.attrib):
                if local_name(attr) in _TEMPLATE_ATTR_LOCALS:
                    del el.attrib[attr]
                    changed = True

    if not changed:
        return data
    return _etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _clean_manifest(data: bytes) -> bytes:
    """J907：manifest.xml 移除 Thumbnails/thumbnail 的 file-entry 声明。

    缩略图部件已不保留（J-0284 同口径），ODF 规范要求 manifest 与包内容
    一致，悬空声明交由严格校验器报错；同步移除保持包自洽。
    解析失败原样返回，保证批处理不中断。
    """
    from lxml import etree as _etree

    try:
        parser = _etree.XMLParser(remove_blank_text=False, remove_comments=False)
        root = _etree.fromstring(data, parser)
    except Exception:
        return data

    changed = False
    for el in list(root.iter()):
        if not isinstance(el.tag, str):
            continue
        if local_name(el.tag) != "file-entry":
            continue
        for attr, val in list(el.attrib.items()):
            if (local_name(attr) == "full-path"
                    and val.lower().startswith("thumbnails/thumbnail")):
                parent = el.getparent()
                if parent is not None:
                    parent.remove(el)
                    changed = True
                break

    if not changed:
        return data
    return _etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _clean_identity_subtrees(data: bytes) -> bytes:
    """J907/J911：清空 content.xml 里修订与批注子树的编辑者/时间文本。

    text:tracked-changes 的 office:change-info 与 office:annotation
    持有修订/批注编辑者（dc:creator）与时间（dc:date/meta:date），
    非 p/h 文本块、混合内容管线不触及——探针实证编辑者真名全串残留
    （J911 探针：批注面与修订面同型）。只清匹配子树内元素文本，结构
    保留；批注正文 text:p 不受影响（仍走文本管线）；无修订/批注样例
    逐字节零变化。解析失败原样返回，保证批处理不中断。
    """
    from lxml import etree as _etree

    try:
        parser = _etree.XMLParser(remove_blank_text=False, remove_comments=False)
        root = _etree.fromstring(data, parser)
    except Exception:
        return data

    changed = False
    for subtree in root.iter():
        if not isinstance(subtree.tag, str):
            continue
        if local_name(subtree.tag) not in _IDENTITY_SUBTREE_LOCALS:
            continue
        for el in subtree.iter():
            if not isinstance(el.tag, str):
                continue
            if (local_name(el.tag) in _IDENTITY_TEXT_LOCALS
                    and el.text and el.text.strip()):
                el.text = ""
                changed = True

    if not changed:
        return data
    return _etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _strip_file_links(data: bytes) -> bytes:
    """J911：content.xml 剥除 text:a 的 file:// 链接目标。

    链接目标命名盘符/用户目录/网络共享（filexray 字段手册「Linked File
    Path」面），且不是可见内容——删属性不影响版式与文本。http/https
    外链保留（文书正常引用，剥离破坏文档功能）。解析失败原样返回。
    """
    from lxml import etree as _etree

    try:
        parser = _etree.XMLParser(remove_blank_text=False, remove_comments=False)
        root = _etree.fromstring(data, parser)
    except Exception:
        return data

    changed = False
    for el in root.iter():
        if not isinstance(el.tag, str) or local_name(el.tag) != "a":
            continue
        for attr in list(el.attrib):
            if local_name(attr) != "href":
                continue
            val = el.attrib[attr]
            if val.strip().lower().startswith("file:"):
                del el.attrib[attr]
                changed = True

    if not changed:
        return data
    return _etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)

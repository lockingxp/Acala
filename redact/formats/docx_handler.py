"""
docx / wps(OOXML) 脱敏。

覆盖：正文段落、表格（含嵌套表格）、**文本框**、页眉页脚、脚注尾注、批注、
      修订残留文本（w:delText）、域代码（w:instrText）、
      修订/协同身份属性（w:ins/w:del/w:comment 的 w:author/w:date/initials、
      people.xml 的 w15:author、协同上下文的 w:userId——J879/J-0297）。
做法：整个包里凡是含 w:t 的 XML 部件都过一遍，按「段落」分块、跨 run 拼接后识别。
因为替换串等长，字体/加粗/颜色/表格边框全部原样保留。
"""

from __future__ import annotations

import io
import zipfile
from ._common import (clean_custom_props, clean_docprops, ensure_dest_dir,
                      ensure_safe_part_name, local_name,
                      strip_attached_template, strip_identity_attrs,
                      strip_local_relationships)
from typing import Callable, List

from PIL import Image
from ..config import RedactConfig
from . import image_handler
from .ooxml_text import process_xml
from .xml_text import redact_mixed_bytes

_CV = "{http://schemas.openxmlformats.org/drawingml/2006/chart}v"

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
    # J-0284：标题/主题/描述常含案卷名与当事人名（「张三诉李四纠纷一案」），
    # 与作者同属 docProps 隐私属性，一并清空。
    "title", "subject", "description",
    # J883（J-0298）：app.xml 的 Template 元素（模板路径）可含内网服务器名/
    # 用户目录/人员组名（J882 轴34 双源互证+探针实证全串残留），一并清空。
    "Template",
}

# J879（J-0297）：修订/协同身份属性（按本地名匹配，w: 与 w15: 前缀一并覆盖）。
# w:author=编辑者真名、w:date=修订时间、w:initials=批注者缩写、
# w:userId/w15:localTime=协同在线身份与本地时间。全部为可选属性，可安全删除。
# J903（J-0303）：补 wt:personId——word/threadedComments.xml 文本在 w:t、
# 走主处理分支，其协同身份 GUID（关联 people.xml 作者）此前残留（xlsx 侧
# J895 已剥同型属性，docx 侧漏）。durableId/paraId 属批注锚点结构性 ID
# （与 rsid 同类），保留。
_REV_ATTR_LOCALS = {"author", "date", "initials", "userId", "localTime",
                    "personId"}


def redact_docx(src: str, dst: str, engine, mapping, cfg: RedactConfig,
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

                # J-0284：首页缩略图（docProps/thumbnail.*）是原文档首页的
                # 渲染视觉信息，脱敏正文不改变它——产物不保留该部件。
                if low.startswith("docprops/thumbnail"):
                    continue

                # r170：内嵌图片脱敏。docx 的图片全在 word/media/*，是独立的
                # 位图/照片，正好复用独立图片的 OCR 涂黑核心。等长约束不适用
                # （图片是独立二进制），但 docx 包结构不变（仅替换媒体部件字节），
                # 版式与文档其余部分不受影响。
                # r441（用户设计口径）：skip_images 只管**独立图片文件**，文档
                # 内嵌图片一律脱敏——内嵌照片是文档内容的一部分，不属于「单独
                # 图片文件」开关范围。OCR 命中即像素级涂黑，异常走 fail-closed
                # 兜底涂黑，绝不原样放行。
                if (low.startswith("word/media/")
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
                        # r357 fail-closed：绝不把原始图片字节写回产物。
                        data = image_handler.fail_closed_image_bytes(
                            data, orig_fmt, log, name=name)
                    zout.writestr(info, data)
                    continue

                if low.endswith(".xml") and _looks_like_wordprocessingml(data):
                    # r416：process_xml 解析失败会抛 XMLSyntaxError（fail-closed），
                    # 冒泡到 redact_docx 上层把该文件标失败——绝不把解析失败的
                    # 原部件（可能含明文 PII）静默写进产物。
                    new_data, count = process_xml(data, TEXT_TAGS, BLOCK_TAGS, engine, mapping)
                    # r392（P2，IMA 噪声）：剥离域代码指令（w:instrText）。
                    # 域内 PII 已随 process_xml 替换，但 MERGEFIELD / 引用类
                    # 关键字与列名本身不是实体、必然残留——它们对下游文本
                    # 提取可见（Word 界面不显示），整段清空即彻底无残留。
                    new_data = _strip_field_instructions(new_data, log)
                    # J879（J-0297）：修订/协同身份属性面——w:ins/w:del/w:comment
                    # 的作者真名与时间、people.xml 的协同人员、revisions.xml
                    # 的协同 ID 都在属性上，正文替换不触碰，clean_metadata 时剥离。
                    if cfg.clean_metadata:
                        new_data = _strip_revision_metadata(new_data, log)
                    # P0 可读性（2026-11-27 用户令）：假名视觉样式注入。
                    # 等长替换保住了原格式；本步再把含假名的 run 加粗/着色/
                    # 下划线/斜体，让脱敏部分一眼可辨。默认全关（零产物变化）。
                    if count and cfg.pseudonym_style:
                        new_data = _style_pseudonym_runs(
                            new_data, mapping, cfg.pseudonym_style, log)
                    data = new_data
                    total += count
                elif low.startswith("word/charts/"):
                    # R889：图表缓存是独立 PII 副本（与 J-0043 透视缓存
                    # 同型）——单元格/正文替换后，strCache/numCache 的 c:v
                    # 仍持原始分类标签与系列名（探针实证）。
                    new_data, count = process_xml(data, (_CV,), (),
                                                  engine, mapping)
                    data = new_data
                    total += count
                elif low.startswith("word/customxml/"):
                    # R888：customXml 数据岛（文档管理系统写入的任意 XML，
                    # 含当事人/案号/内网路径）不匹配 WordprocessingML 检测、
                    # 也不属 docprops，两面都不沾——PII 原样穿透（探针实证）。
                    # 全文本节点扫描脱敏（结构保留，与 ODF content.xml 同
                    # redact_mixed_bytes 通道，空 tags=整树一块）。
                    new_data, count = redact_mixed_bytes(data, engine, mapping)
                    data = new_data
                    total += count
                elif low.endswith(".xml") and cfg.clean_metadata and "docprops" in low:
                    data = _clean_docprops(data)
                    # R882：custom.xml 的 <property name=..><vt:lpwstr>值</vt:lpwstr>
                    # 结构，clean_docprops 的 local-name 匹配不覆盖——员工号/
                    # 案号/内路径等身份值残留（探针实证），清空值文本。
                    data = clean_custom_props(data)
                elif low.endswith((".xml", ".rels")) and cfg.clean_metadata:
                    data = _strip_comments_persons(data)
                    # J879：people.xml / revisions.xml 等无 w:t 部件走此分支，
                    # _strip_comments_persons 的 personId 子串门对它们不命中
                    # （元素叫 person、属性叫 author/userId）——原样放行即泄漏。
                    data = _strip_revision_metadata(data, log)
                    # R882：settings.xml.rels 的 attachedTemplate 外链含本机
                    # 用户名与模板路径（探针实证残留），整条关系移除。
                    if low.endswith(".rels"):
                        data = strip_attached_template(data)
                        # R887：超链接等 Target 指向本机路径（file:///、
                        # 盘符、UNC）含用户名与目录结构（探针实证残留），
                        # 与 ODF/OFD 本机链接口径对齐——删 Target 属性。
                        data = strip_local_relationships(data)

                zout.writestr(info, data)
    return total


def _style_pseudonym_runs(data: bytes, mapping, style: dict,
                          log=None) -> bytes:
    """P0 可读性：给含假名的 run 注入视觉样式（加粗/颜色/下划线/斜体）。

    等长替换保住了原文档格式；本步在替换完成后做第二遍扫描，把文本中
    出现任一假名的 w:r 加上 rPr。run 级粒度：中文 docx 的 run 通常按
    格式切分，假名多数独占 run；与原文同 run 时会连带加粗（v1 可容忍，
    用户可关样式）。样式失败不阻断脱敏（尽力而为）。
    """
    from lxml import etree as _etree

    try:
        pats = sorted({v for v in mapping.entries.values()
                       if isinstance(v, str) and len(v) >= 2},
                      key=len, reverse=True)
    except Exception:
        return data
    if not pats:
        return data
    try:
        root = _etree.fromstring(data)
    except Exception:
        return data
    changed = 0
    for t in root.iter(_T):
        txt = t.text
        if not txt or not any(p in txt for p in pats):
            continue
        r = t.getparent()
        if r is None or r.tag != "{%s}r" % W:
            continue
        rPr = r.find("{%s}rPr" % W)
        if rPr is None:
            rPr = _etree.Element("{%s}rPr" % W)
            r.insert(0, rPr)
        if style.get("bold") and rPr.find("{%s}b" % W) is None:
            _etree.SubElement(rPr, "{%s}b" % W)
        if style.get("italic") and rPr.find("{%s}i" % W) is None:
            _etree.SubElement(rPr, "{%s}i" % W)
        if style.get("underline") and rPr.find("{%s}u" % W) is None:
            u = _etree.SubElement(rPr, "{%s}u" % W)
            u.set("{%s}val" % W, "single")
        color = style.get("color")
        if color:
            c = rPr.find("{%s}color" % W)
            if c is None:
                c = _etree.SubElement(rPr, "{%s}color" % W)
            # OOXML w:color 的 val 是六位十六进制、无 # 前缀
            c.set("{%s}val" % W, color.lstrip("#"))
        changed += 1
    if not changed:
        return data
    if log:
        log(f"假名样式：{changed} 个 run 已应用 "
            + ",".join(k for k, v in style.items() if v))
    return _etree.tostring(root, xml_declaration=True, encoding="UTF-8",
                           standalone=True)


def _strip_field_instructions(data: bytes, log=None) -> bytes:
    """清空 w:instrText 的文本（域代码指令剥离）。

    保留元素本身与结构（w:fldChar 配对不受影响），仅令指令文本为空；
    Word 仍显示域的缓存结果，文本提取工具不再读到 MERGEFIELD 等指令串。
    非 wordprocessing XML 或解析失败原样返回（尽力而为、不阻断脱敏）。
    """
    if b"instrText" not in data:
        return data
    from lxml import etree as _etree

    try:
        parser = _etree.XMLParser(remove_blank_text=False, remove_comments=False)
        root = _etree.fromstring(data, parser)
    except Exception:
        return data
    n = 0
    for el in root.iter(_INSTR):
        if el.text:
            el.text = None
            n += 1
    if not n:
        return data
    if log:
        log(f"域代码指令剥离：清空 {n} 处 w:instrText")
    return _etree.tostring(root, xml_declaration=True, encoding="UTF-8",
                           standalone=True)


def _strip_revision_metadata(data: bytes, log=None) -> bytes:
    """清空修订/协同身份属性（J879/J-0297；J895 抽公共转调）。

    正文替换只动文本节点（w:t/w:delText/w:instrText/m:t），属性面是相邻
    未验面：w:ins/w:del/w:comment 的 w:author（编辑者真名）、w:date（修订
    时间）、w:initials（批注者缩写），people.xml 的 w15:author、协同上下文
    的 w:userId/w15:localTime 全部原样残留（J879 探针五面实证）。
    目标属性均为可选，整体删除不影响包结构与 Word 打开；w:id 为必填属性
    保留（删除反而 schema 非法）。尽力而为：非 XML / 解析失败原样返回；
    无目标属性时字节级原样返回（子串门零开销）。clean_metadata=False 时
    调用方整体跳过（与批注作者清理同口径——保留元数据按用户明示意愿）。
    J895：实现抽到 _common.strip_identity_attrs（xlsx/pptx 共用），本壳
    仅保留日志口径——子串门含 localTime（修复 J879 门未含 localTime 的
    孤属性角落，剥离行为严格超集）。
    """
    out = strip_identity_attrs(data, _REV_ATTR_LOCALS)
    if out is not data and log:
        log("修订属性剥离：清空 author/date/initials/userId 身份属性")
    return out


def _looks_like_wordprocessingml(data: bytes) -> bool:
    """快速判断该 XML 是否含 wordprocessingml / OMML 文本节点（避免解析无关部件）。

    收口：标准 `<w:t>`、无命名空间变体 `<t>`、`<w:t `（属性前）；
    r175 增补 OMML 公式 `<m:t` / `<m:oMath`（公式所在的 document.xml 通常也含
    `<w:t`，但独立公式部件或仅含公式的页眉页脚也可能只有 `<m:t`，须一并识别）。
    J879 增补 `<w:delText`（纯删除修订部件只有 w:del/w:delText、无任何 w:t）
    与 `<w:instrText`（纯域代码部件）——漏检会把整部件明文 PII 原样放行
    （J879 探针 E 面实证：纯删除脚注身份证号零替换残留）。"""
    return (b"<w:t" in data[:20000] or b"<w:t" in data[-20000:]
            or b"<w:t " in data
            or b"<t>" in data[:20000] or b"<t>" in data[-20000:]
            or b"<m:t" in data or b"<m:oMath" in data
            or b"<w:delText" in data or b"<w:instrText" in data)


def _clean_docprops(data: bytes) -> bytes:
    """清空 docProps 里的作者/公司等隐私属性（r248 转调 _common 共用实现）。"""
    return clean_docprops(data, _META_LOCAL)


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
            local = local_name(attr)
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

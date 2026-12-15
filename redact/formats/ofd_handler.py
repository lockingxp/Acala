"""OFD（GB/T 33190-2016《电子文件存储与交换格式 版式文档》）处理器。

为什么需要
----------
OFD 是**党政机关电子公文与档案的标准版式格式**，在信创/政务场景里是刚需
（竞品 WPS 黑马校对把「OFD 版式文件直接智能校对、无需格式转换」列为核心卖点）。
本项目此前遇到 .ofd 会被直接跳过——在真实案卷里这等于**整份文件零脱敏**。

结构与处理策略
--------------
OFD 本质是 **ZIP 容器 + XML 描述**：
    OFD.xml → Doc_0/Document.xml → Pages/Page_N/Content.xml
    → TextObject(Boundary) → TextCode（逐字定位，DeltaX 描述字间距）

我们**不做坐标重组**（那是「转文本 / 转 PDF」的需求，参见 ofd-convert 技能），
而是**原地等长替换**：
  1. 一个 TextObject 下的全部 TextCode 拼成整段文本（段内字序本身正确）；
  2. 整段送引擎识别与替换（复用 ooxml_text.redact_blocks，与 docx 同一条链路）；
  3. 假名**等长**（PseudonymGenerator 的硬约束：docx/.doc 都靠它保版式），
     因此字符数不变 → **DeltaX 无需改动 → 版式与坐标完全不变**；
  4. 按各 TextCode 的原字符长度切回新文本，逐个写回。

无文本层的 OFD（扫描件）走不通本路径，按「跳过并提示」处理——OFD 无文本层
时需 OCR，那是另一条链路（本项目当前不覆盖）。

依赖：仅标准库（zipfile）+ lxml（项目已依赖），**零新增第三方依赖**。

J887（J-0299）：Doc_0/DocInfo.xml 元数据面——GB/T 48666—2026（OFD-H）
点名的「责任者/创建时间/关键词」存于该部件的 ofd:Creator/CreationDate/
ModDate/CustomTags 文本节点，原实现只处理含 TextObject/TextCode 的 XML，
DocInfo 整部件原样回写（探针实证全串残留）。按 clean_metadata 清空上述
标签文本（元素保留、包结构与版式不变）。
"""

from __future__ import annotations

import io
import os
import re
import zipfile
from typing import Callable, List, Optional

from lxml import etree

from .ooxml_text import LengthMismatchError, redact_blocks
from ._common import (ensure_dest_dir, ensure_safe_part_name, local_name,
                      UnsafePartNameError)

# OFD 命名空间（GB/T 33190-2016）。实际文件可能带不同前缀或无前缀，
# 故解析时一律用「标签后缀匹配」，不依赖具体前缀。
OFD_NS = "http://www.ofdspec.org/2016"


class OFDFormatError(ValueError):
    """OFD 部件结构损坏或替换后不再满足等长/坐标前提。

    r95：旧实现在 XML 解析、序列化、替换三处用 `except Exception:
    return data, 0, 0` 把异常全吞掉，结果是**原文原样写回输出文件**，
    上层却只看到「替换 0 处」当成一个正常跳过 —— 等于静默产出一份
    完全未脱敏的文件。宁可让该文件明确失败，也不能让它看起来成功。
    """


def _snapshot_textcodes(blocks) -> list:
    """替换前快照：每个 TextCode 的原文长度与 DeltaX 原串。

    同时做 DeltaX 语法校验：它应当是空白分隔的数值序列。这里**不**断言
    「数量 == 字符数」，因为 GB/T 33190 对末字 DeltaX 的语义在不同实现里
    有差异（需核实标准原文），硬断言会误伤合法文件。真正的硬约束是：
    等长替换不得改变文本长度，也不得改动 DeltaX 本身。
    """
    snap = []
    for codes in blocks:
        for tc in codes:
            delta = tc.get("DeltaX")
            if delta is not None and delta.strip():
                for token in delta.split():
                    try:
                        float(token)
                    except ValueError as exc:
                        raise OFDFormatError(
                            f"TextCode 的 DeltaX 含非数值项 {token!r}，"
                            "字间距数组已损坏，拒绝写入") from exc
            snap.append((tc, len(tc.text or ""), delta))
    return snap


def _assert_unchanged_structure(snap: list) -> None:
    """替换后断言：字符数与 DeltaX 均未变（等长替换的前提）。"""
    for tc, orig_len, orig_delta in snap:
        now_len = len(tc.text or "")
        if now_len != orig_len:
            raise OFDFormatError(
                f"TextCode 字符数变化（{orig_len} -> {now_len}）："
                "DeltaX 逐字定位数组会错位，拒绝产出坏 OFD")
        if tc.get("DeltaX") != orig_delta:
            raise OFDFormatError("TextCode 的 DeltaX 在替换过程中被改动")



def is_ofd(path: str) -> bool:
    """判断是否是 OFD 包（ZIP 且含 OFD.xml）。"""
    if not zipfile.is_zipfile(path):
        return False
    try:
        with zipfile.ZipFile(path) as zf:
            names = zf.namelist()
            return any(n.upper() == "OFD.XML" for n in names)
    except (OSError, zipfile.BadZipFile):
        return False


def _looks_like_ofd_xml(data: bytes) -> bool:
    """快速判断该 XML 是否含 OFD 文本对象（避免解析无关部件）。"""
    head = data[:400000]
    return b"TextObject" in head or b"TextCode" in head


# J887（J-0299）：DocInfo 里需清空文本的标签本地名（责任者/时间/自定义标签）。
_DOCINFO_CLEAR_LOCALS = {"Creator", "CreationDate", "ModDate", "Name", "Value",
                         # R884：ofd:Author（作者真名，元素文本）与 ofd:Tag
                         # （自定义标签，值在 Tag 元素文本上——探针实证
                         # EMP-2023-8842 残留，J887 只覆盖 Name/Value 形态）。
                         "Author", "Tag"}


def _strip_annotation_attrs(data: bytes) -> bytes:
    """删除 OFD 批注（ofd:Annotation）的 Creator/Date 属性（R884）。

    批注正文在 TextObject 里走文本层；Creator（批注人）与 Date（时间）是
    Annotation 元素的属性，文本层不触碰——探针实证「李四（批注人）」残留。
    作用域限 Annotation 元素。尽力而为：解析失败原样返回；无命中原样返回。
    """
    if b"Annotation" not in data:
        return data
    try:
        root = etree.fromstring(data, etree.XMLParser(remove_blank_text=False))
    except Exception:  # noqa: BLE001 - 尽力而为，不阻断主流程
        return data
    removed = 0
    for el in root.iter():
        if not isinstance(el.tag, str) or local_name(el.tag) != "Annotation":
            continue
        for attr in ("Creator", "Date"):
            if attr in el.attrib:
                del el.attrib[attr]
                removed += 1
    if not removed:
        return data
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8",
                          standalone=True)


_LOCAL_LINK_RE = re.compile(r"^(?:file:|[A-Za-z]:|\\\\)")


def _strip_local_links(data: bytes) -> bytes:
    """删除 OFD 本机链接目标（R884）。

    ofd:PageLink 的 Dest 属性与通用 xlink:href 指向 file:///、盘符、UNC
    路径时含用户名与目录结构（探针实证残留）；链接文字（TextCode 文本，
    内容）保留。http(s)/mailto 等内容性外链不受影响。尽力而为：解析失败
    原样返回；无命中原样返回。
    """
    if b"Dest" not in data and b"href" not in data:
        return data
    try:
        root = etree.fromstring(data, etree.XMLParser(remove_blank_text=False))
    except Exception:  # noqa: BLE001 - 尽力而为，不阻断主流程
        return data
    removed = 0
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        for attr in list(el.attrib.keys()):
            a = local_name(attr)
            if a not in ("Dest", "href"):
                continue
            if _LOCAL_LINK_RE.match(el.attrib[attr]):
                del el.attrib[attr]
                removed += 1
    if not removed:
        return data
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8",
                          standalone=True)


def _clean_docinfo(data: bytes) -> bytes:
    """清空 OFD DocInfo.xml 的隐私元数据文本（元素保留、尽力而为）。

    GB/T 48666—2026（OFD-H）点名的身份面：Creator/责任者/关键词落在
    ofd:CustomTags 的 Name/Value 文本上，CreationDate/ModDate 为时间。
    docinfo 不含 TextObject/TextCode，原实现整部件原样回写——本函数按
    本地名清空上述标签文本，元素与命名空间保留（与 docx _clean_docprops
    同范式）；解析失败原样返回，不阻断主流程。
    """
    try:
        root = etree.fromstring(data, etree.XMLParser(remove_blank_text=False))
    except Exception:  # noqa: BLE001 - 尽力而为，不阻断主流程
        return data
    from ._common import local_name

    changed = False
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        local = local_name(el.tag)
        # R885：Name="AIGC" 的 Tag 是 GB 45438-2025 规定的 AI 生成合成内容
        # 隐式标识，《标识办法》第十一条禁止隐匿——保留值。
        if local == "Tag" and el.get("Name") == "AIGC":
            continue
        if local in _DOCINFO_CLEAR_LOCALS and el.text:
            el.text = ""
            changed = True
    if not changed:
        return data
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8",
                          standalone=True)


# r175：OFD 内嵌栅格图片（印章 / 证件照 / 扫描页）的底层文件，需像素级脱敏。
# 这些正是此前「完全漏网」的一类——OFD 只处理 TextObject，ImageObject 零覆盖。
_IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".bmp", ".gif", ".tif", ".tiff",
               ".webp", ".jp2", ".jpx", ".j2k")


def _is_ofd_image(name: str, data: bytes) -> bool:
    """判断 OFD 包内某条目是否是栅格图片（ImageObject 的底层文件）。

    按扩展名优先判断；Res 目录下无扩展名的文件再用文件头 magic 兜底，避免
    漏掉 WPS 导出的无扩展名图片。非图片部件（XML / 字体 / 矢量）一律 False，
    绝不误改——与 docx 的 ``word/media/*`` 路径判定同口径。
    """
    low = name.lower()
    if any(low.endswith(ext) for ext in _IMAGE_EXTS):
        return True
    if "/res/" in low and data[:4] in (
        b"\xff\xd8\xff\xe0", b"\xff\xd8\xff\xe1", b"\xff\xd8\xff\xdb",
        b"\x89PNG", b"BM\x00\x00", b"GIF8", b"II*\x00", b"MM\x00*",
        b"RIFF", b"\x00\x00\x00\x0cjP",
    ):
        return True
    return False


def _collect_text_blocks(root) -> List[List]:
    """收集块：每个 TextObject 下的全部 TextCode 节点。

    用标签后缀匹配（`}TextCode` / `TextCode`）兼容不同前缀与无前缀写法。
    """
    blocks: List[List] = []
    for to in root.iter():
        tag = to.tag
        if not (tag.endswith("}TextObject") or tag == "TextObject"):
            continue
        codes = []
        for tc in to.iter():
            ttag = tc.tag
            if ttag.endswith("}TextCode") or ttag == "TextCode":
                codes.append(tc)
        if codes:
            blocks.append(codes)
    return blocks


def detect_ofd_signature(names: list) -> int:
    """J-0008：只读检测 OFD 包内是否含电子签章（改写会使签章验签失效）。

    依据 GB/T 33190 与常见实现：签章以独立 ``*.sig`` / ``*signature*`` 部件
    或 ``Signatures`` 目录形式存在。只数部件名，不解析签名内容——提示性告警，
    检测不到不阻断脱敏。返回签章相关部件数。
    """
    n = 0
    for name in names or []:
        low = str(name).lower()
        if low.endswith(".sig") or "signature" in low or "/signatures/" in low:
            n += 1
    return n


def redact_ofd(src: str, dst: str, engine, mapping, cfg,
               log: Optional[Callable[[str], None]] = None) -> int:
    """OFD 脱敏主流程。返回替换总数。

    Args:
        src: 源 .ofd 路径。
        dst: 输出 .ofd 路径。
        engine: RedactionEngine 实例（提供 find）。
        mapping: MappingStore（假名与还原凭据）。
        cfg: RedactConfig。
        log: 可选日志回调。

    Returns:
        替换实体总数。
    """
    ensure_dest_dir(dst)

    total = 0
    pages = 0
    try:
        with zipfile.ZipFile(src, "r") as zin:
            names = zin.namelist()
            # J-0008：OFD 改写会使电子签章验签失效，须显式告知（只读探测）
            _sig_n = detect_ofd_signature(names)
            if _sig_n and log:
                log("  [提示] 原件含 %d 个电子签章部件；脱敏改写会使签章验签失效，"
                    "产物须由签发方重新签章后方可正式使用。" % _sig_n)
            with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
                for name in names:
                    # R881（R-0305）：部件名穿越校验——恶意 `../` 名不得进产物。
                    ensure_safe_part_name(name)
                    info = zin.getinfo(name)
                    data = zin.read(name)
                    low = name.lower()

                    if low.endswith("docinfo.xml") and getattr(
                            cfg, "clean_metadata", True):
                        # J887（J-0299）：DocInfo 元数据面按 clean_metadata
                        # 清空责任者/创建时间/修改时间/自定义标签文本。
                        # 元素结构保留（OFD 包签名覆盖版面描述，清空文本不
                        # 改变包结构），解析失败尽力而为不阻断脱敏。
                        data = _clean_docinfo(data)
                    elif low.endswith(".xml") and _looks_like_ofd_xml(data):
                        new_data, count, npages = _process_ofd_xml(
                            data, engine, mapping)
                        if count:
                            data = new_data
                            total += count
                            pages += npages
                        if getattr(cfg, "clean_metadata", True):
                            # R884：批注人面（ofd:Annotation 的 Creator 属性
                            # 与 Date 属性）——文本层只走 TextObject，注释
                            # 元数据属性不触碰（探针实证「李四（批注人）」残留）。
                            data = _strip_annotation_attrs(data)
                            # R884：本机链接路径（ofd:PageLink 的 Dest 属性、
                            # 通用 xlink:href）——file:///、盘符、UNC 含用户名
                            # 与目录结构，链接文字（内容）保留。
                            data = _strip_local_links(data)
                    # r441 用户口径：skip_images 只管独立图片文件，文档内嵌
                    # 图片一律脱敏（见 docx_handler 注）。
                    elif _is_ofd_image(name, data):
                        # r175：OFD 内嵌栅格图片（印章/证件照/扫描页）。复用与
                        # docx 内嵌图片完全相同的 OCR 像素级涂黑核心；不改动
                        # 图片时保留原始字节（避免无谓重编码与 digest 漂移）。
                        fmt_hint = "PNG"
                        try:
                            from PIL import Image

                            from . import image_handler

                            im = Image.open(io.BytesIO(data))
                            fmt_hint = (im.format or "PNG").upper()
                            if im.mode not in ("RGB", "L"):
                                im = im.convert("RGB")
                            obj, hits, im_notes, _ = image_handler._redact_image_obj(
                                im, engine, mapping, cfg, log, embedded=True,
                                fail_closed_on_no_ocr=True)
                            if obj is not None:
                                fmt = (im.format or "PNG").upper()
                                buf = io.BytesIO()
                                if fmt in ("JPEG", "JPG"):
                                    obj.save(buf, format="JPEG", quality=95)
                                else:
                                    obj.save(buf, format=fmt)
                                data = buf.getvalue()
                                total += hits
                                if hits and log:
                                    log(f"OFD 图片脱敏：{name} 命中 {hits} 处已像素级涂黑")
                            elif im_notes and log:
                                log(f"OFD 图片脱敏：{name} {im_notes[0]}")
                        except Exception as exc:
                            if log:
                                log(f"OFD 图片脱敏跳过 {name}："
                                    f"{type(exc).__name__}: {exc}")
                            # r357 fail-closed：原始图片字节绝不进产物。
                            from . import image_handler as _ih
                            data = _ih.fail_closed_image_bytes(
                                data, fmt_hint, log, name=name)
                    zout.writestr(info, data)
    except (OFDFormatError, LengthMismatchError, UnsafePartNameError) as exc:
        # 结构校验失败时 zip 已经开了个头，必须删掉半成品，避免输出目录里
        # 留一份「看似脱敏、其实含原文」的坏文件被误当成品。
        try:
            if os.path.isfile(dst):
                os.remove(dst)
        except OSError:
            pass
        if log:
            log(f"⚠ OFD 结构校验失败，已中止该文件并清理半成品：{exc}")
        raise

    if log:
        if total:
            log("OFD 脱敏完成：%d 处替换（%d 个页面部件含文本）" % (total, pages))
        else:
            log("OFD 未发现可替换的文本（可能为扫描件，无文本层）")
    return total


def _process_ofd_xml(data: bytes, engine, mapping) -> tuple:
    """处理单个 OFD XML 部件。返回 (new_bytes, replaced_count, page_parts)。"""
    # r95：解析失败不再静默返回原文。recover=True 会尽力修复，真的解析不了
    # 说明该部件损坏，必须让上层把该文件判为失败，而不是写回原文当跳过。
    try:
        parser = etree.XMLParser(remove_blank_text=False, remove_comments=False,
                                 recover=True, huge_tree=True)
        root = etree.fromstring(data, parser)
    except (etree.XMLSyntaxError, ValueError, TypeError) as exc:
        raise OFDFormatError(f"OFD XML 部件解析失败：{exc}") from exc
    if root is None:
        raise OFDFormatError("OFD XML 部件解析结果为空")

    blocks = _collect_text_blocks(root)
    if not blocks:
        return data, 0, 0

    snap = _snapshot_textcodes(blocks)
    # LengthMismatchError / OFDFormatError 一律向上抛，由 redact_ofd 清理并
    # 交给 pipeline 标记失败；绝不在这里吞掉。
    count = redact_blocks(blocks, engine, mapping)
    if not count:
        return data, 0, 0

    _assert_unchanged_structure(snap)
    try:
        new_data = etree.tostring(root, xml_declaration=True, encoding="UTF-8",
                                  standalone=True)
    except (TypeError, ValueError) as exc:
        raise OFDFormatError(f"OFD XML 序列化失败：{exc}") from exc
    return new_data, count, 1


def extract_ofd_text(path: str) -> str:
    """提取 OFD 全文（供审计模块复用）。

    与转文本技能的「坐标重组」不同，这里按**部件与块的原始顺序**拼接——
    审计只需要判断「原文是否残留」，不关心阅读顺序。
    """
    chunks: List[str] = []
    try:
        with zipfile.ZipFile(path) as zf:
            for name in zf.namelist():
                if not name.lower().endswith(".xml"):
                    continue
                try:
                    parser = etree.XMLParser(recover=True, huge_tree=True)
                    root = etree.fromstring(zf.read(name), parser)
                except (etree.XMLSyntaxError, ValueError, TypeError):
                    continue
                for to in root.iter():
                    tag = to.tag
                    if not (tag.endswith("}TextObject") or tag == "TextObject"):
                        continue
                    text = "".join(
                        (tc.text or "") for tc in to.iter()
                        if tc.tag.endswith("}TextCode") or tc.tag == "TextCode")
                    if text.strip():
                        chunks.append(text)
    except (OSError, zipfile.BadZipFile):
        # 审计辅助函数：读不出来只能返回空串，由调用方按「无文本层」处理。
        # 脱敏主链路（redact_ofd）绝不静默，失败一律抛 OFDFormatError。
        return ""
    return "\n".join(chunks)

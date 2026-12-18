"""OLE2 .doc/.wps → 干净 docx 的纯 Python 重建转换（Linux 无 COM 路径）。

背景（2026-12-18 用户令「强制转换成 docx」）
------------------------------------------------
Windows 侧 .doc 转换走 COM（WPS/Word），Linux 无 COM/LibreOffice/antiword，
等长替换路径（ole_handler）能脱敏文本却无法处理**内嵌图片**（照片/扫描件）。
本模块用 olefile 从 OLE2 容器提取文本与图片，重建一个干净的 docx：文档
正文为纯文本段落，图片落入 word/media/。重建后的 docx 交回既有 docx 管线：
文本走 process_xml 脱敏、图片走 image_handler OCR 涂黑（docx_handler 已实现）。

设计取舍
--------
* **不保真排版**：重建 docx 只保留文本与图片内容，原 .doc 的字体/表格/页眉
  版式不保留。用户已确认此取舍（换取图片可脱敏 + 零外部办公软件 + 纯 Python）。
* **文本双策略**：优先解析 FIB→CLX piece table 精确取全文；复杂/异常流回退
  UTF-16LE 双视图可读区段（与 ole_handler 同口径）。文字型 .doc 用前者，
  扫描图片型 .doc（piece 仅控制符）两者都得到空文本、图片照常提取。
* **图片 magic 边界**：从 Data/WordDocument/0Table 流按 JPEG/PNG/GIF/BMP
  签名与结束标记切分，去重（同一图常在多流重复），只保留可解码图片；
  解码验证交给下游 image_handler，本模块只做字节边界提取。
* **fail-closed**：任何异常（olefile 打不开、无有效内容、写盘失败）返回
  False，绝不产出半成品 docx（半成品可能被当脱敏稿外发）。

零重型依赖：仅 olefile（114KB 纯 Python）+ 标准库 zipfile/struct/xml。
"""
from __future__ import annotations

import struct
import zipfile
from pathlib import Path
from typing import List, Tuple

# 图片签名 → (起始 magic, 结束标记或 None)。None 表示需按格式尾标记定位。
_IMAGE_SPECS = (
    ("jpeg", b"\xff\xd8\xff", b"\xff\xd9"),
    ("png", b"\x89PNG\r\n\x1a\n", b"IEND\xaeB`\x82"),
    ("gif", b"GIF87a", b"\x3b"),
    ("gif", b"GIF89a", b"\x3b"),
)

# docx 最小 OOXML 骨架（标准库 zip 直写，不依赖 python-docx）。
_CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Default Extension="jpeg" ContentType="image/jpeg"/>
<Default Extension="png" ContentType="image/png"/>
<Default Extension="gif" ContentType="image/gif"/>
<Default Extension="bmp" ContentType="image/bmp"/>
<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
</Types>"""

_ROOT_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>"""

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
_R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_WP_NS = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
_PIC_NS = "http://schemas.openxmlformats.org/drawingml/2006/picture"


def _xml_escape(s: str) -> str:
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
             .replace('"', "&quot;").replace("'", "&apos;"))


def _clean_text(s: str) -> str:
    """去掉 Word 控制符，只保留可打印文本与段落分隔。"""
    out = []
    for ch in s:
        o = ord(ch)
        if ch in "\r\n\t":
            out.append("\n" if ch in "\r\n" else " ")
        elif o < 0x20 or 0x7F <= o < 0xA0 or o in (0xFFFE, 0xFFFF):
            continue  # 控制符/代理边界丢弃
        else:
            out.append(ch)
    return "".join(out)


def _extract_text_piece_table(wd: bytes, table_stream: bytes) -> str:
    """按 FIB fcClx/lcbClx → CLX → PlcPcd piece table 精确提取全文。"""
    if len(wd) < 0x1AA:
        raise ValueError("WordDocument 太短，无 FIB")
    fc_clx, lcb_clx = struct.unpack("<II", wd[0x1A2:0x1AA])
    if not lcb_clx or fc_clx + lcb_clx > len(table_stream):
        raise ValueError("fcClx 越界")
    clx = table_stream[fc_clx:fc_clx + lcb_clx]
    i = 0
    while i < len(clx) and clx[i] == 0x01:  # 跳过 Prc 组
        if i + 3 > len(clx):
            raise ValueError("CLX Prc 截断")
        cb = struct.unpack("<H", clx[i + 1:i + 3])[0]
        i += 3 + cb
    if i >= len(clx) or clx[i] != 0x02:
        raise ValueError("CLX 无 Pcdt")
    if i + 5 > len(clx):
        raise ValueError("CLX Pcdt 截断")
    lcb = struct.unpack("<I", clx[i + 1:i + 5])[0]
    plc = clx[i + 5:i + 5 + lcb]
    if len(plc) < 4 or (len(plc) - 4) % 12 != 0:
        raise ValueError("PlcPcd 尺寸异常")
    n = (len(plc) - 4) // 12
    cps = [struct.unpack("<I", plc[j * 4:j * 4 + 4])[0] for j in range(n + 1)]
    parts: List[str] = []
    for k in range(n):
        pcd = plc[(n + 1) * 4 + k * 8:(n + 1) * 4 + k * 8 + 8]
        if len(pcd) < 8:
            break
        fc_raw = struct.unpack("<I", pcd[2:6])[0]
        compressed = bool(fc_raw & 0x40000000)
        fc = fc_raw & 0x3FFFFFFF
        cch = cps[k + 1] - cps[k]
        if cch <= 0 or cch > 10_000_000:  # 防御恶意 cch
            continue
        if compressed:
            fc //= 2
            raw = wd[fc:fc + cch]
            txt = raw.decode("cp1252", errors="replace")
        else:
            raw = wd[fc:fc + cch * 2]
            txt = raw.decode("utf-16-le", errors="replace")
        parts.append(txt)
    return "".join(parts)


def _extract_text_utf16(wd: bytes) -> str:
    """回退：UTF-16LE 双视图取可读中文/长拉丁区段（与 ole_handler 同口径）。"""
    import re
    run_re = re.compile(
        r"[一-龥　-〿＀-￯0-9A-Za-z¥￥，。、；：？！“”‘’（）【】《》\s\-—·．.,;:?!()\[\]/@]+"
    )
    padded = wd if len(wd) % 2 == 0 else wd + b"\x00"
    best = ""
    for off in (0, 1):
        body = padded[off:]
        if len(body) % 2:
            body = body[:-1]
        if not body:
            continue
        text = body.decode("utf-16-le", errors="surrogatepass")
        runs = [r for r in run_re.findall(text)
                if any("\u4e00" <= c <= "\u9fff" for c in r) or len(r) >= 8]
        joined = "\n".join(runs)
        if len(joined) > len(best):
            best = joined
    return best


def extract_text(ole) -> str:
    """提取文档正文（piece table 优先，UTF-16 回退）。"""
    wd = ole.openstream("WordDocument").read()
    raw = ""
    for tn in ("1Table", "0Table"):
        if ole.exists(tn):
            try:
                raw = _extract_text_piece_table(wd, ole.openstream(tn).read())
                if _clean_text(raw).strip():
                    break
            except Exception:
                continue
    cleaned = _clean_text(raw)
    if not cleaned.strip():
        cleaned = _clean_text(_extract_text_utf16(wd))
    return cleaned.strip()


def extract_images(ole) -> List[Tuple[str, bytes]]:
    """从 OLE 各流按 magic 边界提取图片，按字节内容去重。"""
    found: List[Tuple[str, bytes]] = []
    seen = set()
    streams: List[bytes] = []
    for s in ole.listdir():
        name = "/".join(s)
        if name in ("Data", "WordDocument", "0Table", "1Table"):
            try:
                streams.append(ole.openstream(s).read())
            except Exception:
                continue
    for data in streams:
        for ext, magic, end in _IMAGE_SPECS:
            pos = 0
            while True:
                i = data.find(magic, pos)
                if i < 0:
                    break
                if end is not None:
                    j = data.find(end, i + len(magic))
                    if j < 0:
                        pos = i + 1
                        continue
                    blob = data[i:j + len(end)]
                    pos = j + len(end)
                else:
                    pos = i + len(magic)
                    blob = data[i:pos]
                if len(blob) >= 64:  # 过滤 magic 误命中碎片
                    key = hash(blob)
                    if key not in seen:
                        seen.add(key)
                        found.append((ext, blob))
    return found


def build_docx_xml(text: str, images: List[Tuple[str, bytes]]) -> Tuple[str, str]:
    """生成 document.xml 与 document.xml.rels，返回 (doc_xml, rels_xml)。"""
    body_parts: List[str] = []
    for line in text.split("\n"):
        if line.strip():
            body_parts.append(
                '<w:p><w:r><w:t xml:space="preserve">%s</w:t></w:r></w:p>'
                % _xml_escape(line))
    for idx, (ext, _blob) in enumerate(images, 1):
        rid = "rIdImg%d" % idx
        body_parts.append(
            '<w:p><w:r><w:drawing>'
            '<wp:inline distT="0" distB="0" distL="0" distR="0">'
            '<wp:extent cx="9144000" cy="6858000"/>'
            '<wp:docPr id="%d" name="image%d"/>'
            '<a:graphic xmlns:a="%s"><a:graphicData uri="%s">'
            '<pic:pic xmlns:pic="%s"><pic:nvPicPr>'
            '<pic:cNvPr id="%d" name="image%d"/><pic:cNvPicPr/>'
            '</pic:nvPicPr><pic:blipFill><a:blip r:embed="%s"/>'
            '<a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
            '<pic:spPr><a:xfrm><a:off x="0" y="0"/>'
            '<a:ext cx="9144000" cy="6858000"/></a:xfrm>'
            '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom>'
            '</pic:spPr></pic:pic></a:graphicData></a:graphic>'
            '</wp:inline></w:drawing></w:r></w:p>'
            % (idx, idx, _A_NS, _PIC_NS, _PIC_NS, idx, idx, rid))
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<w:document xmlns:w="%s" xmlns:r="%s" xmlns:wp="%s" xmlns:a="%s" '
        'xmlns:pic="%s"><w:body>%s'
        '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/></w:sectPr>'
        '</w:body></w:document>'
        % (_W_NS, _R_NS, _WP_NS, _A_NS, _PIC_NS, "".join(body_parts)))
    rel_lines = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
                 '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">']
    for idx, (ext, _blob) in enumerate(images, 1):
        rel_lines.append(
            '<Relationship Id="rIdImg%d" Type="http://schemas.openxmlformats.org/'
            'officeDocument/2006/relationships/image" Target="media/image%d.%s"/>'
            % (idx, idx, ext))
    rel_lines.append("</Relationships>")
    return document, "".join(rel_lines)


def convert(src: str, dst_docx: str, log=None) -> bool:
    """把 OLE2 .doc/.wps 重建为干净 docx。成功返回 True，失败 False（fail-closed）。

    调用方（pipeline）拿到 True 后把 dst_docx 交 docx_handler 脱敏；本函数
    产出的 docx **含原文**，属中间态——调用方必须在同一流程内完成脱敏，
    绝不可把本函数产物直接交付用户。
    """
    try:
        import olefile
        if not olefile.isOleFile(src):
            return False
        ole = olefile.OleFileIO(src)
        try:
            if not ole.exists("WordDocument"):
                return False
            text = extract_text(ole)
            images = extract_images(ole)
        finally:
            ole.close()
        # 无任何可脱敏内容——扫描件无文本但可能有图片；两者皆空则无意义转换。
        if not text and not images:
            if log:
                log("OLE 重建转换：未提取到文本或图片，放弃转换")
            return False
        doc_xml, rels_xml = build_docx_xml(text, images)
        dst = Path(dst_docx)
        dst.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("[Content_Types].xml", _CONTENT_TYPES)
            z.writestr("_rels/.rels", _ROOT_RELS)
            z.writestr("word/document.xml", doc_xml)
            z.writestr("word/_rels/document.xml.rels", rels_xml)
            for idx, (ext, blob) in enumerate(images, 1):
                z.writestr("word/media/image%d.%s" % (idx, ext), blob)
        if not dst.is_file() or dst.stat().st_size <= 0:
            return False
        if log:
            log("OLE 重建转换成功：文本 %d 字 + %d 张图片 → docx"
                % (len(text), len(images)))
        return True
    except Exception as exc:
        if log:
            log("OLE 重建转换失败：%s: %s" % (type(exc).__name__, str(exc)[:120]))
        # fail-closed：清掉可能的半成品
        try:
            p = Path(dst_docx)
            if p.is_file():
                p.unlink()
        except Exception:
            pass
        return False

"""
构造最小可解析 .docx 的辅助函数（零额外依赖，只用 zipfile + 手写 XML）。

借鉴 ima.copilot 版「自带样本文件」的做法，让我们的测试也能开箱即跑，
不依赖 python-docx 这类额外库。
"""

from __future__ import annotations

import os
import zipfile

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
M = "http://schemas.openxmlformats.org/officeDocument/2006/math"

_CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
</Types>"""

_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>"""


def _run(text: str) -> str:
    return (
        '<w:r><w:rPr><w:sz w:val="24"/></w:rPr>'
        f'<w:t xml:space="preserve">{text}</w:t></w:r>'
    )


def _paragraph(*runs: str) -> str:
    return "<w:p>" + "".join(_run(r) for r in runs) + "</w:p>"


def make_docx(path: str, lines: list, with_textbox: bool = False) -> None:
    """把一个字符串列表写进 .docx，每行一个段落（整行作为单个 run，保留空格）。"""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    body = "".join(_paragraph(line) for line in lines)
    if with_textbox:
        body += (
            "<w:p><w:r><w:pict>"
            '<v:shape xmlns:v="urn:schemas-microsoft-com:vml">'
            "<v:textbox><w:txbxContent>"
            + "".join(_paragraph(line) for line in ["文本框内：" + l for l in lines[:2]])
            + "</w:txbxContent></v:textbox></v:shape></w:pict></w:r></w:p>"
        )
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document xmlns:w="{W}" xmlns:v="urn:schemas-microsoft-com:vml">'
        f"<w:body>{body}</w:body></w:document>"
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", _CONTENT_TYPES)
        zf.writestr("_rels/.rels", _RELS)
        zf.writestr("word/document.xml", document)


def read_docx_text(path: str) -> str:
    """读取 docx 内全部文字（含文本框），用于断言脱敏后无残留。"""
    import zipfile
    from lxml import etree

    with zipfile.ZipFile(path) as zf:
        xml = zf.read("word/document.xml")
    root = etree.fromstring(xml)
    parts = []
    for t in root.iter(f"{{{W}}}t"):
        if t.text:
            parts.append(t.text)
    return "".join(parts)


def make_docx_with_formula(path: str, lines: list, formula_runs: list) -> None:
    """构造含 OMML 公式（m:oMath）的 docx。

    formula_runs: 每个元素是一段 ``<m:t>`` 文本；可多段（模拟公式被拆 run）。
    公式整体包在一个独立 ``<w:p>`` 里，与正文段落隔离，便于断言「公式内的
    PII 也被脱净」（r175 覆盖点）。
    """
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    body = "".join(_paragraph(line) for line in lines)
    formula_inner = "".join(
        f'<m:r><m:t xml:space="preserve">{fr}</m:t></m:r>' for fr in formula_runs
    )
    body += f'<w:p><m:oMath>{formula_inner}</m:oMath></w:p>'
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document xmlns:w="{W}" xmlns:v="urn:schemas-microsoft-com:vml" '
        f'xmlns:m="{M}">'
        f"<w:body>{body}</w:body></w:document>"
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", _CONTENT_TYPES)
        zf.writestr("_rels/.rels", _RELS)
        zf.writestr("word/document.xml", document)


def read_docx_text_all(path: str) -> str:
    """读取 docx 内全部文字（w:t + m:t），用于公式脱敏断言。

    w:t 与 m:t 的本地名都是 ``t``，故按「以 }t 结尾的 tag」收集二者。"""
    import zipfile
    from lxml import etree

    with zipfile.ZipFile(path) as zf:
        xml = zf.read("word/document.xml")
    root = etree.fromstring(xml)
    parts = []
    for t in root.iter():
        if not isinstance(t.tag, str):
            continue
        if t.tag.endswith("}t") and t.text:
            parts.append(t.text)
    return "".join(parts)


def count_mt_chars(path: str) -> int:
    """统计 m:t 节点文本总字符数（断言等长替换未改公式长度）。"""
    import zipfile
    from lxml import etree

    with zipfile.ZipFile(path) as zf:
        xml = zf.read("word/document.xml")
    root = etree.fromstring(xml)
    total = 0
    for t in root.iter(f"{{{M}}}t"):
        if t.text:
            total += len(t.text)
    return total


def render_pii_jpg(path: str, text: str) -> bool:
    """用本机中文字体把 PII 文本渲染成 JPG（供图片类脱敏测试）。

    返回 True 表示渲染成功；无中文字体时返回 False（调用方应 skip 而非误判）。
    图片为白底黑字、大字号，便于 OCR 稳定读出数字身份证号。
    """
    from PIL import Image, ImageDraw, ImageFont

    try:
        from redact.formats import cnfont
    except Exception:
        return False
    paths = cnfont.pil_font_paths()
    if not paths:
        return False
    img = Image.new("RGB", (1000, 160), (255, 255, 255))
    d = ImageDraw.Draw(img)
    try:
        f = ImageFont.truetype(paths[0], 56)
    except (OSError, IOError):
        return False
    d.text((20, 50), text, fill=(0, 0, 0), font=f)
    img.save(path, "JPEG", quality=95)
    return True


def render_pii_tiff(path: str, pages: int, text: str) -> bool:
    """渲染多页 PII TIFF：每页白底黑字写 text，供多页图片脱敏测试（#358）。

    返回 True 表示渲染成功；无中文字体时返回 False（调用方应 skip 而非误判）。
    所有页写入相同 PII，便于逐帧断言「每页都被脱净」。
    """
    from PIL import Image, ImageDraw, ImageFont

    try:
        from redact.formats import cnfont
    except Exception:
        return False
    paths = cnfont.pil_font_paths()
    if not paths:
        return False
    try:
        f = ImageFont.truetype(paths[0], 56)
    except (OSError, IOError):
        return False
    imgs = []
    for _ in range(max(1, pages)):
        im = Image.new("RGB", (1000, 160), (255, 255, 255))
        d = ImageDraw.Draw(im)
        d.text((20, 50), text, fill=(0, 0, 0), font=f)
        imgs.append(im)
    imgs[0].save(
        path, save_all=True, append_images=imgs[1:],
        format="TIFF", compression="tiff_deflate")
    return True

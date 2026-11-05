"""
构造最小可解析 .docx 的辅助函数（零额外依赖，只用 zipfile + 手写 XML）。

借鉴 ima.copilot 版「自带样本文件」的做法，让我们的测试也能开箱即跑，
不依赖 python-docx 这类额外库。
"""

from __future__ import annotations

import os
import zipfile

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"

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

# -*- coding: utf-8 -*-
"""网页「还原」标签页端到端冒烟：起服务 -> 上传脱敏稿+映射表 -> 还原 -> 下载 zip。"""
import io
import os
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from redact.webgui import launch_web

URL = "http://127.0.0.1:8731/"


def _make_pdf(path, text):
    from reportlab.pdfgen import canvas
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    fonts_dir = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
    cn = None
    for f, idx in (("msyh.ttc", 0), ("simhei.ttf", 0), ("simsun.ttc", 0)):
        p = os.path.join(fonts_dir, f)
        if os.path.isfile(p):
            try:
                pdfmetrics.registerFont(TTFont("CN", p, subfontIndex=idx))
                cn = "CN"; break
            except Exception:
                continue
    c = canvas.Canvas(path, pagesize=(595, 842))
    c.setFont(cn or "Helvetica", 14)
    c.drawString(60, 760, text); c.showPage(); c.save()


def _make_multipart(fields, files, boundary="----WebKitFormBoundaryXYZ"):
    body = io.BytesIO()
    for name, val in fields.items():
        body.write(f"--{boundary}\r\n".encode())
        body.write(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode())
        body.write(val.encode("utf-8") + b"\r\n")
    for name, (fname, data) in files.items():
        body.write(f"--{boundary}\r\n".encode())
        body.write(f'Content-Disposition: form-data; name="{name}"; filename="{fname}"\r\n'.encode())
        body.write(b"Content-Type: application/octet-stream\r\n\r\n")
        body.write(data + b"\r\n")
    body.write(f"--{boundary}--\r\n".encode())
    return body.getvalue(), boundary


def main():
    tmp = tempfile.mkdtemp(prefix="web_restore_smoke_")
    from redact.config import RedactConfig
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.formats import pdf_handler
    import pypdfium2 as pdfium

    src = os.path.join(tmp, "in.pdf")
    red = os.path.join(tmp, "in_脱敏.pdf")
    map_path = os.path.join(tmp, "redact_map.json")
    _make_pdf(src, "执法人员 张  伟 执法证号15060519088 电话13800138000")
    cfg = RedactConfig(strategy="pseudonym", pdf_mode="clean", use_ner="auto", use_ocr=False)
    mapping = MappingStore("")
    engine = RedactionEngine(cfg, logger=lambda m: None)
    pdf_handler.redact_pdf(src, red, engine, mapping, cfg)
    mapping.save(map_path)

    red_bytes = open(red, "rb").read()
    map_bytes = open(map_path, "rb").read()

    t = threading.Thread(target=launch_web, kwargs=dict(host="127.0.0.1", port=8731, open_browser=False), daemon=True)
    t.start()
    time.sleep(1.0)

    # 1) 页面
    with urllib.request.urlopen(URL, timeout=10) as r:
        page = r.read().decode("utf-8", "ignore")
    assert "还原" in page and "脱敏" in page, "页面应包含 脱敏/还原 两个标签页"
    print("[OK] GET / 返回含双标签页的页面")

    # 2) 还原接口
    body, boundary = _make_multipart(
        {"password": ""},
        {"mapping": ("redact_map.json", map_bytes), "files": ("in_脱敏.pdf", red_bytes)},
    )
    req = urllib.request.Request(URL + "api/restore", data=body,
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req, timeout=30) as r:
        resp = r.read().decode("utf-8", "ignore")
    print("[OK] POST /api/restore 返回:", resp[:200])
    assert '"ok": true' in resp or '"ok":true' in resp, "还原接口应返回 ok=true"
    import json
    j = json.loads(resp)
    assert j["ok"] is True, j
    print("[OK] 还原统计:", j.get("stats"))

    # 3) 下载 zip 并校验内含 _还原.pdf，且还原稿里有原文
    dl = urllib.request.urlopen(URL + "/" + j["download"].lstrip("/"), timeout=10).read()
    assert dl[:2] == b"PK", "下载的应是 zip"
    zf = zipfile.ZipFile(io.BytesIO(dl))
    names = zf.namelist()
    print("[OK] 下载 zip 内含:", names)
    assert any("_还原" in n for n in names), "zip 应含 _还原 文件"
    pdf_name = [n for n in names if n.endswith(".pdf")][0]
    restored_pdf = os.path.join(tmp, "restored.pdf")
    with open(restored_pdf, "wb") as fh:
        fh.write(zf.read(pdf_name))
    import pypdfium2 as pdfium
    with pdfium.PdfDocument(restored_pdf) as pdf:
        txt = pdf[0].get_textpage().get_text_range()
    print("[OK] 还原稿文本:", repr(txt))
    assert "15060519088" in txt, "还原稿应含原执法证号"
    print("\n✅ 网页还原标签页端到端通过")


if __name__ == "__main__":
    main()

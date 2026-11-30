# -*- coding: utf-8 -*-
"""三个端到端冒烟工具合一（r492 合并：原 _smoke_web / _smoke_web_restore /
_pdf_restore_smoke 均 0 外部引用，逻辑逐字保留，仅加子命令分发）。

运行：python _smoke_tools.py web | web-restore | pdf
"""
import argparse
import io
import os
import re
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

PORT = 8731
URL = f"http://127.0.0.1:{PORT}/"


def _make_pdf(path, text):
    """r100：跨平台字体夹具，不再只找 Windows 字体 / 回退 Helvetica。"""
    from font_fixture import make_pdf
    make_pdf(path, text)


def smoke_web() -> None:
    """网页界面：起 http.server → 服务页面 → 本机路径脱敏 → 下载 zip。"""
    import json
    import urllib.parse
    from redact import webgui
    from tests import _mkdocx

    tmp = tempfile.mkdtemp(prefix="web_smoke_")
    src = os.path.join(tmp, "决定书.docx")
    _mkdocx.make_docx(src, ["当事人：张  伟", "执法证号 15060519088", "电话138-0013-8000"])

    srv = webgui.ThreadingHTTPServer(("127.0.0.1", PORT), webgui._Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()

    with urllib.request.urlopen(URL, timeout=10) as r:
        page = r.read().decode("utf-8")
    assert "不动脱敏" in page, "页面标题缺失"
    assert r.status == 200
    print("[OK] GET / 返回页面")

    data = json.dumps({"path": src, "strategy": "mask"}).encode("utf-8")
    req = urllib.request.Request(URL + "/api/path", data=data,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        resp = json.loads(r.read().decode("utf-8"))
    assert resp.get("ok") is True, resp
    assert "download" in resp, resp
    print("[OK] POST /api/path 处理成功，输出目录：", resp.get("out_dir"))

    out_docx = os.path.join(os.path.dirname(src), "决定书_脱敏.docx")
    assert os.path.isfile(out_docx), f"输出文件未生成：{out_docx}"
    out_text = _mkdocx.read_docx_text(out_docx)
    assert "15060519088" not in out_text, "输出文件仍含原始证号"
    assert "张  伟" not in out_text, "输出文件仍含原始人名"
    print("[OK] 输出文件已脱敏（无原始证号/人名）")

    with urllib.request.urlopen(URL + resp["download"].lstrip("/"), timeout=10) as r:
        zbytes = r.read()
    assert zbytes[:2] == b"PK", "下载的不是 zip"
    print(f"[OK] GET {resp['download']} 返回 zip（{len(zbytes)} 字节）")

    bad_opts = {"path": src, "strategy": "mask", "pdf_mode": 123,
                "password": 999, "officers": 456, "html": ["<b>x</b>"]}
    req2 = urllib.request.Request(URL + "/api/path",
                                  data=json.dumps(bad_opts).encode("utf-8"),
                                  headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req2, timeout=30) as r:
        resp2 = json.loads(r.read().decode("utf-8"))
    assert resp2.get("ok") is True, resp2
    out_text2 = _mkdocx.read_docx_text(out_docx)
    assert "15060519088" not in out_text2, "杂型 opts 下产物未脱敏"
    print("[OK] 杂型 opts（pdf_mode/password/officers 数字）防错回退并正常脱敏")

    srv.shutdown()
    print("\n网页界面冒烟测试通过。")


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


def smoke_web_restore() -> None:
    """网页还原标签页：上传脱敏稿+映射表 → /api/restore → 下载 zip 校验原文。"""
    import json
    from redact.webgui import launch_web
    from redact.config import RedactConfig
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.formats import pdf_handler
    import pypdfium2 as pdfium

    tmp = tempfile.mkdtemp(prefix="web_restore_smoke_")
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

    t = threading.Thread(target=launch_web,
                         kwargs=dict(host="127.0.0.1", port=PORT, open_browser=False),
                         daemon=True)
    t.start()
    time.sleep(1.0)

    with urllib.request.urlopen(URL, timeout=10) as r:
        page = r.read().decode("utf-8", "ignore")
    assert "还原" in page and "脱敏" in page, "页面应包含 脱敏/还原 两个标签页"
    print("[OK] GET / 返回含双标签页的页面")

    body, boundary = _make_multipart(
        {"password": ""},
        {"mapping": ("redact_map.json", map_bytes), "files": ("in_脱敏.pdf", red_bytes)})
    req = urllib.request.Request(URL + "api/restore", data=body,
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req, timeout=30) as r:
        resp = r.read().decode("utf-8", "ignore")
    print("[OK] POST /api/restore 返回:", resp[:200])
    j = json.loads(resp)
    assert j["ok"] is True, j
    print("[OK] 还原统计:", j.get("stats"))

    dl = urllib.request.urlopen(URL + j["download"].lstrip("/"), timeout=10).read()
    assert dl[:2] == b"PK", "下载的应是 zip"
    zf = zipfile.ZipFile(io.BytesIO(dl))
    names = zf.namelist()
    print("[OK] 下载 zip 内含:", names)
    assert any("_还原" in n for n in names), "zip 应含 _还原 文件"
    pdf_name = [n for n in names if n.endswith(".pdf")][0]
    restored_pdf = os.path.join(tmp, "restored.pdf")
    with open(restored_pdf, "wb") as fh:
        fh.write(zf.read(pdf_name))
    with pdfium.PdfDocument(restored_pdf) as pdf:
        txt = pdf[0].get_textpage().get_text_range()
    print("[OK] 还原稿文本:", repr(txt))
    assert "15060519088" in txt, "还原稿应含原执法证号"
    print("\n网页还原标签页端到端通过")


def smoke_pdf_restore() -> None:
    """PDF clean 真清洗 → 反向还原回原文。"""
    from redact.config import RedactConfig
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.formats import pdf_handler
    import pypdfium2 as pdfium

    def extract(path):
        with pdfium.PdfDocument(path) as pdf:
            return pdf[0].get_textpage().get_text_range()

    tmp = tempfile.mkdtemp(prefix="pdf_restore_smoke_")
    src = os.path.join(tmp, "in.pdf")
    red = os.path.join(tmp, "in_脱敏.pdf")
    back = os.path.join(tmp, "in_还原.pdf")
    map_path = os.path.join(tmp, "redact_map.json")

    _make_pdf(src, "执法人员 张  伟 执法证号15060519088 电话13800138000")
    print("[原] PDF 文本:", repr(extract(src)))

    cfg = RedactConfig(strategy="pseudonym", pdf_mode="clean", use_ner="auto", use_ocr=False)
    mapping = MappingStore("")
    engine = RedactionEngine(cfg, logger=lambda m: None)
    n, notes = pdf_handler.redact_pdf(src, red, engine, mapping, cfg)
    mapping.save(map_path)
    print("[脱敏] 替换", n, "段; 备注:", notes)
    red_txt = extract(red)
    print("[脱敏后] 文本:", repr(red_txt))
    assert "张  伟" not in red_txt, "脱敏后不应残留原名"
    assert "15060519088" not in red_txt, "脱敏后不应残留执法证号"

    cfg2 = RedactConfig(password="")
    mapping2 = MappingStore.load(map_path, "")
    nb, notes2 = pdf_handler.restore_pdf(red, back, mapping2, cfg2)
    print("[还原] 还原", nb, "段; 备注:", notes2)
    back_txt = extract(back)
    print("[还原后] 文本:", repr(back_txt))
    assert "张" in back_txt and "伟" in back_txt, "还原后未恢复原名"
    assert "15060519088" in back_txt, "还原后未恢复执法证号"
    red_officer = re.search(r"执法证号(\d{11})", red_txt)
    red_phone = re.search(r"电话(\d{11})", red_txt)
    if red_officer and red_officer.group(1) != "15060519088":
        assert red_officer.group(1) not in back_txt, "还原后不应残留执法证号假名"
    if red_phone:
        assert red_phone.group(1) not in back_txt, "还原后不应残留电话假名"
    print("\nPDF 真清洗 + 可逆还原闭环通过")


def main() -> None:
    ap = argparse.ArgumentParser(description="端到端冒烟工具集")
    ap.add_argument("kind", choices=("web", "web-restore", "pdf"))
    args = ap.parse_args()
    {"web": smoke_web, "web-restore": smoke_web_restore,
     "pdf": smoke_pdf_restore}[args.kind]()


if __name__ == "__main__":
    main()

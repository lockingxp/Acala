"""临时冒烟测试：真正起一个 http.server，验证网页界面可服务页面并处理本机路径。"""
import json
import os
import sys
import tempfile
import threading
import urllib.request
import urllib.parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from redact import webgui
from tests import _mkdocx

PORT = 8731
URL = f"http://127.0.0.1:{PORT}"


def main():
    tmp = tempfile.mkdtemp(prefix="web_smoke_")
    src = os.path.join(tmp, "决定书.docx")
    _mkdocx.make_docx(src, ["当事人：张  伟", "执法证号 15060519088", "电话138-0013-8000"])

    srv = webgui.ThreadingHTTPServer(("127.0.0.1", PORT), webgui._Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()

    # 1) 页面
    with urllib.request.urlopen(URL + "/", timeout=10) as r:
        page = r.read().decode("utf-8")
    assert "执法案卷脱敏工具" in page, "页面标题缺失"
    assert r.status == 200
    print("[OK] GET / 返回页面")

    # 2) 本机路径处理
    data = json.dumps({"path": src, "strategy": "mask"}).encode("utf-8")
    req = urllib.request.Request(URL + "/api/path", data=data,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        resp = json.loads(r.read().decode("utf-8"))
    assert resp.get("ok") is True, resp
    assert "download" in resp, resp
    print("[OK] POST /api/path 处理成功，输出目录：", resp.get("out_dir"))
    # 报告里会回显「命中原文」用于人工复核，这是预期行为；
    # 真正要校验的是「输出文件」里原始证号已消失。
    out_docx = os.path.join(os.path.dirname(src), "决定书_脱敏.docx")
    assert os.path.isfile(out_docx), f"输出文件未生成：{out_docx}"
    out_text = _mkdocx.read_docx_text(out_docx)
    assert "15060519088" not in out_text, "输出文件仍含原始证号"
    assert "张  伟" not in out_text, "输出文件仍含原始人名"
    print("[OK] 输出文件已脱敏（无原始证号/人名）")

    # 3) 下载 zip
    with urllib.request.urlopen(URL + "/" + resp["download"].lstrip("/"), timeout=10) as r:
        zbytes = r.read()
    assert zbytes[:2] == b"PK", "下载的不是 zip"
    print(f"[OK] GET {resp['download']} 返回 zip（{len(zbytes)} 字节）")

    srv.shutdown()
    print("\n网页界面冒烟测试通过。")


if __name__ == "__main__":
    main()

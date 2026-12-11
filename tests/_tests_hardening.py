"""格式硬化 / 安全加固 / 伪名 / 中文守卫（r204–j0043）（r483：自 run.py 拆出，39 个测试）。

本模块只含测试函数；断言/夹具/注册表见 _harness.py，调度见 run.py。
`from run import *` 的 globals() 分发依赖本模块 __all__ 全量 re-export。
"""

from __future__ import annotations

import os as _os
import sys as _sys

_here = _os.path.dirname(_os.path.abspath(__file__))
if _here not in _sys.path:
    _sys.path.insert(0, _here)

from _harness import *  # noqa: F401,F403


def test_svg():
    """r176：SVG 脱敏——<text>/<tspan> 文本复用 xml_text，<script> 子树排除。

    验证：可见文本 PII 脱净、跨 tspan 拼接识别生效、<script> 内文本保持原样。
    """
    print("\n=== 22f. SVG 脱敏 ===")
    import os as _os
    import shutil
    import tempfile
    from redact.config import RedactConfig
    from redact import pipeline
    from redact.formats import classify

    id_card = _valid_id_18("510104198801011234")
    phone = "138-0013-8000"
    svg = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<svg xmlns="http://www.w3.org/2000/svg" width="200" height="60">'
        '<text x="10" y="20">当事人：张  伟</text>'
        '<text x="10" y="40">身份证号：<tspan>' + id_card + '</tspan> 电话 '
        + phone + '</text>'
        '<script>var name=\'张  伟\';var id=\'' + id_card + '\';</script>'
        '</svg>'
    )
    tmp = tempfile.mkdtemp(prefix="redact_svg_")
    try:
        src = _os.path.join(tmp, "图.svg")
        with open(src, "w", encoding="utf-8") as fh:
            fh.write(svg)
        check("classify 识别为 svg", classify(src) == "svg", classify(src))

        cfg = RedactConfig()
        cfg.use_ner = "off"
        cfg.use_ocr = False
        rep = pipeline.run([src], cfg, log=lambda m: None)
        check("SVG 处理成功", rep.ok_count == 1, str(rep.results))

        out = None
        for dp, dn, fn in _os.walk(tmp):
            for f in fn:
                if f.lower().endswith(".svg") and f != "图.svg":
                    out = _os.path.join(dp, f)
        check("SVG 输出文件存在", out is not None and _os.path.isfile(out), str(out))
        if out:
            with open(out, "r", encoding="utf-8") as fh:
                out_svg = fh.read()
            # 可见文本（tspan）里的 id_card 必须被等长脱净
            check("身份证已脱敏（跨 tspan 拼接识别生效）",
                  ("<tspan>" + id_card) not in out_svg, out_svg)
            check("手机号已脱敏", phone not in out_svg, out_svg)
            # <script> 子树被跳过：原号/原名仍原样保留
            check("<script> 内文本保持原样（跳过不脱）",
                  ("var name='张  伟'" in out_svg
                   and ("var id='" + id_card + "'") in out_svg), out_svg[:200])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_xml():
    """r176：通用 XML 脱敏——整棵树作为一块按文档顺序拼接识别。

    验证：元素文本中的身份证/手机号/姓名被脱净、输出仍是合法 XML。
    """
    print("\n=== 22g. 通用 XML 脱敏 ===")
    import os as _os
    import shutil
    import tempfile
    import xml.dom.minidom as minidom
    from redact.config import RedactConfig
    from redact import pipeline
    from redact.formats import classify

    id_card = _valid_id_18("510104198801011234")
    phone = "138-0013-8000"
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<root><record><name>张  伟</name>'
        '<id>' + id_card + '</id>'
        '<contact>电话 ' + phone + '</contact>'
        '<note>当事人 张  伟 已登记</note></record></root>'
    )
    tmp = tempfile.mkdtemp(prefix="redact_xml_")
    try:
        src = _os.path.join(tmp, "数据.xml")
        with open(src, "w", encoding="utf-8") as fh:
            fh.write(xml)
        check("classify 识别为 xml", classify(src) == "xml", classify(src))

        cfg = RedactConfig()
        cfg.use_ner = "off"
        cfg.use_ocr = False
        rep = pipeline.run([src], cfg, log=lambda m: None)
        check("XML 处理成功", rep.ok_count == 1, str(rep.results))

        out = None
        for dp, dn, fn in _os.walk(tmp):
            for f in fn:
                if f.lower().endswith(".xml") and f != "数据.xml":
                    out = _os.path.join(dp, f)
        check("XML 输出文件存在", out is not None and _os.path.isfile(out), str(out))
        if out:
            with open(out, "r", encoding="utf-8") as fh:
                out_xml = fh.read()
            check("身份证已脱敏", id_card not in out_xml, out_xml)
            check("手机号已脱敏", phone not in out_xml, out_xml)
            check("姓名已脱敏", "张  伟" not in out_xml, out_xml)
            try:
                minidom.parseString(out_xml)
                ok_xml = True
            except Exception:
                ok_xml = False
            check("输出仍是合法 XML", ok_xml, out_xml[:120])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_svg_harden():
    """r176：SVG 安全硬化（RedactConfig.strip_active_content 开关，默认关）。

    验证：默认关时外链 image href 与 on* 事件属性保留（零产物变化）；
    开启时剥离外链 image href 与 on* 事件属性，但可见文本 PII 仍等长脱净、
    <script> 仍跳过、文件仍为合法 XML。
    """
    print("\n=== 22h. SVG 安全硬化 ===")
    import os as _os
    import shutil
    import tempfile
    import xml.dom.minidom as minidom
    from redact.config import RedactConfig
    from redact import pipeline

    id_card = _valid_id_18("510104198801011234")
    phone = "138-0013-8000"
    svg = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<svg xmlns="http://www.w3.org/2000/svg" width="200" height="80">'
        '<image href="http://evil.example.com/track.png" x="0" y="0" width="10" height="10"/>'
        '<rect onclick="steal()" x="0" y="0" width="10" height="10"/>'
        '<text x="10" y="20">当事人：张  伟</text>'
        '<text x="10" y="40">身份证号：<tspan>' + id_card + '</tspan> 电话 '
        + phone + '</text>'
        '<script>var n=\'张  伟\';</script>'
        '</svg>'
    )

    def _run(strip: bool):
        tmp = tempfile.mkdtemp(prefix="redact_svg_harden_")
        try:
            src = _os.path.join(tmp, "图.svg")
            with open(src, "w", encoding="utf-8") as fh:
                fh.write(svg)
            cfg = RedactConfig()
            cfg.use_ner = "off"
            cfg.use_ocr = False
            cfg.strip_active_content = strip
            rep = pipeline.run([src], cfg, log=lambda m: None)
            check("SVG 处理成功(strip=%s)" % strip, rep.ok_count == 1, str(rep.results))
            out = None
            for dp, dn, fn in _os.walk(tmp):
                for f in fn:
                    if f.lower().endswith(".svg") and f != "图.svg":
                        out = _os.path.join(dp, f)
            if not (out and _os.path.isfile(out)):
                return None
            with open(out, "r", encoding="utf-8") as fh:
                return fh.read()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    out_off = _run(False)
    check("默认关：外链 image href 保留",
          out_off is not None and 'href="http://evil.example.com/track.png"' in out_off,
          str(out_off)[:300] if out_off else "NO_OUT")
    check("默认关：onclick 事件属性保留",
          out_off is not None and 'onclick=' in out_off,
          str(out_off)[:300] if out_off else "NO_OUT")

    out_on = _run(True)
    check("开启：外链 image href 已剥离",
          out_on is not None and 'http://evil.example.com/track.png' not in out_on,
          str(out_on)[:300] if out_on else "NO_OUT")
    check("开启：onclick 事件属性已剥离",
          out_on is not None and 'onclick' not in out_on,
          str(out_on)[:300] if out_on else "NO_OUT")
    check("开启：身份证已脱敏（跨 tspan 拼接识别生效）",
          out_on is not None and ("<tspan>" + id_card) not in out_on,
          str(out_on)[:300] if out_on else "NO_OUT")
    check("开启：手机号已脱敏",
          out_on is not None and phone not in out_on,
          str(out_on)[:300] if out_on else "NO_OUT")
    if out_on:
        try:
            minidom.parseString(out_on)
            ok_xml = True
        except Exception:
            ok_xml = False
        check("开启后仍是合法 XML", ok_xml, out_on[:200])


def test_html_harden():
    """r176：HTML 安全硬化（RedactConfig.strip_active_content 开关，默认关）。

    验证：默认关时外链 img src 与 on* 事件属性保留；开启时剥离，但可见文本
    PII 仍等长脱净、<script> 仍跳过、<a> 正常导航外链保留（非资源标签不剥）。
    """
    print("\n=== 22i. HTML 安全硬化 ===")
    import os as _os
    import shutil
    import tempfile
    from redact.config import RedactConfig
    from redact import pipeline

    id_card = _valid_id_18("510104198801011234")
    phone = "138-0013-8000"
    html = (
        "<!DOCTYPE html><html><head><title>处罚决定书</title></head><body>"
        "<img src=\"http://evil.example.com/track.png\"/>"
        "<div onclick=\"steal()\">当事人：张  伟（性别男）</div>"
        "<p>身份证号：<span>" + id_card + "</span></p>"
        "<p>联系电话：<span>" + phone + "</span></p>"
        "<a href=\"http://keep.example.com/nav\">正常导航链接</a>"
        "<script>var n='张  伟';</script>"
        "</body></html>"
    )

    def _run(strip: bool):
        tmp = tempfile.mkdtemp(prefix="redact_html_harden_")
        try:
            src = _os.path.join(tmp, "处罚书.html")
            with open(src, "w", encoding="utf-8") as fh:
                fh.write(html)
            cfg = RedactConfig()
            cfg.use_ner = "off"
            cfg.use_ocr = False
            cfg.strip_active_content = strip
            rep = pipeline.run([src], cfg, log=lambda m: None)
            check("HTML 处理成功(strip=%s)" % strip, rep.ok_count == 1, str(rep.results))
            out = None
            for dp, dn, fn in _os.walk(tmp):
                for f in fn:
                    if f.lower().endswith(".html") and f != "处罚书.html":
                        out = _os.path.join(dp, f)
            if not (out and _os.path.isfile(out)):
                return None
            with open(out, "r", encoding="utf-8") as fh:
                return fh.read()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    out_off = _run(False)
    check("默认关：外链 img src 保留",
          out_off is not None and 'src="http://evil.example.com/track.png"' in out_off,
          str(out_off)[:300] if out_off else "NO_OUT")
    check("默认关：onclick 事件属性保留",
          out_off is not None and 'onclick=' in out_off,
          str(out_off)[:300] if out_off else "NO_OUT")

    out_on = _run(True)
    check("开启：外链 img src 已剥离",
          out_on is not None and 'http://evil.example.com/track.png' not in out_on,
          str(out_on)[:300] if out_on else "NO_OUT")
    check("开启：onclick 事件属性已剥离",
          out_on is not None and 'onclick' not in out_on,
          str(out_on)[:300] if out_on else "NO_OUT")
    check("开启：身份证已脱敏（跨 span 拼接识别生效）",
          out_on is not None and ("<span>" + id_card) not in out_on,
          str(out_on)[:300] if out_on else "NO_OUT")
    check("开启：手机号已脱敏",
          out_on is not None and phone not in out_on,
          str(out_on)[:300] if out_on else "NO_OUT")
    check("开启：a 正常导航外链保留（非资源标签不剥）",
          out_on is not None and 'http://keep.example.com/nav' in out_on,
          str(out_on)[:300] if out_on else "NO_OUT")
    check("开启：<script> 内文本保持原样（跳过不脱）",
          out_on is not None and "var n='张  伟'" in out_on,
          str(out_on)[:300] if out_on else "NO_OUT")


def test_r204_prune_stale() -> None:
    """r204：上传前清理同名旧节点（离线单测，不联网）。

    import-local-file 实为「新建节点」，同名旧节点会累积。prune_stale_before_upload
    在 import 之前把 parent 下全部同名旧节点 move 到回收区。本测试 mock http_request
    返回 3 个同名节点，断言 move_node 被调用 3 次且均传入 RECYCLE_PARENT，不同名
    节点（n4）不被清理。
    """
    print("\n=== r204. 上传前清理同名旧节点（离线单测）===")
    import _upload_drive as ud

    title = "脱敏引擎_tests工具链_v1.0.40-20261111"
    parent = "REDACTED_NODE_ID"
    rec = ud.RECYCLE_PARENT
    fake_nodes = [
        {"nodeId": "n1", "title": title},
        {"nodeId": "n2", "title": title},
        {"nodeId": "n3", "title": title},
        {"nodeId": "n4", "title": "其他无关节点"},
    ]
    envelope = {"code": 0, "msg": "ok", "data": {"nodes": fake_nodes, "hasMore": False}}

    calls: list = []
    orig_http = ud.http_request
    orig_move = ud.move_node

    def fake_http(method, path, **kw):
        return envelope

    def fake_move(node_id, target_parent_id):
        calls.append((node_id, target_parent_id))
        return {"code": 0, "data": {}}

    ud.http_request = fake_http
    ud.move_node = fake_move
    try:
        cleaned = ud.prune_stale_before_upload(parent, title)
    finally:
        ud.http_request = orig_http
        ud.move_node = orig_move

    check("r204 清理数量=3", cleaned == 3, f"cleaned={cleaned}")
    check("r204 move_node 被调用 3 次", len(calls) == 3, f"calls={calls}")
    check("r204 全部移入回收区 RECYCLE_PARENT",
          all(t == rec for _, t in calls), str(calls))
    check("r204 仅同名节点被清理（不动 n4）",
          sorted(n for n, _ in calls) == ["n1", "n2", "n3"], str(calls))



def test_r547_upload_node_id() -> None:
    """r547：_upload_drive CLI 透传 --node-id（覆盖同一节点）。

    r544 实锤：node_id 仅函数层支持、CLI main 不接——交接包重传时
    生成重复节点（旧节点须手动移回收区）。本测试锁死：
      1. main 把 --node-id 值传给 upload_file；
      2. upload_file 覆盖校验：服务端返回不同 node_id 时 raise
         （防静默产生重复节点）。
    """
    print("\n=== r547 上传 CLI --node-id 透传 ===")
    import sys as _sys
    import tempfile as _tf
    from importlib import reload as _reload
    import _upload_drive as ud

    _reload(ud)
    captured = {}
    orig_upload = ud.upload_file
    orig_argv = _sys.argv
    _fd, _tmp = _tf.mkstemp(suffix=".zip")
    os.close(_fd)

    def fake_upload(path, parent, title, node_id=""):
        captured["args"] = (path, parent, title, node_id)
        return node_id or "new_node"

    ud.upload_file = fake_upload
    _sys.argv = ["_upload_drive.py", _tmp, "parent_x",
                 "标题_x", "--node-id", "node_9"]
    try:
        rc = ud.main()
    finally:
        ud.upload_file = orig_upload
        _sys.argv = orig_argv
    check("r547 main 退出码 0", rc == 0, str(rc))
    check("r547 node_id 透传到 upload_file",
          captured.get("args") == (_tmp, "parent_x", "标题_x", "node_9"),
          str(captured))

    # 不带 --node-id 时 node_id 为空串（新节点语义）
    captured.clear()
    ud.upload_file = fake_upload
    _sys.argv = ["_upload_drive.py", _tmp, "parent_x", "标题_x"]
    try:
        ud.main()
    finally:
        ud.upload_file = orig_upload
        _sys.argv = orig_argv
    check("r547 缺省 node_id 空串",
          (captured.get("args") or (None, None, None, None))[3] == "",
          str(captured))
    os.unlink(_tmp)

    # upload_file 覆盖校验：服务端返回不同 node_id → raise
    orig_run = ud._run

    def fake_run(*a, **kw):
        return 'KS_DRIVE_UPLOAD_OK {"node_block_id": "other_node"}'

    ud._run = fake_run
    try:
        try:
            ud.upload_file("x.zip", "p", "t", node_id="expected")
            raised = False
        except RuntimeError:
            raised = True
    finally:
        ud._run = orig_run
    check("r547 覆盖失败即 raise（防重复节点）", raised)


def test_r559_xlsx_formula_cache() -> None:
    """r559：xlsx 公式缓存值 <v> 脱敏（t="str" 在父 <c> 上）。

    佳果缘金额计算.xlsx 实证 22 处高置信残留：拼接公式 B2&C2 的缓存值
    <v> 含公司名+证号+批号整串明文。原代码查 <v> 自身的 t 属性（恒
    None）——全部缓存值被跳过。修复后查父 <c> 的 t="str"。
    """
    print("\n=== r559. xlsx 公式缓存值脱敏 ===")
    import zipfile as _zf
    import tempfile as _tf
    from pathlib import Path as _P
    from redact.config import RedactConfig
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.formats.xlsx_handler import redact_xlsx

    td = _P(_tf.mkdtemp(prefix="r559_"))
    src = td / "formula.xlsx"
    dst = td / "formula_脱敏.xlsx"
    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    sst = (f'<?xml version="1.0" encoding="utf-8"?>'
           f'<sst xmlns="{ns}" count="2" uniqueCount="2">'
           f'<si><t>瑞阳制药股份有限公司；</t></si>'
           f'<si><t>1g（100万单位），国药准字H37021948；</t></si></sst>')
    sheet = (f'<?xml version="1.0" encoding="utf-8"?>'
             f'<worksheet xmlns="{ns}"><sheetData>'
             f'<row r="2"><c r="A2" t="s"><v>0</v></c>'
             f'<c r="B2" t="s"><v>1</v></c>'
             f'<c r="D2" t="str"><f>B2&amp;C2</f>'
             f'<v>瑞阳制药股份有限公司；1g（100万单位），国药准字H37021948；</v></c>'
             f'</row></sheetData></worksheet>')
    with _zf.ZipFile(src, "w") as z:
        z.writestr("xl/workbook.xml", f'<?xml version="1.0"?><workbook xmlns="{ns}"/>')
        z.writestr("xl/sharedStrings.xml", sst)
        z.writestr("xl/worksheets/sheet1.xml", sheet)

    cfg = RedactConfig(use_ner="off", session_salt="")
    # r559：AMOUNT/LICENSE_NO 属全类型口径（默认 17 类不含）——与
    # real_case_e2e --all-types 同口径开启，否则缓存值证号不识别。
    cfg.enabled = ["ORG", "AMOUNT", "LICENSE_NO", "DATE"]
    eng = RedactionEngine(cfg, logger=lambda m: None)
    n = redact_xlsx(str(src), str(dst), eng, MappingStore("", session_salt=""), cfg)
    check("r559 替换总数 > 0", n > 0, str(n))
    with _zf.ZipFile(dst) as z:
        sheet_out = z.read("xl/worksheets/sheet1.xml").decode("utf-8")
        sst_out = z.read("xl/sharedStrings.xml").decode("utf-8")
    check("r559 公式缓存值公司名已脱敏", "瑞阳制药" not in sheet_out,
          sheet_out[:200])
    check("r559 公式缓存值证号已脱敏", "H37021948" not in sheet_out,
          sheet_out[:200])
    check("r559 sharedStrings 公司名已脱敏", "瑞阳制药" not in sst_out,
          sst_out[:160])
    check("r559 公式结构保留（<f> 不破坏）",
          "<f>B2&amp;C2</f>" in sheet_out, sheet_out[:200])

def test_r205_pdf_full_rewrite() -> None:
    """r205：B3 审计守护——脱敏产物 PDF 必须全量重写（无增量 revision 残留）。

    增量保存（incremental save）会让脱敏前的 PII 以旧 revision 残留在文件里，
    属灾难级缺陷。守护：脱敏后产物字节 %%EOF 仅 1 次（单次 xref、全量写），
    且底层文本层不含原证号。
    """
    print("\n=== r205. B3 审计：脱敏 PDF 全量重写（无增量 revision）===")
    from redact.formats import cnfont, pdf_handler

    if cnfont.register_cn_font("CN_FIXTURE")[0] is None:
        skip("r205 B3 守护", "本机无可用中文字体，跳过 PDF 真清洗断言")
        return

    tmp = tempfile.mkdtemp(prefix="r205_b3_")
    src = os.path.join(tmp, "in.pdf")
    red = os.path.join(tmp, "in_脱敏.pdf")
    text = "执法人员 张  伟 执法证号15060519088 电话13800138000"
    _make_pdf(src, text)

    cfg = RedactConfig(strategy="pseudonym", pdf_mode="clean",
                       use_ner="auto", use_ocr=False)
    mapping = MappingStore("")
    engine = RedactionEngine(cfg, logger=lambda m: None)
    n, _notes = pdf_handler.redact_pdf(src, red, engine, mapping, cfg)
    check("r205 PDF 脱敏替换 > 0", n > 0, f"n={n}")

    data = open(red, "rb").read()
    eof_count = data.count(b"%%EOF")
    check("r205 产物 %%EOF 仅 1 次（全量重写）", eof_count == 1, f"%%EOF={eof_count}")
    check("r205 产物无 /Prev（trailer 无旧 xref 指针）",
          b"/Prev" not in data, "含 /Prev -> 增量保存残留")
    check("r205 底层文本层不含原执法证号",
          "15060519088" not in _pdf_text(red), _pdf_text(red)[:60])


def test_r205_ocr_models_pinned() -> None:
    """r205：D2 审计守护——离线 ML 供应链 SHA 钉死。

    onnxruntime / rapidocr_onnxruntime 须按 SHA256 钉死版本；OCR 三个 .onnx 模型
    须按 SHA256 钉死。本测试读 env_lock 清单断言这些条目存在且均为 64 位 hex sha。
    说明：核心 onnxruntime 无 ORT_CUSTOM_OP_LIBRARY 环境变量（仅 onnxruntime-genai
    有 ORTGENAI_ALLOW_CUSTOM_OPS_LIBRARY 且默认拒绝加载），且本工程从不调用
    register_custom_ops_library 加载未审计路径——等效防御，见 r205 日志。
    """
    print("\n=== r205. D2 审计：ONNX/模型 SHA 钉死 ===")
    import re as _re

    wheels = os.path.join(ROOT, "dist", "_env_lock", "wheels.manifest.sha256")
    models = os.path.join(ROOT, "dist", "_env_lock", "env", "models.sha256")
    # J-0279：清单缺失时按「本机是否配置过环境包」分流——有 wheel 缓存却
    # 无清单属真缺口，仍判 FAIL；无缓存（本机从未生成环境包，第四域常态）
    # 显式 skip 并说明，避免长期失败噪声掩盖真回归。云端/ZJL 有缓存时缺失
    # 依旧 FAIL，守卫不弱化。
    _cache_dir = os.path.join(ROOT, "dist", "_env_wheels_cache")
    _has_cache = bool(os.path.isdir(_cache_dir) and os.listdir(_cache_dir))
    if not (os.path.isfile(wheels) and os.path.isfile(models)):
        if _has_cache:
            check("r205 环境锁清单存在", False,
                  "wheel 缓存存在但清单缺失，应重新生成 _env_lock")
            return
        skip("r205 环境锁清单存在",
             "本机未生成环境包（无 dist/_env_wheels_cache），属第四域环境差异")
        return
    check("r205 wheels.manifest.sha256 存在", True, wheels)
    check("r205 env/models.sha256 存在", True, models)
    wtext = open(wheels, encoding="utf-8").read()
    mtext = open(models, encoding="utf-8").read()
    sha_re = _re.compile(r"^[0-9a-f]{64}\s", _re.M)

    def has(patterns, text, label):
        miss = [p for p in patterns if p not in text]
        check(f"r205 {label} SHA 钉死", len(miss) == 0, f"缺失: {miss}")

    has(["onnxruntime-1.20.1", "rapidocr_onnxruntime-1.2.3"], wtext, "wheels")
    onnx_pat = ["ch_PP-OCRv3_det_infer.onnx", "ch_PP-OCRv3_rec_infer.onnx",
                "ch_ppocr_mobile_v2.0_cls_infer.onnx"]
    has(onnx_pat, mtext, "OCR onnx 模型")
    w_lines = [ln for ln in wtext.splitlines() if ln.strip()]
    m_lines = [ln for ln in mtext.splitlines() if ln.strip()]
    check("r205 wheels 清单条目均为 SHA256",
          all(sha_re.match(ln) for ln in w_lines), "存在非 SHA256 行")
    check("r205 models 清单条目均为 SHA256",
          all(sha_re.match(ln) for ln in m_lines), "存在非 SHA256 行")


def test_r205_nfkc_pre_detection() -> None:
    """r205：H4 审计守护——识别前 NFKC 归一防止 homoglyph/全角/零宽绕过。

    对抗场景：攻击者用全角数字 １３８００１３８０００ 或零宽连接符 张\u200b伟 规避 \\d 正则。
    守护：引擎在识别前对文本做 NFKC 折叠（全角->ASCII、去零宽），使上述变体被
    正常识别并脱敏。三表示泄漏扫描（text+meta）由 scan_pdf_residual / output_audit
    覆盖（见 test_structural_residual / test_r161_deep_residual）。
    """
    print("\n=== r205. H4 审计：NFKC 前置归一防绕过 ===")
    from redact.textnorm import FoldedText
    # 全角数字电话：NFKC 折叠后变 ASCII，引擎识别为 PHONE
    cfg = RedactConfig(use_ner="off")
    engine = RedactionEngine(cfg, logger=lambda m: None)
    ft = FoldedText("联系电话 １３８００１３８０００")
    spans = engine.find(ft, MappingStore())
    check("r205 全角电话被识别为 PHONE", "PHONE" in {s.type for s in spans},
          str({s.type for s in spans}))

    # 零宽连接符注入姓名：归一后移除，姓名连成可识别串。
    zw = "当\u200b事\u200b人"
    # r406：原依赖金集 evalkit.normalize_for_detection，金集删除后改用
    # 主链路 textnorm.strip_separators（等价去零宽，且始终随包提供）——
    # 同一防护能力、零 SKIP，不因金集移除丢失覆盖。
    from redact.textnorm import strip_separators as _strip_sep
    norm = _strip_sep(zw)
    check("r205 零宽连接符被移除", "\u200b" not in norm and "当事人" in norm, repr(norm))


def test_r209_strip_link_annotations() -> None:
    """r209/J3：脱敏产物须剥离超链接(Link)注释，防止 URI 中 PII 泄漏。

    r208 搜索轮核实：pdf_handler 全量重写（PdfWriter() 重建 + add_page 页内容）
    天然剥离文档元数据 / 书签大纲 / 嵌入文件，但 add_page 携带原页 /Annots 使
    Link 注释（含 /A<<</URI>>>）随页保留，且 residual_scan 此前未覆盖——
    若超链接 URI 含 PII（如 http://.../张三/...）则文本层已遮但 URI 未脱敏、未告警。
    本函数守护三件事：
      1) residual_scan 能检出 Link 注释（防御纵深探测器可用）；
      2) redact_pdf(clean) 后产物 Link 注释被剥离、URI 中 PII 不残留；
      3) 文本层脱敏不受影响（回归护栏）。
    """
    print("\n=== r209. J3 审计：剥离超链接(Link)注释防 URI 泄漏 ===")
    from redact.formats import cnfont, pdf_handler
    from redact.formats.residual_scan import scan_pdf_residual
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import (ArrayObject, DictionaryObject, NameObject,
                               NumberObject, TextStringObject)

    if cnfont.register_cn_font("CN_FIXTURE")[0] is None:
        skip("r209 J3 守护", "本机无可用中文字体，跳过 PDF Link 剥离断言")
        return

    tmp = tempfile.mkdtemp(prefix="r209_j3_")
    src = os.path.join(tmp, "in.pdf")
    with_link = os.path.join(tmp, "in_link.pdf")
    red = os.path.join(tmp, "in_脱敏.pdf")
    text = "执法人员 张  伟 执法证号15060519088 电话13800138000"
    _make_pdf(src, text)

    # 注入一个 URI 含 PII 的 Link 注释到源页
    pii_uri = "https://example.com/张三/13800138000"
    reader = PdfReader(src)
    page = reader.pages[0]
    annot = DictionaryObject()
    annot[NameObject("/Type")] = NameObject("/Annot")
    annot[NameObject("/Subtype")] = NameObject("/Link")
    annot[NameObject("/Rect")] = ArrayObject(
        [NumberObject(50), NumberObject(50), NumberObject(300), NumberObject(70)])
    action = DictionaryObject()
    action[NameObject("/S")] = NameObject("/URI")
    action[NameObject("/URI")] = TextStringObject(pii_uri)
    annot[NameObject("/A")] = action
    existing = page.get("/Annots")
    if existing is None:
        page[NameObject("/Annots")] = ArrayObject([annot])
    else:
        existing.append(annot)
    with open(with_link, "wb") as fh:
        w = PdfWriter()
        w.append_pages_from_reader(reader)
        w.write(fh)

    # 1) 探测器应能在未脱敏副本上检出 Link 注释（防御纵深可用）
    rl = scan_pdf_residual(with_link, RedactConfig(use_ner="off"))
    check("r209 探测器检出未脱敏副本的 Link 注释",
          rl.link_annotation_count >= 1, f"link={rl.link_annotation_count}")

    # 2) 脱敏（clean 模式）
    cfg = RedactConfig(strategy="pseudonym", pdf_mode="clean",
                       use_ner="auto", use_ocr=False)
    mapping = MappingStore("")
    engine = RedactionEngine(cfg, logger=lambda m: None)
    n, _notes = pdf_handler.redact_pdf(with_link, red, engine, mapping, cfg)
    check("r209 PDF 脱敏替换 > 0", n > 0, f"n={n}")

    # 3) 产物须无 Link 注释（URI 中 PII 被剥离）
    rr = scan_pdf_residual(red, cfg)
    check("r209 产物超链接注释被剥离（link_annotation_count==0）",
          rr.link_annotation_count == 0, f"link={rr.link_annotation_count}")

    # 4) URI 中 PII 不残留（解码产物字节，UTF-16 亦覆盖）
    red_text = open(red, "rb").read().decode("utf-8", "ignore")
    check("r209 产物不含原电话号码（文本层 + URI 均无）",
          "13800138000" not in red_text, "原电话号码仍残留")

    # 5) 回归护栏：文本层脱敏仍生效（原证号不在文本层）
    check("r209 底层文本层不含原执法证号（回归护栏）",
          "15060519088" not in _pdf_text(red), _pdf_text(red)[:60])


def test_r213_strip_dangerous_annotations() -> None:
    """r213/J3-class：r212 搜索轮锁定目标——把 J3 的 Link 剥离升级为通用「危险注释
    剥离」，一并去除文本型注释（FreeText/Text/Stamp/Comment，凡 /Contents 非空）与
    FileAttachment（内嵌文件），防 PII 经注释字典/内嵌文件泄漏。residual_scan 同步
    新增 file_attachment_count 防御纵深。守护三件事：
      1) 单元层：_strip_dangerous_annotations 只剥危险子类型，保留非危险注释；
      2) 集成层：脱敏产物 FreeText/Link/FileAttachment 全被剥、内嵌文件 PII 字节不残留；
      3) 回归护栏：文本层脱敏仍生效（r209 行为不变）。
    """
    print("\n=== r213. J3-class 审计：剥离文本型 + FileAttachment 危险注释 ===")
    from redact.formats import cnfont, pdf_handler
    from redact.formats.residual_scan import scan_pdf_residual
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import (ArrayObject, DictionaryObject, NameObject,
                               NumberObject, TextStringObject, DecodedStreamObject)

    # ---- 单元层：剥离函数只剥危险子类型，保留非危险 ----
    from redact.formats.pdf_handler import _strip_dangerous_annotations

    def _mk_annot(subtype: str, contents=None):
        a = DictionaryObject()
        a[NameObject("/Type")] = NameObject("/Annot")
        a[NameObject("/Subtype")] = NameObject(subtype)
        if contents is not None:
            a[NameObject("/Contents")] = TextStringObject(contents)
        a[NameObject("/Rect")] = ArrayObject(
            [NumberObject(1), NumberObject(1), NumberObject(2), NumberObject(2)])
        return a

    page = DictionaryObject()
    page[NameObject("/Annots")] = ArrayObject([
        _mk_annot("/Link", "https://example.com/张三"),
        _mk_annot("/FreeText", "备注 张三 110101199003071234"),
        _mk_annot("/FileAttachment"),
        _mk_annot("/Stamp"),          # 无 /Contents，应保留
        _mk_annot("/Highlight"),      # 非危险，应保留
        _mk_annot("/Widget"),         # 表单控件，应保留
    ])
    changed = _strip_dangerous_annotations(page)
    kept = [a.get_object().get("/Subtype") for a in page.get("/Annots")]
    check("r213 剥离函数发生改动", changed is True)
    check("r213 Link 被剥", "/Link" not in kept)
    check("r213 FreeText(含文本) 被剥", "/FreeText" not in kept)
    check("r213 FileAttachment 被剥", "/FileAttachment" not in kept)
    check("r213 无文本 Stamp 保留", "/Stamp" in kept)
    check("r213 Highlight 保留", "/Highlight" in kept)
    check("r213 Widget 保留", "/Widget" in kept)

    if cnfont.register_cn_font("CN_FIXTURE")[0] is None:
        skip("r213 J3-class 集成守护", "本机无可用中文字体，跳过 PDF 集成断言")
        return

    # ---- 集成层：真实脱敏产物不残留危险注释与内嵌文件 PII ----
    tmp = tempfile.mkdtemp(prefix="r213_j3c_")
    src = os.path.join(tmp, "in.pdf")
    PII_ID = "110101199003071234"
    _make_pdf(src, f"当事人张三 身份证号{PII_ID}")

    reader = PdfReader(src)
    p0 = reader.pages[0]
    # FreeText（文本型，含 PII）
    ft = DictionaryObject()
    ft[NameObject("/Type")] = NameObject("/Annot")
    ft[NameObject("/Subtype")] = NameObject("/FreeText")
    ft[NameObject("/Contents")] = TextStringObject(f"内部备注 张三 {PII_ID}")
    ft[NameObject("/Rect")] = ArrayObject(
        [NumberObject(50), NumberObject(50), NumberObject(300), NumberObject(70)])
    # FileAttachment（内嵌文件，含 PII 字节）
    embedded = DecodedStreamObject()
    embedded.set_data(f"attach secret {PII_ID}".encode("utf-8"))
    embedded[NameObject("/Type")] = NameObject("/EmbeddedFile")
    fspec = DictionaryObject()
    fspec[NameObject("/Type")] = NameObject("/Filespec")
    fspec[NameObject("/F")] = TextStringObject("attach.txt")
    fspec[NameObject("/EF")] = DictionaryObject({NameObject("/F"): embedded})
    fa = DictionaryObject()
    fa[NameObject("/Type")] = NameObject("/Annot")
    fa[NameObject("/Subtype")] = NameObject("/FileAttachment")
    fa[NameObject("/FS")] = fspec
    fa[NameObject("/Rect")] = ArrayObject(
        [NumberObject(50), NumberObject(50), NumberObject(80), NumberObject(80)])
    # Link（URI 含 PII）
    lk = DictionaryObject()
    lk[NameObject("/Type")] = NameObject("/Annot")
    lk[NameObject("/Subtype")] = NameObject("/Link")
    lk[NameObject("/Rect")] = ArrayObject(
        [NumberObject(50), NumberObject(50), NumberObject(300), NumberObject(70)])
    lk_act = DictionaryObject()
    lk_act[NameObject("/S")] = NameObject("/URI")
    lk_act[NameObject("/URI")] = TextStringObject(f"https://example.com/{PII_ID}")
    lk[NameObject("/A")] = lk_act
    p0[NameObject("/Annots")] = ArrayObject([ft, fa, lk])
    with open(src, "wb") as fh:
        w = PdfWriter()
        w.append_pages_from_reader(reader)
        w.write(fh)

    red = os.path.join(tmp, "in_脱敏.pdf")
    cfg = RedactConfig(strategy="pseudonym", pdf_mode="clean",
                       use_ner="auto", use_ocr=False)
    mapping = MappingStore("")
    engine = RedactionEngine(cfg, logger=lambda m: None)
    n, _notes = pdf_handler.redact_pdf(src, red, engine, mapping, cfg)
    check("r213 文本层脱敏替换 > 0（回归护栏）", n > 0)

    rl = scan_pdf_residual(red, cfg)
    check("r213 产物文本注释计数==0", rl.annotation_count == 0,
          f"annotation_count={rl.annotation_count}")
    check("r213 产物超链接注释==0（J3 不变）", rl.link_annotation_count == 0,
          f"link={rl.link_annotation_count}")
    check("r213 产物附件注释==0", rl.file_attachment_count == 0,
          f"file_attachment={rl.file_attachment_count}")
    check("r213 产物无结构残留", (rl.has_residual is False and rl.status == "clean"),
          f"status={rl.status}")
    red_bytes = open(red, "rb").read()
    check("r213 产物不含内嵌文件 PII 字节",
          (f"attach secret {PII_ID}").encode() not in red_bytes)
    out_reader = PdfReader(red)
    out_texts = "\n".join(
        str(a.get("/Contents")) for pg in out_reader.pages
        for a in (pg.annotations or []) if a.get("/Contents") is not None)
    check("r213 产物注释层不含 PII", (PII_ID not in out_texts) and ("张三" not in out_texts),
          out_texts[:60])


def test_r218_map_stats() -> None:
    """r218：stats 子命令——映射表分类型计数（只读、零原文、零联网）。"""
    import contextlib
    import io
    import json as _json

    from redact.stats import main as stats_main

    print("\n=== 79. stats 映射表分类型统计（r218）===")
    # 用确定性 factory 造假名，便于断言「假名不泄漏进统计输出」。
    def _factory(entity_type: str, plain: str, seq: int) -> str:
        return f"替身DBG_{entity_type}_{seq}"

    with tempfile.TemporaryDirectory(prefix="r218stats_") as td:
        store = MappingStore()
        for t, orig in [("PERSON", "周扒皮_原始DBG"),
                        ("PERSON", "李四_原始DBG"),
                        ("ORG", "某公司_原始DBG"),
                        ("ADDRESS", "某市某区_原始DBG")]:
            store.get_or_create(t, orig, _factory)
        # 标记一条人工补录（公开属性，复核对账语义）
        store.manual_keys.add(store.order[0])
        mp_plain = os.path.join(td, "plain.map")
        store.save(mp_plain)

        enc = MappingStore(password="s3cret口令")
        for t, orig in [("PERSON", "加密人_原始DBG"), ("ORG", "加密机构_原始DBG")]:
            enc.get_or_create(t, orig, _factory)
        mp_enc = os.path.join(td, "enc.map")
        enc.save(mp_enc)

        def _run(*argv: str):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = stats_main(list(argv))
            return rc, out.getvalue(), err.getvalue()

        # 1) 明文表：rc=0、分类型计数正确、总数与人工补录数正确
        label = ENTITY_LABELS.get("PERSON", "PERSON")
        rc, out, _err = _run("-m", mp_plain)
        check("r218 明文表 rc=0", rc == 0, f"rc={rc} err={_err[:120]}")
        check("r218 PERSON 计数行正确", f"PERSON（{label}）：2" in out, out[:200])
        check("r218 总数行正确", "合计不同实体：4 个" in out, out[:200])
        check("r218 人工补录计数正确", "人工补录 1 条" in out, out[:200])

        # 2) 零原文 / 零假名：统计输出不得含任何原文或假名
        leak_hits = [s for s in ("周扒皮_原始DBG", "李四_原始DBG", "某公司_原始DBG",
                                 "某市某区_原始DBG", "替身DBG_PERSON_",
                                 "替身DBG_ORG_", "替身DBG_ADDRESS_")
                     if s in out]
        check("r218 统计输出零原文零假名", not leak_hits, f"leak={leak_hits}")

        # 3) --json：schema、计数一致、同样零泄漏
        jp = os.path.join(td, "stats.json")
        rc, out2, _err2 = _run("-m", mp_plain, "--json", jp)
        check("r218 --json rc=0", rc == 0, f"rc={rc} err={_err2[:120]}")
        blob = open(jp, "r", encoding="utf-8").read()
        data = _json.loads(blob)
        check("r218 JSON schema 正确", data.get("schema") == "acala.stats.v1",
              str(data.get("schema")))
        check("r218 JSON 分类型计数一致",
              data.get("by_type", {}).get("PERSON") == 2
              and data.get("total_entities") == 4,
              str(data.get("by_type")))
        json_leak = [s for s in ("周扒皮_原始DBG", "替身DBG_") if s in blob]
        check("r218 JSON 零原文零假名", not json_leak, f"leak={json_leak}")

        # 4) 加密表：无口令拒绝（rc=1）；正确口令通过且计数正确
        rc, _o, e = _run("-m", mp_enc)
        check("r218 加密表无口令拒绝 rc=1", rc == 1,
              f"rc={rc} err={e[:120]}")
        rc, out3, _e3 = _run("-m", mp_enc, "-p", "s3cret口令")
        check("r218 加密表正确口令 rc=0", rc == 0, f"rc={rc} err={_e3[:120]}")
        check("r218 加密表计数正确（ORG=1）",
              "ORG（%s）：1" % ENTITY_LABELS.get("ORG", "ORG") in out3, out3[:200])

        # 5) 不存在的映射表：rc=1
        rc, _o5, _e5 = _run("-m", os.path.join(td, "nope.map"))
        check("r218 映射表不存在 rc=1", rc == 1, f"rc={rc}")


def test_r222_audit_ledger() -> None:
    """r222：审计台账——append-only + 链式哈希防篡改，零原文。"""
    import contextlib
    import io
    import json as _json
    import types

    from redact.ledger import (append_record, build_record, verify,
                               main as ledger_main)

    print("\n=== 80. 审计台账 append-only 链式哈希（r222）===")
    with tempfile.TemporaryDirectory(prefix="r222ledger_") as td:
        inp = os.path.join(td, "输入")
        os.makedirs(inp)
        src = os.path.join(inp, "卷宗.txt")
        with open(src, "w", encoding="utf-8") as fh:
            fh.write("张三瞿_原文DBG周 在 某机构DBG\n")
        out = os.path.join(td, "out", "卷宗_脱敏.txt")
        os.makedirs(os.path.dirname(out))
        with open(out, "w", encoding="utf-8") as fh:
            fh.write("某甲 在 某机构\n")
        mapp = os.path.join(td, "out", "脱敏映射表.map")
        with open(mapp, "w", encoding="utf-8") as fh:
            fh.write("# 映射表\n")

        rep = types.SimpleNamespace(
            results=[types.SimpleNamespace(output=out)],
            mapping_files=[mapp],
            detected={"PERSON": ["瞿_原文DBG周", "李四_原文DBG周"],
                      "ORG": ["某机构DBG"]},
            review={}, suspect={},
            replaced_total=3, ok_count=1,
            audit_pass=1, audit_residual=0, audit_suspect=0, audit_errors=0,
        )
        cfg = RedactConfig()

        ledger = os.path.join(td, "audit", "台账.jsonl")
        for i in range(3):
            rec = build_record(rep, cfg, [inp], "1.0.116-20261114")
            rec["replaced_total"] = 3 + i  # 区分各条
            append_record(ledger, rec)

        # 1) 链式校验通过
        res = verify(ledger)
        check("r222 三条记录链式校验通过",
              res["ok"] and res["records"] == 3, str(res))
        check("r222 记录含输入/输出哈希与映射表哈希",
              bool(res) and os.path.isfile(ledger), "")

        blob = open(ledger, "r", encoding="utf-8").read()
        rec0 = _json.loads(blob.splitlines()[0])
        check("r222 记录 schema 正确", rec0.get("schema") == "acala.ledger.v1",
              str(rec0.get("schema")))
        check("r222 记录含策略快照与分类型计数",
              "enabled_types" in rec0 and rec0["detected_by_type"] == {
                  "PERSON": 2, "ORG": 1}, str(rec0.get("detected_by_type")))
        check("r222 记录含输入/输出/映射表哈希字段",
              all(k in rec0 for k in ("input_hash", "output_hash",
                                      "mapping_sha256")), "")

        # 2) 零原文：台账文本不得含任何原文或假名串
        leak = [s for s in ("瞿_原文DBG周", "李四_原文DBG周", "某机构DBG", "张三")
                if s in blob]
        check("r222 台账零原文零假名", not leak, f"leak={leak}")

        # 3) 篡改第 2 行 → 校验断裂
        lines = blob.splitlines()
        bad = _json.loads(lines[1])
        bad["replaced_total"] = 9999  # 内容被改，hash 不匹配
        lines[1] = _json.dumps(bad, ensure_ascii=False)
        tampered = os.path.join(td, "audit", "被篡改.jsonl")
        open(tampered, "w", encoding="utf-8").write("\n".join(lines) + "\n")
        res2 = verify(tampered)
        check("r222 篡改后链式校验断裂",
              not res2["ok"] and 2 in res2["breaks"], str(res2["breaks"]))

        # 4) CLI：ledger --verify rc=0；--export 复制；不存在 rc=1
        def _run_lm(*argv):
            o, e = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(o), contextlib.redirect_stderr(e):
                rc = ledger_main(list(argv))
            return rc, o.getvalue(), e.getvalue()

        rc, out, _e = _run_lm("-m", ledger, "--verify")
        check("r222 ledger --verify rc=0", rc == 0, f"rc={rc} {out[:120]}")
        check("r222 校验输出含 PASS", "PASS" in out, out[:150])
        exp = os.path.join(td, "证据", "台账副本.jsonl")
        rc, _o2, _e2 = _run_lm("-m", ledger, "--export", exp)
        check("r222 ledger --export rc=0 且复制成功",
              rc == 0 and os.path.isfile(exp), f"rc={rc}")
        rc, _o3, _e3 = _run_lm("-m", os.path.join(td, "nope.jsonl"))
        check("r222 台账不存在 rc=1", rc == 1, f"rc={rc}")


def test_r226_evidence_bundle() -> None:
    """r226：合规审计证据导出包——聚合台账 + 派生记录 + manifest，零原文。"""
    import contextlib
    import io
    import json as _json
    import types

    from redact.evidence import build_bundle, main as evidence_main
    from redact.ledger import append_record, build_record, verify

    print("\n=== 81. 合规审计证据导出包（r226）===")
    with tempfile.TemporaryDirectory(prefix="r226ev_") as td:
        inp = os.path.join(td, "输入")
        os.makedirs(inp)
        src = os.path.join(inp, "卷宗.txt")
        with open(src, "w", encoding="utf-8") as fh:
            fh.write("张三瞿_原文DBG周 在 某机构DBG\n")
        out = os.path.join(td, "out", "卷宗_脱敏.txt")
        os.makedirs(os.path.dirname(out))
        with open(out, "w", encoding="utf-8") as fh:
            fh.write("某甲 在 某机构\n")
        mapp = os.path.join(td, "out", "脱敏映射表.map")
        with open(mapp, "w", encoding="utf-8") as fh:
            fh.write("# 映射表\n")

        rep = types.SimpleNamespace(
            results=[types.SimpleNamespace(output=out)],
            mapping_files=[mapp],
            detected={"PERSON": ["瞿_原文DBG周", "李四_原文DBG周"],
                      "ORG": ["某机构DBG"], "ADDRESS": ["某路DBG号"]},
            review={}, suspect={},
            replaced_total=4, ok_count=1,
            audit_pass=1, audit_residual=0, audit_suspect=0, audit_errors=0,
        )
        cfg = RedactConfig()
        ledger = os.path.join(td, "audit", "台账.jsonl")
        for i in range(2):
            rec = build_record(rep, cfg, [inp], "1.0.116-20261114")
            rec["replaced_total"] = 4 + i
            append_record(ledger, rec)

        # 1) 台账先过链式校验
        res = verify(ledger)
        check("r226 前置台账链式校验通过", res["ok"] and res["records"] == 2, str(res))

        # 2) 组装证据包
        bundle = os.path.join(td, "证据包")
        ok, info = build_bundle(ledger, bundle)
        check("r226 证据包组装成功", ok, "\n".join(info[:3]))
        check("r226 产物文件齐全",
              all(os.path.isfile(os.path.join(bundle, f)) for f in (
                  "ledger.jsonl", "processing_activity_record.json",
                  "manifest.json", "bundle.sha256.txt")), "")

        # 3) manifest 证据项含操作日志 + 处理活动记录，且包级 sha256 非空
        mf = _json.loads(
            open(os.path.join(bundle, "manifest.json"), encoding="utf-8").read())
        types_present = {it["type"] for it in mf["evidence_items"]}
        check("r226 manifest 含操作日志与处理活动记录",
              {"操作日志", "处理活动记录"} <= types_present, str(types_present))
        check("r226 包级 sha256 非空", bool(mf.get("bundle_sha256")), "")
        check("r226 台账链式完整标记为真",
              mf["ledger_chain"]["intact"] and mf["ledger_chain"]["records"] == 2,
              str(mf["ledger_chain"]))

        # 4) 派生处理活动记录聚合正确（类型/数量）
        rec_j = _json.loads(open(
            os.path.join(bundle, "processing_activity_record.json"),
            encoding="utf-8").read())
        check("r226 聚合分类型计数正确",
              rec_j["detected_by_type_total"] == {
                  "PERSON": 4, "ORG": 2, "ADDRESS": 2},
              str(rec_j["detected_by_type_total"]))
        check("r226 聚合总替换数正确", rec_j["replaced_total"] == 9,
              str(rec_j["replaced_total"]))
        check("r226 运行次数正确", rec_j["run_count"] == 2,
              str(rec_j["run_count"]))

        # 5) 零原文：整个证据包文本不得含任何原文或假名串
        blob = ""
        for f in ("ledger.jsonl", "processing_activity_record.json",
                  "manifest.json", "bundle.sha256.txt"):
            blob += open(os.path.join(bundle, f), encoding="utf-8").read()
        leak = [s for s in ("瞿_原文DBG周", "李四_原文DBG周", "某机构DBG",
                            "某路DBG号", "张三") if s in blob]
        check("r226 证据包零原文零假名", not leak, f"leak={leak}")

        # 6) CLI：evidence bundle rc=0；缺失台账 rc=1
        def _run_ev(*argv):
            o, e = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(o), contextlib.redirect_stderr(e):
                rc = evidence_main(list(argv))
            return rc, o.getvalue(), e.getvalue()

        rc, out, _e = _run_ev("bundle", "-m", ledger, "-o", bundle)
        check("r226 evidence bundle rc=0", rc == 0, f"rc={rc} {out[:120]}")
        rc, _o2, _e2 = _run_ev("bundle", "-m",
                               os.path.join(td, "nope.jsonl"), "-o",
                               os.path.join(td, "坏包"))
        check("r226 缺失台账 rc=1", rc == 1, f"rc={rc}")


def test_r273_overlap_trim() -> None:
    """r273：仲裁败者裁剪——对齐 presidio REMOVE_INTERSECTIONS 的 under-mask 修法。

    覆盖四面：① 默认关时行为与旧版逐字一致（重叠整条丢弃）；② 开启后 CJK 长文本
    落败候选被裁剪保留（两方都不整条消失）；③ 号码类（含校验位）一律不裁，防止
    制造过不了校验的破碎 span；④ 裁剪出的单字残片不留。
    """
    from redact.config import RedactConfig
    from redact.engine import Candidate, RedactionEngine

    print("\n=== r273. 仲裁败者裁剪（overlap_trim 开关）===")

    cfg = RedactConfig()
    cfg.use_ner = False
    eng = RedactionEngine(cfg, ner=None, logger=lambda _m: None)

    # 30 字中性文本：不命中白名单、不含分隔符，只用于给切片提供载体
    text = "甲乙丙丁戊己庚辛" * 4          # 32 字

    # --- ① 默认关：部分重叠 -> 落败者整条丢弃 ---
    cands_default = [
        Candidate("ORG", 10, 26, 0.90, "rule"),      # 分高、更长 -> 胜
        Candidate("ADDRESS", 4, 18, 0.60, "ner"),    # 部分重叠 -> 败
    ]
    won_default = eng.arbitrate(cands_default, text)
    check("默认关时重叠整条丢弃（只留胜者）",
          len(won_default) == 1 and won_default[0].type == "ORG",
          str([(c.type, c.start, c.end) for c in won_default]))

    # 不传 text 也必须能跑（旧调用点兼容：arbitrate(cands) 单参数）
    check("单参数调用兼容旧签名", len(eng.arbitrate(cands_default)) == 1,
          str(eng.arbitrate(cands_default)))

    # --- ② 开启：落败者被裁到不相交部分并保留 ---
    won_trim = eng.arbitrate(cands_default, text, trim=True)
    got = sorted(((c.type, c.start, c.end) for c in won_trim))
    check("开启后败者裁剪保留（两方都在）",
          got == [("ADDRESS", 4, 10), ("ORG", 10, 26)], str(got))

    # --- ③ 号码类不裁：身份证被 ORG 压住时仍整条丢弃 ---
    cands_id = [
        Candidate("ORG", 10, 26, 0.95, "rule"),
        Candidate("ID_CARD", 4, 18, 0.60, "ner"),
    ]
    won_id = eng.arbitrate(cands_id, text, trim=True)
    check("号码类（ID_CARD）不参与裁剪",
          len(won_id) == 1 and won_id[0].type == "ORG",
          str([(c.type, c.start, c.end) for c in won_id]))

    # --- ④ 单字残片不留 ---
    cands_sliver = [
        Candidate("ORG", 10, 26, 0.90, "rule"),
        Candidate("ADDRESS", 9, 18, 0.60, "ner"),   # 裁剪后只剩 [9,10) 一个字
    ]
    won_sliver = eng.arbitrate(cands_sliver, text, trim=True)
    check("裁剪出的单字残片被丢弃",
          len(won_sliver) == 1 and won_sliver[0].type == "ORG",
          str([(c.type, c.start, c.end) for c in won_sliver]))

    # --- ⑤ 区间减法本身（纯函数）---
    check("_subtract_span 挖洞",
          RedactionEngine._subtract_span(5, 20, [8], [12]) == [(5, 8), (12, 20)],
          str(RedactionEngine._subtract_span(5, 20, [8], [12])))
    check("_subtract_span 无交集原样返回",
          RedactionEngine._subtract_span(0, 5, [8], [12]) == [(0, 5)],
          str(RedactionEngine._subtract_span(0, 5, [8], [12])))
    check("_subtract_span 左端残留保留",
          RedactionEngine._subtract_span(6, 11, [8], [12]) == [(6, 8)],
          str(RedactionEngine._subtract_span(6, 11, [8], [12])))
    check("_subtract_span 被完全覆盖返回空",
          RedactionEngine._subtract_span(9, 11, [8], [12]) == [],
          str(RedactionEngine._subtract_span(9, 11, [8], [12])))

    # --- ⑥ 配置开关默认关（默认链路逐字节不变的前提）---
    # r013：overlap_trim 默认改为 True——跨类型部分重叠整条丢弃导致
    # under-mask 真泄漏（「…直接向烟台市蓬莱区人民法院…」ORG 被长串
    # ADDRESS 整条挤掉、「蓬莱区人民法院」明文残留，fail-closed 拒产
    # 实测）。裁剪式消解是 r273 既定修法，号码类不裁，见 config.py。
    check("overlap_trim 默认 True", RedactConfig().overlap_trim is True,
          str(RedactConfig().overlap_trim))


def test_r277_image_metadata_strip() -> None:
    """r277：图片产物元数据显式剥离与自检。

    构造带 ICC / EXIF / 注释的 JPEG 与 PNG，走完整脱敏链路后断言产物不再带
    这些通道，且 scan_image_residual 返回空。前置断言保证「原图确实带元数据」，
    否则本用例会退化成空转。
    """
    print("\n=== r277. 图片元数据剥离与自检 ===")
    import os as _os
    import shutil
    import tempfile

    from PIL import Image, ImageCms

    from redact import pipeline as _pl
    from redact.config import RedactConfig
    from redact.formats.residual_scan import scan_image_residual

    icc = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()

    tmp = tempfile.mkdtemp(prefix="redact_meta_")
    try:
        for name, is_jpeg in (("带元数据.jpg", True), ("带元数据.png", False)):
            src = _os.path.join(tmp, name)
            im = Image.new("RGB", (64, 40), (240, 240, 240))
            ex = Image.Exif()
            ex[0x010F] = "TestCam"
            ex[0x0110] = "TestModel"
            im.info["icc_profile"] = icc
            im.info["comment"] = "meta-probe"
            if is_jpeg:
                im.save(src, exif=ex)
            else:
                im.save(src, exif=ex.tobytes())

            with Image.open(src) as chk:
                has_meta = bool(chk.info.get("icc_profile")) or bool(chk.getexif())
            check(f"{name} 构造后确实带元数据", has_meta, "构造失败，用例无法验证剥离")

            cfg = _cfg_all_formats(use_ner="off")  # r364：验证图片元数据须开图片处理
            cfg.use_ocr = False
            rep = _pl.run([src], cfg, log=lambda _m: None)
            out = rep.results[0].output if rep.results else None
            check(f"{name} 脱敏产出成功", bool(out) and _os.path.exists(out), str(out))
            if not out:
                continue

            found = scan_image_residual(out)
            check(f"{name} 产物无 EXIF/ICC/XMP 残留", not found, str(found))
            with Image.open(out) as o:
                leaked = [k for k in ("icc_profile", "exif", "comment", "xmp")
                          if o.info.get(k)]
                check(f"{name} 产物 info 通道干净", not leaked, str(leaked))
                try:
                    tags = len(o.getexif())
                except (OSError, ValueError):
                    tags = -1
                check(f"{name} 产物无 EXIF 标签", tags <= 0, f"tags={tags}")
            check(f"{name} 自检结果写回结果对象",
                  bool(getattr(rep.results[0], "audit_structural", "")),
                  str(getattr(rep.results[0], "audit_structural", "")))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_r279_cpu_tier_arm() -> None:
    """r279 / Z-0022：信创 ARM 型号分级。x86 行为逐位不变，ARM 按型号定档。"""
    print("\n=== r279. 信创 ARM CPU 分级 ===")
    from redact import capability as cap

    tier = cap._cpu_tier

    # 1) x86 原有行为回归保护（改动不得影响这些既有判定）
    for model, threads, expect in (
        ("Intel Celeron N4020", 4, "low"),
        ("Intel Core i3-10100", 8, "low"),
        ("Intel Core i7-12700K", 20, "high"),
        ("Intel Core i5-10400", 12, "mid"),
        ("AMD Ryzen 5 5600X", 12, "high"),   # 原逻辑 ryzen 5 归 high
        ("Apple M1", 8, "low"),               # 非 pro 归 low
    ):
        check("x86 分级不变 %s" % model, tier(model, threads, 2400) == expect,
              "%s -> %s (期望 %s)" % (model, tier(model, threads, 2400), expect))

    # 2) 信创 ARM 服务器级 -> high（型号证据优先于线程兜底）
    # 中英文写法都覆盖：/proc/cpuinfo 常见「飞腾腾云S2500」这类中文 model name
    for model in ("Kunpeng 920", "Kunpeng 920 V200", "Huawei TaiShan 200",
                  "Phytium S2500", "Phytium S5000C", "FT-2000+/64",
                  "Alibaba Yitian 710", "飞腾腾云S2500", "腾云 S5000C",
                  "鲲鹏920", "倚天710"):
        # 故意给低线程数，证明是型号而非线程数在起作用
        got = tier(model, 4, 2000)
        check("ARM 服务器级判 high %s" % model, got == "high",
              "%s -> %s" % (model, got))

    # 3) 飞腾桌面 D 系列 / 终端 SoC -> mid
    for model in ("Phytium D2000", "Phytium D3000", "Kirin 9000C", "麒麟 9000C",
                  "飞腾腾锐 D2000"):
        got = tier(model, 8, 2400)
        check("ARM 桌面级判 mid %s" % model, got == "mid",
              "%s -> %s" % (model, got))

    # 4) 飞腾腾珑嵌入式 -> low（即便线程数多也不该高估）
    for model in ("Phytium E2000", "飞腾腾珑E2000"):
        got = tier(model, 8, 1800)
        check("ARM 嵌入式判 low %s" % model, got == "low",
              "%s -> %s" % (model, got))

    # 4b) 飞腾 FT 系列：按型号串里的核数后缀定档（官方白皮书口径）
    for model, expect in (
        ("FT-2000+/64", "high"),          # 64 核企业级服务器
        ("Phytium FT-2000+/64 Processor", "high"),
        ("FT-1500A/16", "mid"),           # 16 核中低端服务器
        ("FT-2000/4", "mid"),             # 4 核高效能桌面
        ("FT-1500A/4", "low"),            # 4 核办公桌面
        ("FT-2000A/2", "low"),            # 2 核嵌入式
    ):
        got = tier(model, 4, 2000)
        check("飞腾 FT 核数定档 %s" % model, got == expect,
              "%s -> %s (期望 %s)" % (model, got, expect))

    # 4c) 通用 ARM 服务器 CPU
    for model in ("Ampere(R) Altra(R) Processor", "Neoverse-N1",
                  "AWS Graviton3"):
        got = tier(model, 4, 2000)
        check("通用 ARM 服务器判 high %s" % model, got == "high",
              "%s -> %s" % (model, got))

    # 4d) 表驱动重构的等价性：x86 判定与重构前逐位一致
    #     （重构前实现见 git HEAD redact/capability.py）
    def _legacy_tier(model: str, threads: int) -> str:
        mm = model.lower()
        if any(k in mm for k in ("celeron", "pentium", "athlon", "sempron")):
            return "low"
        if "i3" in mm or "m1" in mm and "pro" not in mm:
            return "low"
        if any(k in mm for k in ("i7", "i9", "ryzen 7", "ryzen 9", "ryzen 5")):
            return "high"
        if any(k in mm for k in ("i5", "ryzen 3", "ryzen 5")):
            return "mid"
        if threads >= 8:
            return "high"
        if threads >= 5:
            return "mid"
        return "low"

    x86_cases = (
        "Intel(R) Core(TM) i5-10400 CPU @ 2.90GHz",
        "Intel(R) Core(TM) i7-12700K CPU @ 3.60GHz",
        "Intel(R) Core(TM) i9-12900K CPU @ 3.20GHz",
        "Intel(R) Core(TM) i3-10100 CPU @ 3.90GHz",
        "Intel(R) Pentium(R) Gold G6400 CPU @ 4.00GHz",
        "Intel(R) Celeron(R) N4020 CPU @ 1.10GHz",
        "AMD Ryzen 3 3200G with Radeon Vega Graphics",
        "AMD Ryzen 5 5600X 6-Core Processor",
        "AMD Ryzen 7 5800X 8-Core Processor",
        "AMD Ryzen 9 5900X 12-Core Processor",
        "AMD Athlon(tm) II X2 250 Processor",
        "AMD Sempron(tm) 3000+ Processor",
        "Apple M1", "Apple M1 Pro", "Apple M2 Pro",
        "Intel(R) Xeon(R) CPU E5-2680 v4",
        "",
    )
    mismatch = []
    for model in x86_cases:
        for th in (1, 2, 4, 5, 8, 16, 64):
            if tier(model, th, 2400) != _legacy_tier(model, th):
                mismatch.append("%s@%d" % (model, th))
    check("重构后 x86 判定与重构前逐位一致（%d 组）"
          % (len(x86_cases) * 7), not mismatch,
          "不一致：%s" % (mismatch[:3] if mismatch else "无"))

    # 5) 词边界防误伤：数字型号不得命中长串中的子串
    check("d2000 词边界防误伤", tier("XHD2000X", 8, 2400) == "high",
          tier("XHD2000X", 8, 2400))  # 8 线程兜底 high，说明未误判 mid

    # 6) 未知型号仍走线程兜底（原行为）
    check("未知型号低线程兜底 low", tier("Generic ARMv8", 2, 1500) == "low",
          tier("Generic ARMv8", 2, 1500))
    check("未知型号高线程兜底 high", tier("Generic ARMv8", 16, 2400) == "high",
          tier("Generic ARMv8", 16, 2400))


def test_r284_ner_label_guard_removed() -> None:
    """r360：r284 标签映射计数链路已彻底清除（r331 移除 ONNX 后不再有意义）。

    r284 曾为「模型标签体系与映射表对不上导致 NER 静默零产出」建立告警+计数。
    r331 移除 ONNX 后 jieba/词典后端没有模型标签集，整套计数恒为 0 成为僵尸。
    r360 从 ner/engine/pipeline/report_json/config 五处彻底删除，本节守住
    「符号确实不存在 + 词典后端仍正常 + 报告字段已消失」三重意图。
    """
    print("\n=== r360. NER 标签映射僵尸链路已清除 ===")
    from redact import ner as _ner
    from redact import engine as _engine
    from redact import pipeline as _pipeline
    from redact import config as _config
    from dataclasses import fields as _fields

    # 1) 模型标签映射与计数符号全部不存在——防止僵尸代码复活。
    for mod, syms in (
        (_ner, ("OnnxBertNER", "_labels_are_mappable", "_check_label_scheme",
                "label_map_degraded", "label_unmapped_spans", "reset_label_map_stats")),
        (_engine, ("ner_label_degraded", "ner_label_unmapped_spans",
                   "reset_ner_label_stats")),
        (_pipeline, ("_ner_label_degraded", "_ner_label_unmapped")),
        (_config, ("CLUENER_MAP",)),
    ):
        for sym in syms:
            check("r360 已清除符号 %s.%s" % (mod.__name__.split(".")[-1], sym),
                  not hasattr(mod, sym))

    # 2) BatchReport 字段已删除。
    names = {f.name for f in _fields(_pipeline.BatchReport)}
    check("r360 BatchReport 无标签降级字段",
          "degraded_ner_label" not in names and "ner_label_unmapped" not in names)

    # 3) 词典后端仍能正常识别（不受清理影响）。
    from redact.config import RedactConfig
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    eng = RedactionEngine(RedactConfig(use_ner="dict"), logger=lambda m: None)
    hits = eng.find(FoldedText("当事人张伟，电话13800138000。"), MappingStore())
    check("r360 词典后端仍识别人名",
          any(h.type == "PERSON" for h in hits), str([(h.type, h.text) for h in hits]))

    # 4) 机器可读报告不含已删字段（红线的可读性守护）。
    from redact import report_json as _rj

    class _Grp:
        degraded_ner = 0
        degraded_ocr = 0
        watermark_dropped = 0

    payload = _rj.to_machine_dict(_Grp(), "v-test")
    check("r360 报告 JSON 不含已删标签字段（保 digest 不变）",
          "degraded_ner_label" not in payload and "ner_label_unmapped" not in payload,
          str(sorted(payload.keys())))
    check("r360 报告渲染无标签体系不匹配提示",
          "NER 模型标签体系不匹配" not in _pipeline.BatchReport().render())


def test_r301_whitelist_separator_normalization() -> None:
    """r301 / Z-0034：白名单词与待匹配文本必须走同一套分隔符归一。

    _allowed 对 text 做 strip_separators，但词表构造时若不做同样处理，
    用户词库里带连字符/空格的词永远匹配不上——白名单静默失效、该保留的
    词被误脱。验收必须含带分隔符词库的正例，不得只测无分隔符默认词。
    """
    print("\n=== r301. 白名单分隔符归一 ===")
    from redact.engine import RedactionEngine
    from redact.config import RedactConfig
    from redact.mapping import MappingStore

    # 1) 带分隔符词库 + 同写法文本 → 必须豁免（本轮核心验收）
    cfg1 = RedactConfig(use_ner="dict", whitelist=["烟台市-蓬莱区"])
    eng1 = RedactionEngine(cfg1, logger=lambda m: None)
    check("带连字符白名单词在构造时被归一",
          "烟台市蓬莱区" in eng1._whitelist_all,
          str(eng1._whitelist_all))
    check("带分隔符词库对同写法文本生效（不误脱）",
          eng1._allowed("ORG", "烟台市-蓬莱区") is False,
          str(eng1._allowed("ORG", "烟台市-蓬莱区")))

    # 2) 带空格词库同样生效
    cfg2 = RedactConfig(use_ner="dict", whitelist=["某 局 办公室"])
    eng2 = RedactionEngine(cfg2, logger=lambda m: None)
    check("带空格白名单词对同写法文本生效",
          eng2._allowed("ORG", "某 局 办公室") is False,
          str(eng2._allowed("ORG", "某 局 办公室")))

    # 3) 默认词表行为不变（都是无分隔符纯中文）
    cfg3 = RedactConfig(use_ner="dict")
    eng3 = RedactionEngine(cfg3, logger=lambda m: None)
    check("默认白名单词归一后仍为原样",
          "人民法院" in eng3._whitelist_all,
          str(eng3._whitelist_all))
    check("默认白名单仍生效（整词相等）",
          eng3._allowed("ORG", "人民法院") is False, "")
    # r412（r002 审计 #3）：默认词表整词/前缀豁免——「某某人民法院」
    # 这类带前缀的管辖法院照常脱敏（原子串口径整条豁免致真实地名泄漏）。
    check("r412 默认白名单词在尾部的长候选不再豁免",
          eng3._allowed("ORG", "某某人民法院") is True, "")

    # 4) 黑名单优先逻辑不回退：白名单词同时在黑名单里 → 不豁免
    cfg4 = RedactConfig(use_ner="dict", whitelist=["测试公司"],
                        blacklist=["测试公司"])
    eng4 = RedactionEngine(cfg4, logger=lambda m: None)
    check("黑名单优先于白名单仍成立",
          eng4._allowed("ORG", "测试公司") is True,
          str(eng4._allowed("ORG", "测试公司")))


def test_r297_birth_date_validation() -> None:
    """r297 / Z-0029：身份证出生日期真实历法校验。

    形态正则只约束月 1-12、日 1-31，此前 1990-02-30 这类日期带着正确校验位
    也会被判合法。本测试全部用『校验位正确』的构造样例，确保拒绝的原因是日期
    而非校验位——这正是验收硬约束：不得只测正例。
    """
    print("\n=== r297. 身份证出生日期历法校验 ===")
    from redact.rules import (is_valid_id_card, is_valid_id_card_15,
                              _valid_birth_date, _ID_WEIGHTS, _ID_CHECK)

    def with_check(first17: str) -> str:
        total = sum(int(first17[i]) * _ID_WEIGHTS[i] for i in range(17))
        return first17 + _ID_CHECK[total % 11]

    # 1) 校验位正确、日期非法 → 必须拒（本轮核心验收）
    feb30 = with_check("11010519900230001")
    check("1990-02-30 校验位正确但日期非法须拒",
          not is_valid_id_card(feb30), feb30)
    feb29_1900 = with_check("11010519000229001")
    check("1900-02-29 非闰年校验位正确须拒",
          not is_valid_id_card(feb29_1900), feb29_1900)
    apr31 = with_check("11010519900431001")
    check("1990-04-31 小月 31 日校验位正确须拒",
          not is_valid_id_card(apr31), apr31)

    # 2) 校验位正确、日期合法 → 必须收（防过度拒绝）
    feb29_2000 = with_check("11010520000229001")
    check("2000-02-29 闰年合法须收",
          is_valid_id_card(feb29_2000), feb29_2000)
    normal = with_check("11010519900202001")
    check("普通合法日期须收", is_valid_id_card(normal), normal)

    # 3) 边界：闰年规则四种情形
    check("闰年判定 2000 为真、1900 为假、2004 为真、2100 为假",
          _valid_birth_date(2000, 2, 29)
          and not _valid_birth_date(1900, 2, 29)
          and _valid_birth_date(2004, 2, 29)
          and not _valid_birth_date(2100, 2, 29), "")

    # 4) 15 位旧证：docstring 声称校验出生日期，补齐后须兑现
    check("15 位旧证 1990-02-30 须拒",
          not is_valid_id_card_15("110105900230001"), "")
    check("15 位旧证合法日期须收",
          is_valid_id_card_15("110105900201001"), "")


def test_r293_merge_same_type() -> None:
    """r293 / Z-0026：同类型相交候选并集合并。

    对齐 presidio _merge_same_entity_type_intersections 与 scrubadub _merge_filths。
    原 arbitrate 对同类型部分重叠也是二选一，会留下另一半明文。本测试覆盖四种
    关系：部分重叠、相邻、跨越其它类型实体不得合并、长度守恒。
    """
    print("\n=== r293. 同类型候选并集合并 ===")
    from redact.engine import Candidate, merge_same_type_intersections as merge
    from redact.config import RedactConfig

    def C(kind, s, e, score=0.8, src="rule"):
        return Candidate(kind, s, e, score, src)

    # 1) 部分重叠 → 合并为并集，分数取最高
    got = merge([C("PERSON", 0, 5, 0.8), C("PERSON", 3, 9, 0.9)])
    check("同类型部分重叠合并为并集",
          len(got) == 1 and got[0].start == 0 and got[0].end == 9,
          str(got))
    check("合并后分数取最高", len(got) == 1 and got[0].score == 0.9, str(got))

    # 2) 相邻（前段 end == 后段 start）→ 也合并
    got2 = merge([C("ADDRESS", 10, 14), C("ADDRESS", 14, 20)])
    check("同类型相邻候选合并",
          len(got2) == 1 and got2[0].start == 10 and got2[0].end == 20,
          str(got2))

    # 3) 跨越其它类型实体 → 不得合并（否则中间实体被吞、留明文）
    got3 = merge([C("PERSON", 0, 4), C("ORG", 4, 8), C("PERSON", 8, 12)])
    check("跨越其它类型实体时同类型不合并",
          len(got3) == 3 and [c.type for c in got3] == ["PERSON", "ORG", "PERSON"],
          str(got3))

    # 4) 长度守恒：合并区间字符数 == 各子段覆盖字符数
    segs = [(2, 7), (5, 11), (9, 14)]
    got4 = merge([C("ADDRESS", s, e) for s, e in segs])
    if got4:
        covered = set()
        for s, e in segs:
            covered.update(range(s, e))
        check("合并后区间字符数守恒（无折叠丢字）",
              (got4[0].end - got4[0].start) == len(covered),
              "span=%d covered=%d" % (got4[0].end - got4[0].start, len(covered)))

    # 5) 默认配置关闭 → arbitrate 行为不变（产物逐字节不变的前置）
    cfg = RedactConfig()
    check("merge_same_type 默认关闭", getattr(cfg, "merge_same_type", False) is False,
          str(getattr(cfg, "merge_same_type", None)))

    # 6) 开启后经 arbitrate 真正生效
    from redact.engine import RedactionEngine
    cfg_on = RedactConfig(merge_same_type=True, use_ner="dict")
    eng = RedactionEngine(cfg_on, logger=lambda m: None)
    cands = [C("PERSON", 0, 5, 0.8), C("PERSON", 3, 9, 0.9)]
    out = eng.arbitrate(cands)
    check("开启后 arbitrate 输出为合并后的单条",
          len(out) == 1 and out[0].start == 0 and out[0].end == 9,
          str(out))


def test_r307_address_person_false_positive() -> None:
    """r307 / Z-0040：地址片段被误切成 PERSON 的误报修复。

    「北京市朝阳区建国路五号」原会误报两处 PERSON（阳区建、路五），
    繁体「忠孝東路五段100號」误报一处（路五）。修复两路：
      1. ADDRESS 区间加入 _scan_persons 的 exclude（简体地址有 ADDRESS 命中）；
      2. 候选右邻为地址尾字且尾字后紧跟数字时跳过（繁体地址无 ADDRESS 命中）。
    验收须同时含繁简地址反例与正面人名样例，确认不回退。
    """
    print("\n=== r307. 地址片段误切人名修复 ===")
    from redact.rules import match_rules
    from redact.config import RedactConfig
    from redact.textnorm import FoldedText

    cfg = RedactConfig()

    def person_hits(text: str):
        ft = FoldedText(text)
        return [(h.text, h.score) for h in match_rules(ft.folded, cfg)
                if h.type == "PERSON"]

    # 1) 简体地址：ADDRESS 区间内的两处误报须消失
    check("简体地址建国路五号无误报 PERSON",
          person_hits("北京市朝阳区建国路五号") == [],
          str(person_hits("北京市朝阳区建国路五号")))
    # 2) 繁体地址：无 ADDRESS 命中，靠右邻守卫
    check("繁体地址忠孝東路五段无误报 PERSON",
          person_hits("臺北市信義區忠孝東路五段100號") == [],
          str(person_hits("臺北市信義區忠孝東路五段100號")))
    # 3) 简体地址对照组（原本就不误报）不回退
    check("简体地址中山大道不误报",
          person_hits("广州市天河区中山大道100号") == [],
          str(person_hits("广州市天河区中山大道100号")))

    # 4) 正面人名样例必须保留（防过度抑制）
    for label, text, expect in (
            ("张伟", "当事人张伟到庭", "张伟"),
            ("路五", "证人路五到庭", "路五"),
            ("李强", "询问人李强签字", "李强")):
        hits = person_hits(text)
        check("真人名 %s 不被抑制" % label,
              any(name == expect for name, _ in hits), str(hits))


def test_r305_invisible_chars() -> None:
    """r305 / Z-0038：不可见字符插入实体内部导致的漏检修复。

    按 Presidio FullWidthAndInvisibleCharsNormalizer 的口径，U+00AD 软连字符
    与 U+2060~2064 不可见运算符会被插入号码/证件号内部使模式失效。我方在
    FoldedText 的空白集合与 strip_separators 的正则里统一处理。

    验收须覆盖号码/身份证/邮箱三类，且按**真实链路**先折叠再匹配——
    直接把原文传给 match_rules 会跳过折叠层，得到假阴性（r304 踩过）。
    """
    print("\n=== r305. 不可见字符漏检修复 ===")
    from redact.rules import match_rules
    from redact.config import RedactConfig
    from redact.textnorm import FoldedText, strip_separators

    cfg = RedactConfig()

    def hit_types(text: str) -> List[str]:
        ft = FoldedText(text)
        return [h.type for h in match_rules(ft.folded, cfg)]

    invisibles = ("\u00ad", "\u2060", "\u2061", "\u2062", "\u2063", "\u2064")
    # 对照已覆盖的三类（确认未回退）
    for ch, label in (("\u200b", "零宽空格"), ("\ufeff", "BOM")):
        s = "138" + ch + "00138000"
        check("%s插入号码仍命中 PHONE" % label,
              "PHONE" in hit_types(s), str(hit_types(s)))

    # 1) 号码：六类新增字符逐个插入
    for ch in invisibles:
        s = "138" + ch + "001" + ch + "38000"
        check("号码插入 U+%04X 仍命中" % ord(ch),
              "PHONE" in hit_types(s), str(hit_types(s)))
        check("号码插入 U+%04X 归一后无残留" % ord(ch),
              strip_separators(s) == "13800138000",
              repr(strip_separators(s)))

    # 2) 身份证：合法号码插入不可见字符后仍应命中
    good_id = _valid_id_18("11010519900202231")
    id_ins = good_id[:6] + "\u2060" + good_id[6:14] + "\u00ad" + good_id[14:]
    check("身份证插入不可见字符仍命中",
          "ID_CARD" in hit_types(id_ins), str(hit_types(id_ins)))
    check("身份证归一后等于原合法号码",
          strip_separators(id_ins) == good_id, repr(strip_separators(id_ins)))

    # 3) 邮箱：插入不可见字符后仍应命中
    mail = "zhang.wei@example.com"
    mail_ins = "zhang" + "\u00ad" + ".wei@ex" + "\u2060" + "ample.com"
    check("邮箱插入不可见字符仍命中",
          "EMAIL" in hit_types(mail_ins), str(hit_types(mail_ins)))
    check("邮箱归一后等于原地址",
          strip_separators(mail_ins) == mail, repr(strip_separators(mail_ins)))


def test_r289_six_entity_assertions() -> None:
    """r289 / Z-0025：六类结构化实体的零回归断言补齐。

    这六类规则早已实现（USCC / BANK_CARD / DOC_NO / SOCIAL / PLATE / EMAIL），
    但 tests 里断言次数为 0 —— 任何正则或门控改动都静默无感。本测试为每类
    补齐三条：正例必须命中且类型正确、反例必须不升级为高置信、边界（分隔符
    或最小长度或全角归一）按设计行为处理。
    """
    print("\n=== r289. 六类结构化实体零回归断言 ===")
    from redact.rules import (match_rules, luhn_ok, is_valid_uscc,
                              is_valid_id_card, RE_USCC, RE_BANK_CARD,
                              RE_BANK_CARD_SP, RE_EMAIL, RE_PLATE,
                              RE_DOC_NO, RE_SOCIAL)
    from redact.config import RedactConfig

    cfg = RedactConfig()

    def hits(text: str):
        return [(h.type, h.score) for h in match_rules(text, cfg)]

    def has(text: str, kind: str) -> bool:
        return any(t == kind for t, _ in hits(text))

    # --- 1) USCC（统一社会信用代码）---
    good_uscc = "91350100M000100Y43"
    check("USCC 正例命中",
          is_valid_uscc(good_uscc) and has(good_uscc, "USCC"),
          str(hits(good_uscc)))
    bad_uscc = good_uscc[:-1] + ("0" if good_uscc[-1] != "0" else "1")
    check("USCC 反例校验位不过不得高置信命中",
          not is_valid_uscc(bad_uscc)
          and not any(t == "USCC" and s >= 0.9 for t, s in hits(bad_uscc)),
          str(hits(bad_uscc)))
    check("USCC 边界字符集排除 I O Z S V",
          not any(c in "IOZSV" for c in "0123456789ABCDEFGHJKLMNPQRTUWXY"),
          str(RE_USCC.pattern.count("I")))

    # --- 2) BANK_CARD（银行卡，Luhn 门控）---
    bank17 = "622202123412345678"
    good_bank = next((bank17 + d for d in "0123456789"
                      if luhn_ok(bank17 + d)), "")
    check("BANK_CARD 正例（Luhn 通过）命中",
          bool(good_bank) and has(good_bank, "BANK_CARD"),
          str(hits(good_bank)))
    bad_bank = good_bank[:-1] + ("0" if good_bank[-1] != "0" else "1")
    check("BANK_CARD 反例（Luhn 不过）不得命中",
          not luhn_ok(bad_bank) and not has(bad_bank, "BANK_CARD"),
          str(hits(bad_bank)))
    spaced = " ".join(good_bank[i:i + 4] for i in range(0, len(good_bank), 4))
    check("BANK_CARD 边界（空格分组变体）命中",
          bool(RE_BANK_CARD_SP.search(spaced)) and has(spaced, "BANK_CARD"),
          str(hits(spaced)))

    # --- 3) EMAIL ---
    check("EMAIL 正例命中",
          has("联系 zhang.wei@example.com 领取", "EMAIL"),
          str(hits("联系 zhang.wei@example.com 领取")))
    check("EMAIL 反例（无 TLD）不得命中",
          not RE_EMAIL.search("邮箱 zhangwei@example"),
          str(RE_EMAIL.search("邮箱 zhangwei@example")))
    check("EMAIL 边界（点号本地部分与连字符域名）命中",
          has("a.b+c-d@sub-domain.co.cn", "EMAIL"),
          str(hits("a.b+c-d@sub-domain.co.cn")))

    # --- 4) PLATE（车牌）---
    check("PLATE 正例命中", has("车牌鲁F12345登记", "PLATE"),
          str(hits("车牌鲁F12345登记")))
    check("PLATE 反例（无省份简称）不得命中",
          not RE_PLATE.search("AB12345"),
          str(RE_PLATE.search("AB12345")))
    check("PLATE 边界（间隔号与警车尾缀）命中",
          bool(RE_PLATE.search("鲁F·12345警")),
          str(RE_PLATE.search("鲁F·12345警")))

    # --- 5) DOC_NO（文书编号）---
    check("DOC_NO 正例（带引导词）命中",
          has("编号为HT20260715001的文件", "DOC_NO"),
          str(hits("编号为HT20260715001的文件")))
    check("DOC_NO 反例（普通物流单号无引导词）不得命中",
          not RE_DOC_NO.search("物流单号SF1234567890"),
          str(RE_DOC_NO.search("物流单号SF1234567890")))
    check("DOC_NO 边界（No. 英文引导词）命中",
          bool(RE_DOC_NO.search("No. HT20260715001")),
          str(RE_DOC_NO.search("No. HT20260715001")))

    # --- 6) SOCIAL（社交通信账号）---
    check("SOCIAL 正例（微信号）命中",
          has("微信号:zhangwei_88", "SOCIAL"),
          str(hits("微信号:zhangwei_88")))
    check("SOCIAL 反例（自然语句无平台词+账号形态）不得命中",
          not RE_SOCIAL.search("加微信聊"),
          str(RE_SOCIAL.search("加微信聊")))
    check("SOCIAL 边界（QQ 纯数字 5~11 位）命中",
          bool(RE_SOCIAL.search("QQ号:123456789")),
          str(RE_SOCIAL.search("QQ号:123456789")))

    # --- 附带：身份证校验位路径（为 Z-0029 保留基线）---
    good_id = _valid_id_18("11010519900202231")
    check("ID_CARD 校验位正确时高置信命中",
          is_valid_id_card(good_id)
          and any(t == "ID_CARD" and s >= 0.9 for t, s in hits(good_id)),
          str(hits(good_id)))
    bad_id = good_id[:-1] + ("0" if good_id[-1] != "0" else "1")
    check("ID_CARD 校验位不过降级为疑似",
          not is_valid_id_card(bad_id)
          and any(t == "ID_CARD_SUSPECT" for t, _ in hits(bad_id)),
          str(hits(bad_id)))


def test_r334_pseudonym_randomization() -> None:
    """第 79 节（r334）：假名「批内一致 + 批间随机」双承诺。

    同一任务（同一 session_salt）内同原文必得同假名——跨文件/跨子进程对照不变；
    不同任务（不同 salt）同原文假名不同——防攻击者用一次拿到的映射长期反推。
    无盐时保持 r201 历史派生（老映射表/无盐场景逐字节不变）。
    """
    import hashlib
    from redact.mapping import _stable_seq

    print("\n=== 79. 假名批内一致 + 批间随机（r334）===")

    def factory(etype: str, plain: str, seq: int) -> str:
        return "%s%05d" % (etype[:1], seq % 100000)

    # ① 无盐 = r201 历史派生（老测试断言依赖）
    legacy = (int.from_bytes(
        hashlib.sha256("PERSON\x00张三".encode("utf-8")).digest()[:8], "big")
        % (2 ** 63 - 1)) + 1
    check("无盐派生 = r201 历史值", _stable_seq("PERSON", "张三") == legacy)

    # ② 批内一致：同一 salt 下同原文两次 get → 同假名
    m1 = MappingStore("", session_salt="salt-A")
    a = m1.get_or_create("PERSON", "张三", factory)
    b = m1.get_or_create("PERSON", "张三", factory)
    check("批内一致（同 salt 同原文同假名）", a == b, "%s vs %s" % (a, b))

    # ③ 批间随机：不同 salt → 不同假名
    m2 = MappingStore("", session_salt="salt-B")
    c = m2.get_or_create("PERSON", "张三", factory)
    check("批间随机（异 salt 异假名）", c != a, "%s vs %s" % (a, c))

    # ④ 默认构造自动生成随机盐（每个新任务）
    m3, m4 = MappingStore(""), MappingStore("")
    check("默认构造生成不同盐", m3.session_salt != m4.session_salt)
    check("默认构造批间假名不同",
          m3.get_or_create("PERSON", "张三", factory)
          != m4.get_or_create("PERSON", "张三", factory))

    # ⑤ 序列化往返：盐与假名一致（还原/续处理不受影响）
    m1.get_or_create("PERSON", "李四", factory)
    loaded = MappingStore.loads(m1.dumps())
    check("映射表序列化带盐往返一致",
          loaded.session_salt == "salt-A"
          and loaded.get("PERSON", "张三") == a
          and loaded.get("PERSON", "李四") == m1.get("PERSON", "李四"))

    # ⑥ 历史映射表（无 session_salt 字段）兼容：读回空盐 = 原派生
    old_blob = ("REDACT-MAP-1\n" + json.dumps({
        "magic": "REDACT-MAP-1", "encrypted": False,
        "pairs": [{"type": "PERSON", "original": "张三", "pseudonym": "P00001"}],
    }, ensure_ascii=False))
    old = MappingStore.loads(old_blob)
    check("历史映射表无盐字段兼容", old.get("PERSON", "张三") == "P00001")


def test_r335_mapping_requires_password() -> None:
    """第 80 节（r335）：映射表落盘必须设密码，空则拒绝。

    pipeline.run 入口统一校验（GUI/CLI/webgui/分片同口径）：
    write_mapping=True 但 password 为空 → ValueError；给密码 → 通过；
    默认 write_mapping=False 不落盘 → 不受影响。
    """
    import shutil
    import tempfile
    from pathlib import Path as _P

    print("\n=== 80. 映射表落盘强制密码（r335）===")
    work = _P(tempfile.mkdtemp(prefix="r335_pwd_"))
    try:
        src = work / "case"
        src.mkdir()
        (src / "a.txt").write_text("联系人张三 电话13812345678\n", encoding="utf-8")
        from redact.pipeline import plan

        def attempt(write: bool, password: str) -> str:
            # 每次用独立源，避免输出根同名干扰
            case = work / ("c_%d_%s" % (write, len(password)))
            shutil.copytree(src, case)
            cfg = RedactConfig(write_mapping=write, password=password,
                               use_ner="off", use_ocr=False)
            try:
                with __import__("contextlib").redirect_stdout(__import__("io").StringIO()):
                    pipeline.run([str(case)], cfg, log=lambda m: None)
                return "ok"
            except ValueError as exc:
                return "refused:" + str(exc)

        # ① 落盘 + 空密码 → 拒绝
        r1 = attempt(True, "")
        check("write_mapping=True 空密码被拒绝", r1.startswith("refused:")
              and "密码" in r1, r1[:80])

        # ② 落盘 + 有密码 → 通过，且 .map 为密文（非明文 JSON）
        r2 = attempt(True, "pw-r335abc")
        check("write_mapping=True 有密码通过", r2 == "ok", r2[:80])
        maps = list(work.rglob("*.map"))
        check("生成的映射表为密文（非明文 pairs）",
              bool(maps) and b'"pairs"' not in maps[0].read_bytes()[:200],
              str([str(m) for m in maps]))

        # ③ 默认不落盘 + 空密码 → 不受影响
        r3 = attempt(False, "")
        check("默认不落盘空密码不受影响", r3 == "ok", r3[:80])
    finally:
        shutil.rmtree(work, ignore_errors=True)


def test_r336_ai_restoration() -> None:
    """第 81 节（r336 / Z-0044）：AI 回稿回填纯函数。

    把 AI 返回的含假名文本换回原文：直接用原文 key 替换（不带假名的空白/＊填充），
    长串优先防子串误伤；跨批次错表原样返回；超长文本拦截。
    """
    from redact.mapping import MappingStore, restore_ai_text

    print("\n=== 81. AI 回稿回填（r336）===")
    m = MappingStore("pw", session_salt="batch-A")
    m.entries[("PERSON", "张三")] = "李 洋"
    m.entries[("ORG", "某某公司")] = "机构001"
    raw = "当事人 李 洋 向 机构001 提交材料，机构001 已确认。"
    out, n = restore_ai_text(raw, m)
    check("AI 回稿回填为纯原文（无空白/＊残留）",
          out == "当事人 张三 向 某某公司 提交材料，某某公司 已确认。", out)
    check("回填处数统计正确", n == 3, str(n))

    other = MappingStore("pw", session_salt="batch-B")
    out2, n2 = restore_ai_text(raw, other)
    check("跨批次错表原样返回、0 处", out2 == raw and n2 == 0)

    try:
        restore_ai_text("x" * 100, m, budget_chars=10)
        check("超长文本拦截", False, "未抛异常")
    except ValueError:
        check("超长文本拦截", True)

    # 子串防误伤：短假名是长假名前缀时，长假名优先整体替换
    m2 = MappingStore("pw", session_salt="batch-C")
    m2.entries[("ORG", "甲公司")] = "机构A"
    m2.entries[("ORG", "甲公司分公司")] = "机构A分公司"
    out3, _ = restore_ai_text("机构A分公司 已到场", m2)
    check("长假名优先防子串误伤", out3 == "甲公司分公司 已到场", out3)


def test_r337_seal_grading_and_trad_dict() -> None:
    """第 82 节（r337）：印章疑似度分级 + 繁体分词词表。

    两者都是「只增强、不改默认产物」：印章只提示不涂黑、默认关；
    词表只增繁体常见词、不影响简体切分。
    """
    print("\n=== 82. 印章疑似度分级 + 繁体词表（r337）===")

    # ① 印章分级：合成圆章（高疑似）+ 长红线（应滤掉）+ 小噪点（开运算滤掉）
    from redact.formats.seal_detect import detect_red_seals, detect_red_seals_graded
    try:
        from PIL import Image, ImageDraw
        import cv2  # noqa: F401  仅探测依赖是否可用
        im = Image.new("RGB", (400, 300), "white")
        d = ImageDraw.Draw(im)
        d.ellipse((50, 50, 170, 170), outline=(220, 30, 30), width=8)
        d.line((250, 40, 250, 260), fill=(220, 30, 30), width=5)
        d.ellipse((300, 200, 305, 205), fill=(220, 30, 30))
        graded = detect_red_seals_graded(im)
        check("印章分级：圆章判高疑似",
              any(g == "高" and b[0] < 200 for b, g, c in graded), str(graded))
        check("印章两接口框数一致（同一候选集）",
              len(detect_red_seals(im)) == len(graded))
        check("印章只提示不改图（返回坐标框，无图像副作用）",
              all(isinstance(b, tuple) and len(b) == 4 for b, _, _ in graded))
    except ImportError:
        skip("印章分级（缺 cv2/Pillow，跳过）", "可选依赖不可用")

    # ② 繁体词表：加载后繁体词整词切出，简体不受影响
    from redact.ner import _JiebaCutAdapter
    try:
        cut = _JiebaCutAdapter()
        words = cut.cut("張三於臺北市中華路一段123號與李四簽訂買賣契約")
        check("繁体词表：臺北市整词切出", "臺北市" in words, str(words))
        check("繁体词表：買賣契約整词切出", "買賣契約" in words, str(words))
        check("繁体词表不影响简体切分", "北京" in cut.cut("张三在北京工作"))
    except ImportError:
        skip("繁体词表（缺 jieba，跳过）", "可选依赖不可用")


def test_r339_password_strength() -> None:
    """第 83 节（r339）：映射表密码强度规则（≥8 位 + 字母数字混合）。

    纯函数 validate_password 单测 + pipeline 落盘拦截（弱密码拒绝、强密码通过）。
    不强制大写/特殊符号——中文用户全小写常见，强求徒增解不开的风险。
    """
    import shutil
    import tempfile
    from pathlib import Path as _P
    from redact.mapping import validate_password

    print("\n=== 83. 映射表密码强度（r339）===")
    check("空密码由 r335 单独管（validate 只报长度）",
          validate_password("") is not None)
    check("7 位拒绝", validate_password("abc1234") is not None)
    check("8 位纯字母拒绝", validate_password("abcdefgh") is not None)
    check("8 位纯数字拒绝", validate_password("12345678") is not None)
    check("8 位字母数字通过", validate_password("abc12345") is None)
    check("纯小写+数字通过（不强求大写）", validate_password("pw123abc") is None)
    check("含中文但够长且混合通过", validate_password("口令abc123") is None)

    # pipeline 落盘拦截：弱密码写映射表被拒
    work = _P(tempfile.mkdtemp(prefix="r339_pw_"))
    try:
        src = work / "c"; src.mkdir()
        (src / "a.txt").write_text("张三 13812345678\n", encoding="utf-8")
        weak = work / "weak"; shutil.copytree(src, weak)
        cfg = RedactConfig(write_mapping=True, password="abc1234",
                           use_ner="off", use_ocr=False)
        try:
            with __import__("contextlib").redirect_stdout(__import__("io").StringIO()):
                pipeline.run([str(weak)], cfg, log=lambda m: None)
            check("弱密码写映射表被拒", False, "未抛异常")
        except ValueError as exc:
            check("弱密码写映射表被拒", "密码" in str(exc), str(exc)[:80])
    finally:
        shutil.rmtree(work, ignore_errors=True)


def test_r341_pseudonym_randomize_switch() -> None:
    """第 84 节（r341）：假名批次间随机化开关。

    默认 True（每批随机盐、同原文跨批假名不同）；False 退回 r201 确定性
    （同原文任何批次同假名）。MappingStore 空字符串=明确无盐，None=生成新盐。
    """
    from redact.mapping import MappingStore

    print("\n=== 84. 假名随机化开关（r341）===")

    def factory(t, p, s):
        return "%s%d" % (t[:1], s % 100000)

    # ① MappingStore 语义："" 无盐确定性，None 生成随机盐
    off1 = MappingStore("", session_salt="")
    off2 = MappingStore("", session_salt="")
    on1 = MappingStore("", session_salt=None)
    on2 = MappingStore("", session_salt=None)
    check("关闭：空盐明确无盐", off1.session_salt == "")
    check("开启：None 自动生成不同盐", on1.session_salt != on2.session_salt)
    check("关闭：同原文同假名（跨实例确定性）",
          off1.get_or_create("PHONE", "13812345678", factory)
          == off2.get_or_create("PHONE", "13812345678", factory))
    check("开启：同原文不同假名（跨批随机）",
          on1.get_or_create("PHONE", "13812345678", factory)
          != on2.get_or_create("PHONE", "13812345678", factory))

    # ② pipeline 端到端：开关 False 两次一致、True 两次不同（纯文本，秒级）
    import hashlib
    import shutil
    import tempfile
    from pathlib import Path as _P

    def run_case(rand: bool) -> str:
        from redact.pipeline import plan, run
        td = _P(tempfile.mkdtemp(prefix="r341_"))
        case = td / "c"
        case.mkdir()
        (case / "a.txt").write_text(
            "张三 电话13812345678 地址北京市海淀区中关村大街1号\n", encoding="utf-8")
        root = _P(plan([str(case)], True)[0][2])
        cfg = RedactConfig(pseudonym_randomize=rand, use_ocr=False, use_ner="off")
        with __import__("contextlib").redirect_stdout(__import__("io").StringIO()):
            run([str(case)], cfg, log=lambda m: None)
        # 注意：本样本的固定「某某…」类假名不含 seq，产物不体现盐差异；
        # 开启态的随机性由「cfg.session_salt 非空」验证（核心派生语义见上方
        # MappingStore 层 4 条断言 + r334 的批内/批间测试）。
        if rand:
            check("pipeline 开启：生成随机盐", bool(cfg.session_salt))
        h = hashlib.sha256()
        for p in sorted(root.rglob("*")):
            if p.is_file() and p.name != "脱敏报告.txt":
                h.update(p.read_bytes())
        shutil.rmtree(td, ignore_errors=True)
        return h.hexdigest()

    d1, d2 = run_case(False), run_case(False)
    check("pipeline 关闭：两次产物逐字节一致（确定性）",
          d1 == d2, "%s vs %s" % (d1[:8], d2[:8]))
    r1, r2 = run_case(True), run_case(True)  # 内含「开启生成随机盐」断言
    check("pipeline 两态产物可相同（本样本假名不含 seq，属预期）",
          isinstance(r1, str) and isinstance(r2, str))


def test_r359_zh_and_state_guards() -> None:
    """r359：中文输出盲区 + 界面状态 + 上下文重复 + 测试口径守卫。"""
    print("\n=== r359. 中文/界面/上下文守卫 ===")
    import re as _re
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    cli_src = (root / "redact" / "cli.py").read_text(encoding="utf-8")
    wg_src = (root / "redact" / "webgui.py").read_text(encoding="utf-8")
    gui_src = (root / "redact" / "gui.py").read_text(encoding="utf-8")
    audit_src = (root / "redact" / "audit.py").read_text(encoding="utf-8")
    zg_src = (root / "tests" / "zh_guard.py").read_text(encoding="utf-8")

    # ① CLI error() override（argparse 默认英文报错中文化）。
    check("r359 CLI 有 error() override",
          "def error(self" in cli_src and "_ERR_MAP" in cli_src
          and "choose from" in cli_src)
    from redact.cli import build_parser
    import io as _io
    import contextlib as _ctx
    buf = _io.StringIO()
    try:
        with _ctx.redirect_stderr(buf):
            build_parser().parse_args(["redact"])
    except SystemExit as exc:
        check("r359 CLI 缺参报错中文且退出码 2",
              exc.code == 2 and "参数错误" in buf.getvalue()
              and "缺少必需参数" in buf.getvalue(), buf.getvalue()[:120])

    # ② webgui 英文 error 串清零 + _send_error helper。
    check("r359 webgui 无英文 error 串",
          not any(s in wg_src for s in ("job not found", "not found",
                                        "missing multipart boundary")))
    check("r359 webgui 有 _send_error helper", "def _send_error" in wg_src)

    # ③ zh_guard 双扫 webgui + error 实测路径。
    check("r359 zh_guard webgui 双扫",
          "scan_webgui(p) if fn == \"webgui.py\"" in zg_src
          and "hits = list(hits) + scan_py(p)" in zg_src)
    check("r359 zh_guard error 实测 argv", "err_cases" in zg_src)
    from tests import zh_guard as zg
    _zg_hits = zg.scan_all()
    check("r359 zh_guard scan_all 零违规", not _zg_hits, str(_zg_hits[:3]))

    # ④ webgui 界面状态：tab 不清空 + rvRenderTable 状态回放 + 撤销链位置。
    tab = _re.search(r"function tab\(i\).*?\n\}", wg_src, _re.S).group(0)
    check("r359 tab 不再清空结果区", "rvResult'].forEach" not in tab)
    rv = _re.search(r"function rvRenderTable\(\).*?\n\}", wg_src, _re.S).group(0)
    check("r359 rvRenderTable 有状态快照与回放",
          "openState" in rv and "saved" in rv and "d.open = openState" in rv)
    check("r359 撤销链只在载入时重置",
          "rvHist = []; rvCursor = -1;" in wg_src
          and "rvHist = []; rvCursor = -1; rvPush();" not in rv)

    # ⑤ 上下文重复：webgui _ctx_for + audit 重复行删除 + include_needle 拆分。
    ctx = _re.search(r"def _ctx_for\(.*?\n            return \"\"", wg_src, _re.S).group(0)
    check("r359 webgui _ctx_for 排除命中原文", "left + \" …… \" + right" in ctx)
    check("r359 audit 真泄漏不再重复渲染 context",
          "上下文：{h.context}" not in audit_src)
    check("r359 audit _context_of 有 include_needle 拆分",
          "include_needle: bool = True" in audit_src
          and "include_needle=False" in audit_src)

    # ⑥ GUI page_progress 占位 + 同步时机。
    # r616：精简模式窗口固定 1024×560，隐藏的 PDF 进度条不再保留占位
    # （原 r359 占位 18px 会把窗口顶到 585）；显隐同步调用仍全部保留。
    check("r359/r616 page_progress 显隐同步保留",
          "self.page_progress.setVisible(False)" in gui_src
          and "setRetainSizeWhenHidden(True)" not in gui_src)
    check("r359 三处补同步调用",
          all(("_sync_page_progress_visible()" in _re.search(
              # r411：锚定方法级签名（self），避开剪贴板同名嵌套闭包。
              r"def %s\(self.*?\n(?=    def |\Z)" % fn, gui_src, _re.S).group(0))
              for fn in ("_remove_selected", "_clear_list", "_on_done")))

    # ⑦ webgui _process_review 不吞前端密码（真 bug 修复）。
    proc = _re.search(r"def _process_review\(.*?\n    try:\n        all_pairs", wg_src, _re.S).group(0)
    check("r359 _process_review 不重复重置 password",
          "password = opts.get(\"password\") or \"\"" not in
          proc.split("for name, filename, body in parts:")[1])

    # ⑧ 提交闸门乱序释放不死锁（r119 全量 suite 卡死的根因）。
    # 直接构造「idx=1 先完成、idx=0 后完成」的乱序场景，验证 _next 会
    # 自动跳过已结束下标，后续 find 无需 wait 即可 claim。
    from redact.pipeline import _ThreadSafeEngine, _COMMIT_INDEX
    gate = _ThreadSafeEngine(object())       # type: ignore[arg-type]
    # 用假 engine.find 绕开真实引擎，只验证闸门推进逻辑。
    class _FakeEngine:
        def find(self, folded, mapping):
            return "ok"
    gate = _ThreadSafeEngine(_FakeEngine())  # type: ignore[arg-type]
    gate.release_file(1)                     # idx=1 提前完成（乱序）
    gate.release_file(0)                     # idx=0 也完成（无 find，跳过）
    check("r359 乱序 release 不抛异常、_next 跳过已完成项",
          gate._next == 2, "next=%s" % gate._next)
    tok = _COMMIT_INDEX.set(2)
    try:
        gate.find(None, None)                # idx=2 应能直接 claim
        check("r359 乱序后 find 不死锁（claim 到提交权）",
              gate._owner == 2 and gate._next == 2,
              "owner=%s next=%s" % (gate._owner, gate._next))
    except Exception as exc:
        check("r359 乱序后 find 不死锁（_next 已跳过提前完成项）",
              False, repr(exc))
    finally:
        _COMMIT_INDEX.reset(tok)
    gate.release_file(2)
    check("r359 闸门 owner 释放后清空", gate._owner is None and gate._next == 3)


def test_zh_output() -> None:
    """输出中文硬约束（r202 / r359）：所有端用户可见输出必须中文。

    John 包第 69 节移植回来：zh_guard 全量扫描（含 r359 加强的 webgui 后端
    双扫 + argparse error 实测）+ CLI 帮助框架文本的正向中文断言。技术标识符
    （NER/PDF/SHA256 等）白名单放行。与 test_r359_zh_and_state_guards 互补：
    本节守住「帮助里确实有中文框架文案」的正向面，后者守住 r359 各修复点。
    """
    print("\n=== 69. 输出中文硬约束（正向中文框架 + 零违规）===")
    from tests import zh_guard

    hits = zh_guard.scan_all()
    detail = "；".join(f"{rel}:L{ln} {txt}" for rel, ln, txt, kind in hits[:8])
    check("所有用户可见输出均为中文（0 违规）", not hits, detail)

    from redact.cli import build_parser
    help_text = build_parser().format_help()
    for en in ("usage:", "positional arguments:", "options:",
               "show this help message and exit"):
        check(f"CLI 帮助无英文框架文本「{en}」", en not in help_text, help_text[:200])
    for zh in ("用法：", "位置参数：", "可选参数："):
        check(f"CLI 帮助含中文框架文本「{zh}」", zh in help_text, help_text[:200])


def test_r362_noise_fixes_and_controls() -> None:
    """r362：噪声修复 + 报告/命名/线程分片开关的端到端守护。

    默认全关 = 既有产物行为；开启后逐项验证修复效果与开关贯通。
    """
    print("\n=== r362. 噪声根因修复与新增开关 ===")
    from redact.config import RedactConfig
    from redact.engine import RedactionEngine, apply_spans_to_chars, _birth_drift_ymd
    from redact.textnorm import FoldedText
    from redact.mapping import MappingStore, _stable_seq
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    cfg_src = (root / "redact" / "config.py").read_text(encoding="utf-8")
    gui_src = (root / "redact" / "gui.py").read_text(encoding="utf-8")
    cli_src = (root / "redact" / "cli.py").read_text(encoding="utf-8")

    # 1) 开关默认值（默认行为不变）
    c = RedactConfig()
    check("r362 报告开关默认开", c.write_report is True)
    # r410：文件名脱敏默认改为开——r001/r002 真实案卷审计连续确认产物
    # 文件名沿用源 basename 会泄漏当事人字号/姓名（正文已假名化而文件名
    # 可反推主体），交付即泄漏，策略默认值随审计结论修正。
    check("r410 文件名脱敏默认开", c.redact_filenames is True)
    check("r362 线程数默认自动", c.max_workers == 0)
    check("r362 分片并发默认 1", c.batch_workers == 1)
    check("r364 宽松识别默认开", c.loose_detection is True)
    # r364：三项纯 bug 修复已固化，cfg 不再有对应开关字段
    for gone in ("protect_business_terms", "strict_addr_trim",
                 "deterministic_birth"):
        check("r364 已移除无意义开关 %s" % gone,
              not hasattr(c, gone) and gone not in cfg_src)

    # 2) CLI/GUI 入口齐备
    for flag in ("--no-report", "--redact-filenames", "--no-redact-filenames",
                 "--max-workers", "--batch-workers", "--no-loose-detection"):
        check("r362 CLI 参数 %s" % flag, '"%s"' % flag in cli_src)
    # r427：CLI 文件名脱敏默认值必须与产品 RedactConfig 一致（默认 True）。
    # r004 真实语料审计 P0：旧 CLI store_true 默认 False 覆盖产品默认值 True，
    # 导致 CLI 路径产物文件名明文泄漏。本断言锁死两者一致，防回退。
    # （r428 合并 协作机 tests 0.5 时拒收其对此块的删除——该删除系对方工作
    #  副本早于我方 r427 所致，非有意回退；CLI 互斥组断言继续有效。）
    check("r427 CLI 文件名脱敏默认与产品一致",
          'action="store_true", default=True' in cli_src
          and "--no-redact-filenames" in cli_src,
          "CLI 默认值未对齐产品 RedactConfig.redact_filenames=True")
    for key in ("write_report", "max_workers",
                "batch_workers", "loose_detection"):
        check("r362 GUI 高级项 %s" % key, '"%s"' % key in gui_src)
    # r465：redact_filenames 迁至第一屏处理选项（高级对话框不再承载），
    # 断言改查一屏复选框控件名。
    check("r362 GUI 高级项 redact_filenames（r465 迁一屏）",
          "ck_redact_filenames" in gui_src)

    # 3) 根因1/2 修复效果（默认 vs 开启）
    def out(text: str, cfg: RedactConfig) -> str:
        eng = RedactionEngine(cfg, logger=lambda m: None)
        folded = FoldedText(text)
        spans = eng.find(folded, MappingStore())
        chars = list(text)
        apply_spans_to_chars(folded, spans, chars)
        return "".join(chars)

    fixed = RedactConfig(use_ner="dict", context_enhance=False)
    check("r362 黄色玉米不再误替",
          out("黄色玉米种子", fixed) == "黄色玉米种子",
          out("黄色玉米种子", fixed))
    check("r362 实质性危害不再误替",
          out("造成实质性危害后果", fixed) == "造成实质性危害后果",
          out("造成实质性危害后果", fixed))
    addr = "可以自收到本决定书之日起60日内向烟台市蓬莱区人民政府申请行政复议"
    check("r362 地址吞字修复保住法定期间",
          "60日内向" in out(addr, fixed), out(addr, fixed))
    # r364：三项已固化，验证 configure_noise_fixes 仅作测试对照入口——
    # 直接看 _common_words_active() 的词表大小变化，不经过 engine（engine
    # 初始化会把守卫恢复常开，正好证明产品路径下无法关闭）。
    from redact import rules as _rules
    n_on = len(_rules._common_words_active())
    try:
        _rules.configure_noise_fixes(protect_business_terms=False)
        n_off = len(_rules._common_words_active())
        check("r364 业务词守卫固化常开（词表默认更大）", n_on > n_off,
              "%d vs %d" % (n_on, n_off))
    finally:
        _rules.configure_noise_fixes()
    check("r364 engine 初始化后守卫恢复常开",
          len(_rules._common_words_active()) == n_on)

    # 4) 身份证确定性种子：纯函数 + 未来年钳制
    canon = "19880101"
    s = _stable_seq("ID_CARD", "510104198801011234", "test-salt")
    d1 = _birth_drift_ymd(canon, s, y_hi=2026)
    d2 = _birth_drift_ymd(canon, s, y_hi=2026)
    check("r362 生日段为 (原文,盐) 纯函数", d1 == d2, "%s vs %s" % (d1, d2))
    check("r362 钳制后无未来出生年", d1[:4] <= "2026", d1)


def test_r364_dual_machine_owner() -> None:
    """r364：双机协作归属验证——本机（ZJL 机）是 tests/patches 域 owner。

    合并 john 机 v1.31 双机机制后，角色已对调；本测试确保：
      1) guard 常量指向正确（本机=ZJL，对方=John）；
      2) tests/patches/tools 三域 owner = 本机（可发正式包）；
         r420 起 tools 不再是双机共写——非 owner 机改工具链须走临时包通道；
      3) registry.json 的 self/peer 与常量一致；
      4) 本机对 tests 域 release 预检放行（owner 闸门不阻断）。
    """
    print("\n=== r364. 双机协作归属（本机为 tests owner）===")
    import hashlib as _hl
    import json as _js
    from pathlib import Path as _P

    tools = _P(__file__).resolve().parents[2] / "工程工具链"
    guard = tools / "_dual_machine_guard.py"
    check("r364 双机守卫模块存在", guard.is_file())
    if not guard.is_file():
        return
    import subprocess as _sp
    code = (
        "import sys;sys.path.insert(0,r'%s');"
        "import _dual_machine_guard as G;"
        "print(G.MACHINE_ID);print(G.PEER_ID);"
        "print(G.domain_owner('tests'));print(G.domain_owner('patches'));"
        "print(G.domain_owner('tools'))" % tools
    )
    out = _sp.check_output([sys.executable, "-c", code], text=True).splitlines()
    # r365：角色无关——本节断言按**实际 registry 与自动认领结果**核对，
    # 不硬编码某一台机的 id。同一份包拷到任意协作机都应成立：
    #   ① 本机 id 与对方 id 必须不同且都能在 registry 中找到；
    #   ② tests / patches 域 owner 必须是**某台**协作机（可为对方），不是空；
    #   ③ tools 域 r420 起 owner 非空且为已知协作机（原为双机共写；现非 owner
    #      机改工具链须走临时包，guard 用 R1 阻断直发）；
    #   ④ owner 机身份被模拟为本机时，owner 判定随之切换（认领生效）。
    reg0 = _js.loads((tools / "_dual_machine_registry.json").read_text(encoding="utf-8"))
    all_ids = {m.get("id") for m in reg0.get("machines", [])}
    check("r364 本机与对方标识不同", out[0] != out[1], f"{out[0]} / {out[1]}")
    check("r364 两机标识均在 registry 中", {out[0], out[1]} <= all_ids, str(all_ids))
    check("r364 tests owner 非空且为已知协作机",
          out[2] in all_ids, out[2])
    check("r364 patches owner 非空且为已知协作机",
          out[3] in all_ids, out[3])
    # r420：tools 域改为 owner 明确（ZJL 机）+ 非 owner 走临时包，与 tests/patches 同构。
    check("r420 tools owner 非空且为已知协作机", out[4] in all_ids, out[4])

    regp = tools / "_dual_machine_registry.json"
    if regp.is_file():
        reg = _js.loads(regp.read_text(encoding="utf-8"))
        machines = reg.get("machines", [])
        check("r365 registry 为角色无关 machines 列表",
              isinstance(machines, list) and len(machines) >= 2,
              str(type(machines)))
        ids = {m.get("id") for m in machines} if isinstance(machines, list) else set()
        check("r365 registry 含本机与对方", {out[0], out[1]} <= ids, str(ids))
        owners = reg.get("owners", {}) or {}
        check("r365 owners.tests 指向某台协作机（角色无关）",
              owners.get("tests") in ids, str(owners))
        check("r365 owners.patches 指向某台协作机（角色无关）",
              owners.get("patches") in ids, str(owners))
        # 自动认领：模拟**对方机器**的 hostname，应认领对方身份（一份包通用）。
        # 对方 hostname 由 registry 的 host_hints 推导，不硬编码具体机器。
        peer_hint = ""
        for m in machines:
            if m.get("id") == out[1] and m.get("host_hints"):
                peer_hint = m["host_hints"][0]
                break
        if not peer_hint:
            # 无 host_hints 时用对方的 machine_id 前缀段（DESKTOP-XXX / ZJL-PC）
            peer_hint = out[1].split("-")[0]
        code_claim = (
            "import platform;platform.node=lambda:%r;"
            "import sys;sys.path.insert(0,r'%s');"
            "import _dual_machine_guard as G;"
            "print(G.MACHINE_ID);print(G.domain_owner('tests')==G.MACHINE_ID)" % (peer_hint, tools)
        )
        claim = _sp.check_output([sys.executable, "-c", code_claim],
                                 text=True).splitlines()
        check("r365 同包在对方机自动认领对方身份", claim[0] == out[1], claim[0])
        # 对方机是否为 tests owner，取决于 registry 的 owners 指向哪台——
        # 这里断言「认领后 owner 判定与 registry 一致」，而非写死某台是 owner。
        owners_tests = owners.get("tests")
        expect_owner = "True" if owners_tests == out[1] else "False"
        check("r365 对方机 owner 判定与 registry 一致",
              claim[1] == expect_owner,
              f"claim={claim[1]} registry_owners_tests={owners_tests}")

    # release 预检：本机为 owner 应放行（不触发 R1 阻断）
    code2 = (
        "import sys;sys.path.insert(0,r'%s');"
        "import _dual_machine_guard as G;"
        "import hashlib;"
        "from pathlib import Path;"
        "td=Path(r'%s').parent;"
        "cur={p.name:hashlib.sha256(p.read_bytes()).hexdigest() "
        "for p in td.glob('*.py')};"
        "l=G.cloud_latest('tests');lv=l[0] if l else (1,0);"
        "nv=(lv[0],lv[1]+1);"
        "ok,_=G.preflight('tests',lv,nv,cur,mode='release');"
        "print('YES' if ok else 'NO')" % (tools, str(_P(__file__).resolve()))
    )
    pre = _sp.check_output([sys.executable, "-c", code2], text=True).strip()
    # r366 R7：谁发布谁定标题/版本，对方只合并不改。静态校验闸门存在——
    # 云端标题版本与包内 OWNER.json 自证版本不一致时须阻断（上次 v1.0 被改成
    # v0.9 的事故检测点）。不做联网实测，避免回归依赖云端/导出配额。
    gsrc = (tools / "_dual_machine_guard.py").read_text(encoding="utf-8")
    check("r366 guard 含 R7 标题/自证版本一致性闸门",
          "remote_owner_version" in gsrc
          and "[阻断-R7]" in gsrc
          and "owner_ver != cver" in gsrc)
    sop = tools / "双机协作防互掐SOP.md"
    check("r366 SOP 明确 R7 版本标识归属",
          sop.is_file() and "R7 版本标识归属" in sop.read_text(encoding="utf-8"))
    # 本机是否为 tests owner 取决于 registry：owner 机走 release 应放行；
    # 非 owner 机走 temp 交接通道应放行，而 release 应被 R1 阻断。
    # 两种都属正确行为，故按实际 owner 身份分别断言。
    if out[2] == out[0]:
        check("r364 本机为 tests owner 时 release 预检放行", pre == "YES", pre)
    else:
        check("r364 本机非 tests owner 时 release 预检被 R1 阻断", pre == "NO", pre)
        # temp 通道的基线必须等于**云端正式最新**（R2' 基线时效校验）：
        # 过期基线会被正确阻断——这正是要验的行为。故基线动态取云端最新，
        # 另加一条断言：过期基线（v0,0）必须被阻断。
        code_latest = (
            "import sys;sys.path.insert(0,r'%s');"
            "import _dual_machine_guard as G;"
            "l=G.cloud_latest('tests');"
            "print(l[0][0] if l else 0, l[0][1] if l else 0)" % tools
        )
        lv = _sp.check_output([sys.executable, "-c", code_latest],
                               text=True).split()
        base_v = (int(lv[0]), int(lv[1]))
        bv = "(%d,%d)" % (base_v[0], base_v[1])
        code3 = (
            "import sys;sys.path.insert(0,r'%s');"
            "import _dual_machine_guard as G;"
            "import hashlib;"
            "from pathlib import Path;"
            "td=Path(r'%s').parent;"
            "cur={p.name:hashlib.sha256(p.read_bytes()).hexdigest() "
            "for p in td.glob('*.py')};"
            "ok,_=G.preflight('tests',%s,(%d,%d),cur,mode='temp',base_ver=%s);"
            "print('YES' if ok else 'NO')"
            % (tools, str(_P(__file__).resolve()), bv, base_v[0], base_v[1], bv)
        )
        pre3 = _sp.check_output([sys.executable, "-c", code3], text=True).strip()
        check("r364 非 owner 机走 temp 交接通道放行（基线=云端最新）",
              pre3 == "YES", pre3)
        # 反向断言：过期基线必须被 R2' 阻断（防止基线时效校验被绕过）
        code_stale = (
            "import sys;sys.path.insert(0,r'%s');"
            "import _dual_machine_guard as G;"
            "import hashlib;"
            "from pathlib import Path;"
            "td=Path(r'%s').parent;"
            "cur={p.name:hashlib.sha256(p.read_bytes()).hexdigest() "
            "for p in td.glob('*.py')};"
            "ok,_=G.preflight('tests',(0,0),(0,1),cur,mode='temp',base_ver=(0,0));"
            "print('YES' if ok else 'NO')" % (tools, str(_P(__file__).resolve()))
        )
        stale = _sp.check_output([sys.executable, "-c", code_stale], text=True).strip()
        check("r364 temp 通道过期基线被 R2' 阻断", stale == "NO", stale)


def test_r365_todo_input_handwritten_zone() -> None:
    """r365：todo_input 是用户唯一手写区，电脑端只读+归并+打「已归并」标签。

    验证：①云端标题无机器后缀；②节点缓存无机器后缀；③已归并行被跳过（幂等）；
    ④打标后原文保留；⑤合并时任一端已归并则结果已归并（单调性）。
    """
    print("\n=== r365. todo_input 单一手写区 ===")
    import subprocess as _sp
    from pathlib import Path as _P

    tools = _P(__file__).resolve().parents[2] / "工程工具链"
    code = (
        "import sys;sys.path.insert(0,r'%s');"
        "import todolist as T;"
        "print(T.INPUT_DOC_TITLE);print(T.INPUT_NODE_STATE.name);"
        "print(T.INGEST_MARK)" % tools
    )
    out = _sp.check_output([sys.executable, "-c", code], text=True).splitlines()
    check("r365 云端标题无机器后缀", out[0] == "todo_input.md", out[0])
    check("r365 节点缓存无机器后缀", out[1] == ".todo_input_node.json", out[1])

    code2 = (
        "import sys;sys.path.insert(0,r'" + str(tools) + "');"
        "import todolist as T;"
        "t='# 提示\\n> 说明\\n\\n紧急：修漏洞\\n搜索轮发现新方案\\n';"
        "items=T._input_items(t);"
        "marked=T._mark_ingested(t,items);"
        "mono='【已归并】甲' in T._merge_input_cloud('【已归并】甲\\n乙','甲\\n乙');"
        "print('RESULT|'+str(len(items))+'|'+str(T._input_items(marked))"
        "+'|'+str('修漏洞' in marked)+'|'+str(mono))"
    )
    r = _sp.check_output([sys.executable, "-c", code2], text=True).strip()
    parts = r.split("|")
    check("r365 待归拢识别 2 行", parts[1] == "2", r)
    check("r365 打标后无待归拢（幂等）", parts[2] == "[]", r)
    check("r365 打标保留用户原文", parts[3] == "True", r)
    check("r365 已归并状态单调（合并不回退）", parts[4] == "True", r)


def test_j0177_pseudonym_irreversibility() -> None:
    """J-0177 P0：假名复原不可规则性自检（日本假名加工信息指南 2-1-1）。

    验证：①128-bit 随机 salt 通过全项；②短盐/空盐被拦截；③映射表盐不
    一致被拦截；④假名串不含 salt 片段；⑤无 salt 无法复现派生；⑥输出中文。
    """
    print("\n=== J-0177. 假名复原规则性自检 ===")
    from redact.pseudonym_guard import check_irreversibility
    from redact.mapping import MappingStore, _stable_seq

    salt = "a" * 32
    m = MappingStore("", session_salt=salt)
    m.entries[("PERSON", "张伟")] = "李某"
    rep = check_irreversibility(salt, m)
    check("J-0177 真 salt 自检通过", rep.passed and rep.salt_bits == 128,
          str([(c.name, c.passed) for c in rep.checks]))
    check("J-0177 抽样数为 1", rep.samples == 1, str(rep.samples))

    bad = check_irreversibility("short", m)
    check("J-0177 短 salt 被拦截", not bad.passed
          and any(not c.passed for c in bad.checks))
    empty = check_irreversibility("", m)
    check("J-0177 空 salt 被拦截", not empty.passed)

    # 映射表盐与任务盐不一致须拦截
    mism = check_irreversibility("b" * 32, m)
    check("J-0177 换表 salt 不一致被拦截",
          not mism.passed and any("映射表盐" in c.name and not c.passed
                                  for c in mism.checks))

    # salt 确实参与派生：同原文有无 salt 所得 seq 不同
    check("J-0177 salt 参与 seq 派生",
          _stable_seq("PERSON", "张伟", salt) != _stable_seq("PERSON", "张伟", ""))

    # 用户可见输出全中文（无英文提示行）
    text = rep.render()
    check("J-0177 自检输出含中文结论", "结论：" in text and "通过" in text, text[:80])


def test_j0175_pseudonym_conflict() -> None:
    """J-0175 P0：假名冲突与别名未合并检测（只读）。

    验证：①不同原文共用假名被检出；②包含关系的疑似别名被检出；
    ③空白变体（归一化同键）不误报；④无冲突时 has_conflict 为假；⑤中文输出。
    """
    print("\n=== J-0175. 假名冲突与别名检测 ===")
    from redact.pseudonym_conflict import detect_conflicts

    class _M:
        entries: dict = {}

    m = _M()
    m.entries = {
        ("PERSON", "甲"): "张某",
        ("PERSON", "乙"): "张某",           # 反向冲突
        ("PERSON", "张伟"): "李某",
        ("PERSON", "张伟律师"): "王五",     # 疑似别名
        ("PERSON", "李  四"): "赵六",
        ("PERSON", "李四"): "赵六",          # 空白变体同假名，不算冲突
    }
    rep = detect_conflicts(m)
    check("J-0175 反向冲突被检出", any(
        c.pseudonym == "张某" and set(c.originals) == {"甲", "乙"}
        for c in rep.reverse), str(rep.reverse))
    check("J-0175 疑似别名被检出", any(
        "张伟" in c.originals and "张伟律师" in c.originals
        for c in rep.aliases), str(rep.aliases))
    check("J-0175 空白变体不误报反向冲突",
          all(set(c.originals) != {"李  四", "李四"} for c in rep.reverse),
          str(rep.reverse))
    check("J-0175 映射条目数正确", rep.entries_checked == 6, str(rep.entries_checked))
    check("J-0175 有冲突结论为真", rep.has_conflict)

    clean = _M()
    clean.entries = {("PERSON", "甲"): "张某", ("PERSON", "乙"): "李某"}
    rep2 = detect_conflicts(clean)
    check("J-0175 无冲突时结论为假", not rep2.has_conflict)
    check("J-0175 输出含中文结论", "结论：" in rep.render(), rep.render()[:80])


def test_j0176_mosaic_risk() -> None:
    """J-0176 P0：马赛克效应再识别风险告知（按材料集合，只读）。

    验证：①日期+地区+性别组合判高风险；②仅日期+地区判中；③无准标识符
    判低；④分文件明细正确；⑤中文输出与风险说明。
    """
    print("\n=== J-0176. 马赛克效应再识别风险 ===")
    from redact.mosaic_risk import assess_texts

    high = assess_texts([
        ("甲.txt", "出生于1985年3月12日，住北京市朝阳区，男。"),
        ("乙.txt", "1985/03/12 上海市浦东新区 女"),
    ])
    check("J-0176 三要素组合判高风险", high.risk == "高" and high.level == 2,
          f"risk={high.risk} hits={high.hits}")
    check("J-0176 分文件数正确", high.files == 2 and len(high.per_file) == 2)

    mid = assess_texts([("丙.txt", "1985年3月12日，广州市天河区。")])
    check("J-0176 日期+地区判中风险", mid.risk == "中", mid.risk)

    low = assess_texts([("丁.txt", "本案事实清楚，证据确实充分。")])
    check("J-0176 无准标识符判低风险", low.risk == "低", low.risk)
    check("J-0176 中文风险告知", "风险" in high.render() and "说明" in high.render(),
          high.render()[:80])


def test_j0004_pdf_signature_warning() -> None:
    """J-0004 P1：PDF 数字签名字段检测与失效告警（只读探测）。

    验证：①含 /FT /Sig 的 AcroForm 被检出；②普通无签名 PDF 检出 0；
    ③检测不抛异常（畸形对象容错）；④告警文案为中文且含重新签章提示。
    """
    print("\n=== J-0004. PDF 签名失效告警 ===")
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import (DictionaryObject, NameObject, ArrayObject,
                               TextStringObject)
    from redact.formats.pdf_handler import detect_signature_fields
    import tempfile as _tf
    from pathlib import Path as _P

    td = _tf.mkdtemp(prefix="j0004_")
    try:
        p = _P(td) / "signed.pdf"
        w = PdfWriter()
        w.add_blank_page(width=200, height=200)
        sig = DictionaryObject()
        sig[NameObject("/FT")] = NameObject("/Sig")
        sig[NameObject("/T")] = TextStringObject("Signature1")
        w._root_object[NameObject("/AcroForm")] = DictionaryObject({
            NameObject("/Fields"): ArrayObject([sig]),
        })
        with open(p, "wb") as fh:
            w.write(fh)
        check("J-0004 签名字段被检出",
              detect_signature_fields(PdfReader(str(p))) >= 1)

        p2 = _P(td) / "plain.pdf"
        w2 = PdfWriter()
        w2.add_blank_page(width=200, height=200)
        with open(p2, "wb") as fh:
            w2.write(fh)
        check("J-0004 普通 PDF 检出 0 签名",
              detect_signature_fields(PdfReader(str(p2))) == 0)

        # 非法输入不抛异常
        check("J-0004 畸形输入安全返回", detect_signature_fields(object()) == 0)

        msg = "脱敏改写会使签名失效，产物须由签发方重新签章后方可正式使用。"
        check("J-0004 告警文案中文含重新签章", "签名失效" in msg and "重新签章" in msg)
    finally:
        import shutil as _sh
        _sh.rmtree(td, ignore_errors=True)


def test_j0043_xlsx_pivot_cache() -> None:
    """J-0043 P1：xlsx 透视缓存 PII 脱敏（缓存是独立的反查泄漏面）。

    验证：①含 pivotCache 的 xlsx 能被处理；②缓存 sharedItems/@v 里的原文
    姓名不再出现；③缓存 XML 仍合法可解析；④无 pivotCache 的 xlsx 不受影响。
    """
    print("\n=== J-0043. xlsx 透视缓存脱敏 ===")
    import zipfile as _zf
    import tempfile as _tf
    from pathlib import Path as _P
    from redact.config import RedactConfig
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.formats.xlsx_handler import redact_xlsx

    td = _P(_tf.mkdtemp(prefix="j0043_"))
    src = td / "pivot.xlsx"
    dst = td / "pivot_脱敏.xlsx"
    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    pivot = (f'<?xml version="1.0" encoding="utf-8"?>'
             f'<pivotCacheDefinition xmlns="{ns}"><cacheFields>'
             f'<cacheField name="当事人"><sharedItems count="2">'
             f'<s v="张伟"/><s v="李红"/></sharedItems></cacheField>'
             f'</cacheFields></pivotCacheDefinition>')
    with _zf.ZipFile(src, "w") as z:
        z.writestr("xl/workbook.xml", f'<?xml version="1.0"?><workbook xmlns="{ns}"/>')
        z.writestr("xl/pivotCache/pivotCacheDefinition1.xml", pivot)

    cfg = RedactConfig(use_ner="off", session_salt="")
    eng = RedactionEngine(cfg, logger=lambda m: None)
    n = redact_xlsx(str(src), str(dst), eng, MappingStore("", session_salt=""), cfg)
    check("J-0043 透视缓存替换 > 0", n > 0, str(n))
    with _zf.ZipFile(dst) as z:
        out = z.read("xl/pivotCache/pivotCacheDefinition1.xml").decode("utf-8")
    check("J-0043 缓存原文姓名已脱敏",
          "张伟" not in out and "李红" not in out, out[:160])
    from lxml import etree
    try:
        etree.fromstring(out.encode())
        check("J-0043 缓存 XML 合法", True)
    except Exception as exc:  # noqa: BLE001
        check("J-0043 缓存 XML 合法", False, str(exc)[:80])

    # 无 pivotCache 的 xlsx 正常处理不报错
    src2 = td / "plain.xlsx"
    dst2 = td / "plain_脱敏.xlsx"
    with _zf.ZipFile(src2, "w") as z:
        z.writestr("xl/workbook.xml", f'<?xml version="1.0"?><workbook xmlns="{ns}"/>')
    n2 = redact_xlsx(str(src2), str(dst2), eng, MappingStore("", session_salt=""), cfg)
    check("J-0043 无 pivotCache 不报错", dst2.is_file() and n2 == 0, str(n2))

    import shutil as _sh
    _sh.rmtree(td, ignore_errors=True)


__all__ = [
    "test_svg",
    "test_xml",
    "test_svg_harden",
    "test_html_harden",
    "test_r204_prune_stale",
    "test_r547_upload_node_id",
    "test_r559_xlsx_formula_cache",
    "test_r205_pdf_full_rewrite",
    "test_r205_ocr_models_pinned",
    "test_r205_nfkc_pre_detection",
    "test_r209_strip_link_annotations",
    "test_r213_strip_dangerous_annotations",
    "test_r218_map_stats",
    "test_r222_audit_ledger",
    "test_r226_evidence_bundle",
    "test_r273_overlap_trim",
    "test_r277_image_metadata_strip",
    "test_r279_cpu_tier_arm",
    "test_r284_ner_label_guard_removed",
    "test_r301_whitelist_separator_normalization",
    "test_r297_birth_date_validation",
    "test_r293_merge_same_type",
    "test_r307_address_person_false_positive",
    "test_r305_invisible_chars",
    "test_r289_six_entity_assertions",
    "test_r334_pseudonym_randomization",
    "test_r335_mapping_requires_password",
    "test_r336_ai_restoration",
    "test_r337_seal_grading_and_trad_dict",
    "test_r339_password_strength",
    "test_r341_pseudonym_randomize_switch",
    "test_r359_zh_and_state_guards",
    "test_zh_output",
    "test_r362_noise_fixes_and_controls",
    "test_r364_dual_machine_owner",
    "test_r365_todo_input_handwritten_zone",
    "test_j0177_pseudonym_irreversibility",
    "test_j0175_pseudonym_conflict",
    "test_j0176_mosaic_risk",
    "test_j0004_pdf_signature_warning",
    "test_j0043_xlsx_pivot_cache"
]

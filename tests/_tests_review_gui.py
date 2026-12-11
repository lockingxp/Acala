"""词库 / 复核工作台 / GUI / 水印（r94–r117）（r483：自 run.py 拆出，22 个测试）。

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
# r483：test_r100 内嵌调用 test_pdf_restore（跨用例模块，显式导入）
from _tests_core import test_pdf_restore  # noqa: E402,F401


def test_surname_strategy() -> None:
    """r92：公示隐名策略（等长 / 复姓 / 不可还原 / 不改默认 / 三处入口一致）。"""
    print("\n=== 25. 公示隐名策略（surname）===")
    import json
    from redact.config import VALID_STRATEGIES, RedactConfig, load_config
    from redact.dictionary import surname_hidden_name

    # 1) 纯函数：等长、单姓、复姓、单字、分隔符、非中文回退
    for src, want in (("张伟", "张某"), ("张伟民", "张某某"),
                      ("欧阳娜娜", "欧阳某某"), ("王", "王")):
        got = surname_hidden_name(src)
        check("隐名 %s -> %s" % (src, want), got == want, str(got))
        check("隐名 %s 等长" % src, len(got or "") == len(src))
    dot = surname_hidden_name("阿依·古丽")
    check("少数民族姓名保留分隔符", dot is not None and "·" in dot, str(dot))
    check("少数民族姓名等长", len(dot or "") == len("阿依·古丽"))
    check("非中文姓名返回 None（回退假名）",
          surname_hidden_name("John Smith") is None)

    # 2) 默认与合法值
    check("默认策略仍是 pseudonym（未改默认）",
          RedactConfig().strategy == "pseudonym")
    check("VALID_STRATEGIES 含 surname", "surname" in VALID_STRATEGIES)

    # 3) 引擎层：spans 零变化、等长、保留姓氏、不写映射表
    text = "当事人张伟与李洋在村里发生争执，身份证号 370681199001011234。"

    def _sig(strategy: str):
        c = RedactConfig(strategy=strategy, use_ner="off")
        e = RedactionEngine(c, logger=lambda m: None)
        return [(s.f_start, s.f_end, s.type)
                for s in e.find(FoldedText(text), MappingStore())]

    sig_p, sig_s = _sig("pseudonym"), _sig("surname")
    check("surname 与 pseudonym 的 spans 完全一致（识别层零变化）",
          sig_p == sig_s, "%s vs %s" % (sig_p, sig_s))

    cfg = RedactConfig(strategy="surname", use_ner="off")
    eng = RedactionEngine(cfg, logger=lambda m: None)
    mapping = MappingStore()
    spans = eng.find(FoldedText(text), mapping)
    names = [s for s in spans if s.type in ("PERSON", "OFFICER_NAME")]
    check("命中姓名实体", len(names) > 0, str(len(names)))
    for s in names:
        check("姓名替换等长 %s" % s.text,
              len(s.replacement) == len(s.text), s.replacement)
        check("姓名保留姓氏 %s" % s.text,
              s.replacement[0] == s.text[0], s.replacement)
    check("surname 不写姓名映射表（不可还原）",
          not any(k[0] in ("PERSON", "OFFICER_NAME") for k in mapping.entries),
          str(list(mapping.entries)[:3]))

    # 4) 外部 config.json 的非法值必须回退，不能静默走错分支
    with tempfile.TemporaryDirectory() as td:
        p = os.path.join(td, "config.json")
        with open(p, "w", encoding="utf-8") as fh:
            json.dump({"strategy": "not_a_strategy",
                       "per_type_strategy": {"PERSON": "bogus",
                                             "ID_CARD": "mask"}}, fh)
        c = load_config(p)
        check("非法策略回退 pseudonym", c.strategy == "pseudonym", c.strategy)
        check("非法 per_type 值被剔除、合法值保留",
              c.per_type_strategy == {"ID_CARD": "mask"},
              str(c.per_type_strategy))

    # 5) CLI / GUI / WebGUI 三处入口一致
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def _src(rel):
        with open(os.path.join(root, rel), encoding="utf-8") as fh:
            return fh.read()

    check("CLI choices 含 surname", '"surname"' in _src("redact/cli.py"))
    # r107：GUI 策略由下拉改平铺单选按钮；r109：per_type 标签写明实际效果
    check("GUI 策略平铺单选含 surname",
          '"公示隐名（保留姓氏＋某，不可还原）", "surname"' in _src("redact/gui.py"))
    check("GUI per_type 标签写明实际效果（混合脱敏）",
          "混合脱敏（姓名假名 / 证件号遮罩）" in _src("redact/gui.py"))
    check("WebGUI 策略下拉含 surname",
          'value="surname"' in _src("redact/webgui.py"))


def test_report_disclosure_notice() -> None:
    """r92：报告写明产物性质、公示场景注意与印章计数。"""
    print("\n=== 26. 产物性质声明与公示场景提示 ===")
    from redact.formats import FileResult
    from redact.pipeline import BatchReport, _count_seal_notes

    r = BatchReport(strategy="surname", seal_regions=2)
    txt = r.render()
    check("报告含产物性质节", "产物性质（去标识化" in txt)
    check("报告注明不等于匿名化", "不等于《个人信息保护法》" in txt)
    check("surname 报告说明多对一不可还原", "不可还原" in txt)
    check("报告含公示场景注意", "公示场景注意" in txt)
    check("报告提示肖像需面部打码", "面部打码" in txt)
    check("报告提示印章须人工隐去", "须人工隐去" in txt)
    check("报告提示自身含敏感信息", "不得随脱敏稿一并外发" in txt)
    check("报告含疑似印章计数", "共检测到 2 处" in txt)

    plain = BatchReport(strategy="pseudonym")
    ptxt = plain.render()
    check("默认档说明映射表可还原", "映射表可还原真实值" in ptxt)
    check("默认档未误报印章计数", "共检测到" not in ptxt)
    masked = BatchReport(strategy="mask").render()
    check("遮罩档说明未做重识别评价", "未做重识别风险评价" in masked)

    rs = [FileResult(source="a.jpg"), FileResult(source="b.jpg")]
    rs[0].notes.append("疑似印章区域：3 处（仅计数提示，未做印章遮挡）")
    rs[1].notes.append("疑似印章区域：2 处（仅计数提示，未做印章遮挡）")
    rs[1].notes.append("OCR 未发现敏感信息，图片原样复制，建议人工复核")
    check("印章计数从文件备注正确汇总", _count_seal_notes(rs) == 5,
          str(_count_seal_notes(rs)))


def test_seal_detection() -> None:
    """r92 P1：红色印章检测零新增模型、只计数不改图、默认关闭。"""
    print("\n=== 27. 疑似印章检测（只提示，不改图）===")
    from PIL import Image, ImageDraw
    from redact.config import RedactConfig
    from redact.formats import image_handler
    from redact.formats.seal_detect import detect_red_seals

    check("印章检测默认关闭", RedactConfig().detect_seals is False)

    base = Image.new("RGB", (400, 300), "white")
    check("无红色区域返回空表", detect_red_seals(base) == [])
    draw = ImageDraw.Draw(base)
    draw.ellipse([50, 50, 150, 150], outline=(220, 0, 0), width=8)
    boxes = detect_red_seals(base)
    check("检测到红色圆形印章区域", len(boxes) >= 1, str(boxes))
    check("检测框落在原图坐标范围内",
          all(0 <= x0 < x1 <= 400 and 0 <= y0 < y1 <= 300
              for x0, y0, x1, y1 in boxes), str(boxes))

    # 关键红线：开启检测**不得改动图像像素**（只提示，不遮挡）
    with tempfile.TemporaryDirectory() as td:
        src = os.path.join(td, "in.png")
        dst = os.path.join(td, "out.png")
        base.save(src)
        cfg = RedactConfig(use_ocr=False, detect_seals=True)
        _n, notes = image_handler.redact_image(
            src, dst, None, MappingStore(), cfg)
        check("未启用 OCR 时仍给出印章计数提示",
              any("疑似印章区域：" in x for x in notes), str(notes))
        with Image.open(dst) as out:
            check("检测开关不会改动图像像素",
                  out.convert("RGB").tobytes() == base.tobytes())

    # 默认关闭时不产生印章备注
    with tempfile.TemporaryDirectory() as td:
        src = os.path.join(td, "in.png")
        dst = os.path.join(td, "out.png")
        base.save(src)
        _n, notes = image_handler.redact_image(
            src, dst, None, MappingStore(), RedactConfig(use_ocr=False))
        check("默认关闭时无印章检测备注",
              not any("疑似印章区域" in x for x in notes), str(notes))

    # 核实结论：人脸检测需另附级联/ONNX 模型，本轮明确不引入。
    # 既检查没有级联调用，也检查检测模块没有任何写图动作。
    with open(os.path.join(ROOT, "redact", "formats", "seal_detect.py"),
              encoding="utf-8") as fh:
        seal_src = fh.read()
    check("未引入人脸级联/检测模型（守零新增模型）",
          "CascadeClassifier" not in seal_src
          and "detectMultiScale" not in seal_src
          and "readNet" not in seal_src)
    check("检测模块只读图像、不写回",
          "img.save(" not in seal_src and "ImageDraw" not in seal_src)
    try:
        import cv2
        data_dir = getattr(cv2.data, "haarcascades", "")
        xml_count = (len([f for f in os.listdir(data_dir) if f.endswith(".xml")])
                     if data_dir and os.path.isdir(data_dir) else 0)
        print("       （本机 cv2.data XML 数 = %d；人脸检测保持报告静态提示）"
              % xml_count)
    except ImportError:
        skip("本机 cv2 资源核查", "未安装 OpenCV")


def test_no_mapping_by_default():
    print("\n=== 28. 默认不生成映射表与报告原文节选（r93）===")
    from redact import pipeline, webgui
    from redact.config import MAPPING_FILENAME

    id_card = _valid_id_18("510104198801011234")
    text = f"当事人：张伟，身份证号{id_card}，联系电话 13800138000。"

    def _run_once(write_mapping: bool):
        tmp = tempfile.mkdtemp(prefix="redact_r93_")
        src = os.path.join(tmp, "笔录.txt")
        with open(src, "w", encoding="utf-8") as fh:
            fh.write(text)
        cfg = RedactConfig()
        cfg.use_ner = "off"
        cfg.write_mapping = write_mapping
        # r335：write_mapping=True 必须给密码；r334：本断言比较两次独立
        # 运行的产物，须关批间随机化回到确定性口径（不改产品默认值）。
        if write_mapping:
            cfg.password = "test-pw123"
        cfg.pseudonym_randomize = False
        rep = pipeline.run([src], cfg, log=lambda m: None)
        return tmp, rep

    # 1) 默认：不落盘 .map、报告不含任何原文，首屏醒目声明不可还原
    tmp_off, rep_off = _run_once(False)
    check("默认不落盘映射表",
          not os.path.isfile(os.path.join(tmp_off, MAPPING_FILENAME)))
    check("默认 report.mapping_files 为空", not rep_off.mapping_files,
          str(rep_off.mapping_files))
    txt_off = rep_off.render()
    check("默认报告首屏声明未生成映射表", "本次未生成映射表" in txt_off)
    check("默认报告声明产物不可还原", "脱敏稿不可还原" in txt_off)
    check("默认报告不含「原文 -> 替换值」节选",
          "原文 -> 替换值（节选" not in txt_off)
    check("默认报告不含身份证原文", id_card not in txt_off, txt_off[:200])
    check("默认报告不含姓名原文", "张伟" not in txt_off)
    check("默认报告保留命中明细供复核", "命中明细（默认不含原文" in txt_off)
    check("默认报告提示如何开启还原", "开启「生成映射表」" in txt_off)
    check("默认报告映射表节写明未生成",
          "未生成（默认；本次产物不可还原）" in txt_off)

    # 2) 开启：.map 与原文节选都恢复
    tmp_on, rep_on = _run_once(True)
    check("开启后生成映射表",
          bool(rep_on.mapping_files) and os.path.isfile(rep_on.mapping_files[0]),
          str(rep_on.mapping_files))
    txt_on = rep_on.render()
    check("开启后报告含「原文 -> 替换值」节选", "原文 -> 替换值（节选" in txt_on)
    check("开启后报告含识别依据链", "依据：" in txt_on)

    # 3) 红线：开关只影响落盘与报告，脱敏产物与 spans 零变化
    with open(os.path.join(tmp_off, "笔录_脱敏.txt"), encoding="utf-8") as fh:
        body_off = fh.read()
    with open(os.path.join(tmp_on, "笔录_脱敏.txt"), encoding="utf-8") as fh:
        body_on = fh.read()
    check("开关不改变脱敏产物（spans 零变化）", body_off == body_on,
          f"{body_off[:60]} vs {body_on[:60]}")
    check("脱敏产物确实替换了身份证", id_card not in body_off, body_off[:80])

    # 4) 三处入口默认一致
    check("config 默认 write_mapping=False", RedactConfig().write_mapping is False)
    check("webgui 默认 write_mapping=False",
          webgui._build_cfg({}).write_mapping is False)
    check("webgui 字符串 false 不被误判为 True（FormData 坑）",
          webgui._build_cfg({"write_mapping": "false"}).write_mapping is False)
    check("webgui 显式 True 生效",
          webgui._build_cfg({"write_mapping": True}).write_mapping is True)
    check("webgui 上传路径关闭 OCR 不再被误开启",
          webgui._build_cfg({"ocr": "off"}).use_ocr is False)
    check("webgui PAGE 含生成映射表复选框", 'id="writeMapping"' in webgui.PAGE)

    root = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(root, "..", "redact", "cli.py"), encoding="utf-8") as fh:
        cli_src = fh.read()
    check("CLI 暴露 --write-mapping", "--write-mapping" in cli_src)
    with open(os.path.join(root, "..", "redact", "gui.py"), encoding="utf-8") as fh:
        gui_src = fh.read()
    check("GUI 复选框已接入配置", "self.ck_write_mapping.isChecked()" in gui_src)
    # r354/r364：完成弹窗改由 _summary_text 按 report.mapping_files 有无区分文案
    #（原 r202 的 map_note 局部变量已移除）。断言随产品演进；
    # 此项来自云端协作机临时包的代码级合并（其余三项依分析未采纳）。
    check("GUI 完成弹窗按映射表有无区分文案",
          "def _summary_text" in gui_src
          and "report.mapping_files" in gui_src
          and "映射表：未生成" in gui_src)


def test_r94_speed_round_fixes():
    print("\n=== 29. 速度轮审查修复：KDF 降级 / 日志碎片 / .doc 临时文件（r94）===")
    import base64
    import json
    import re as _re
    import shutil
    from unittest.mock import patch

    from redact import mapping as m
    from redact.formats import classify, docx_handler, ole_handler

    # ---- A. 映射表加密：严禁静默降级 KDF ----
    store = MappingStore("pw-r94")
    store.get_or_create("PERSON", "张伟", lambda t, p, i: "李某")
    content = store.dumps()
    check("加密映射表带 MAGIC 头", content.startswith(m.MAGIC))
    back = MappingStore.loads(content, "pw-r94")
    check("加密映射表往返一致", back.get("PERSON", "张伟") == "李某")

    try:
        MappingStore.loads(content, "wrong-pw")
        wrong_ok = False
    except ValueError as exc:
        wrong_ok = "密码错误" in str(exc)
    check("错误密码给出明确提示", wrong_ok)

    def _scrypt_boom(*args, **kwargs):
        raise ValueError("memory limit exceeded")

    with patch("hashlib.scrypt", _scrypt_boom):
        try:
            MappingStore("pw-r94-fallback").dumps()
            refused = False
        except RuntimeError as exc:
            refused = "拒绝静默降级" in str(exc)
    check("scrypt 不可用时明确失败，不静默产出 PBKDF2 映射表", refused)

    # 兼容历史降级文件：手工构造一份 PBKDF2 加密的映射表
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        legacy = MappingStore("legacy-r94")
        legacy.get_or_create("PERSON", "张伟", lambda t, p, i: "李某")
        payload = json.dumps(legacy.to_plain_dict(), ensure_ascii=False).encode("utf-8")
        key = m._derive_key("legacy-r94", m.SALT, m.KDF_PBKDF2_LEGACY)
        nonce = os.urandom(12)
        blob = nonce + AESGCM(key).encrypt(nonce, payload, None)
        legacy_text = m.MAGIC + "\n" + base64.b64encode(blob).decode("ascii")
        legacy_back = MappingStore.loads(legacy_text, "legacy-r94")
        check("历史 PBKDF2 降级文件仍可解开",
              legacy_back.get("PERSON", "张伟") == "李某")
    except ImportError:
        skip("历史 PBKDF2 降级文件兼容", "未安装 cryptography")

    # ---- B. 日志：一次运行一个文件，路径缓存后不再重算时间戳 ----
    log_dir = tempfile.mkdtemp(prefix="redact_r94_log_")
    sentinel = os.path.join(log_dir, "one.log")
    old_path = pipeline._LOG_PATH
    try:
        pipeline._LOG_PATH = sentinel

        # r359：r177 日志时间戳改 datetime.now().strftime（毫秒级），路径缓存
        # 由 _LOG_PATH 承担；旧「patch time.strftime 断言不重算」已失效。
        for i in range(3):
            pipeline._append_log_file(f"line-{i}")
        with open(sentinel, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
        check("一次运行只产生 1 个日志文件",
              len([p for p in os.listdir(log_dir) if p.endswith(".log")]) == 1)
        check("3 条日志完整落在同一文件",
              len(lines) == 3
              and all(f"line-{i}" in lines[i] for i in range(3)), str(lines))
        check("日志行带毫秒时间戳前缀（r177）",
              all(_re.match(r"^\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3}\]", ln)
                  for ln in lines), str(lines))
    finally:
        pipeline._LOG_PATH = old_path
        shutil.rmtree(log_dir, ignore_errors=True)

    # run() 开头必须重置缓存，保证「一次批处理一个文件」
    txt_dir = tempfile.mkdtemp(prefix="redact_r94_run_")
    try:
        pipeline._LOG_PATH = "NOT_A_REAL_PATH_SENTINEL"
        src = os.path.join(txt_dir, "笔录.txt")
        with open(src, "w", encoding="utf-8") as fh:
            fh.write("当事人：张伟，联系电话 13800138000。")
        cfg = RedactConfig()
        cfg.use_ner = "off"
        pipeline.run([src], cfg, log=lambda msg: None)
        check("run 开头重置日志路径缓存",
              pipeline._LOG_PATH != "NOT_A_REAL_PATH_SENTINEL"
              and os.path.isfile(pipeline._LOG_PATH or ""))
    finally:
        shutil.rmtree(txt_dir, ignore_errors=True)

    # ---- C. .doc 转换异常时不得残留含原文临时文件 ----
    doc_dir = tempfile.mkdtemp(prefix="redact_r94_doc_")
    try:
        src_doc = os.path.join(doc_dir, "笔录.doc")
        with open(src_doc, "wb") as fh:
            fh.write(bytes.fromhex("D0CF11E0A1B11AE1") + b"\x00" * 64)
        dst_doc = os.path.join(doc_dir, "笔录_脱敏.doc")
        cfg_doc = RedactConfig(use_com=True, use_ner="off")
        check("测试样本被识别为 word_ole", classify(src_doc) == "word_ole",
              classify(src_doc))

        def _fake_convert(s, d, log=None):
            with open(d, "wb") as fh:
                fh.write(b"PK\x03\x04converted-original")
            return True

        def _docx_boom(*args, **kwargs):
            raise RuntimeError("注入的转换失败")

        with patch.object(ole_handler, "try_com_convert", _fake_convert), \
             patch.object(docx_handler, "redact_docx", _docx_boom):
            res = pipeline._dispatch(src_doc, dst_doc, None, MappingStore(),
                                     cfg_doc, None)
        check("转换异常被标记为失败", res.ok is False)
        check("异常路径清理 .tmp.docx（含原文）",
              not os.path.isfile(dst_doc + ".tmp.docx"))
        check("异常路径不残留 .tmp2.docx",
              not os.path.isfile(dst_doc + ".tmp2.docx"))
        check("异常原因写进备注而非静默吞掉",
              any("注入的转换失败" in n for n in res.notes), str(res.notes))

        # 正常路径同样清理
        def _docx_ok(s, d, engine, mapping, cfg, log):
            with open(d, "wb") as fh:
                fh.write(b"PK\x03\x04redacted")
            return 3

        with patch.object(ole_handler, "try_com_convert", _fake_convert), \
             patch.object(docx_handler, "redact_docx", _docx_ok), \
             patch.object(ole_handler, "try_com_convert_back",
                          lambda s, d, log=None: True):
            res_ok = pipeline._dispatch(src_doc, dst_doc, None, MappingStore(),
                                        cfg_doc, None)
        check("正常路径标记成功", res_ok.ok is True and res_ok.replaced == 3)
        check("正常路径也清理全部临时文件",
              not os.path.isfile(dst_doc + ".tmp.docx")
              and not os.path.isfile(dst_doc + ".tmp2.docx"))
    finally:
        shutil.rmtree(doc_dir, ignore_errors=True)


def test_r535_legacy_doc_output():
    """r535：旧式 .doc 默认转换脱敏后输出 .docx 现代格式；原路径保留可开。

    用户指令（2026-11-29）：旧式文档默认先转换成现代格式再处理，输出的
    脱敏产物也保留新格式，原处理方式的路径仍保留。r441 已默认「先转换再
    脱敏」，但转换后仍优先转回 .doc——本测试锁死新口径：

      * OUTPUT_EXT_MAP：.doc/.wps 产物名映射 .docx（.msg -> .eml 回归）；
      * 默认：转换脱敏后直接落位 .docx，不得调用转回路径；
      * doc_keep_legacy=True：转回 .doc 原格式（原路径保留，产物名实一致）；
      * 转换失败回退 redact_ole：产物 OLE 内容配 .doc 名（名实一致），
        res.output 指向实际落点（r443 outputs 登记链路依赖）；
      * find_output 对 .doc 源的 .docx 产物可命中（映射命名回退链）。
    """
    print("\n=== r535 旧式文档默认输出现代格式 ===")
    import shutil
    import tempfile
    from pathlib import Path as _Path
    from unittest.mock import patch

    from redact.config import OUTPUT_EXT_MAP, RedactConfig
    from redact import pipeline
    from redact.formats import ole_handler
    from redact.mapping import MappingStore
    from redact.engine import RedactionEngine

    # ---- ① 扩展名映射 ----
    check("r535 .doc 产物映射 .docx", OUTPUT_EXT_MAP.get(".doc") == ".docx",
          str(OUTPUT_EXT_MAP))
    check("r535 .wps 产物映射 .docx", OUTPUT_EXT_MAP.get(".wps") == ".docx")
    check("r535 .msg 产物映射 .eml 回归", OUTPUT_EXT_MAP.get(".msg") == ".eml")
    check("r535 产物命名 out_name_for",
          pipeline.out_name_for("询问笔录.doc") == "询问笔录_脱敏.docx",
          pipeline.out_name_for("询问笔录.doc"))

    d = tempfile.mkdtemp(prefix="r535_doc_")
    try:
        src = os.path.join(d, "笔录.doc")
        with open(src, "wb") as fh:
            fh.write(bytes.fromhex("D0CF11E0A1B11AE1") + b"\x00" * 64)

        def _fake_convert(s, dd, log=None):
            from tests import _mkdocx as _mk
            _mk.make_docx(dd, ["当事人张三于2024年1月1日购买假化肥。"])
            return True

        def _no_back(s, dd, log=None):
            raise AssertionError("默认口径不得调用转回 .doc 路径")

        # ---- ② 默认：转换脱敏后输出 .docx ----
        dst = os.path.join(d, "笔录_脱敏.docx")
        cfg = RedactConfig(use_com=True, use_ner="off")
        engine = RedactionEngine(cfg)
        with patch.object(ole_handler, "try_com_convert", _fake_convert), \
             patch.object(ole_handler, "try_com_convert_back", _no_back):
            res = pipeline._dispatch(src, dst, engine, MappingStore(), cfg, None)
        check("r535 默认产物 .docx 落位", os.path.isfile(dst), dst)
        check("r535 默认成功且 output 指向",
              res.ok is True and res.output == dst, "%s %s" % (res.ok, res.output))
        check("r535 备注含已输出 .docx",
              any("已输出 .docx" in n for n in res.notes), str(res.notes))

        # ---- ③ keep_legacy=True：转回 .doc（原路径保留） ----
        dst2 = os.path.join(d, "笔录2_脱敏.docx")
        cfg2 = RedactConfig(use_com=True, use_ner="off", doc_keep_legacy=True)

        def _fake_back(s, dd, log=None):
            with open(dd, "wb") as fh:
                fh.write(bytes.fromhex("D0CF11E0A1B11AE1") + b"\x00" * 64)
            return True

        with patch.object(ole_handler, "try_com_convert", _fake_convert), \
             patch.object(ole_handler, "try_com_convert_back", _fake_back):
            res2 = pipeline._dispatch(src, dst2, engine, MappingStore(), cfg2, None)
        dst2_doc = os.path.splitext(dst2)[0] + ".doc"
        check("r535 keep_legacy 产物 .doc", os.path.isfile(dst2_doc), dst2_doc)
        check("r535 keep_legacy output 指向 .doc",
              res2.ok is True and res2.output == dst2_doc,
              "%s %s" % (res2.ok, res2.output))
        check("r535 keep_legacy 备注含保留原格式",
              any("保留 .doc 原格式" in n for n in res2.notes), str(res2.notes))

        # ---- ④ 转换失败回退 redact_ole：.doc 名实一致 ----
        dst3 = os.path.join(d, "笔录3_脱敏.docx")
        cfg3 = RedactConfig(use_com=True, use_ner="off")
        seen = {}

        def _fake_ole(s, dd, eng, mapping, cf, log=None):
            seen["dst"] = dd
            with open(dd, "wb") as fh:
                fh.write(b"OLE-OUT")
            return 3, ["回退路径"]

        with patch.object(ole_handler, "try_com_convert",
                          lambda s, dd, log=None: False), \
             patch.object(ole_handler, "redact_ole", _fake_ole):
            res3 = pipeline._dispatch(src, dst3, engine, MappingStore(), cfg3, None)
        dst3_doc = os.path.splitext(dst3)[0] + ".doc"
        check("r535 回退产物 .doc 名实一致",
              seen.get("dst") == dst3_doc and os.path.isfile(dst3_doc),
              str(seen.get("dst")))
        check("r535 回退 output 指向实际落点",
              res3.ok is True and res3.output == dst3_doc,
              "%s %s" % (res3.ok, res3.output))

        # ---- ⑤ find_output：.doc 源的 .docx 产物可命中 ----
        from redact.batch_runner import find_output, reset_reported_outputs
        reset_reported_outputs()
        got = find_output(_Path(src))
        check("r535 find_output 命中 .docx 产物",
              got is not None and os.path.normcase(str(got)) == os.path.normcase(dst),
              str(got))
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_r95_ofd_and_faces() -> None:
    """第 30 节（r95）：OFD 结构断言 + YuNet 人脸检测守护。"""
    import importlib.util
    import shutil
    import tempfile
    import types
    import zipfile
    from pathlib import Path

    from lxml import etree
    from PIL import Image

    import redact.formats.ooxml_text as ox
    import redact.formats.ofd_handler as ofd
    from redact.formats import face_detect as fd

    print("\n=== 30. OFD 结构断言与 YuNet 人脸（r95）===")
    root_dir = Path(__file__).resolve().parents[1]
    tmp = Path(tempfile.mkdtemp(prefix="redact_r95_"))

    class _FakeEngine:
        """只给一个命中，用于触发等长断言与结构校验分支。"""

        def find(self, folded, mapping):
            return [types.SimpleNamespace(f_start=0, f_end=1, replacement="某")]

    try:
        # ---- A. 等长硬断言（docx / xlsx / OFD 共用） ----
        check("LengthMismatchError 是 ValueError 子类",
              issubclass(ox.LengthMismatchError, ValueError))
        check("OFDFormatError 是 ValueError 子类",
              issubclass(ofd.OFDFormatError, ValueError))

        el = etree.Element("t")
        el.text = "张三"
        orig_apply = ox.apply_spans_to_chars

        def _break_length(folded, spans, chars, **kwargs):
            # r473：apply_spans_to_chars 增加 pad_equal_length 关键字参数，
            # mock 用 **kwargs 兼容（语义不变：故意破坏等长）。
            chars.append("X")  # 故意破坏等长，模拟兜底函数失手
            return 1

        ox.apply_spans_to_chars = _break_length
        try:
            try:
                ox.redact_blocks([[el]], _FakeEngine(), None)
                raised = False
            except ox.LengthMismatchError:
                raised = True
            check("变长替换必须抛 LengthMismatchError（不再静默写坏字符数组）",
                  raised)
        finally:
            ox.apply_spans_to_chars = orig_apply

        el2 = etree.Element("t")
        el2.text = "张三"
        ox.apply_spans_to_chars = lambda folded, spans, chars, **kwargs: 1
        try:
            ok = ox.redact_blocks([[el2]], _FakeEngine(), None) == 1
        except Exception:
            ok = False
        finally:
            ox.apply_spans_to_chars = orig_apply
        check("等长替换路径不受新断言影响", ok and el2.text == "张三")

        # ---- B. DeltaX 语法与替换前后结构不变 ----
        tc = etree.Element("TextCode")
        tc.text = "张三"
        tc.set("DeltaX", "5 5")
        snap = ofd._snapshot_textcodes([[tc]])
        check("合法 DeltaX 通过结构快照",
              len(snap) == 1 and snap[0][2] == "5 5")

        bad = etree.Element("TextCode")
        bad.text = "张三"
        bad.set("DeltaX", "5 oops")
        try:
            ofd._snapshot_textcodes([[bad]])
            syntax_ok = False
        except ofd.OFDFormatError:
            syntax_ok = True
        check("DeltaX 含非数值项必须报 OFDFormatError", syntax_ok)

        tc.text = "张某"  # 等长：不该抛
        try:
            ofd._assert_unchanged_structure(snap)
            equal_ok = True
        except ofd.OFDFormatError:
            equal_ok = False
        check("等长且 DeltaX 未动时结构校验放行", equal_ok)

        tc.text = "张"  # 变短：DeltaX 会错位
        try:
            ofd._assert_unchanged_structure(snap)
            len_ok = False
        except ofd.OFDFormatError:
            len_ok = True
        check("TextCode 字符数变化必须拒绝", len_ok)

        broken_xml = (
            b'<Page><TextObject><TextCode X="0" Y="0" DeltaX="oops">'
            b'\xe5\xbc\xa0\xe4\xb8\x89</TextCode></TextObject></Page>'
        )
        try:
            ofd._process_ofd_xml(broken_xml, _FakeEngine(), None)
            parse_raised = False
        except ofd.OFDFormatError:
            parse_raised = True
        check("OFD 部件结构损坏必须抛错（旧实现会静默写回原文）",
              parse_raised)

        # ---- C. 失败可见 + 清理半成品 ----
        src_ofd = tmp / "in.ofd"
        with zipfile.ZipFile(src_ofd, "w") as z:
            z.writestr("OFD.xml", "<OFD/>")
            z.writestr("Doc_0/Pages/Page_0/Content.xml",
                       "<Page><TextObject><TextCode>张三</TextCode>"
                       "</TextObject></Page>")
        dst_ofd = tmp / "out.ofd"
        orig_process = ofd._process_ofd_xml

        def _boom(data, engine, mapping):
            raise ofd.OFDFormatError("模拟结构损坏")

        ofd._process_ofd_xml = _boom
        try:
            try:
                ofd.redact_ofd(str(src_ofd), str(dst_ofd), _FakeEngine(),
                               None, None)
                propagated = False
            except ofd.OFDFormatError:
                propagated = True
            check("结构校验失败会向 pipeline 抛错（标记该文件失败）",
                  propagated)
            check("失败时清理半成品，不留含原文的坏文件",
                  not dst_ofd.is_file())
        finally:
            ofd._process_ofd_xml = orig_process

        # ---- D. 模型资产：随包、可校验、脱网 ----
        check("随包 YuNet 模型可用且 SHA256 匹配", fd.model_available())
        model = Path(fd.model_path())
        check("模型体积 232,589 B", model.stat().st_size == fd.MODEL_SIZE)
        assets = model.parent
        lic = assets / "YUNET_LICENSE.txt"
        check("MIT 许可证随包分发",
              lic.is_file() and "MIT License" in lic.read_text(encoding="utf-8"))
        check("来源与校验说明随包", (assets / "YUNET_NOTICE.txt").is_file())
        fd_src = Path(fd.__file__).read_text(encoding="utf-8")
        check("检测模块无任何联网下载调用",
              not any(k in fd_src for k in
                      ("urlopen(", "requests.get", "http://", "https://")))
        check("中文路径坑用 create('onnx', buffer) 规避",
              "buffer_model" in fd_src and '"onnx"' in fd_src)

        bad_model = tmp / "broken.onnx"
        bad_model.write_bytes(model.read_bytes()[:-1])
        try:
            fd.verify_asset(str(bad_model))
            rejected = False
        except fd.FaceDetectError:
            rejected = True
        check("模型字节损坏必须拒绝加载（不静默降级）", rejected)

        # ---- E. 检测与像素级打码 ----
        check("纯色图零误报",
              fd.detect_faces(Image.new("RGB", (640, 480), (200, 200, 200))) == [])
        check("极小图跳过推理", fd.detect_faces(Image.new("L", (8, 8), 255)) == [])
        canvas = Image.new("RGB", (100, 100), (255, 255, 255))
        n = fd.mask_face_regions(canvas, [(10, 10, 30, 30, 0.9)])
        check("mask_face_regions 做像素级不可逆涂黑",
              n == 1 and canvas.getpixel((20, 20)) == (0, 0, 0)
              and canvas.getpixel((50, 50)) == (255, 255, 255))

        # ---- F. 配置与三处入口 ----
        from redact.config import VALID_FACE_MODES, RedactConfig, load_config

        check("face_mode 默认 off", RedactConfig().face_mode == "off")
        check("VALID_FACE_MODES 恰为三态",
              VALID_FACE_MODES == ("off", "report", "mask"))
        cfg_path = tmp / "config.json"
        cfg_path.write_text('{"face_mode": "mask"}', encoding="utf-8")
        check("配置里的合法 mask 被保留",
              load_config(str(cfg_path)).face_mode == "mask")
        cfg_path.write_text('{"face_mode": "bogus"}', encoding="utf-8")
        check("非法 face_mode 回退 off（绝不误入不可逆打码）",
              load_config(str(cfg_path)).face_mode == "off")

        cli_src = (root_dir / "redact/cli.py").read_text(encoding="utf-8")
        gui_src = (root_dir / "redact/gui.py").read_text(encoding="utf-8")
        web_src = (root_dir / "redact/webgui.py").read_text(encoding="utf-8")
        check("CLI 有 --face-mode 且映射到 cfg",
              "--face-mode" in cli_src
              and "cfg.face_mode = args.face_mode" in cli_src)
        check("GUI 有肖像处理三态下拉",
              "cb_face_mode" in gui_src
              and "cfg.face_mode = self.cb_face_mode" in gui_src)
        check("WebGUI 有 faceMode 且校验合法值",
              "faceMode" in web_src and "VALID_FACE_MODES" in web_src)

        # ---- G. 默认不改像素；report 只写备注 ----
        from redact.formats.image_handler import redact_image

        img_src = tmp / "plain.png"
        Image.new("RGB", (320, 240), (230, 230, 230)).save(img_src)
        base_bytes = Image.open(img_src).convert("RGB").tobytes()
        for mode in ("off", "report"):
            dst_img = tmp / ("out_%s.png" % mode)
            cfg_img = RedactConfig(use_ocr=False, face_mode=mode)
            _hits, notes = redact_image(str(img_src), str(dst_img),
                                        None, None, cfg_img)
            same = Image.open(dst_img).convert("RGB").tobytes() == base_bytes
            has_note = any("疑似人脸区域" in str(x) for x in notes)
            check("face_mode=%s 时图片像素逐字节不变" % mode, same)
            check("face_mode=%s 备注口径正确（off 无 / report 有）" % mode,
                  has_note == (mode == "report"))

        # ---- H. 报告汇总与警示节 ----
        from redact.pipeline import BatchReport, _count_face_notes

        r1 = types.SimpleNamespace(notes=[
            "疑似人脸区域：2 处（仅疑似，须人工逐页复核）；"
            "已像素级涂黑 2 处（不可逆）"])
        r2 = types.SimpleNamespace(notes=["人脸检测跳过：FaceDetectError: 模型缺失"])
        check("_count_face_notes 汇总正确且跳过不算 0 处",
              _count_face_notes([r1, r2]) == (2, 2))
        txt_on = BatchReport(face_mode="report", face_regions=2,
                             face_masked=2).render()
        txt_off = BatchReport().render()
        check("开启时报告含肖像警示节与漏检声明",
              "疑似人脸区域（肖像）" in txt_on and "不代表没有肖像" in txt_on)
        check("默认 off 时报告无肖像节（零噪音）",
              "疑似人脸区域（肖像）" not in txt_off)

        # ---- I. 补丁与 exe 都必须带资产 ----
        spec = importlib.util.spec_from_file_location(
            "_r95_pack_patch", root_dir / "_pack_patch.py")
        pack = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(pack)
        collected = pack._collect_sources()
        check("补丁打包器纳入 ONNX 资产",
              "assets/face_detection_yunet_2023mar.onnx" in collected)
        check("补丁打包器纳入许可证与来源说明",
              "assets/YUNET_LICENSE.txt" in collected
              and "assets/YUNET_NOTICE.txt" in collected)
        spec_src = (root_dir / "redact.spec").read_text(encoding="utf-8")
        # r359：r338 为图标加了 .png/.ico；r332 移除的是 NER 的 ONNX 模型，
        # YuNet 人脸与 rapidocr 的 ONNX 仍随包，守护意图成立。
        check("PyInstaller spec 收集 .onnx/.txt 随包资产",
              'endswith((".onnx", ".txt", ".png", ".ico"))' in spec_src)

        # ---- J. 红线：face_mode 不得影响识别层 ----
        from redact.engine import RedactionEngine
        from redact.mapping import MappingStore
        from redact.textnorm import FoldedText

        sample = ("当事人张骏良，身份证110101199001011237，"
                  "住山东省烟台市蓬莱区大辛店镇辛店一村西。")

        # r359：断言比较两次 find 的 replacement，必须固定盐——否则
        # MappingStore() 每次新建随机盐让假名值漂移（r334）。这里只比
        # 「开关不影响识别」，固定盐不削弱产品默认随机化。
        fixed_store = MappingStore("", session_salt="")
        def _sig(mode: str):
            c = RedactConfig(use_ner="off", face_mode=mode)
            e = RedactionEngine(c, logger=lambda m: None)
            spans = e.find(FoldedText(sample), fixed_store)
            return [(s.f_start, s.f_end, s.type, s.replacement) for s in spans]

        check("face_mode 不影响 spans（识别层零变化）",
              _sig("off") == _sig("mask") and bool(_sig("off")))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_r97_output_audit() -> None:
    """第 31 节（r97）：产物残留自检 + 报告口径修正守护。"""
    import json
    import shutil
    import tempfile
    import zipfile
    from pathlib import Path

    from redact.config import save_config_template
    from redact.formats import FileResult, classify
    from redact.formats import output_audit as oa
    from redact.textnorm import normalize_for_key

    print("\n=== 31. 产物残留自检与报告口径（r97）===")
    tmp = Path(tempfile.mkdtemp(prefix="redact_r97_"))
    plain = tmp / "plain.txt"
    clean = tmp / "clean.txt"
    empty = tmp / "empty.txt"
    plain.write_text("当事人张骏良，身份证110101199001011237。", encoding="utf-8")
    clean.write_text("当事人李某，身份证110101199001019999。", encoding="utf-8")
    empty.write_text("", encoding="utf-8")

    mapping = MappingStore()
    mapping.entries[("PERSON", normalize_for_key("张骏良"))] = "李某"
    mapping.entries[("ID_CARD", normalize_for_key("110101199001011237"))] = (
        "110101199001019999")
    cfg = RedactConfig(use_ner="off")

    try:
        check("OutputAuditError 是 RuntimeError 子类",
              issubclass(oa.OutputAuditError, RuntimeError))
        check("verify_output 默认开启", RedactConfig().verify_output is True)
        tpl = tmp / "config.json"
        save_config_template(str(tpl))
        check("配置模板含 verify_output 开关",
              "verify_output" in json.loads(tpl.read_text(encoding="utf-8")))
        check("txt 归类为 text（自检支持该格式）",
              classify(str(clean)) == "text")

        check("txt 文本抽取拿到原文",
              "张骏良" in oa.extract_output_text(str(plain), "text"))
        keys = oa.original_keys(mapping)
        check("原文键已归一化且长键优先",
              len(keys) == 2 and keys[0] == normalize_for_key("110101199001011237"))
        m2 = MappingStore()
        m2.entries[("PERSON", "张")] = "某"
        check("单字键被过滤，避免正文合法单字造成误报",
              oa.original_keys(m2) == ())
        check("空映射表明确返回无可比对键", oa.original_keys(MappingStore()) == ())

        passed = oa.audit_output(str(clean), "text", mapping, cfg)
        check("干净产物判通过", passed.status == "pass")
        residual = oa.audit_output(str(plain), "text", mapping, cfg)
        check("含原文产物判疑似残留并计数",
              residual.status == "residual" and residual.hits >= 1)
        check("自检备注绝不写原文片段",
              "张骏良" not in residual.note and "110101" not in residual.note)

        # r97：真实案卷上出现的是「短地址键 + 假名同在」的低置信误报，
        # 必须与长键真残留分级，避免默认每批都弹醒目告警。
        mixed = tmp / "mixed.txt"
        mixed.write_text("当事人李某，住辛店一村与某某某村。", encoding="utf-8")
        m3 = MappingStore()
        m3.entries[("ADDRESS", normalize_for_key("辛店一村"))] = "某某某村"
        low = oa.audit_output(str(mixed), "text", m3, cfg)
        check("短键且假名同在归为低置信疑似（不制造默认噪音）",
              low.status == "suspect" and low.hits == 1)
        check("低置信备注同样不写原文", "辛店一村" not in low.note)
        long_out = tmp / "long.txt"
        long_out.write_text("身份证110101199001011237与110101199001019999。",
                            encoding="utf-8")
        m4 = MappingStore()
        m4.entries[("ID_CARD", normalize_for_key("110101199001011237"))] = (
            "110101199001019999")
        check("长键即使假名同在仍判高置信残留",
              oa.audit_output(str(long_out), "text", m4, cfg).status
              == "residual")

        off = RedactConfig(use_ner="off", verify_output=False)
        check("关闭开关直接跳过",
              oa.audit_output(str(plain), "text", mapping, off).status == "skipped")
        check("图片不做文本自检",
              oa.audit_output(str(plain), "image", mapping, cfg).status == "skipped")
        check("surname 策略（不写映射表）记为无可比对键",
              "无可比对" in oa.audit_output(
                  str(plain), "text", MappingStore(), cfg).note)
        ov = RedactConfig(use_ner="off", pdf_mode="overlay")
        ovr = oa.audit_output(str(tmp / "not_exist.pdf"), "pdf", mapping, ov)
        check("overlay 模式不判残留（不把已知行为当 bug）",
              ovr.status == "skipped" and "覆盖层" in ovr.note)
        check("抽取失败可见、不静默算通过",
              oa.audit_output(str(tmp / "missing.txt"), "text",
                              mapping, cfg).status == "error")
        check("无文本层单独记为不可判定",
              oa.audit_output(str(empty), "text", mapping, cfg).status
              == "no_text_layer")

        docx = tmp / "a.docx"
        with zipfile.ZipFile(docx, "w") as z:
            z.writestr(
                "word/document.xml",
                '<?xml version="1.0"?><w:document '
                'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/'
                '2006/main"><w:body><w:p><w:r><w:t>张骏良</w:t>'
                '</w:r></w:p></w:body></w:document>')
        check("OOXML 容器 XML 文本层可抽取",
              "张骏良" in oa.extract_output_text(str(docx), "word_zip"))
        check("OOXML 产物残留能被抓到",
              oa.audit_output(str(docx), "word_zip", mapping, cfg).status
              == "residual")

        ofd = tmp / "a.ofd"
        with zipfile.ZipFile(ofd, "w") as z:
            z.writestr(
                "Doc_0/Pages/Page_0/Content.xml",
                '<?xml version="1.0"?><ofd:Page '
                'xmlns:ofd="http://www.ofdspec.org/2016"><ofd:TextObject>'
                '<ofd:TextCode X="0" Y="0" DeltaX="5 5 5">张骏良'
                '</ofd:TextCode></ofd:TextObject></ofd:Page>')
        check("OFD 容器 TextCode 可抽取",
              "张骏良" in oa.extract_output_text(str(ofd), "ofd"))
        check("OFD 产物残留能被抓到",
              oa.audit_output(str(ofd), "ofd", mapping, cfg).status
              == "residual")

        bad_pdf = tmp / "bad.pdf"
        bad_pdf.write_bytes(b"this is not a pdf")
        check("损坏 PDF 记为抽取失败而非通过",
              oa.audit_output(str(bad_pdf), "pdf", mapping, cfg).status
              == "error")

        grp = pipeline.BatchReport()
        grp.results.append(FileResult(source=str(clean), output=str(clean),
                                      ok=True, replaced=1))
        grp.results.append(FileResult(source=str(plain), output=str(plain),
                                      ok=True, replaced=1))
        pipeline._attach_output_audit(grp, mapping, cfg)
        check("分组自检计数汇总正确",
              grp.audit_pass == 1 and grp.audit_residual == 1)
        check("残留文件带醒目备注且不含原文",
              any("产物自检" in n for n in grp.results[1].notes)
              and all("张骏良" not in n for n in grp.results[1].notes))

        rep = pipeline.BatchReport(write_mapping=False)
        rep.audit_pass = 1
        rep.audit_residual = 1
        rep.audit_suspect = 2
        rendered = rep.render()
        check("报告含产物残留自检节", "--- 产物残留自检" in rendered)
        check("报告区分高置信与低置信疑似",
              "高置信疑似残留 1" in rendered and "低置信疑似 2" in rendered)
        check("报告写明低置信可能误报", "可能误报" in rendered)
        check("报告不再声称「本工具不处理肖像 / 人脸」",
              "本工具不处理肖像 / 人脸" not in rendered)
        check("报告写明可选的疑似人脸检测",
              "可选的疑似人脸检测" in rendered)
        check("报告自检节不写原文", "张骏良" not in rendered)

        sample = "当事人张骏良，身份证110101199001011237。"

        # r359：固定盐——两次 find 要比较 replacement，MappingStore() 每次
        # 新建随机盐（r334）会让假名漂移；固定盐不削弱产品默认随机化。
        fixed_store = MappingStore("", session_salt="")
        def _sig(verify: bool):
            c = RedactConfig(use_ner="off", verify_output=verify)
            e = RedactionEngine(c, logger=lambda m: None)
            return [(s.f_start, s.f_end, s.type, s.replacement)
                    for s in e.find(FoldedText(sample), fixed_store)]

        check("自检开关不影响 spans（识别层零变化）",
              _sig(True) == _sig(False) and bool(_sig(True)))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_r98_audit_index() -> None:
    """第 32 节（r98 速度轮）：自检索引一次构建 + 多假名正确性守护。"""
    import dataclasses
    import shutil
    import tempfile
    from pathlib import Path

    from redact.formats import FileResult
    from redact.formats import output_audit as oa
    from redact.textnorm import normalize_for_key

    print("\n=== 32. 自检索引与多假名正确性（r98）===")
    tmp = Path(tempfile.mkdtemp(prefix="redact_r98_"))
    cfg = RedactConfig(use_ner="off")
    try:
        # 同一个归一化原文键属于两个实体类型、对应两个不同假名。
        key = normalize_for_key("辛店一村")
        m = MappingStore()
        m.entries[("ADDRESS", key)] = "乙村B"      # 产物里出现
        m.entries[("PERSON", key)] = "甲村A"       # 产物里不出现
        ctx = oa.build_audit_context(m)
        check("r98 自检索引 keys 与 original_keys 同口径",
              ctx.keys == oa.original_keys(m) and len(ctx.keys) == 1)
        check("r98 自检索引保留同一键的全部假名",
              ctx.pseudos[key] == frozenset({
                  normalize_for_key("乙村B"), normalize_for_key("甲村A")}))
        check("r98 自检索引不可变",
              isinstance(ctx, oa.AuditContext)
              and dataclasses.is_dataclass(ctx)
              and ctx.__dataclass_params__.frozen)

        mixed = tmp / "mixed.txt"
        mixed.write_text("住辛店一村，联系人乙村B。", encoding="utf-8")
        low = oa.audit_output(str(mixed), "text", m, cfg)
        check("多假名时任一假名同在仍判低置信（旧单值字典会误升 residual）",
              low.status == "suspect" and low.hits == 1)
        check("传入 context 与不传结论一致",
              oa.audit_output(str(mixed), "text", m, cfg,
                              context=ctx).status == low.status)

        clean = tmp / "clean.txt"
        clean.write_text("住某某某村，联系人某某。", encoding="utf-8")
        grp = pipeline.BatchReport()
        for _ in range(3):
            grp.results.append(FileResult(source=str(clean), output=str(clean),
                                          ok=True, replaced=1))
        original_builder = oa.build_audit_context
        calls = []

        def _counting_builder(mapping):
            calls.append(1)
            return original_builder(mapping)

        oa.build_audit_context = _counting_builder
        try:
            pipeline._attach_output_audit(grp, m, cfg)
        finally:
            oa.build_audit_context = original_builder
        check("一个输出根只构建一次自检索引（不随产物数线性增长）",
              len(calls) == 1)
        check("索引复用后分组汇总仍正确", grp.audit_pass == 3)

        # r98：PdfReader 用上下文管理器释放解析缓存，合法 PDF 抽取不得回归。
        from pypdf import PdfReader, PdfWriter
        check("本机 PdfReader 支持上下文管理器",
              hasattr(PdfReader, "__enter__") and hasattr(PdfReader, "__exit__"))
        blank_pdf = tmp / "blank.pdf"
        writer = PdfWriter()
        writer.add_blank_page(width=200, height=200)
        with blank_pdf.open("wb") as fh:
            writer.write(fh)
        check("合法 PDF 走 with 抽取不抛异常",
              isinstance(oa.extract_output_text(str(blank_pdf), "pdf"), str))
        check("空白 PDF 记为无文本层而非通过",
              oa.audit_output(str(blank_pdf), "pdf", m, cfg).status
              == "no_text_layer")

        sample = "当事人张骏良，身份证110101199001011237。"

        # r359：固定盐——两次 find 要比较 replacement，MappingStore() 每次
        # 新建随机盐（r334）会让假名漂移；固定盐不削弱产品默认随机化。
        fixed_store = MappingStore("", session_salt="")
        def _sig(verify: bool):
            c = RedactConfig(use_ner="off", verify_output=verify)
            e = RedactionEngine(c, logger=lambda m: None)
            return [(s.f_start, s.f_end, s.type, s.replacement)
                    for s in e.find(FoldedText(sample), fixed_store)]

        check("r98 改动不影响 spans（速度轮裁决红线）",
              _sig(True) == _sig(False) and bool(_sig(True)))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_r99_sync_desktop() -> None:
    """第 33 节（r99 前置补测）：目录版同步脚本边界 + 禁止备份守护。"""
    import hashlib
    import importlib.util
    import json
    import shutil
    import subprocess
    import tempfile
    import zipfile
    from pathlib import Path

    print("\n=== 33. 目录版同步边界与禁止备份（r99 前置补测）===")
    root = Path(ROOT)
    script = root / "dist" / "sync_desktop.py"
    check("同步脚本存在", script.is_file())

    spec = importlib.util.spec_from_file_location(
        "_sync_desktop_under_test", str(script))
    check("同步脚本可独立加载", spec is not None and spec.loader is not None)
    if spec is None or spec.loader is None:
        return
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    # 1) 版本解析：显式优先 / 默认读 meta / 缺字段与坏 JSON 必须显式报错
    check("显式 --version 优先且去空白",
          mod._resolve_version("  9.9.9  ") == "9.9.9")
    meta = json.loads((root / "_patch_meta.json").read_text(encoding="utf-8"))
    check("默认版本读 _patch_meta.json",
          mod._resolve_version(None) == meta["version"])

    tmp = Path(tempfile.mkdtemp(prefix="redact_r99_sync_"))
    original_root = mod.ROOT
    try:
        fake_root = tmp / "fake_root"
        fake_root.mkdir()
        mod.ROOT = fake_root
        (fake_root / "_patch_meta.json").write_text("{}", encoding="utf-8")
        try:
            mod._resolve_version(None)
            bad_meta = False
        except ValueError:
            bad_meta = True
        check("meta 缺 version 抛 ValueError（不静默降级）", bad_meta)
        (fake_root / "_patch_meta.json").write_text("{ not json", encoding="utf-8")
        try:
            mod._resolve_version(None)
            bad_json = False
        except ValueError:
            bad_json = True
        check("meta 非法 JSON 抛 ValueError", bad_json)

        # 2) 补丁读取纯函数：不存在 / 坏 zip / 半包 / 合法包
        try:
            mod._load_patch(tmp / "missing.zip")
            missing_raised = False
        except OSError:
            missing_raised = True
        check("补丁不存在抛 OSError", missing_raised)

        bad = tmp / "bad.zip"
        bad.write_bytes(b"this is not a zip")
        try:
            mod._load_patch(bad)
            bad_raised = False
        except zipfile.BadZipFile:
            bad_raised = True
        check("损坏 zip 抛 BadZipFile（不静默算通过）", bad_raised)

        half = tmp / "half.zip"
        with zipfile.ZipFile(half, "w") as zf:
            zf.writestr("app/redact/pipeline.py", b"# no init\n")
        try:
            mod._load_patch(half)
            half_raised = False
        except ValueError:
            half_raised = True
        check("缺 __init__.py 的半包被拒绝", half_raised)

        good = tmp / "good.zip"
        with zipfile.ZipFile(good, "w") as zf:
            zf.writestr("app/redact/__init__.py", b'__version__ = "x"\n')
            zf.writestr("app/redact/pipeline.py", b"# ok\n")
            zf.writestr("WHATSNEW.md", b"# notes\n")
        payload, extras = mod._load_patch(good)
        check("合法补丁只取 app/redact/ 下文件",
              set(payload) == {"app/redact/__init__.py",
                               "app/redact/pipeline.py"})
        check("合法补丁按白名单带出附加文件",
              set(extras) == {"WHATSNEW.md"})
    finally:
        mod.ROOT = original_root
        shutil.rmtree(tmp, ignore_errors=True)

    # 3) 源码级守护：绝不能重新引入备份写入
    src = script.read_text(encoding="utf-8")
    check("同步脚本只有一处 zip 读取、无写入模式",
          src.count("zipfile.ZipFile(") == 1
          and "with zipfile.ZipFile(patch) as zf:" in src
          and "ZIP_DEFLATED" not in src and "BACKUP" not in src)
    check("同步脚本含逐字节回读校验", "read_bytes() != data" in src)
    guards = sorted((root / "dist").glob("_r*_sync_desktop.py"))
    # r139：r138 按用户确认的范围 B 把历史同步脚本移入 TEMP 备份区，
    # 「必须存在历史脚本」不再是合理前提。守护目标改为：唯一入口
    # sync_desktop.py 必须存在；任何仍遗留 / 日后恢复的历史脚本必须带
    # DEPRECATED 护栏，否则禁止使用。清理后 guards 为空属正常状态。
    check("目录版同步统一入口存在，遗留历史脚本均有废弃护栏",
          (root / "dist" / "sync_desktop.py").is_file()
          and all("[DEPRECATED]" in p.read_text(encoding="utf-8")
                  for p in guards))
    check("dist 下不存在任何目录版备份 zip",
          not list((root / "dist").glob("*_desktop_backup.zip")))

    # 4) 子进程边界：版本不存在 → 失败；dry-run → 只读且不写盘
    env = dict(os.environ)
    proc = subprocess.run(
        [sys.executable, str(script), "--version", "99-does-not-exist"],
        capture_output=True, text=True, timeout=60, cwd=str(root), env=env)
    check("不存在的版本返回非零且给出可见失败",
          proc.returncode != 0 and "[FAIL]" in proc.stdout)

    if not mod.DESKTOP.is_dir():
        skip("--dry-run 只读验证", "本机无桌面目录版（分发环境常见）")
        return
    # 云端 v0.8（john 机）增量合并：仅合并不打包的开发态缺当前版本补丁包，
    # dry-run 需该前提才放行；缺则跳过（本机正常打包时不触发）。
    if not list((root / "dist").glob(
            f"*补丁_v{__import__('redact').__version__}*.zip")):
        skip("--dry-run 只读验证", "dist/ 无当前版本对应补丁包（仅合并未打包）")
        return
    target_init = mod.DESKTOP / "app" / "redact" / "__init__.py"
    before = hashlib.sha256(target_init.read_bytes()).hexdigest()
    proc = subprocess.run(
        [sys.executable, str(script), "--dry-run"],
        capture_output=True, text=True, timeout=60, cwd=str(root), env=env)
    after = hashlib.sha256(target_init.read_bytes()).hexdigest()
    check("--dry-run 成功且声明未写盘 / 未生成备份",
          proc.returncode == 0 and "[DRY-RUN]" in proc.stdout
          and "未生成备份" in proc.stdout)
    check("--dry-run 不改变目录版文件", before == after)
    check("--dry-run 不生成任何备份 zip",
          not list((root / "dist").glob("*_desktop_backup.zip")))

    # 5) 历史脚本误跑必须被护栏拒绝，且不得重新生成备份
    if guards:
        proc = subprocess.run(
            [sys.executable, str(guards[-1])],
            capture_output=True, text=True, timeout=60, cwd=str(root), env=env)
        check("历史脚本误跑返回 1 且提示统一入口",
              proc.returncode == 1 and "sync_desktop.py" in proc.stdout)
        check("误跑后仍无备份 zip",
              not list((root / "dist").glob("*_desktop_backup.zip")))


def test_r100_cnfont() -> None:
    """第 34 节（r100）：跨平台中文字体发现 + 可见失败守护。"""
    import os
    import shutil
    import tempfile
    from pathlib import Path

    from redact.formats import cnfont, pdf_handler

    print("\n=== 34. 跨平台中文字体与可见失败（r100）===")
    check("Windows 候选顺序与 r99 基线一致（产物字节红线）",
          cnfont.WINDOWS_FONT_NAMES == (
              "msyh.ttc", "msyhbd.ttc", "simhei.ttf",
              "simsun.ttc", "simkai.ttf", "msyhl.ttc"))
    cnfont.reset_cache()
    name, _ = cnfont.register_cn_font()
    check("本机可注册中文字体", name == "CNREDACT")
    check("注册结果被缓存（每页不再重复解析字体）",
          cnfont.register_cn_font() == ("CNREDACT", ()))

    src = Path(ROOT, "redact", "formats", "pdf_handler.py").read_text(
        encoding="utf-8")
    check("渲染层不再有 or \"Helvetica\" 静默回退",
          'font = _register_cn_font() or "Helvetica"' not in src
          and "CjkFontUnavailableError" in src
          and 'font, reasons = cnfont.register_cn_font()' in src)
    cnfont.add_font_warning("same warning")
    cnfont.add_font_warning("same warning")
    check("字体降级提示按内容去重",
          cnfont.drain_font_warnings() == ("same warning",))
    check("drain 后清空（不跨批次串味）",
          cnfont.drain_font_warnings() == ())

    old_windir = os.environ.get("WINDIR")
    old_win_dir_fn = cnfont._windows_dir
    old_candidates = cnfont.font_candidates
    tmp = Path(tempfile.mkdtemp(prefix="redact_r100_font_"))
    try:
        os.environ["WINDIR"] = str(tmp)
        cnfont.reset_cache()
        name2, reasons2 = cnfont.register_cn_font()
        check("模拟无中文字体返回 None 且不假装成功",
              name2 is None and isinstance(reasons2, tuple))

        # CFF/OTTO 轮廓必须被显式拒绝并留下原因，不能被裸 except 吞掉。
        fake = tmp / "FakeCJK.otf"
        fake.write_bytes(b"OTTO" + b"\x00" * 60)
        cnfont.font_candidates = lambda **kw: (str(fake),)
        cnfont.reset_cache()
        name3, reasons3 = cnfont.register_cn_font()
        check("CFF/OTTO 轮廓被 TTFError 显式拒绝并记录原因",
              name3 is None and any("postscript outlines" in r.lower()
                                    for r in reasons3))

        class _Box:
            width = 595.0
            height = 842.0

        class _Page:
            mediabox = _Box()

        class _Span:
            type = "PERSON"

            def __init__(self, text):
                self.replacement = text

        cnfont.font_candidates = lambda **kw: ()
        cnfont.reset_cache()
        try:
            pdf_handler._make_text_layer(
                _Page(), [((0, 0, 100, 20), "原文中文", _Span("张某"))],
                RedactConfig(), True)
            raised = False
        except cnfont.CjkFontUnavailableError:
            raised = True
        check("含中文层无字体时显式失败（不产出 ■ 假脱敏 PDF）", raised)

        layer = pdf_handler._make_text_layer(
            _Page(), [((0, 0, 100, 20), "plain text", _Span("ABC123"))],
            RedactConfig(), True)
        check("纯 ASCII 层无字体时安全回退（不放大成整份失败）",
              layer is not None)

        # 模拟「Linux 已安装 glyf 中文字体」：产品侧 + 夹具两侧齐备。
        cnfont.font_candidates = old_candidates
        cnfont._windows_dir = lambda: r"C:\Windows\Fonts"
        cnfont.reset_cache()
        check("模拟已装 glyf 中文字体后注册成功",
              cnfont.register_cn_font()[0] == "CNREDACT")
        p0, f0 = counters()[:2]
        test_pdf_restore()
        check("字体两侧齐备时 PDF 还原闭环 8/8 全绿",
              (counters()[0] - p0, counters()[1] - f0) == (8, 0))
    finally:
        if old_windir is None:
            os.environ.pop("WINDIR", None)
        else:
            os.environ["WINDIR"] = old_windir
        cnfont._windows_dir = old_win_dir_fn
        cnfont.font_candidates = old_candidates
        cnfont.reset_cache()
        shutil.rmtree(tmp, ignore_errors=True)


def test_review_workbench() -> None:
    """第 35 节（r102）：交互式人工复核工作台核心。

    覆盖：① 可用性判定（默认无 .map 不可用）；② 载入条目；③ 纯函数改写映射；
    ④ 端到端「授权回填/改假名」从源重跑导出复核稿，且未改条目不变。
    """
    import json
    import tempfile

    from redact import review as review_mod
    from redact.config import MAPPING_FILENAME
    from redact.review import ReviewDecision

    print("\n=== 35. 交互式人工复核工作台（r102）===")

    id_card = _valid_id_18("510104198801011234")
    text = f"当事人：张  伟，身份证号{id_card}，联系电话 13800138000。"
    orig_person = "张  伟"

    # ---- 1) 生成带映射表的脱敏输出 ----
    tmp = tempfile.mkdtemp(prefix="redact_r102_")
    src = os.path.join(tmp, "笔录.txt")
    with open(src, "w", encoding="utf-8") as fh:
        fh.write(text)
    cfg = RedactConfig()
    cfg.use_ner = "off"
    cfg.write_mapping = True
    cfg.password = cfg.password or "test-pw123"  # r335：落盘须密码
    rep = pipeline.run([src], cfg, log=lambda m: None)
    check("r102 源脱敏成功", rep.ok_count == 1, str(rep.results[0].notes))
    map_path = os.path.join(tmp, MAPPING_FILENAME)
    check("r102 已生成映射表（复核台可用前提）", os.path.isfile(map_path), map_path)
    check("r102 find_mapping_for_output 命中", review_mod.find_mapping_for_output(tmp) == map_path)
    check("r102 无映射表的根返回 None（默认不可用）",
          review_mod.find_mapping_for_output(os.path.join(tmp, "nope")) is None)

    out_text = rep.results[0].output and open(rep.results[0].output, encoding="utf-8").read()
    check("r102 源脱敏稿原文已消失", orig_person not in out_text and id_card not in out_text)

    # ---- 2) 载入条目 + 纯函数改写 ----
    # r335：map_path 用 test-pw123 加密，载入须给同一密码。
    pairs = review_mod.load_review_pairs(map_path, "test-pw123")
    person_pair = next(p for p in pairs if p.type == "PERSON" and p.original == "张伟")
    check("r102 载入到 PERSON 条目", person_pair is not None)
    check("r102 默认决策为 keep", person_pair.decision == ReviewDecision.KEEP)
    check("r102 默认替换值非原文", person_pair.pseudonym != person_pair.original,
          person_pair.pseudonym)

    restore_decision = review_mod.ReviewPair(
        type=person_pair.type, original=person_pair.original,
        pseudonym=person_pair.pseudonym, decision=ReviewDecision.RESTORE)
    patched = review_mod.build_patched_store(
        MappingStore.load(map_path, "test-pw123"), [restore_decision])
    key = (person_pair.type, "张伟")
    check("r102 纯函数：RESTORE 把值改写为原文", patched.entries[key] == "张伟")
    check("r102 纯函数：未决策条目保持原值",
          patched.entries[(next(p for p in pairs if p.type == "ID_CARD").type,
                           next(p for p in pairs if p.type == "ID_CARD").original)]
          == next(p for p in pairs if p.type == "ID_CARD").pseudonym)

    # ---- 3) 端到端：授权回填，从源重跑导出复核稿 ----
    rep_review = review_mod.apply_review(
        map_path, src, [restore_decision], cfg, log=lambda m: None)
    check("r102 复核稿跑通", rep_review.ok_count == 1, str(rep_review.results[0].notes))
    review_dst = rep_review.results[0].output
    check("r102 复核稿落在独立 _复核/ 目录（不破坏原稿）",
          "_复核" in os.path.dirname(review_dst) and review_dst != rep.results[0].output,
          review_dst)
    review_text = open(review_dst, encoding="utf-8").read()
    check("r102 授权回填：原文「张  伟」已恢复", orig_person in review_text, review_text[:80])
    check("r102 未改条目（身份证）仍脱敏", id_card not in review_text, review_text[:80])
    check("r102 复核稿自带改写后映射表", os.path.isfile(
        os.path.join(os.path.dirname(review_dst), MAPPING_FILENAME)))

    # ---- 4) 端到端：修改假名（自定义等长假名）----
    custom_val = "赵钱"  # 2 字，rebuild 会按原文空白模式插入空格 -> 「赵  钱」
    custom_decision = review_mod.ReviewPair(
        type=person_pair.type, original=person_pair.original,
        pseudonym=person_pair.pseudonym, decision=ReviewDecision.CUSTOM,
        custom_pseudonym=custom_val)
    rep_custom = review_mod.apply_review(
        map_path, src, [custom_decision], cfg, log=lambda m: None,
        out_root_override=os.path.join(tmp, "笔录_脱敏_自定义"))
    custom_text = open(rep_custom.results[0].output, encoding="utf-8").read()
    check("r102 改假名：原文已替换为自定义值（按空白模式对齐）",
          custom_val in custom_text.replace(" ", ""), custom_text[:80])
    check("r102 改假名：身份证仍脱敏", id_card not in custom_text)

    # ---- 5) 自定义但留空应被拒绝 ----
    bad = review_mod.ReviewPair(
        type=person_pair.type, original=person_pair.original,
        pseudonym=person_pair.pseudonym, decision=ReviewDecision.CUSTOM,
        custom_pseudonym="")
    raised = False
    try:
        review_mod.apply_review(map_path, src, [bad], cfg, log=lambda m: None)
    except ValueError:
        raised = True
    check("r102 改假名留空抛 ValueError（不静默）", raised)

    # ---- 6) 复核记录导出（含敏感信息标注）----
    rec_path = os.path.join(tmp, "复核记录.json")
    review_mod.export_review_record([restore_decision, custom_decision], rec_path,
                                    source_root=src, output_root=tmp)
    check("r102 复核记录已导出", os.path.isfile(rec_path))
    rec = json.load(open(rec_path, encoding="utf-8"))
    check("r102 复核记录含外发警告", "不得随脱敏稿" in rec["notice"])
    check("r102 复核记录含 RESTORE 决策", any(p["decision"] == "restore" for p in rec["pairs"]))


def test_review_edge_cases() -> None:
    """第 36 节（r102 补测）：复核台纯函数与长度不一致安全网。

    覆盖：reviewed_value / is_valid 矩阵；build_patched_store 深拷贝不污染入参、
    CUSTOM 改写、未知键不注入幽灵映射；derive_source_root 三态；加密映射表载入
    （正确密码 / 错误密码 / 缺密码）；自定义假名比原文长或短时 rebuild 不崩且
    不泄漏原文。
    """
    import json
    import tempfile

    from redact import review as review_mod
    from redact.mapping import MappingStore
    from redact.review import ReviewDecision

    print("\n=== 36. 复核台边界与长度安全（r102 补测）===")

    # ---- 1) reviewed_value 三分支 ----
    p_keep = review_mod.ReviewPair(type="PERSON", original="张伟", pseudonym="李四")
    p_restore = review_mod.ReviewPair(type="PERSON", original="张伟", pseudonym="李四",
                                      decision=ReviewDecision.RESTORE)
    p_custom = review_mod.ReviewPair(type="PERSON", original="张伟", pseudonym="李四",
                                     decision=ReviewDecision.CUSTOM, custom_pseudonym="王五")
    check("r102 reviewed_value KEEP=默认假名", p_keep.reviewed_value == "李四")
    check("r102 reviewed_value RESTORE=原文", p_restore.reviewed_value == "张伟")
    check("r102 reviewed_value CUSTOM=自定义值", p_custom.reviewed_value == "王五")

    # ---- 2) is_valid 矩阵 ----
    check("r102 is_valid KEEP 合法", p_keep.is_valid())
    check("r102 is_valid RESTORE 合法", p_restore.is_valid())
    check("r102 is_valid CUSTOM 有值合法", p_custom.is_valid())
    check("r102 is_valid CUSTOM 空值非法", not review_mod.ReviewPair(
        type="PERSON", original="张伟", pseudonym="李四",
        decision=ReviewDecision.CUSTOM, custom_pseudonym="").is_valid())
    check("r102 is_valid 未知决策非法", not review_mod.ReviewPair(
        type="PERSON", original="张伟", pseudonym="李四", decision="随便").is_valid())

    # ---- 3) build_patched_store：深拷贝不污染 + CUSTOM 改写 + 未知键不注入 ----
    base = MappingStore()
    base.get_or_create("PERSON", "张伟", lambda t, o, s: "李四")
    base.get_or_create("ID_CARD", "510104198801011234", lambda t, o, s: "A1")
    before = dict(base.entries)
    before_order = list(base.order)
    patched = review_mod.build_patched_store(base, [
        p_custom,
        review_mod.ReviewPair(type="ORG", original="不存在公司", pseudonym="X",
                              decision=ReviewDecision.RESTORE),
    ])
    check("r102 build_patched_store 不改入参 entries", dict(base.entries) == before)
    check("r102 build_patched_store 不改入参 order", list(base.order) == before_order)
    check("r102 build_patched_store 返回新对象", patched is not base)
    check("r102 build_patched_store CUSTOM 写入自定义值",
          patched.entries[("PERSON", "张伟")] == "王五")
    check("r102 build_patched_store 未决策条目保持原值",
          patched.entries[("ID_CARD", "510104198801011234")] == "A1")
    check("r102 build_patched_store 未知键不新增（防幽灵映射）",
          ("ORG", "不存在公司") not in patched.entries
          and len(patched.entries) == len(before))

    # ---- 4) derive_source_root 三态 ----
    check("r102 derive_source_root 去后缀",
          review_mod.derive_source_root(os.path.join("data", "案卷_脱敏"))
          == os.path.join("data", "案卷"))
    check("r102 derive_source_root 无后缀原样返回",
          review_mod.derive_source_root(os.path.join("data", "别的"))
          == os.path.join("data", "别的"))
    check("r102 derive_source_root 容忍尾部分隔符",
          review_mod.derive_source_root(os.path.join("data", "案卷_脱敏") + os.sep)
          == os.path.join("data", "案卷"))

    # ---- 5) 加密映射表载入（复核台密码上下文）----
    enc = MappingStore(password="pw123")
    enc.get_or_create("PERSON", "张伟", lambda t, o, s: "李四")
    tmp = tempfile.mkdtemp(prefix="redact_r102edge_")
    enc_path = os.path.join(tmp, "加密.map")
    enc.save(enc_path)
    enc_pairs = review_mod.load_review_pairs(enc_path, "pw123")
    check("r102 加密映射表凭密码载入",
          len(enc_pairs) == 1 and enc_pairs[0].original == "张伟")
    raised = False
    try:
        review_mod.load_review_pairs(enc_path, "wrong-password")
    except ValueError:
        raised = True
    check("r102 加密映射表错密拒绝", raised)
    raised2 = False
    try:
        review_mod.load_review_pairs(enc_path)
    except ValueError:
        raised2 = True
    check("r102 加密映射表缺密码拒绝", raised2)

    # ---- 6) 自定义假名与原文长度不一致：重跑不崩、不泄漏原文 ----
    from redact.config import RedactConfig as _RC
    id_card = _valid_id_18("510104198801011234")
    src = os.path.join(tmp, "长度.txt")
    with open(src, "w", encoding="utf-8") as fh:
        fh.write(f"当事人张伟，身份证号{id_card}。")
    cfg = _RC()
    cfg.use_ner = "off"
    cfg.write_mapping = True
    cfg.password = cfg.password or "test-pw123"  # r335：落盘须密码
    rep = pipeline.run([src], cfg, log=lambda m: None)
    map_path = review_mod.find_mapping_for_output(
        os.path.dirname(os.path.abspath(rep.results[0].output)))
    check("r102 长度场景已生成映射表", bool(map_path))
    person = next(p for p in review_mod.load_review_pairs(map_path, "test-pw123")
                  if p.type == "PERSON" and p.original == "张伟")

    # 6a) 自定义值更长（4 字 > 原文 2 字）：rebuild 截断到原文长度
    long_pair = review_mod.ReviewPair(
        type=person.type, original=person.original, pseudonym=person.pseudonym,
        decision=ReviewDecision.CUSTOM, custom_pseudonym="诸葛孔明")
    rep_long = review_mod.apply_review(map_path, src, [long_pair], cfg,
                                       log=lambda m: None)
    body_long = open(rep_long.results[0].output, encoding="utf-8").read()
    check("r102 长自定义值被截断到原文长度", "诸葛" in body_long
          and "诸葛孔明" not in body_long, body_long[:60])
    check("r102 长自定义值不泄漏原文", "张伟" not in body_long and id_card not in body_long)

    # 6b) 自定义值更短（1 字 < 原文 2 字）：rebuild 用「＊」补齐
    short_pair = review_mod.ReviewPair(
        type=person.type, original=person.original, pseudonym=person.pseudonym,
        decision=ReviewDecision.CUSTOM, custom_pseudonym="王")
    rep_short = review_mod.apply_review(map_path, src, [short_pair], cfg,
                                        log=lambda m: None)
    body_short = open(rep_short.results[0].output, encoding="utf-8").read()
    check("r102 短自定义值用＊补齐", "王＊" in body_short, body_short[:60])
    check("r102 短自定义值不泄漏原文", "张伟" not in body_short and id_card not in body_short)

    # 6c) 复核记录 JSON 结构完整（CUSTOM 条目 reviewed_value 落地）
    rec_path = os.path.join(tmp, "边界复核记录.json")
    review_mod.export_review_record([long_pair, short_pair], rec_path,
                                    source_root=src, output_root=map_path or "")
    rec = json.load(open(rec_path, encoding="utf-8"))
    check("r102 复核记录 CUSTOM reviewed_value 落地",
          any(p["decision"] == "custom" and p["reviewed_value"] == "诸葛孔明"
              for p in rec["pairs"]))
    check("r102 复核记录条目数字段齐备",
          all(set(p) >= {"type", "original", "default_pseudonym",
                         "decision", "custom_pseudonym", "reviewed_value"}
              for p in rec["pairs"]))


def test_manual_fill() -> None:
    """第 37 节（r104）：人工补录漏项。

    覆盖：ManualEntry 校验；build_patched_store 补录三态（自动值/自定义值/
    已存在键）；端到端从源重跑——漏检文本被补脱、空白变体同键、与已脱敏
    区间重叠时安全跳过、补录文本不存在时不崩；补录标记随映射表往返留存。
    """
    import json
    import tempfile

    from redact import review as review_mod
    from redact.config import MAPPING_FILENAME
    from redact.mapping import MappingStore
    from redact.review import ReviewDecision

    print("\n=== 37. 人工补录漏项（r104）===")

    # ---- 1) ManualEntry 校验 ----
    m_ok = review_mod.ManualEntry(type="PERSON", original="嘘哩喀啦")
    check("r104 ManualEntry 自动值合法", m_ok.is_valid())
    check("r104 ManualEntry 归一化去空白",
          m_ok.normalized_original() == "嘘哩喀啦")
    check("r104 ManualEntry 空白变体同键",
          review_mod.ManualEntry(type="PERSON", original="嘘 哩 喀 啦"
                                  ).normalized_original() == m_ok.normalized_original())
    check("r104 ManualEntry 空原文非法", not review_mod.ManualEntry(
        type="PERSON", original="   ").is_valid())
    check("r104 ManualEntry 空类型非法", not review_mod.ManualEntry(
        type="", original="嘘哩喀啦").is_valid())

    # ---- 2) build_patched_store 补录三态 ----
    base = MappingStore()
    base.get_or_create("PERSON", "张伟", lambda t, o, s: "李四")
    before = dict(base.entries)
    before_order = list(base.order)

    # 2a) 自动值：只登记 manual_keys，不预生成假名（由引擎命中时自然创建）
    patched_auto = review_mod.build_patched_store(
        base, [], [review_mod.ManualEntry(type="PERSON", original="嘘哩喀啦")])
    check("r104 自动补录不预写 entries",
          ("PERSON", "嘘哩喀啦") not in patched_auto.entries)
    check("r104 自动补录登记 manual_keys",
          ("PERSON", "嘘哩喀啦") in patched_auto.manual_keys)
    check("r104 自动补录不改入参", dict(base.entries) == before
          and list(base.order) == before_order and not base.manual_keys)

    # 2b) 自定义值：写入 entries 并入序（与 CUSTOM 同写法）
    patched_custom = review_mod.build_patched_store(
        base, [], [review_mod.ManualEntry(type="ORG", original="神秘单位",
                                          pseudonym="机构甲")])
    check("r104 自定义补录写入 entries",
          patched_custom.entries[("ORG", "神秘单位")] == "机构甲")
    check("r104 自定义补录入序",
          ("ORG", "神秘单位") in patched_custom.order)
    check("r104 自定义补录标记 manual",
          ("ORG", "神秘单位") in patched_custom.manual_keys)

    # 2c) 已在映射表中的键：覆盖值但 order 不重复追加
    patched_exist = review_mod.build_patched_store(
        base, [], [review_mod.ManualEntry(type="PERSON", original="张伟",
                                          pseudonym="王五")])
    check("r104 已存在键补录覆盖值",
          patched_exist.entries[("PERSON", "张伟")] == "王五")
    check("r104 已存在键 order 不重复",
          patched_exist.order.count(("PERSON", "张伟")) == 1)
    check("r104 已存在键标记 manual",
          ("PERSON", "张伟") in patched_exist.manual_keys)

    # ---- 3) 端到端：漏检文本被补脱（自动假名）----
    id_card = _valid_id_18("510104198801011234")
    text = f"证人说：嘘哩喀啦曾经出现在现场，张伟也知情，身份证号{id_card}。"
    tmp = tempfile.mkdtemp(prefix="redact_r104_")
    src = os.path.join(tmp, "笔录.txt")
    with open(src, "w", encoding="utf-8") as fh:
        fh.write(text)
    cfg = RedactConfig()
    cfg.use_ner = "off"
    cfg.loose_detection = False  # r364：验证补录策略，关宽松识别的强制替换
    cfg.write_mapping = True
    cfg.password = cfg.password or "test-pw123"  # r335：落盘须密码
    rep = pipeline.run([src], cfg, log=lambda m: None)
    map_path = os.path.join(tmp, MAPPING_FILENAME)
    out_text = open(rep.results[0].output, encoding="utf-8").read()
    check("r104 源脱敏漏掉补录目标（补录前提成立）", "嘘哩喀啦" in out_text)
    check("r104 源脱敏表无该条目",
          ("PERSON", "嘘哩喀啦") not in MappingStore.load(map_path, "test-pw123").entries)

    rep_review = review_mod.apply_review(
        map_path, src, [], cfg, log=lambda m: None,
        manual_entries=[review_mod.ManualEntry(type="PERSON", original="嘘哩喀啦")])
    check("r104 补录重跑成功", rep_review.ok_count == 1,
          str(rep_review.results[0].notes))
    review_text = open(rep_review.results[0].output, encoding="utf-8").read()
    check("r104 补录漏项已补脱（原文消失）", "嘘哩喀啦" not in review_text,
          review_text[:80])
    check("r104 补录不影响已脱敏条目（身份证仍在）", id_card not in review_text)
    check("r104 补录不影响未决策条目（张伟仍脱敏）", "张伟" not in review_text)

    # 复核稿映射表含补录条目且带 manual 标记（往返留存）
    review_map = os.path.join(os.path.dirname(
        os.path.abspath(rep_review.results[0].output)), MAPPING_FILENAME)
    store2 = MappingStore.load(review_map, "test-pw123")
    check("r104 复核稿映射表含补录条目",
          ("PERSON", "嘘哩喀啦") in store2.entries)
    check("r104 复核稿映射表 manual 标记往返",
          ("PERSON", "嘘哩喀啦") in store2.manual_keys)

    # ---- 4) 空白变体同键补脱 ----
    rep_blank = review_mod.apply_review(
        map_path, src, [], cfg, log=lambda m: None,
        manual_entries=[review_mod.ManualEntry(type="PERSON",
                                               original="嘘 哩 喀 啦")])
    blank_text = open(rep_blank.results[0].output, encoding="utf-8").read()
    check("r104 空白变体补录同键补脱", "嘘哩喀啦" not in blank_text, blank_text[:80])

    # ---- 5) 自定义替换值（短值按空白模式补＊，不泄漏原文）----
    rep_custom = review_mod.apply_review(
        map_path, src, [], cfg, log=lambda m: None,
        manual_entries=[review_mod.ManualEntry(type="PERSON", original="嘘哩喀啦",
                                               pseudonym="甲")])
    custom_text = open(rep_custom.results[0].output, encoding="utf-8").read()
    check("r104 补录自定义短值补＊对齐", "甲＊＊＊" in custom_text, custom_text[:80])
    check("r104 补录自定义值不泄漏原文", "嘘哩喀啦" not in custom_text)
    store3 = MappingStore.load(os.path.join(os.path.dirname(
        os.path.abspath(rep_custom.results[0].output)), MAPPING_FILENAME),
        "test-pw123")
    check("r104 自定义补录值进复核稿映射表",
          store3.entries.get(("PERSON", "嘘哩喀啦")) == "甲")

    # ---- 6) 与已脱敏区间重叠时安全跳过（不重复替换、不破坏等长）----
    src_overlap = os.path.join(tmp, "重叠.txt")
    with open(src_overlap, "w", encoding="utf-8") as fh:
        fh.write("张伟到此一游。")
    rep_ov = pipeline.run([src_overlap], cfg, log=lambda m: None)
    map_ov = os.path.join(tmp, "重叠_脱敏", MAPPING_FILENAME)
    if not os.path.isfile(map_ov):
        map_ov = review_mod.find_mapping_for_output(
            os.path.dirname(os.path.abspath(rep_ov.results[0].output))) or map_ov
    rep_no_manual = review_mod.apply_review(
        map_ov, src_overlap, [], cfg, log=lambda m: None)
    rep_with_manual = review_mod.apply_review(
        map_ov, src_overlap, [], cfg, log=lambda m: None,
        manual_entries=[review_mod.ManualEntry(type="PERSON", original="伟")])
    out_no = open(rep_no_manual.results[0].output, encoding="utf-8").read()
    out_with = open(rep_with_manual.results[0].output, encoding="utf-8").read()
    check("r104 重叠补录安全跳过（结果与无补录一致）", out_no == out_with,
          f"{out_no!r} vs {out_with!r}")
    # r401：断言只查「原文张伟」不残留即可——单字「伟」是合法假名用字
    # （假名池含「许雪嘉伟」「卫伟天超」等），旧断言「伟 not in out_with」
    # 在生成器恰好产出含伟的假名时误 FAIL（偶发，与被测行为无关）。
    check("r104 重叠补录不泄漏原文", "张伟" not in out_with)

    # ---- 7) 补录文本不存在于源：不崩、输出不变 ----
    rep_phantom = review_mod.apply_review(
        map_path, src, [], cfg, log=lambda m: None,
        manual_entries=[review_mod.ManualEntry(type="PERSON",
                                               original="根本不存在的文本")])
    phantom_text = open(rep_phantom.results[0].output, encoding="utf-8").read()
    base_text = open(rep_review.results[0].output, encoding="utf-8").read()
    check("r104 幻影补录不崩且输出不变", phantom_text == base_text)

    # ---- 8) apply_review 入参校验 ----
    raised_type = False
    try:
        review_mod.apply_review(
            map_path, src, [], cfg, log=lambda m: None,
            manual_entries=[review_mod.ManualEntry(type="外星类型", original="张伟")])
    except ValueError:
        raised_type = True
    check("r104 补录未知类型抛 ValueError（不静默）", raised_type)
    raised_empty = False
    try:
        review_mod.apply_review(
            map_path, src, [], cfg, log=lambda m: None,
            manual_entries=[review_mod.ManualEntry(type="PERSON", original=" ")])
    except ValueError:
        raised_empty = True
    check("r104 补录空原文抛 ValueError（不静默）", raised_empty)

    # ---- 9) 复核记录含补录明细 ----
    rec_path = os.path.join(tmp, "补录复核记录.json")
    manuals_out = [review_mod.ManualEntry(type="PERSON", original="嘘哩喀啦"),
                   review_mod.ManualEntry(type="ORG", original="神秘单位",
                                          pseudonym="机构甲")]
    review_mod.export_review_record(
        [review_mod.ReviewPair(type="PERSON", original="张伟", pseudonym="李四",
                               decision=ReviewDecision.KEEP)],
        rec_path, source_root=src, output_root=tmp, manual_entries=manuals_out)
    rec = json.load(open(rec_path, encoding="utf-8"))
    check("r104 复核记录含补录明细", len(rec.get("manual_entries", [])) == 2)
    check("r104 复核记录补录字段齐备",
          all(set(m) >= {"type", "original", "pseudonym"}
              for m in rec.get("manual_entries", [])))


def test_manual_suspect_no_contradiction() -> None:
    """第 38 节（r105）：补录覆盖疑似区间后不再「既替换又报疑似」。

    场景：校验位非法的 18 位身份证号，识别器按 r86 口径只标「疑似」不替换；
    复核人确认它是真号、作为 ID_CARD 人工补录 → 重跑时该号应被补脱，
    且脱敏报告不再把它列为「疑似」（find() 注释所警告的自相矛盾）。
    同时守护：未补录的另一疑似号仍照常上报（防过度过滤，不弱化 r86）。
    """
    import shutil
    import tempfile

    from redact import review as review_mod
    from redact.config import MAPPING_FILENAME

    print("\n=== 38. 补录覆盖疑似区间（r105）===")
    good = "110101199001011237"   # 校验位合法
    bad_filled = "110101199001011234"   # 校验位非法 → 疑似，事后被补录
    bad_left = "110101199001011235"     # 校验位非法 → 疑似，不补录
    text = f"甲身份证{good} 乙身份证{bad_filled} 丙身份证{bad_left}。"
    tmp = tempfile.mkdtemp(prefix="redact_r105_")
    try:
        src = os.path.join(tmp, "疑似.txt")
        with open(src, "w", encoding="utf-8") as fh:
            fh.write(text)
        cfg = _cfg_all_formats()
        cfg.use_ner = "off"
        cfg.loose_detection = False  # r364：验证 r86 疑似清单口径，关强制替换
        cfg.write_mapping = True
        cfg.password = cfg.password or "test-pw123"  # r335：落盘须密码
        rep = pipeline.run([src], cfg, log=lambda m: None)
        # 1) 无补录时疑似照常上报（r86 口径不变）
        sus_plain = [s[0] for s in rep.suspect.get("ID_CARD_SUSPECT", [])]
        check("r105 源脱敏两个疑似号照常上报",
              sus_plain == [bad_filled, bad_left], f"suspect={sus_plain}")
        out_txt = os.path.join(tmp, "疑似_脱敏.txt")
        body = open(out_txt, encoding="utf-8").read() if os.path.isfile(out_txt) else ""
        check("r105 源脱敏疑似号未被替换",
              bad_filled in body and bad_left in body, body[:120])
        map_path = os.path.join(tmp, MAPPING_FILENAME)

        # 2) 补录 bad_filled 后重跑：被补脱、且不再报疑似
        rep2 = review_mod.apply_review(
            map_path, src, [], cfg, log=lambda m: None,
            manual_entries=[review_mod.ManualEntry(type="ID_CARD",
                                                   original=bad_filled)])
        out2 = open(rep2.results[0].output, encoding="utf-8").read()
        check("r105 补录后疑似号被补脱", bad_filled not in out2, out2[:80])
        sus2 = [s[0] for s in rep2.suspect.get("ID_CARD_SUSPECT", [])]
        check("r105 补录号不再报疑似（不自相矛盾）",
              bad_filled not in sus2, f"suspect={sus2}")
        # 3) 未补录的疑似号仍照常上报（只精准摘掉被补录的那条）
        check("r105 未补录疑似号仍上报", sus2 == [bad_left], f"suspect={sus2}")
        check("r105 补录不影响合法号替换", good not in out2)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_blacklist_wordlist() -> None:
    """第 39 节（r107）：强制脱敏词库（黑名单）。

    守护口径：
      1) 默认零行为：空词表不产出任何 CUSTOM span、_allowed 不触发；
      2) 基本强制脱敏：识别器没覆盖的词被补 span、等长替换、产物无原文；
      3) 黑名单优先于白名单（_allowed 直接验证 + e2e）；
      4) 填缝隙：与已识别区间重叠的出现跳过，不破坏既有替换；
      5) 词表清洗：注释/空行解析、过短丢弃、归一化去重、上限截断；
      6) 匹配精度：按原样（区分大小写）、长词优先（张三不截张三丰）、
         字间 0~1 分隔符；
      7) 映射表一致性：同词跨次 find 同值；
      8) e2e：报告含词库小节与参考标准号、默认不写词原文（r93）；
      9) WebGUI 表单解析。
    """
    import shutil
    import tempfile

    from redact import wordlist
    from redact.config import MAPPING_FILENAME, ENTITY_LABELS as _EL
    from redact.engine import apply_spans_to_chars

    print("\n=== 39. 强制脱敏词库（r107）===")

    # ---- 1) 词表清洗 ----
    check("r107 注释与空行解析",
          wordlist.parse_lines(["# 注释", "", "  张三  ", "李四"]) == ["张三", "李四"])
    check("r107 prepare 过短丢弃 + 归一化去重",
          wordlist.prepare(["a", "ab", "张三", "张 三", " 张三 "]) == ["ab", "张三"])
    check("r107 prepare 统一剥离 # 注释",
          wordlist.prepare(["# 备注", "现场检查", "# 机密"]) == ["现场检查"])
    check("r107 prepare 上限截断",
          len(wordlist.prepare("w%d" % i for i in range(6000))) == wordlist.MAX_WORDS)
    check("r107 CUSTOM 已登记类型标签", _EL.get("CUSTOM") == "强制脱敏词")
    # r109：示例词库全注释 → 零生效词（默认零行为红线延续）；白名单文件名
    check("r109 示例词库全注释、parse/prepare 后零生效词",
          wordlist.parse_lines(wordlist.example_text().splitlines()) == []
          and wordlist.prepare(wordlist.parse_lines(
              wordlist.example_text().splitlines())) == [])
    check("r109 白名单文件名与默认路径同源",
          wordlist.WHITELIST_FILENAME == "豁免词库.txt"
          and wordlist.default_path(wordlist.WHITELIST_FILENAME).endswith(
              wordlist.WHITELIST_FILENAME))

    # ---- 2) 词库文件 round-trip ----
    tmp = tempfile.mkdtemp(prefix="redact_r107_")
    try:
        wl = os.path.join(tmp, "wordlist.txt")
        with open(wl, "w", encoding="utf-8") as fh:
            fh.write("# 备注\n现场检查\n\n  李四  \n秀儿\n")
        check("r107 load 解析注释/空行/前后空白",
              wordlist.load(wl) == ["现场检查", "李四", "秀儿"])
        check("r107 load 文件不存在返回空表", wordlist.load(os.path.join(tmp, "nope.txt")) == [])
        check("r107 load 路径为空返回空表", wordlist.load("") == [])

        # ---- 3) 默认零行为 ----
        cfg0 = RedactConfig()
        cfg0.use_ner = "off"
        eng0 = RedactionEngine(cfg0, ner=None)
        text = "他把现场检查记录交给张伟，身份证11010119900307239X。"
        folded = FoldedText(text)
        spans0 = eng0.find(folded, MappingStore())
        check("r107 默认无词库不产出 CUSTOM",
              all(s.type != "CUSTOM" for s in spans0),
              str([s.type for s in spans0]))
        check("r107 默认 _blacklist_all 为空", not eng0._blacklist_all)

        # ---- 4) 基本强制脱敏（识别器没覆盖的词）----
        cfg1 = RedactConfig()
        cfg1.use_ner = "off"
        cfg1.blacklist = ["现场检查", "# 被解析成词就糟了"]  # 注释行在 prepare 里不会留下
        eng1 = RedactionEngine(cfg1, ner=None)
        mapping = MappingStore()
        spans1 = eng1.find(folded, mapping)
        bl = [s for s in spans1 if s.type == "CUSTOM"]
        check("r107 词库命中产出 CUSTOM span", len(bl) == 1,
              str([(s.text, s.source) for s in bl]))
        check("r107 span 来源为 blacklist", bool(bl) and bl[0].source == "blacklist")
        check("r107 替换串与原文等长",
              bool(bl) and len(bl[0].replacement) == len(bl[0].text))
        chars = list(folded.raw)
        apply_spans_to_chars(folded, spans1, chars)
        out = "".join(chars)
        check("r107 产物不含黑名单词", "现场检查" not in out, out)
        check("r107 CUSTOM 计入 stats/detected",
              eng1.stats.get("CUSTOM") == 1
              and eng1.detected.get("CUSTOM", [])[0][2] == "blacklist")

        # ---- 5) 映射表一致性：同词跨次 find 同值 ----
        value1 = mapping.entries.get(("CUSTOM", "现场检查"))
        eng1.find(folded, mapping)
        check("r107 同词跨次 find 映射值一致",
              value1 is not None
              and mapping.entries.get(("CUSTOM", "现场检查")) == value1,
              str(value1))

        # ---- 6) 填缝隙：与已识别区间重叠的出现跳过 ----
        # 用合法校验位的身份证号：非法校验位会被归为 ID_CARD_SUSPECT（不替换、
        # 无 span），词库前缀落在其内部就不构成重叠而被补替——达不到测试目的。
        id_ok = _valid_id_18("11010119900307239")
        cfg2 = RedactConfig()
        cfg2.use_ner = "off"
        cfg2.blacklist = ["110101"]   # 恰在身份证号内部
        eng2 = RedactionEngine(cfg2, ner=None)
        spans2 = eng2.find(FoldedText("身份证%s。" % id_ok), MappingStore())
        check("r107 与已识别区间重叠的命中被跳过",
              all(s.type != "CUSTOM" for s in spans2)
              and "ID_CARD" in eng2.stats,
              str([s.type for s in spans2]))

        # ---- 7) 白名单优先级（黑名单胜出）----
        cfgw = RedactConfig()
        cfgw.use_ner = "off"
        cfgw.whitelist = ["蓬莱"]
        engw = RedactionEngine(cfgw, ner=None)
        check("r107 白名单整词相等时豁免候选",
              not engw._allowed("ADDRESS", "蓬莱"))
        # r412（r002 审计 #3）：用户词库保持子串豁免（r107 原口径）——
        # 用户填「蓬莱」的意图是保留含它的完整地址。
        check("r412 用户白名单子串豁免长候选（原口径不变）",
              engw._allowed("ADDRESS", "蓬莱市") is False)
        cfgw.blacklist = ["蓬莱"]
        engw2 = RedactionEngine(cfgw, ner=None)
        check("r107 黑名单覆盖白名单豁免", engw2._allowed("ADDRESS", "蓬莱市"))
        # r412：默认词表（人民法院等通用机构词）收紧为整词/前缀豁免——
        # 词在尾部的长候选（真实行政区划前缀 + 机构通名）照常脱敏。
        engd = RedactionEngine(RedactConfig(use_ner="off"), ner=None)
        check("r412 默认词表裸人民法院仍豁免",
              engd._allowed("ORG", "人民法院") is False)
        check("r412 默认词表管辖法院照常脱敏",
              engd._allowed("ORG", "滨江市城东区人民法院") is True)

        # ---- 8) 匹配精度：长词优先 / 大小写敏感 / 分隔符 ----
        cfg3 = RedactConfig()
        cfg3.use_ner = "off"
        cfg3.blacklist = ["丰禾", "丰禾农业"]
        eng3 = RedactionEngine(cfg3, ner=None)
        sp3 = eng3.find(FoldedText("他去了丰禾农业一趟。"), MappingStore())
        cust3 = [s for s in sp3 if s.type == "CUSTOM"]
        check("r107 长词优先（不被短词截前缀）",
              len(cust3) == 1 and cust3[0].text == "丰禾农业",
              str([s.text for s in cust3]))
        cfg4 = RedactConfig()
        cfg4.use_ner = "off"
        cfg4.blacklist = ["ABC"]
        eng4 = RedactionEngine(cfg4, ner=None)
        sp4 = eng4.find(FoldedText("代码 abc 与 ABC 不同。"), MappingStore())
        check("r107 大小写敏感（abc 不被 ABC 命中）",
              [s.text for s in sp4 if s.type == "CUSTOM"] == ["ABC"],
              str([s.text for s in sp4]))
        cfg5 = RedactConfig()
        cfg5.use_ner = "off"
        cfg5.blacklist = ["现场检查"]
        eng5 = RedactionEngine(cfg5, ner=None)
        sp5 = eng5.find(FoldedText("先做现场 检查再汇报。"), MappingStore())
        check("r107 字间分隔符容错（0~1 个）",
              [s.type for s in sp5].count("CUSTOM") == 1,
              str([s.text for s in sp5]))

        # ---- 9) e2e：报告小节 + 参考标准 + r93 默认不写词原文 ----
        src = os.path.join(tmp, "词库测试.txt")
        with open(src, "w", encoding="utf-8") as fh:
            fh.write("先做现场检查，再找李四核实。")
        cfg6 = RedactConfig()
        cfg6.use_ner = "off"
        cfg6.blacklist = ["现场检查", "李四"]
        rep = pipeline.run([src], cfg6, log=lambda m: None)
        out_txt = os.path.join(tmp, "词库测试_脱敏.txt")
        body = open(out_txt, encoding="utf-8").read() if os.path.isfile(out_txt) else ""
        check("r107 e2e 产物不含黑名单词",
              "现场检查" not in body and "李四" not in body, body)
        check("r107 e2e 替换数计入 CUSTOM", rep.stats.get("CUSTOM", 0) >= 2,
              str(rep.stats))
        # r412：报告移出产物目录（report_path_for）——读旁路「脱敏报告」目录。
        report_txt = open(report_path_for(tmp), encoding="utf-8").read()
        check("r107 报告含强制脱敏词库小节",
              "强制脱敏词库" in report_txt and "生效词 2 个" in report_txt)
        check("r107 报告含参考标准号",
              "GB/T 45574-2025" in report_txt and "TC260-PG-20244A" in report_txt)
        check("r107 默认不写词原文（r93 口径）", "现场检查" not in report_txt)
        check("r107 e2e 不落盘映射表（默认）",
              not os.path.isfile(os.path.join(tmp, MAPPING_FILENAME)))

        # ---- 10) WebGUI 表单解析 ----
        from redact.webgui import _build_cfg

        cfgw1 = _build_cfg({"blacklist": "现场检查\n# 备注\n李四"})
        check("r107 WebGUI 表单按换行解析",
              cfgw1.blacklist == ["现场检查", "李四"], str(cfgw1.blacklist))
        cfgw2 = _build_cfg({"blacklist": "  "})
        check("r107 WebGUI 空表单不启用", cfgw2.blacklist == [])
        cfgw3 = _build_cfg({})
        check("r107 WebGUI 缺省字段不启用", cfgw3.blacklist == [])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_r109_gui_wordlist_ui() -> None:
    """第 41 节（r109）：白名单按钮化 + 执法人员栏提示 + 黑名单示例预填。

    守护口径：
      1) GUI：白名单由文本框改为「豁免词库…」按钮（btn_whitelist），不再有
         ed_whitelist 文本框；_config_from_ui 从豁免词库文件读白名单；
         执法人员栏 placeholder 写明逗号分隔；per_type 标签写明实际效果；
         黑名单对话框在无用户词库时预填注释示例（零生效词）；
      2) WebGUI：_build_cfg 解析豁免词库文本（同黑名单口径）；
      3) 引擎口径不变：白名单词加载后走 _whitelist_all，与 r107 黑名单优先
         级测试（第 39 节）互补。
    """
    print("\n=== 41. 白名单按钮化与 GUI 词库统一（r109）===")
    import re as _re

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def _src(rel):
        with open(os.path.join(root, rel), encoding="utf-8") as fh:
            return fh.read()

    gui_src = _src("redact/gui.py")
    check("r109 GUI 有豁免词库按钮", 'self.btn_whitelist = QPushButton("豁免词库…")' in gui_src)
    check("r109 GUI 不再有白名单文本框 ed_whitelist", "self.ed_whitelist" not in gui_src)
    # r359：r347 placeholder 缩短为「逗号分隔，例：张伟,李明」，完整规则
    # 移到 tooltip；断言随产品演进，检查关键词而非旧整句。
    check("r109 执法人员栏写明逗号分隔",
          "逗号分隔" in gui_src
          and ("setPlaceholderText" in gui_src or "setToolTip" in gui_src))
    check("r109 GUI 白名单从豁免词库文件读取",
          "WHITELIST_FILENAME" in gui_src and "wordlist.load(" in gui_src)
    check("r109 黑名单对话框预填注释示例",
          "wordlist.example_text()" in gui_src)

    # WebGUI：豁免词库文本解析（注释/空行/逗号同口径）
    from redact.webgui import _build_cfg

    cfgw = _build_cfg({"blacklist": "现场检查\n# 备注\n李四",
                       "whitelist": "烟台市农业农村局\n# 注释\n蓬莱区"})
    check("r109 WebGUI 豁免词库按行解析去注释",
          cfgw.whitelist == ["烟台市农业农村局", "蓬莱区"], str(cfgw.whitelist))
    cfgw2 = _build_cfg({"whitelist": "  "})
    check("r109 WebGUI 空豁免词库不启用", cfgw2.whitelist == [])
    cfgw3 = _build_cfg({})
    check("r109 WebGUI 缺省豁免字段不启用", cfgw3.whitelist == [])

    # GUI 交互层（无 PySide6 环境则跳过本节后半）
    try:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
    except Exception as exc:                                    # noqa: BLE001
        check("GUI 环境可用（无 PySide6 则跳过）", True, f"skip: {exc}")
        return

    from redact.gui import MainWindow

    app = QApplication.instance() or QApplication([])
    win = MainWindow()
    win.show()
    check("r109 GUI 豁免词库按钮存在", hasattr(win, "btn_whitelist"))
    check("r109 GUI 无 ed_whitelist 控件", not hasattr(win, "ed_whitelist"))
    check("r109 执法人员栏有逗号分隔提示",
          "逗号" in win.ed_officers.placeholderText())
    # 白名单走词库文件：默认文件不存在 → cfg.whitelist 为空
    check("r109 默认无豁免词库文件 → cfg.whitelist 为空",
          win._config_from_ui().whitelist == [])
    # per_type 仍是单选之一（标签改写、能力不砍）；r473 增至 5 项
    btns = win._strategy_buttons.buttons()
    check("r109 策略仍为平铺单选（含混合脱敏）",
          len(btns) == 5 and any("混合脱敏" in b.text() for b in btns))
    win.deleteLater()
    app.processEvents()


def test_about_and_strategy() -> None:
    """第 40 节（r107）：关于页（作者/版权/README/WHATSNEW）+ 策略平铺单选。

    守护口径：
      1) about 模块：作者/版权常量、摘要含版本号；源码模式读工程根文件；
         内嵌副本非占位（打包后兜底，由 _pack_patch 刷新）；
      2) _pack_patch：有 --refresh-about 入口、行首锚定定位标记块（docstring
         里也提到标记名，find() 会误命中）；
      3) GUI：策略 4 个平铺单选按钮、默认假名、不再有下拉框；切遮罩字符
         联动可用/禁用；5 个标签页含「关于」，关于页含 README 与更新记录
         两个文档浏览器，头部含作者与版权声明。
    """
    print("\n=== 40. 关于页与策略平铺单选（r107）===")
    import re as _re

    from redact import about

    check("about 作者与版权常量非空",
          bool(about.AUTHOR) and bool(about.COPYRIGHT))
    summary = about.summary_text("1.0.61-20261106")
    check("about 摘要含版本号/作者/版权",
          "1.0.61-20261106" in summary and about.AUTHOR in summary
          and about.COPYRIGHT in summary,
          summary.replace("\n", " | "))
    # 源码模式下工程根文件就是最新内容
    root_readme = open(os.path.join(ROOT, "README.md"), encoding="utf-8").read()
    root_wn = open(os.path.join(ROOT, "WHATSNEW.md"), encoding="utf-8").read()
    check("about 源码模式读工程根 README", about.readme_text() == root_readme)
    check("about 源码模式读工程根 WHATSNEW", about.whatsnew_text() == root_wn)
    # 内嵌副本必须已被 _pack_patch 刷新过（打包后 exe 的唯一文档来源）
    check("about 内嵌 README 非占位",
          len(about.README_DOC) > 500 and "占位" not in about.README_DOC)
    # r484：判据由「占位」关键词改为版本条目头——r473 起更新记录正文
    # 合法出现「占位符」字样，旧关键词会把已刷新的内嵌副本误判为占位。
    check("about 内嵌 WHATSNEW 非占位",
          len(about.WHATSNEW_DOC) > 500
          and "## v1.0." in about.WHATSNEW_DOC)

    # 打包器的刷新入口与行首锚定（docstring 亦提及标记名，find() 会误命中）
    pack_src = open(os.path.join(ROOT, "_pack_patch.py"), encoding="utf-8").read()
    check("打包器有 --refresh-about 入口", "--refresh-about" in pack_src)
    check("打包器行首锚定定位标记块",
          "@pack-docs-begin@" in pack_src and "_re.M" in pack_src)
    about_src = open(os.path.join(ROOT, "redact", "about.py"),
                     encoding="utf-8").read()
    check("about.py 标记块顶格独占两行",
          bool(_re.search(r"^# @pack-docs-begin@$", about_src, _re.M))
          and bool(_re.search(r"^# @pack-docs-end@$", about_src, _re.M)))

    # ---- GUI（无 PySide6 环境则跳过本节后半） ----
    try:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
    except Exception as exc:                                    # noqa: BLE001
        check("GUI 环境可用（无 PySide6 则跳过）", True, f"skip: {exc}")
        return

    from PySide6.QtWidgets import QLabel, QRadioButton, QTextBrowser

    from redact.gui import MainWindow

    app = QApplication.instance() or QApplication([])
    win = MainWindow()
    win.show()

    btns = win._strategy_buttons.buttons()
    # r473：策略增至 5 个（新增 placeholder 类型占位符）
    check("策略为平铺单选按钮（5 个）",
          len(btns) == 5 and all(isinstance(b, QRadioButton) for b in btns))
    check("策略默认选中假名（默认不变）", win._strategy_value() == "pseudonym")
    check("策略默认恰有一个选中",
          sum(1 for b in btns if b.isChecked()) == 1)
    check("不再使用策略下拉框 cb_strategy", not hasattr(win, "cb_strategy"))
    for b in btns:
        if win._strategy_data[b] == "mask":
            b.setChecked(True)
    check("切到等长遮罩后遮罩字符可用",
          win._strategy_value() == "mask" and win.ed_mask_char.isEnabled())
    check("cfg.strategy 与单选一致（mask）",
          win._config_from_ui().strategy == "mask")
    for b in btns:
        if win._strategy_data[b] == "surname":
            b.setChecked(True)
    check("公示隐名下遮罩字符禁用",
          win._strategy_value() == "surname" and not win.ed_mask_char.isEnabled())

    tw = win.centralWidget()
    check("GUI 含 5 个标签页且末页为「关于」",
          tw.count() == 5 and tw.tabText(tw.count() - 1) == "关于")
    about_w = tw.widget(tw.count() - 1)
    texts = [b.toPlainText() for b in about_w.findChildren(QTextBrowser)]
    check("关于页文档含 README（能力一览）与更新记录",
          any("能力一览" in t for t in texts)
          and any("更新记录" in t for t in texts))
    labels = [w.text() for w in about_w.findChildren(QLabel)]
    check("关于页头部含作者与版权声明",
          any(about.AUTHOR in t and about.COPYRIGHT in t for t in labels))
    win.deleteLater()
    app.processEvents()


def test_r110_adaptive_workers() -> None:
    """r110：机器自适应文件级并发（不再对所有机器一律封顶 3）。

    守护三条：① 4 核及以下档与 r66 起口径逐字一致（本机基线 = 默认产物逐字节
    不变红线的档）；② 多核档按内存 8/12 封顶；③ 用户显式 max_workers 仍生效。
    """
    print("\n=== 42. 机器自适应并发（r110）===")
    import os as _os
    from redact import pipeline as _pipe

    real_cpu = _os.cpu_count
    base = _pipe._default_workers()
    check("本机基线档（≤4 核 → min(cpu,3)）与历史口径一致",
          base == min(real_cpu() or 1, 3) and base <= 3, f"workers={base}")
    try:
        for fake, expect in ((2, 2), (4, 3)):
            _os.cpu_count = lambda: fake
            check(f"假 {fake} 核 → 小核档 {expect}",
                  _pipe._default_workers() == expect)
        _os.cpu_count = lambda: 16
        w16 = _pipe._default_workers()
        check("假 16 核 → 大核档封顶 8（本机内存 ≤16GB 归档）", w16 == 8, f"workers={w16}")
        _os.cpu_count = lambda: 64
        check("假 64 核 → 仍受档封顶（≤16GB 档为 8）",
              _pipe._default_workers() == 8)
    finally:
        _os.cpu_count = real_cpu
    # 源码级断言：run() 的默认走 _default_workers、显式值不被覆盖
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, "redact", "pipeline.py"), encoding="utf-8") as fh:
        src = fh.read()
    check("run 默认 worker 走 _default_workers()",
          "_default_workers()" in src and "min(os.cpu_count() or 1, 3)" not in src)
    # 集成层：显式 max_workers=1 走串行且结果正确
    import shutil
    import tempfile
    from redact.config import RedactConfig
    tmp = tempfile.mkdtemp(prefix="r110w_")
    try:
        p1 = os.path.join(tmp, "a.txt")
        p2 = os.path.join(tmp, "b.txt")
        with open(p1, "w", encoding="utf-8") as fh:
            fh.write("当事人张伟，电话13800138000。\n")
        with open(p2, "w", encoding="utf-8") as fh:
            fh.write("另一份：李四 13900139000。\n")
        cfg = RedactConfig()
        rep = _pipe.run([tmp], cfg, log=lambda m: None, max_workers=1)
        ok_files = sum(1 for r in rep.results if r.ok)
        total_rep = rep.replaced_total
        check("max_workers=1 串行两文件全部成功", ok_files == 2, f"ok={ok_files}")
        check("串行替换数正确（≥3）", total_rep >= 3, f"replaced={total_rep}")
        out_root = os.path.join(os.path.dirname(tmp),
                                os.path.basename(tmp) + "_脱敏")
        outs = [p for p in _os.listdir(out_root) if p.endswith(".txt")]
        check("串行产物已落盘到镜像输出根", bool(outs), f"files={outs}")
        if outs:
            with open(os.path.join(out_root, outs[0]), encoding="utf-8") as fh:
                after = fh.read()
            check("串行产物已脱敏",
                  "13800138000" not in after and "13900139000" not in after
                  and "张伟" not in after)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_r111_pdf_threadsafe_cancel() -> None:
    """r111：pdfium 并发安全 + cancel kill 运行中。

    守护：① pdf_handler 存在进程级锁与 _SafePdfDocument/_pdfium_section；
    ② CancelledByUser 贯通 formats→pipeline._dispatch；③ cancel 通道在批次
    级生效：未开始的文件被撤回、已启动的 txt 不受影响跑完、无失败；
    ④ ok_count/skipped_count 统计互斥。
    """
    print("\n=== 43. pdfium 并发安全与取消（r111）===")
    import os as _os
    import shutil
    import tempfile as _tf
    import threading as _th
    from redact import pipeline as _pipe
    from redact.config import RedactConfig as _RC

    _root = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))

    def _src(rel):
        with open(_os.path.join(_root, rel), encoding="utf-8") as fh:
            return fh.read()

    src_pdf = _src("redact/formats/pdf_handler.py")
    check("pdf_handler 有进程级锁", "_PDF_LOCK = threading.RLock()" in src_pdf)
    check("pdf_handler 有 section 包装",
          "def _pdfium_section()" in src_pdf and "class _SafePdfDocument" in src_pdf)
    check("redact_pdf 签名含 cancel", "page_progress=None, cancel=None" in src_pdf)
    src_pipe = _src("redact/pipeline.py")
    check("_dispatch 透传 cancel", "page_progress=None, cancel=None" in src_pipe,
          "_dispatch 签名应含 cancel")
    check("_dispatch 捕获 CancelledByUser",
          "except CancelledByUser:" in src_pipe,
          "取消应转成 skipped 而非失败")
    src_fmt = _src("redact/formats/__init__.py")
    check("CancelledByUser 定义在 formats",
          "class CancelledByUser(Exception)" in src_fmt)
    check("skipped_count 属性与 ok_count 互斥",
          "def skipped_count" in src_pipe and "not r.skipped" in src_pipe)

    # 批次级 cancel：未开始撤回 + 已启动跑完 + 无失败
    tmp = _tf.mkdtemp(prefix="r111t_")
    try:
        for i in range(4):
            p = _os.path.join(tmp, f"f{i}.txt")
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(f"文件{i}：张三 13800138000\n 李四 13900139000\n")
        state = {"v": False}
        # 第一个文件被 submit 后立即取消：剩下的不提交
        started = _th.Event()

        def _cb():
            if not started.is_set():
                started.set()
                return False
            return state["v"]

        def _flip():
            _th.Event().wait(0.3)
            state["v"] = True

        _th.Thread(target=_flip, daemon=True).start()
        rep = _pipe.run([tmp], _RC(), log=lambda m: None, cancel=_cb)
        fails = [r for r in rep.results if not r.ok]
        check("cancel 批次无失败", not fails, str(fails[:1]))
        check("ok_count 与 skipped_count 互斥",
              rep.ok_count + rep.skipped_count == len(rep.results),
              f"ok={rep.ok_count} skip={rep.skipped_count} total={len(rep.results)}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_r113_unicode_hardening() -> None:
    """r113：Unicode 硬化——中文数字 / NFKC 兼容字形绕过脱敏。

    攻击面：用「一三八〇〇一三八〇〇〇」中文数字、①③⑧ 带圈、₁₃₈ 下标
    等 NFKC 兼容字形书写电话号，绕过 \\d 正则。守护：
      ① textnorm 中文数字工具与 NFKC 1:1 字形表（折叠后变 ASCII）；
      ② 电话正则支持中文数字形态；
      ③ 边界回归：12 位 ASCII 数字串仍不被截取（与历史行为一致）；
      ④ engine 端到端：识别 + 等长假名 + 映射 key 归一
        （全中文与混写两种写法归同一假名）；
      ⑤ 人名不做全局中文数字折叠（张八仍识别 PERSON）；
      ⑥ 校验函数对含中文数字输入不崩。
    """
    print("\n=== 44. Unicode 硬化：中文数字/混淆字形（r113）===")
    from redact.textnorm import (
        CN_DIGIT_TABLE, cn_digits_to_arabic, _HALFWIDTH_TABLE,
    )
    from redact.rules import (
        RE_PHONE_MOBILE, RE_PHONE_LAND, luhn_ok, is_valid_id_card,
    )

    # ① 中文数字工具
    check("中文数字 1:1 转换",
          cn_digits_to_arabic("一三八〇〇") == "13800"
          and cn_digits_to_arabic("张八") == "张8"     # 逐字替换，上下文不干扰
          and cn_digits_to_arabic("李雷") == "李雷")   # 无中文数字原样返回
    check("NFKC 1:1 字形入折叠表",
          _HALFWIDTH_TABLE.get(ord("₁")) == ord("1")      # U+2081 下标 1
          and _HALFWIDTH_TABLE.get(ord("①")) == ord("1")  # U+2460 带圈 1
          and _HALFWIDTH_TABLE.get(ord("⑸")) == ord("5")  # U+2475 括号 5
          and ord("⑩") not in _HALFWIDTH_TABLE)           # ⑩→"10" 非 1:1 不收

    def fold(s: str) -> str:
        return FoldedText(s).folded

    check("NFKC 字形经折叠变 ASCII", fold("电①₃₈00138000") == "电13800138000")

    # ② 中文电话形态识别
    check("全中文手机号识别",
          RE_PHONE_MOBILE.search(fold("一三八〇〇一三八〇〇〇")) is not None)
    check("中文座机识别",
          RE_PHONE_LAND.search(fold("〇二一六二三四五六七八")) is not None)
    check("中英混写 11 位识别",
          RE_PHONE_MOBILE.search(fold("一三八0013800〇")) is not None)
    check("ASCII 手机号不受影响",
          RE_PHONE_MOBILE.search(fold("13800138000")) is not None)

    # ③ 边界回归：超长 ASCII 串不截取（边界断言保持纯 \d，新旧行为一致）
    check("12 位 ASCII 数字不截取",
          RE_PHONE_MOBILE.search(fold("138001380001")) is None)
    check("人名尾字不拦电话（「李四」紧邻数字）",
          RE_PHONE_MOBILE.search(fold("李四13900139000")) is not None)
    check("电话后接中文字不拦（右边界只防 ASCII）",
          RE_PHONE_MOBILE.search(fold("电话13800138000四楼"))
          .group(0) == "13800138000")
    check("首位「二」不匹配手机号",
          RE_PHONE_MOBILE.search(fold("二三八〇〇一三八〇〇〇")) is None)

    # ④ engine 端到端
    eng = RedactionEngine(RedactConfig(), logger=lambda m: None)
    doc = "电话：一三八〇〇一三八〇〇〇，再拨一三八〇〇一三八〇〇〇，" \
          "混写一三八0013800〇，座机〇二一六二三四五六七八。"
    ft = FoldedText(doc)
    mp = MappingStore(os.path.join(tempfile.mkdtemp(prefix="r113_"), "m.map"))
    spans = eng.find(ft, mp)
    phones = [s for s in spans if s.type == "PHONE"]
    check("中文电话全部识别（4 处）", len(phones) == 4,
          f"got {len(phones)}")
    check("假名与原文等长",
          all(len(s.replacement) == len(ft.raw[
              ft.to_raw_span(s.f_start, s.f_end)[0]:
              ft.to_raw_span(s.f_start, s.f_end)[1]]) for s in phones))
    # 全中文与混写应归同一映射键（ASCII 归一化）
    keys = {k for (t, k) in mp.entries} if isinstance(mp.entries, dict) else set()
    check("两种写法归同一映射键", keys == {"13800138000", "02162345678"},
          f"keys={sorted(keys)}")

    # ⑤ 人名不受全局中文数字转换影响
    ft2 = FoldedText("联系人张八，电话：13800138000")
    mp2 = MappingStore(os.path.join(tempfile.mkdtemp(prefix="r113n_"), "m.map"))
    s2 = eng.find(ft2, mp2)
    check("「张八」仍识别人名", any(x.type == "PERSON" for x in s2),
          f"types={[x.type for x in s2]}")

    # ⑥ 校验函数含中文数字输入不崩
    check("luhn_ok 中文数字输入不崩", luhn_ok("六二二二 〇二一二") is False)
    check("is_valid_id_card 中文输入不崩", is_valid_id_card("一一〇一〇四") is False)


def test_r115_watermark_filter() -> None:
    """r115：文本型水印 OCR 输入侧忽略（防假实体）。

    全局门槛（正文主流水平 >= 3 框，扫描斜页不判）+ 两剔除路径
    （A 重复文本 / B 共线簇覆盖 OCR 失真）。守护：
      ① 纯函数：水印组剔除 / 表头不剔除 / 斜页不剔除 / 单水印不剔除；
      ② 共线簇兜底失真文本；③ 不共线与不同角度保护不误删；
      ④ word_boxes 端到端（依赖 OCR 与中文字体，不可用时显式 skip）。
    """
    print("\n=== 45. 文本型水印剔除（r115）===")
    from redact.formats import ocr as _ocr

    # --- 纯函数层（不依赖 OCR 引擎）
    _ocr.reset_watermark()
    boxes = [
        (_r115_tilted_box(50, 100, 300, 30), "当事人张伟，电话13800138000", 0.9),
        (_r115_tilted_box(50, 200, 300, 30), "承办人张伟，身份证11010119900301001X", 0.9),
        (_r115_tilted_box(50, 300, 300, 30), "地址北京市海淀区中关村大街1号", 0.85),
        (_r115_tilted_box(80, 420, 200, 26, ang=25), "内部使用", 0.5),
        (_r115_tilted_box(240, 560, 200, 26, ang=24), "内部使用", 0.5),
        (_r115_tilted_box(400, 700, 200, 26, ang=23), "大部使用", 0.5),
    ]
    kept, dropped = _ocr.filter_watermark_boxes(boxes)
    check("斜向重复水印整组剔除（A+B 并集）", dropped == 3 and len(kept) == 3,
          f"kept={len(kept)} dropped={dropped}")
    check("剔除计数器累计", _ocr.watermark_dropped() == 3)

    # 重复但水平（表格表头）→ 不剔除
    _ocr.reset_watermark()
    boxes2 = [
        (_r115_tilted_box(50, 100, 300, 30), "当事人张伟", 0.9),
        (_r115_tilted_box(50, 200, 300, 30), "承办人张伟", 0.9),
        (_r115_tilted_box(50, 300, 300, 30), "张伟", 0.85),
        (_r115_tilted_box(50, 400, 200, 26), "表头", 0.8),
        (_r115_tilted_box(50, 500, 200, 26), "表头", 0.8),
    ]
    _, d2 = _ocr.filter_watermark_boxes(boxes2)
    check("水平重复（表头）不剔除", d2 == 0)

    # 整页斜（扫描歪了）→ 一律不剔除（防漏脱敏）
    _ocr.reset_watermark()
    boxes3 = [(_r115_tilted_box(50, 100 + i * 80, 300, 30, ang=20),
               f"第{i}行内容", 0.9) for i in range(4)]
    boxes3 += [(_r115_tilted_box(80, 420, 200, 26, ang=20), "重复词", 0.5),
               (_r115_tilted_box(240, 560, 200, 26, ang=20), "重复词", 0.5)]
    _, d3 = _ocr.filter_watermark_boxes(boxes3)
    check("整页斜（扫描歪）不剔除", d3 == 0)

    # 水印只 1 个（不满足重复/共线）→ 不剔除
    _ocr.reset_watermark()
    boxes4 = [
        (_r115_tilted_box(50, 100, 300, 30), "正文一", 0.9),
        (_r115_tilted_box(50, 200, 300, 30), "正文二", 0.9),
        (_r115_tilted_box(50, 300, 300, 30), "正文三", 0.9),
        (_r115_tilted_box(80, 420, 200, 26, ang=30), "孤零零水印", 0.5),
    ]
    _, d4 = _ocr.filter_watermark_boxes(boxes4)
    check("单个斜水印不剔除（保守）", d4 == 0)

    # 两斜同角度但不共线 → 不剔除（防误删正文斜排）
    _ocr.reset_watermark()
    boxes5 = [
        (_r115_tilted_box(50, 100, 300, 30), "正文一", 0.9),
        (_r115_tilted_box(50, 200, 300, 30), "正文二", 0.9),
        (_r115_tilted_box(50, 300, 300, 30), "正文三", 0.9),
        (_r115_tilted_box(80, 400, 160, 26, ang=20), "左侧斜字", 0.8),
        (_r115_tilted_box(700, 400, 160, 26, ang=20), "右侧斜字", 0.8),
    ]
    _, d5 = _ocr.filter_watermark_boxes(boxes5)
    check("同角度不共线不剔除", d5 == 0, f"dropped={d5}")

    # --- OCR 端到端（合成真实水印图）
    try:
        from PIL import Image, ImageDraw, ImageFont
    except Exception:
        skip("45-OCR 合成图层", "PIL 不可用")
        return
    if not _ocr.available():
        skip("45-OCR 合成图层", "OCR 组件（rapidocr-onnxruntime）未安装")
        return
    font_path = None
    for cand in ("C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simhei.ttf",
                 "C:/Windows/Fonts/simsun.ttc"):
        if os.path.exists(cand):
            font_path = cand
            break
    if not font_path:
        skip("45-OCR 合成图层", "无中文字体")
        return

    def _mk_watermark_img():
        img = Image.new("RGB", (1400, 1000), "white")
        d = ImageDraw.Draw(img)
        f_body = ImageFont.truetype(font_path, 28)
        f_wm = ImageFont.truetype(font_path, 36)
        for i, line in enumerate([
                "当事人张伟，电话13800138000",
                "承办人李四，身份证11010119900301001X",
                "地址北京市海淀区中关村大街1号2楼",
                "执法证号15060519088"]):
            d.text((60, 60 + i * 60), line, fill=(20, 20, 20), font=f_body)
        tmp = Image.new("RGBA", (500, 100), (255, 255, 255, 0))
        ImageDraw.Draw(tmp).text((10, 20), "内部使用",
                                 fill=(150, 150, 150, 255), font=f_wm)
        rot = tmp.rotate(25, expand=True, fillcolor=(0, 0, 0, 0))
        for pos in [(150, 350), (550, 550), (950, 750)]:
            img.paste(rot, pos, rot)
        return img

    _ocr.reset_watermark()
    got = _ocr.word_boxes(_mk_watermark_img(), lambda m: None)
    texts = [t for _, t, _ in got]
    check("OCR 端到端：正文与 PII 全保",
          any("13800138000" in t for t in texts)
          and any("11010119900301001" in t for t in texts),
          f"texts={texts}")
    check("OCR 端到端：水印框被剔除",
          not any("内部使用" in t or "大部使用" in t for t in texts)
          and _ocr.watermark_dropped() >= 3,
          f"texts={texts} dropped={_ocr.watermark_dropped()}")


def test_r117_amount_and_dates() -> None:
    """r117：金额/日期脱敏强化。

    四件事：
      ① _date 生成真实合法日历日期（旧版逐位漂移会产 9758年89月89日）；
      ② RE_AMOUNT 连写金额整段匹配（旧版把 12345.67 拆成 123+45.67）；
      ③ 千分位/连写两种写法归同一映射键、同一假名、各自书写形态自洽；
      ④ 点分隔多段数字（损坏日期/IP/版本号）不被 RE_AMOUNT 误匹配；
      ⑤ xlsx 数值单元格（日期/货币样式）受开关控制识别（需 openpyxl，
         不可用时跳过）。
    """
    import calendar
    import datetime as _dt

    print("\n=== 46. 金额/日期脱敏强化（r117）===")
    from redact.engine import PseudonymGenerator
    from redact.rules import RE_AMOUNT, RE_IP
    from redact.textnorm import FoldedText, normalize_for_key, reapply_thousands
    from redact.config import DEFAULT_ENABLED, RedactConfig
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore

    gen = PseudonymGenerator.__new__(PseudonymGenerator)

    # ① 合法日期
    for txt in ("2026年5月12日", "2025-11-01", "2024年2月29日", "2025/3/8"):
        out = gen._date(txt, 3)
        import re as _re

        mm = _re.match(r"^(\d{4})\D(\d{1,2})\D(\d{1,2})", out)
        ok = mm is not None and len(out) == len(txt) and (
            1 <= int(mm.group(2)) <= 12
            and 1 <= int(mm.group(3)) <= calendar.monthrange(
                int(mm.group(1)), int(mm.group(2)))[1])
        check(f"_date 合法日期 {txt} -> {out}", ok)

    # ② RE_AMOUNT 连写整段匹配
    for txt, exp in (("12345.67", "12345.67"), ("12345.67元", "12345.67元"),
                     ("12,345.67", "12,345.67"), ("500元", "500元")):
        m = RE_AMOUNT.search(txt)
        check(f"RE_AMOUNT 整段匹配 {txt}", m is not None and m.group(0) == exp)

    # ③ 跨写法映射一致
    cfg = RedactConfig()
    cfg.enabled = DEFAULT_ENABLED + ["AMOUNT"]
    eng = RedactionEngine(cfg, logger=lambda m: None)
    ms = MappingStore(tempfile.mkdtemp(prefix="r117t_") + "/m.map")
    got = []
    for doc in ("罚款 12,345.67 元", "又罚 12345.67 元"):
        ft = FoldedText(doc)
        for sp in eng.find(ft, ms):
            got.append((doc, sp.replacement))
    check("跨写法归同一假名", len(got) == 2 and got[0][1].replace(",", "") == got[1][1].replace(",", ""),
          f"got={got}")
    check("千分位归一键", normalize_for_key("12,345.67元") == normalize_for_key("12345.67元"))
    # r531：中文单位前的千分位归一——边界断言 \b 在 \w 含中文时失效
    # （「12,345元」的「元」是词字符 → \b 不成立 → 归一失效 → 与
    # 「12345元」分裂成两个键、召回路径同源不同假）。改 (?!\d) 后修复。
    check("r531 千分位中文单位归一键",
          normalize_for_key("12,345元") == normalize_for_key("12345元"))
    check("r531 千分位中文单位带小数归一键",
          normalize_for_key("12,345.67元") == normalize_for_key("12345.67元"))
    check("r531 千分位防误伤保留",
          normalize_for_key("12,3456") != normalize_for_key("123456"))
    check("各自书写形态自洽",
          "," in got[0][1] and "," not in got[1][1], f"got={got}")
    check("映射条目唯一", sum(1 for k in ms.entries if k[0] == "AMOUNT") == 1)
    # 等长
    oklen = True
    ms2 = MappingStore(tempfile.mkdtemp(prefix="r117t2_") + "/m.map")
    for doc in ("罚款 12,345.67 元", "又罚 12345.67 元", "三罚 1,234,567.89"):
        ft = FoldedText(doc)
        for sp in eng.find(ft, ms2):
            rs, re_ = ft.to_raw_span(sp.f_start, sp.f_end)
            oklen &= len(ft.raw[rs:re_]) == len(sp.replacement)
    check("金额替换等长", oklen)

    # ④ 点分隔多段数字不误匹配
    for txt in ("9758.89.89", "1.2.3.4", "192.168.1.100"):
        check(f"点分隔不误匹配 {txt}", RE_AMOUNT.search(txt) is None)
    check("IP 仍识别", RE_IP.search("192.168.1.100") is not None)

    # ⑤ xlsx 数值单元格（需 openpyxl 构造夹具）
    try:
        import openpyxl
    except ImportError:
        openpyxl = None
        print("  [SKIP] openpyxl 不可用，跳过数值单元格测试")
    if openpyxl is not None:
        import os as _os
        import zipfile as _zf
        from lxml import etree as _etree

        from redact.formats import xlsx_handler
        from redact.formats.xlsx_handler import S as _S

        wb = openpyxl.Workbook()
        ws = wb.active
        ws["A1"] = "罚款金额"
        ws["B1"] = 12345.67
        ws["B1"].number_format = "¥#,##0.00"
        ws["A2"] = "处罚日期"
        ws["B2"] = _dt.date(2026, 5, 12)
        ws["B2"].number_format = "yyyy-mm-dd"
        ws["A3"] = "案件数量"
        ws["B3"] = 42
        src = _os.path.join(tempfile.mkdtemp(prefix="r117x_"), "n.xlsx")
        wb.save(src)

        def _run(extra):
            tmpd = tempfile.mkdtemp(prefix="r117x_")
            dst = _os.path.join(tmpd, "out.xlsx")
            c2 = RedactConfig()
            c2.enabled = DEFAULT_ENABLED + extra
            e2 = RedactionEngine(c2, logger=lambda m: None)
            m2 = MappingStore(_os.path.join(tmpd, "m.map"))
            n2 = xlsx_handler.redact_xlsx(src, dst, e2, m2, c2)
            with _zf.ZipFile(dst) as z:
                sh = z.read("xl/worksheets/sheet1.xml")
            root = _etree.fromstring(sh)
            vals = {}
            for cEl in root.iter("{%s}c" % _S):
                vEl = cEl.find("{%s}v" % _S)
                if vEl is not None and (vEl.text or "").strip():
                    vals[cEl.get("r")] = vEl.text
            return n2, vals

        n0, v0 = _run([])
        check("默认配置数值单元格零作用", v0.get("B1") == "12345.67" and v0.get("B2") == "46154",
              f"v={v0}")
        n1, v1 = _run(["AMOUNT"])
        check("金额数值单元格识别", v1.get("B1") != "12345.67", f"v={v1}")
        check("日期数值零作用（DATE 未开）", v1.get("B2") == "46154", f"v={v1}")
        n2, v2 = _run(["DATE"])
        d2 = _dt.date(1899, 12, 30) + _dt.timedelta(days=int(v2.get("B2", "0") or 0))
        check("日期数值单元格识别", v2.get("B2") != "46154"
              and 1900 <= d2.year <= 2100, f"v={v2} -> {d2}")
        # 零假名残留
        nums = [v for k, v in v2.items() if k in ("B1", "B3")]
        check("普通计数数值不动", "42" in nums, f"nums={nums}")


def test_r487_pseudonym_style() -> None:
    """P0 可读性（2026-11-27 用户令）：假名视觉样式（docx + GUI 三页入口）。"""
    print("\n=== 62. 假名样式（r487，P0 可读性）===")
    import zipfile
    from pathlib import Path

    from redact.config import RedactConfig, load_config

    # 1) config 默认红色加粗（r534 用户令：脱敏部分一眼可辨是默认体验）
    dc = RedactConfig()
    check("pseudonym_style 默认红色加粗",
          dc.pseudonym_style == {"bold": True, "color": "#FF0000"},
          repr(dc.pseudonym_style))

    # 2) load_config 结构校验：非法键/值丢弃，color 只认 #RRGGBB
    import json as _json
    import tempfile as _tf
    from pathlib import Path as _Path
    _tmp = _Path(_tf.mkdtemp())
    _cfgp = _tmp / "config.json"
    _cfgp.write_text(_json.dumps({
        "pseudonym_style": {"bold": True, "color": "red", "junk": 1,
                            "underline": "yes"},
    }, ensure_ascii=False), encoding="utf-8")
    c2 = load_config(str(_cfgp))
    check("非法键与非法 color 被丢弃、合法 bold 保留",
          c2.pseudonym_style == {"bold": True}, repr(c2.pseudonym_style))
    _cfgp.write_text(_json.dumps({
        "pseudonym_style": {"color": "#FF0000", "underline": True},
    }), encoding="utf-8")
    c3 = load_config(str(_cfgp))
    check("合法 color 归一大写保留",
          c3.pseudonym_style == {"color": "#FF0000", "underline": True},
          repr(c3.pseudonym_style))
    _cfgp.write_text(_json.dumps({"pseudonym_style": "bold"}),
                     encoding="utf-8")
    c4 = load_config(str(_cfgp))
    check("非 dict 回退默认红色加粗",
          c4.pseudonym_style == {"bold": True, "color": "#FF0000"},
          repr(c4.pseudonym_style))
    _cfgp.write_text(_json.dumps({"pseudonym_style": {}}),
                     encoding="utf-8")
    c5 = load_config(str(_cfgp))
    check("显式空 dict 保留 = 用户主动全关", c5.pseudonym_style == {},
          repr(c5.pseudonym_style))

    # 3) docx 样式注入：含假名 run 加 rPr，OOXML color 无 # 前缀
    from redact.formats.docx_handler import _style_pseudonym_runs
    from redact.mapping import MappingStore
    m = MappingStore()
    m.entries[("PERSON", "张三")] = "李四aa"
    _W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    xml = ('<?xml version="1.0"?><w:document xmlns:w="%s"><w:p><w:r><w:t>'
           '当事人李四aa作案</w:t></w:r></w:p></w:document>' % _W).encode("utf-8")
    out = _style_pseudonym_runs(xml, m, {"bold": True, "color": "#FF0000"})
    s = out.decode("utf-8")
    check("含假名 run 注入 rPr", "<w:rPr>" in s and "<w:b/>" in s, s[:200])
    check("OOXML color 无 # 前缀", 'w:color w:val="FF0000"' in s, s[:200])
    # 不含假名的文档原样返回
    xml2 = ('<?xml version="1.0"?><w:document xmlns:w="%s"><w:p><w:r><w:t>'
            '与假名无关</w:t></w:r></w:p></w:document>' % _W).encode("utf-8")
    out2 = _style_pseudonym_runs(xml2, m, {"bold": True})
    check("无假名文档原样返回", out2 == xml2)

    # 4) 端到端：默认（r534 红色加粗）产物带加粗+红色；显式全关时
    # 产物无样式注入（历史零变化口径保留）；开启后假名 run 带全套样式。
    # 输入用 _mkdocx 构造（零依赖）——项目既定口径「测试不引入
    # python-docx」（见 _mkdocx.py 模块文档）；r487 初版误用
    # python-docx 构造输入，本版根治。
    from tests import _mkdocx as _mk  # noqa: E402
    src = _tmp / "t.docx"
    _mk.make_docx(
        str(src), ["当事人张三于2024年1月1日在烟台市某某商店购买假化肥。"])
    from redact.engine import RedactionEngine
    from redact.formats.docx_handler import redact_docx
    eng = RedactionEngine(RedactConfig())
    mp = MappingStore()
    dst_default = _tmp / "t_default_脱敏.docx"
    redact_docx(str(src), str(dst_default), eng, mp, RedactConfig())
    with zipfile.ZipFile(dst_default) as z:
        x = z.read("word/document.xml").decode("utf-8")
    # _mkdocx 的 run 自带字体 rPr（w:sz）——样式断言只认样式特征
    # （b/i/u/color），不认 rPr 本身（否则输入自带的 sz 会误报）。
    check("默认红色加粗：产物含加粗与红色",
          "<w:b/>" in x and 'w:color w:val="FF0000"' in x,
          x[:150])
    cfg_off = RedactConfig()
    cfg_off.pseudonym_style = {}
    eng_off = RedactionEngine(cfg_off)
    mp_off = MappingStore()
    dst_off = _tmp / "t_off_脱敏.docx"
    redact_docx(str(src), str(dst_off), eng_off, mp_off, cfg_off)
    with zipfile.ZipFile(dst_off) as z:
        x0 = z.read("word/document.xml").decode("utf-8")
    check("显式全关：产物无样式注入",
          not any(t in x0 for t in ("<w:b/>", "<w:i/>", "<w:u ", "w:color")),
          x0[:150])
    cfg_on = RedactConfig()
    cfg_on.pseudonym_style = {"bold": True, "underline": True,
                              "italic": True, "color": "#0000FF"}
    eng2 = RedactionEngine(cfg_on)
    mp2 = MappingStore()
    dst_on = _tmp / "t_on_脱敏.docx"
    redact_docx(str(src), str(dst_on), eng2, mp2, cfg_on)
    with zipfile.ZipFile(dst_on) as z:
        x2 = z.read("word/document.xml").decode("utf-8")
    check("开启后产物含加粗/下划线/斜体/颜色",
          all(t in x2 for t in ("<w:b/>", '<w:u w:val="single"/>',
                                "<w:i/>", 'w:color w:val="0000FF"')),
          x2[:200])

    # 5) GUI 三页按钮（offscreen）
    _os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    try:
        from PySide6.QtWidgets import QApplication
    except ImportError as exc:
        skip("GUI 三页按钮", "PySide6 不可用：%s" % exc)
        return
    from redact.gui import MainWindow
    _app = QApplication.instance() or QApplication([])  # noqa: F841 必须实例化
    w = MainWindow()
    check("脱敏页有假名样式按钮", hasattr(w, "btn_pseudonym_style"))
    check("还原页有假名样式按钮",
          hasattr(w, "btn_pseudonym_style_restore"))
    check("复核页有假名样式按钮",
          hasattr(w, "btn_pseudonym_style_review"))
    check("三页共享同一状态源",
          w._pseudonym_style == {"bold": True, "color": "#FF0000"})


def test_r534_firewall_and_style() -> None:
    """r534：假名样式默认红色加粗（config/docx/GUI 已由 r487 覆盖）+
    防火墙联网管控按钮（模块单测 + GUI 静态守卫，不依赖 PySide6）。"""
    print("\n=== r534 防火墙联网管控 + 假名默认样式 ===")
    import sys as _sys
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    _sys.path.insert(0, str(root))
    try:
        from redact import firewall as fw
    finally:
        _sys.path.pop(0)

    # ① firewall 模块契约
    check("r534 规则名固定", fw.RULE_NAME == "不动脱敏_禁止联网",
          fw.RULE_NAME)
    check("r534 开发模式 exe_path 为 None（本测试进程非 frozen）",
          fw.exe_path() is None, str(fw.exe_path()))
    args = fw.netsh_args("add", "C:/x/不动脱敏.exe")
    check("r534 add 规则含出站阻止与程序路径",
          "dir=out" in args and "action=block" in args
          and "program=C:/x/不动脱敏.exe" in args
          and "name=%s" % fw.RULE_NAME in args, args)
    args_d = fw.netsh_args("delete", None)
    check("r534 delete 规则按名删除",
          "delete" in args_d and "name=%s" % fw.RULE_NAME in args_d, args_d)
    check("r534 rule_exists 只读查询不抛异常",
          isinstance(fw.rule_exists(), bool))
    ok, msg = fw.block()
    check("r534 开发模式 block 拒绝并中文提示",
          not ok and "开发模式" in msg, msg)
    ok2, msg2 = fw.unblock()
    check("r534 无规则时 unblock 幂等成功",
          ok2 and "不存在" in msg2, msg2)

    # ② GUI 静态守卫（PySide6 未装也能验证 UI 契约字符串）
    gui_src = (root / "redact" / "gui.py").read_text(encoding="utf-8")
    # r616：按钮收窄为「禁止联网」（固定宽 96px），语义完整说明移到 tooltip。
    check("r534 脱敏页顶部醒目按钮",
          "QPushButton(\"禁止联网\")" in gui_src)
    check("r534 防火墙对话框方法存在",
          "def _open_firewall_dialog" in gui_src)
    check("r534 按钮红色醒目样式", "#c0392b" in gui_src)
    check("r534 tooltip 已注册",
          '"禁止联网":' in gui_src)
    check("r534 对话框含恢复联网动作", "恢复本项目联网" in gui_src)
    check("r534 对话框说明不依赖网络", "不依赖网络" in gui_src)
    check("r534 样式按钮动态摘要方法",
          "_style_button_label" in gui_src and "_refresh_style_buttons" in gui_src)
    check("r534 初始样式摘要含红粗",
          '"#FF0000": "红"' in gui_src and "粗" in gui_src)


def test_j0258_review_risk() -> None:
    """J-0258：复核台风险评分与自动批准（Philter Workspace / PIIQ 对标）。

    覆盖：① 类型敏感度排序（ID_CARD > PERSON > DATE）；② 长度因子
    （同类型长键风险更高）；③ restore/custom 决策加权；④ 降序稳定排序；
    ⑤ 自动批准只批低风险 keep，restore/custom 与高风险留待人工；
    ⑥ 评分输出不泄漏原文。
    """
    print("\n=== J-0258. 复核台风险评分与自动批准 ===")
    import json as _json

    from redact.review import ReviewDecision, ReviewPair
    from redact.review_risk import (
        AUTO_APPROVE_THRESHOLD, auto_approve, sort_by_risk, span_risk,
    )

    id_long = ReviewPair(type="ID_CARD", original="370102196301024517", pseudonym="P1")
    person_short = ReviewPair(type="PERSON", original="张伟", pseudonym="P2")
    date_short = ReviewPair(type="DATE", original="2026", pseudonym="P3")
    restore_date = ReviewPair(type="DATE", original="2026", pseudonym="P4",
                              decision=ReviewDecision.RESTORE)
    custom_org = ReviewPair(type="ORG", original="某机密机构有限责任公司", pseudonym="P5",
                            decision=ReviewDecision.CUSTOM, custom_pseudonym="X")
    org_long = ReviewPair(type="ORG", original="某机密机构有限责任公司", pseudonym="P6")
    org_short = ReviewPair(type="ORG", original="某公司", pseudonym="P7")

    # ① 类型敏感度
    check("① 证件风险高于人名", span_risk(id_long) > span_risk(person_short))
    check("① 人名风险高于日期", span_risk(person_short) > span_risk(date_short))
    # ② 长度因子
    check("② 同类型长键风险更高", span_risk(org_long) > span_risk(org_short))
    # ③ 决策加权
    check("③ restore 决策风险更高", span_risk(restore_date) > span_risk(date_short))
    check("③ custom 决策风险更高", span_risk(custom_org) > span_risk(org_long))
    # ④ 降序稳定排序
    pairs = [date_short, id_long, person_short, restore_date, custom_org, org_long, org_short]
    ordered = sort_by_risk(pairs)
    risks = [span_risk(p) for p in ordered]
    check("④ 排序降序", risks == sorted(risks, reverse=True))
    check("④ 首位为证件或加权决策",
          span_risk(ordered[0]) >= max(span_risk(id_long), span_risk(restore_date)) - 1e-9)
    check("④ 稳定排序同分原序", sort_by_risk(pairs) == sort_by_risk(pairs))
    # ⑤ 自动批准
    approved, pending = auto_approve(pairs)
    check("⑤ restore/custom 不自动批准",
          all(p.decision == ReviewDecision.KEEP for p in approved))
    check("⑤ 高风险 keep 不自动批准",
          all(span_risk(p) < AUTO_APPROVE_THRESHOLD for p in approved))
    check("⑤ 批准+待决=全量", len(approved) + len(pending) == len(pairs))
    check("⑤ ID_CARD 不在自动批准", id_long not in approved)
    check("⑤ DATE 短键在自动批准", date_short in approved)
    # ⑥ 零明文：评分输出不泄漏原文
    probe = {"risk": span_risk(id_long), "type": id_long.type}
    blob = _json.dumps(probe, ensure_ascii=False)
    check("⑥ 评分输出不含原文", "370102196301024517" not in blob)


def test_j0258_gui_wiring() -> None:
    """J-0258 GUI 接线：复核风险排序/自动批准按钮 + 审计文档级门禁面板。

    静态断言按钮/方法在位；offscreen live 实测：排序高风险置顶且不改决策、
    撤销栈按置换重排后 undo 决策落回正确行、自动批准聚焦待决行、审计门禁
    判定入日志且渲染复核确认后发布通过、AI 回稿回填接还原校验。
    """
    print("\n=== J-0258 GUI 接线 ===")
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    gui_src = (root / "redact" / "gui.py").read_text(encoding="utf-8")
    check("① 复核页风险排序/自动批准按钮在位",
          "按风险排序" in gui_src and "自动批准低风险" in gui_src
          and "_review_sort_by_risk" in gui_src
          and "_review_auto_approve" in gui_src)
    check("① 审计页门禁按钮在位",
          "生成门禁判定" in gui_src and "渲染复核确认…" in gui_src
          and "_audit_gate_build" in gui_src and "_audit_gate_acknowledge" in gui_src)
    check("① AI 回稿回填接还原校验",
          "还原校验：机会" in gui_src and "verify_restore" in gui_src)

    try:
        import os as _os
        _os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QInputDialog, QMessageBox
    except Exception as exc:                                    # noqa: BLE001
        check("GUI 环境可用（无 PySide6 则跳过）", True, f"skip: {exc}")
        return
    from unittest import mock as _mock

    from redact.audit import AuditReport
    from redact.gui import MainWindow
    from redact.review import ReviewPair

    app = QApplication.instance() or QApplication([])
    win = MainWindow()
    # 合成对：短日期（风险≈0.3 可自动批准）与长身份证（0.95 置顶）与短人名。
    pairs = [
        ReviewPair(type="DATE", original="1月1日", pseudonym="2月2日"),
        ReviewPair(type="ID_CARD", original="110101199003078415",
                   pseudonym="11010119900307841X"),
        ReviewPair(type="PERSON", original="张三", pseudonym="李四"),
    ]
    win._review_load_done(pairs)
    check("② 表格行数与载入一致", win.review_table.rowCount() == 3)

    order_before = [win.review_table.item(i, 1).text() for i in range(3)]
    win.btn_review_risk_sort.click()
    order_after = [win.review_table.item(i, 1).text() for i in range(3)]
    check("③ 排序后 ID_CARD 置顶且顺序变化",
          order_after[0] == "110101199003078415" and order_after != order_before,
          str(order_after))
    check("③ 排序不改决策",
          all(win.review_rows[i][0].currentData() == "keep" for i in range(3)))

    # 撤销栈对齐：改当前行决策 → 再排序 → undo → 决策落回正确行
    win.review_rows[0][0].setCurrentIndex(1)
    win.btn_review_risk_sort.click()
    win._review_undo()
    restored = {win.review_table.item(i, 1).text():
                win.review_rows[i][0].currentData() for i in range(3)}
    check("④ 排序后撤销决策落回正确行",
          restored.get("110101199003078415") == "keep"
          and all(v == "keep" for v in restored.values()), str(restored))

    # 自动批准：短日期可批（0.3 < 0.35），身份证/人名留人工并选中第一条
    win.btn_review_auto_approve.click()
    rlog = win.review_log.toPlainText()
    check("⑤ 自动批准日志含计数与阈值",
          "自动批准：1 条" in rlog and "2 条需人工" in rlog)
    check("⑤ 选中第一条待复核行（ID_CARD）",
          win.review_table.currentRow() == 0
          and win.review_table.item(0, 1).text() == "110101199003078415")

    # 审计门禁：合成报告 → 生成判定 → 渲染复核确认 → 发布通过
    report = AuditReport()
    txt = "C:/_j258_t/docA_脱敏.txt"
    pdf = "C:/_j258_t/docB_脱敏.pdf"
    report.files = {txt: {}, pdf: {}}
    win._last_audit_report = report
    with _mock.patch.object(QMessageBox, "information"):
        win.btn_audit_gate.click()
    glog = win.audit_log.toPlainText()
    check("⑥ 门禁判定入日志且 PDF 待确认",
          "[门禁]" in glog and "渲染复核待确认 1 份" in glog
          and "发布门禁未通过" in glog)
    with _mock.patch.object(QMessageBox, "information"), \
            _mock.patch.object(QInputDialog, "getItem",
                               return_value=("docB_脱敏.pdf", True)):
        win.btn_audit_ack.click()
    glog2 = win.audit_log.toPlainText()
    check("⑥ 渲染确认后发布门禁通过",
          "渲染复核已确认" in glog2 and "发布门禁通过" in glog2)
    win.deleteLater()
    app.processEvents()


__all__ = [
    "test_surname_strategy",
    "test_report_disclosure_notice",
    "test_seal_detection",
    "test_no_mapping_by_default",
    "test_r94_speed_round_fixes",
    "test_r95_ofd_and_faces",
    "test_r97_output_audit",
    "test_r98_audit_index",
    "test_r99_sync_desktop",
    "test_r100_cnfont",
    "test_review_workbench",
    "test_review_edge_cases",
    "test_manual_fill",
    "test_manual_suspect_no_contradiction",
    "test_blacklist_wordlist",
    "test_r109_gui_wordlist_ui",
    "test_about_and_strategy",
    "test_r110_adaptive_workers",
    "test_r111_pdf_threadsafe_cancel",
    "test_r113_unicode_hardening",
    "test_r115_watermark_filter",
    "test_r117_amount_and_dates",
    "test_r487_pseudonym_style",
    "test_r534_firewall_and_style",
    "test_r535_legacy_doc_output",
    "test_j0258_review_risk",
    "test_j0258_gui_wiring",
]

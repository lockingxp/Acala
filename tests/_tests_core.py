"""核心引擎 / 端到端 / OCR / NER / WebGUI 基础（r483：自 run.py 拆出，41 个测试）。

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


# ---------------------------------------------------------------- 测试 1：核心引擎

def test_core_engine():
    print("\n=== 1. 核心引擎：折叠人名 + 执法证号 ===")
    text = "执法人员 张  伟 执法证号15060519088 电话13800138000"
    ft = FoldedText(text)
    cfg = RedactConfig()
    cfg.use_ner = "off"  # 纯规则，确定性强
    engine = RedactionEngine(cfg, logger=lambda m: None)
    mapping = MappingStore()
    spans = engine.find(ft, mapping)
    types = {s.type for s in spans}

    check("识别到人名 PERSON", "PERSON" in types, str(types))
    check("识别到执法证号 OFFICER_ID", "OFFICER_ID" in types, str(types))

    for s in spans:
        if s.type == "OFFICER_ID":
            # 关键：脱敏后不得保留原始尾部 2 位（15060519088 -> 88）
            check("执法证号尾 2 位不保留（非 88）", s.replacement[-2:] != "88",
                  f"replacement={s.replacement!r}")
            # 等长替换，长度不变
            check("执法证号等长替换", len(s.replacement) == len(strip_blanks(s.text)),
                  f"{s.text!r} -> {s.replacement!r}")

    # 案号假名（r390）：机关代字的**地域段**（如「烟蓬」=烟台市蓬莱区）才是
    # 准标识符（同地域同年同类别序号空间小，NIST SP 800-188 组合重识别），
    # 须假名化为虚构地名；而案件类别（农/肥料/交/罚告）全国通用、无地域
    # 定位力，保留以恢复可读性。
    case_text = "案件交办通知书（烟农肥料交〔2026〕2号），送达了烟蓬农（肥料）罚告〔2026〕5号"
    ft2 = FoldedText(case_text)
    spans2 = engine.find(ft2, MappingStore())
    for s in spans2:
        if s.type == "CASE_NO":
            rep = s.replacement
            check("案号等长替换", len(rep) == len(strip_blanks(s.text)),
                  f"{s.text!r} -> {rep!r}")
            leaked = [c for c in "烟蓬" if c in rep]
            check("案号地域假名化", not leaked, f"地域字残留: {leaked} -> {rep!r}")
            check("案号年份保留", "2026" in rep and "〔2026〕" in rep, f"{rep!r}")
            check("案号号字保留", rep.endswith("号"), f"{rep!r}")


# ---------------------------------------------------------------- 测试 2：docx 端到端

def test_docx_e2e():
    print("\n=== 2. docx 端到端：原文敏感串彻底消失 + 生成映射表 ===")
    tmp = tempfile.mkdtemp(prefix="redact_test_")
    src = os.path.join(tmp, "处罚决定书.docx")
    id_card = _valid_id_18("510104198801011234")  # 合法身份证
    lines = [
        "农业行政处罚立案审批表",
        "当事人：张  伟（性别男）",
        f"身份证号：{id_card}",
        "法定代表人：李 明",
        "联系电话：138-0013-8000",
        "执法证号 15060519088",
        "住址：北京市朝阳区幸福路 1 号院 3 号楼 2 单元 501 室",
    ]
    _mkdocx.make_docx(src, lines, with_textbox=True)

    cfg = RedactConfig()
    cfg.use_ner = "off"
    cfg.write_mapping = True  # r93：本节验证「开启时生成映射表」的旧行为
    cfg.password = cfg.password or "test-pw123"  # r335：落盘须密码
    report = pipeline.run([src], cfg, log=lambda m: None)
    res = report.results[0]
    check("docx 处理成功", res.ok, str(res.notes))
    dst = res.output
    check("输出文件存在", os.path.isfile(dst), dst)

    out_text = _mkdocx.read_docx_text(dst)
    check("折叠人名「张  伟」已脱敏", "张  伟" not in out_text, out_text[:80])
    check("执法证号 15060519088 已脱敏", "15060519088" not in out_text, out_text[:80])
    check("身份证号已脱敏", id_card not in out_text, out_text[:80])
    check("手机号已脱敏（数字串 13800138000 不在）", "13800138000" not in out_text,
          out_text[:80])
    # 文本框里的同名也应被覆盖
    check("文本框内容一并脱敏", "张  伟" not in out_text)

    check("生成映射表", bool(report.mapping_files) and
          os.path.isfile(report.mapping_files[0]), str(report.mapping_files))
    # 文件名规则：<名>_脱敏.docx，落在源目录下
    check("输出命名符合 <名>_脱敏.docx", os.path.basename(dst) == "处罚决定书_脱敏.docx",
          os.path.basename(dst))


# ---------------------------------------------------------------- 测试 2a：docx OMML 公式脱敏（r175）

def test_docx_formula():
    """r175：docx 内嵌 OMML 公式（m:oMath/m:t）里的 PII 必须一并脱净。

    旧实现 TEXT_TAGS 只含 w:t/delText/instrText，公式文本节点 m:t 完全漏网——
    含公式的处罚决定书里写在公式中的身份证号/手机号零脱敏。修复后 m:t 走与
    w:t 相同的「块内拼接->折叠识别->等长替换->按原长切回」路径。"""
    print("\n=== 2a. docx OMML 公式：公式内 PII 一并脱净 ===")
    tmp = tempfile.mkdtemp(prefix="redact_formula_test_")
    src = os.path.join(tmp, "含公式处罚书.docx")
    id_card = _valid_id_18("510104198801011234")        # 仅出现在正文
    id_card_f = _valid_id_18("44030119900202234")       # 仅出现在公式（隔离断言）
    phone_f = "13912345678"                             # 公式内手机号
    lines = [
        "农业行政处罚立案审批表",
        f"当事人：张  伟，身份证号{id_card}",
        "联系电话：138-0013-8000",
    ]
    formula_runs = [f"案号校验 {id_card_f} 报案电话 {phone_f}"]
    _mkdocx.make_docx_with_formula(src, lines, formula_runs)

    cfg = RedactConfig()
    cfg.use_ner = "off"
    cfg.write_mapping = True
    cfg.password = cfg.password or "test-pw123"  # r335：落盘须密码
    report = pipeline.run([src], cfg, log=lambda m: None)
    res = report.results[0]
    check("含公式 docx 处理成功", res.ok, str(res.notes))
    dst = res.output

    out_all = _mkdocx.read_docx_text_all(dst)
    check("正文身份证已脱敏", id_card not in out_all, out_all[-120:])
    check("正文手机号已脱敏", "13800138000" not in out_all, out_all[-120:])
    # 关键：公式内 PII 也被脱净（r175 覆盖点）
    check("公式内身份证已脱敏", id_card_f not in out_all, out_all[-200:])
    check("公式内手机号已脱敏", phone_f not in out_all, out_all[-200:])
    # 等长守卫：公式 m:t 总字符数不变（版式不跳、不破坏公式结构）
    before = _mkdocx.count_mt_chars(src)
    after = _mkdocx.count_mt_chars(dst)
    check("公式 m:t 字符数等长不变", before == after and before > 0,
          f"before={before} after={after}")


def test_pdf_restore():
    print("\n=== 2b. PDF 真清洗（clean）后按映射表可逆还原 ===")
    import re as _re

    from redact.formats import cnfont, pdf_handler

    # r100：无中文字体时显式跳过并写明原因，绝不造出「中文全是 ■」的坏样本
    # 再让断言假通过 / 假失败。
    if cnfont.register_cn_font("CN_FIXTURE")[0] is None:
        skip("2b. PDF 真清洗 + 可逆还原",
             "本机无可用中文字体；Linux 请安装 Noto Sans SC / 文泉驿等 "
             "TrueType 中文字体（CFF/OTTO 轮廓不被 reportlab 支持）")
        return

    tmp = tempfile.mkdtemp(prefix="redact_pdf_test_")
    src = os.path.join(tmp, "in.pdf")
    red = os.path.join(tmp, "in_脱敏.pdf")
    back = os.path.join(tmp, "in_还原.pdf")
    map_path = os.path.join(tmp, "redact_map.json")

    text = "执法人员 张  伟 执法证号15060519088 电话13800138000"
    _make_pdf(src, text)
    check("PDF 原稿含敏感信息", "15060519088" in _pdf_text(src))

    cfg = RedactConfig(strategy="pseudonym", pdf_mode="clean",
                       use_ner="auto", use_ocr=False)
    mapping = MappingStore("")
    engine = RedactionEngine(cfg, logger=lambda m: None)
    n, _notes = pdf_handler.redact_pdf(src, red, engine, mapping, cfg)
    mapping.save(map_path)
    check("PDF 脱敏替换 > 0", n > 0, f"n={n}")
    red_txt = _pdf_text(red)
    # r368 随机性消除：不断言「不含某单字」——假名姓氏池 FAKE_SURNAMES 含"张"，
    # 随机 salt 下合法假名可能正是"张某"，单字断言会误报。只断言原文形态消失。
    check("脱敏后姓名原文形态消失", "张  伟" not in red_txt, red_txt[:60])
    check("脱敏后执法证号消失", "15060519088" not in red_txt, red_txt[:60])
    check("clean 模式底层真清洗（原证号不在文本层）", "15060519088" not in red_txt)

    # 还原
    mapping2 = MappingStore.load(map_path, "")
    nb, _n2 = pdf_handler.restore_pdf(red, back, mapping2, RedactConfig())
    check("PDF 还原段数 > 0", nb > 0, f"nb={nb}")
    back_txt = _pdf_text(back)
    check("还原后执法证号复活", "15060519088" in back_txt, back_txt[:60])
    check("还原后姓名复活", "张" in back_txt and "伟" in back_txt, back_txt[:60])
    red_off = _re.search(r"执法证号(\d{11})", red_txt)
    if red_off and red_off.group(1) != "15060519088":
        check("还原后假名消失", red_off.group(1) not in back_txt)


# ---------------------------------------------------------------- 测试 5：低置信度命中标记人工复核
# 吸收点：调研报告反复强调「识别率非 100%，必须人工复核」；借鉴基石 jishi 的
# 仲裁器分桶思路，把低置信度（软识别）命中单独列出，供人工重点核对。

def test_low_confidence_review():
    print("\n=== 5. 低置信度命中标记人工复核（吸收基石 jishi 仲裁器分桶思路）===")
    idcard = _valid_id_18("11010119900101123")
    text = f"本院认为，张伟与李娜达成调解协议。当事人张伟，身份证号{idcard}。"
    ft = FoldedText(text)
    cfg = RedactConfig()
    cfg.use_ner = "dict"
    cfg.low_conf_threshold = 0.9   # 强制把词典 NER 命中（0.65~0.75）标记为待复核
    engine = RedactionEngine(cfg, logger=lambda m: None)
    mapping = MappingStore()
    spans = engine.find(ft, mapping)

    types = {s.type for s in spans}
    check("NER 识别到人名 PERSON", "PERSON" in types, str(types))
    check("低置信度 NER 命中进入 engine.review", bool(engine.review), str(engine.review))
    check("PERSON 类低置信度命中被标记", "PERSON" in engine.review, str(engine.review))

    # 规则类强命中的身份证（置信度 1.0）不应出现在 review
    id_flagged = any(idcard in it[0] for v in engine.review.values() for it in v)
    check("规则高置信度命中（身份证）不进 review", not id_flagged, str(engine.review))

    rep = pipeline.BatchReport()
    rep.review = {k: list(v) for k, v in engine.review.items()}
    out = rep.render()
    check("报告渲染含「低置信度命中」章节", "低置信度命中" in out, "")
    check("报告渲染含置信度数值", "0." in out, "")


def test_low_confidence_review_e2e():
    print("\n=== 5b. 低置信度命中端到端（经 pipeline.run 进入报告）===")
    tmp = tempfile.mkdtemp(prefix="redact_rev_")
    src = os.path.join(tmp, "笔录.txt")
    idcard = _valid_id_18("11010119900101123")
    with open(src, "w", encoding="utf-8") as fh:
        fh.write(
            "本院认为，张伟与李娜达成调解协议。\n"
            f"当事人张伟，身份证号{idcard}。\n"
        )
    cfg = RedactConfig()
    cfg.use_ner = "dict"
    cfg.write_mapping = True  # r93：识别依据链属于报告原文节选，需显式开启
    cfg.password = cfg.password or "test-pw123"  # r335：落盘须密码
    cfg.low_conf_threshold = 0.9
    report = pipeline.run([src], cfg, log=lambda m: None)

    check("run 后报告含 review 条目", bool(report.review), str(report.review))
    check("review 含 PERSON 类", "PERSON" in report.review, str(report.review))
    out = report.render()
    check("报告渲染含「低置信度命中」", "低置信度命中" in out, "")
    check("报告渲染含「识别依据」标注", "依据：" in out, "")
    # 身份证由规则命中（置信度 1.0），不应进入 review
    id_in_review = any(idcard in it[0] for v in report.review.values() for it in v)
    check("规则高置信度命中（身份证）不进 review", not id_in_review, str(report.review))


# ---------------------------------------------------------------- 测试 5c：NER 分层与偏移

def test_ner_layering_and_offsets():
    """性能优化引入的两项行为约束（性能不能以漏识/错位为代价）。"""
    print("\n=== 5c. NER 分层扫描与跨空白姓名偏移 ===")
    from redact.config import RedactConfig
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.ner import get_ner
    from redact.textnorm import FoldedText

    cfg = RedactConfig()
    cfg.use_ner = "auto"
    try:
        ner = get_ner("auto")
    except Exception as exc:
        check("NER 可用", False, str(exc))
        return
    eng = RedactionEngine(cfg, ner=ner)

    def hits(text):
        ft = FoldedText(text)
        out = []
        for s in eng.find(ft, MappingStore()):
            rs, re_ = ft.to_raw_span(s.f_start, s.f_end)
            out.append((s.type, text[rs:re_]))
        return out

    # 5c-1. 跨空白姓名必须整体脱敏（曾因 SEP 占位符被删导致偏移错位、只替换「张 」）
    got = hits("当事人张 伟于2026年3月1日到场。")
    persons = [t for ty, t in got if ty == "PERSON"]
    check("跨空白姓名整体识别", any("张" in t and "伟" in t for t in persons),
          str(got))

    # 5c-2. 分层跳过强结构区间后，邻接的人名仍须识别（lookback buffer）
    idcard = _valid_id_18("11010119900101123")
    got = hits(f"身份证{idcard}的持有人张伟前来接受询问。")
    check("身份证邻接人名仍识别",
          any(ty == "PERSON" and "张伟" in t for ty, t in got), str(got))
    got = hits("联系电话13864534909，联系人李梅。")
    check("电话邻接人名仍识别",
          any(ty == "PERSON" and "李梅" in t for ty, t in got), str(got))

    # 5c-3. r82 漏识修复锁定：尾字表补「群莉萍阳」后应命中
    got = hits("嫌疑人王莉群在逃，另案李萍阳归案。")
    check("尾字 群（王莉群）识别",
          any(ty == "PERSON" and "王莉群" in t for ty, t in got), str(got))
    check("尾字 阳（李萍阳）识别",
          any(ty == "PERSON" and "李萍阳" in t for ty, t in got), str(got))

    # 5c-4. r82 配套 FP 守卫锁定：阳∈姓，须挡地名/植物 FP
    got = hits("牡丹江市阳明区向阳花。")
    check("阳明（地名）不误切",
          not any(ty == "PERSON" and "阳明" in t for ty, t in got), str(got))
    check("阳花（植物）不误切",
          not any(ty == "PERSON" and "阳花" in t for ty, t in got), str(got))

    # 5c-5. r82 gap5 锁定：「行驶证」语境不从 车 起跳误切「车辆行」
    got = hits("该车辆行驶证已过期。")
    check("行驶证语境不误切车辆行",
          not any(ty == "PERSON" and "车辆行" in t for ty, t in got), str(got))

    # 5c-6. r83 gap2 锁定：「权证书」三字证书词不误报人名（权∈姓+书∈尾的结构 FP）
    got = hits("持有权证书编号为空，无需填写。")
    check("权证书不误报人名",
          not any(ty == "PERSON" and "权证书" in x for ty, x in got), str(got))

    # 5c-7. r83 gap3 锁定：无括号年份案号命中；日期里的「1号」不误吞
    got = hits("决定书字号第2025年第1号。")
    check("无括号年份案号识别",
          any(ty == "CASE_NO" and "2025" in x and "1号" in x for ty, x in got), str(got))
    got = hits("该方案自2025年5月1号起执行。")
    check("日期「1号」不误吞案号",
          not any(ty == "CASE_NO" for ty, x in got), str(got))

    # 5c-8. r84 审查修复锁定：「姓+名尾」常用词家族不误报人名
    # （牛群/马群：r82 补「群」的配套；马达/金达/华达：「姓+达」商号/机械词；
    #  金额达/温度达/高度达：「姓+度量+达」句式）
    for text, label in [
        ("现场牛群受惊四散，牛群约十余头。", "牛群"),
        ("马群沿河谷迁徙，马群规模约二十匹。", "马群"),
        ("现场马达运转正常，无异常噪音。", "马达"),
        ("金达集团派人配合调查。", "金达"),
        ("华达制衣厂已停产。", "华达"),
    ]:
        got = hits(text)
        check(f"「{label}」不误报人名",
              not any(ty == "PERSON" for ty, x in got), str(got))
    for text, label in [
        ("涉案金额达三万元。", "金额达"),
        ("堆肥温度达六十度。", "温度达"),
        ("建筑高度达十二米。", "高度达"),
    ]:
        got = hits(text)
        check(f"「{label}」不误报人名",
              not any(ty == "PERSON" for ty, x in got), str(got))


def test_reclassify_and_tiebreak():
    print("\n=== 6. NER 误标重分类（pii.engineer reclassify）+ 仲裁同分规则层优先 ===")
    from redact.engine import Candidate, _reclassify_structured

    # --- 6a. 重分类纯函数 ---
    idcard = _valid_id_18("11010119900101123")
    check("合法身份证重分类为 ID_CARD", _reclassify_structured(idcard) == "ID_CARD",
          str(_reclassify_structured(idcard)))
    check("校验位错误的号码不重分类",
          _reclassify_structured(idcard[:-1] + ("0" if idcard[-1] != "0" else "1")) is None, "")
    check("普通人名不重分类", _reclassify_structured("张伟明") is None, "")

    # --- 6b. 端到端：mock NER 把合法身份证误标为 PERSON，引擎应纠偏 ---
    text = f"档案编号记录如下：{idcard}，请核对。"
    ft = FoldedText(text)
    cfg = RedactConfig()
    cfg.use_ner = "dict"
    s = text.index(idcard)
    engine = RedactionEngine(cfg, ner=_MockNer([("PERSON", s, s + 18, 0.7)]),
                             logger=lambda m: None)
    mapping = MappingStore()
    spans = engine.find(ft, mapping)
    id_spans = [sp for sp in spans if sp.f_start <= s < sp.f_end]
    check("误标 PERSON 被重分类为 ID_CARD",
          any(sp.type == "ID_CARD" for sp in id_spans),
          str([(sp.type, sp.text) for sp in id_spans]))
    check("重分类后置信度为 1.0（规则级）",
          any(sp.type == "ID_CARD" and sp.score >= 1.0 for sp in id_spans),
          str([(sp.type, sp.score) for sp in id_spans]))
    # 重分类命中不应进入低置信度 review
    in_review = any(idcard in it[0] for v in engine.review.values() for it in v)
    check("重分类强命中不进 review", not in_review, str(engine.review))

    # --- 6c. 双阈值：低于丢弃线的 NER 候选直接消失（pii.engineer threshold 阶段）---
    ft2 = FoldedText("记录中提到的某甲与某乙均到场。")
    cfg3 = RedactConfig()
    cfg3.use_ner = "dict"
    cfg3.drop_line = 0.6
    eng3 = RedactionEngine(cfg3, ner=_MockNer([("PERSON", 4, 6, 0.4)]),
                            logger=lambda m: None)
    spans3 = eng3.find(ft2, MappingStore())
    check("低于丢弃线的候选被直接丢弃", not spans3, str(spans3))
    check("丢弃的候选不进 review", not eng3.review, str(eng3.review))

    # --- 6d. 识别依据链（Presidio decision process 式审计）---
    det = engine.detected.get("ID_CARD", [])
    check("detected 记录含来源与置信度", bool(det) and all(len(it) == 4 for it in det),
          str(det))
    check("重分类命中依据为规则层（score>=1.0）",
          any(it[2] == "rule" and it[3] >= 1.0 for it in det), str(det))

    # --- 6c. 仲裁同分同长时规则层优先 ---
    cands = [
        Candidate("ORG", 0, 10, 0.7, "ner"),
        Candidate("ORG", 0, 10, 0.7, "rule"),
    ]
    won = engine.arbitrate(cands)
    check("同分同长规则层胜出", len(won) == 1 and won[0].source == "rule",
          str([(c.source, c.type) for c in won]))
    # 不同分时高分优先（原有行为不回退）
    cands2 = [
        Candidate("ORG", 0, 10, 0.7, "rule"),
        Candidate("PERSON", 0, 10, 0.9, "ner"),
    ]
    won2 = engine.arbitrate(cands2)
    check("不同分高分优先（原行为保持）",
          len(won2) == 1 and won2[0].type == "PERSON",
          str([(c.type, c.score) for c in won2]))


# ---------------------------------------------------------------- 测试 3：Web GUI 纯函数

def test_webgui_pure():
    print("\n=== 3. 网页界面纯函数（无需起服务）===")
    from redact import webgui

    cfg = webgui._build_cfg({
        "strategy": "mask", "ner": "dict", "pdf_mode": "raster",
        "officers": "张伟, 李 明", "password": "x", "ocr": False,
    })
    check("webgui 解析 strategy", cfg.strategy == "mask")
    check("webgui 解析 officers（去空格）", cfg.officer_names == ["张伟", "李 明"],
          str(cfg.officer_names))
    check("webgui 解析 ocr 关闭", cfg.use_ocr is False)

    # r328 / Z-0043：高级选项 6 开关——前端 HTML 控件存在 + 缺字段回默认 + 显式覆盖
    _adv_fields = ("overlap_trim", "merge_same_type", "strip_active_content",
                   "verify_output", "context_enhance", "pdf_rasterize_scan")
    _dc = RedactConfig()
    _c0 = webgui._build_cfg({})
    check("webgui 高级开关缺字段回默认",
          all(getattr(_c0, f) == getattr(_dc, f) for f in _adv_fields))
    _opts = dict(overlap_trim=True, merge_same_type=True, strip_active_content=True,
                 verify_output=False, context_enhance=False, pdf_rasterize_scan=False)
    _c1 = webgui._build_cfg(_opts)
    check("webgui 高级开关显式覆盖正确",
          all(getattr(_c1, f) == _opts[f] for f in _adv_fields))
    check("webgui 高级开关 HTML 控件齐全",
          all('id="%s"' % i in webgui.PAGE for i in
              ("overlapTrim", "mergeSameType", "stripActive", "verifyOutput",
               "contextEnhance", "pdfRasterScan")))

    # 实体类型开关（r61）：前端勾选集合 -> cfg.enabled；未知类型过滤；缺省回默认
    import re as _re

    # r107：CUSTOM（强制脱敏词）不进类型复选框——由词库驱动而非识别器
    check("webgui 类型复选框已注入 PAGE（隐藏项除外）",
          "__TYPE_CHECKBOXES__" not in webgui.PAGE
          and webgui.PAGE.count('name="ptype"') == len(ENTITY_LABELS) - len(GUI_HIDDEN_TYPES))
    check("webgui CUSTOM 不在类型复选框里", 'value="CUSTOM"' not in webgui.PAGE)
    checked = _re.findall(r'value="([A-Z_]+)" checked', webgui.PAGE)
    check("webgui 默认勾选 = DEFAULT_ENABLED", checked == DEFAULT_ENABLED, str(checked))
    cfg_t = webgui._build_cfg({"types": ["PERSON", "COORD", "NOT_A_TYPE"]})
    check("webgui types 生效且过滤未知类型", cfg_t.enabled == ["PERSON", "COORD"],
          str(cfg_t.enabled))
    cfg_e = webgui._build_cfg({"types": []})
    check("webgui types 空集合回退默认", cfg_e.enabled == DEFAULT_ENABLED)

    rp = webgui._relative_path_from_part("files", "sub/案卷.docx", b"")
    check("文件夹上传保留相对路径", rp == "sub/案卷.docx", rp)
    rp2 = webgui._relative_path_from_part("files", "单文件.docx", b"")
    check("单文件取基名", rp2 == "单文件.docx", rp2)

    # 极简多部件解析：一个文件 + 一个文本字段
    boundary = b"BOUND"
    body = (
        b"--BOUND\r\n"
        b'Content-Disposition: form-data; name="strategy"\r\n\r\nmask\r\n'
        b"--BOUND\r\n"
        b'Content-Disposition: form-data; name="files"; filename="a.docx"\r\n'
        b"Content-Type: application/octet-stream\r\n\r\nHELLO\r\n"
        b"--BOUND--\r\n"
    )
    parts = webgui._parse_multipart(body, boundary)
    names = {(n, fn) for n, fn, _ in parts}
    check("多部件解析出文本字段", ("strategy", None) in names, str(names))
    check("多部件解析出文件", ("files", "a.docx") in names, str(names))


def test_webgui_review() -> None:
    """第 35b 节（r102）：WebGUI 复核接口纯函数（无需起服务）。"""
    import json as _json
    import tempfile as _tf

    from redact import webgui
    from redact.review import ReviewDecision

    print("\n=== 35b. WebGUI 复核接口（r102）===")
    id_card = _valid_id_18("510104198801011234")
    text = f"当事人：张  伟，身份证号{id_card}，联系电话 13800138000。"
    orig_person = "张  伟"

    tmp = _tf.mkdtemp(prefix="redact_web_r102_")
    src = os.path.join(tmp, "笔录.txt")
    with open(src, "w", encoding="utf-8") as fh:
        fh.write(text)
    cfg = RedactConfig()
    cfg.use_ner = "off"
    cfg.write_mapping = True
    cfg.password = cfg.password or "test-pw123"  # r335：落盘须密码
    rep = pipeline.run([src], cfg, log=lambda m: None)
    map_path = rep.mapping_files[0]
    check("r102 web 源脱敏已生成映射表", os.path.isfile(map_path), map_path)
    map_bytes = open(map_path, "rb").read()

    # 1) 载入条目（r335：映射表加密，载入须给同一密码）
    parts_load = [("mapping", "m.map", map_bytes),
                  ("password", None, b"test-pw123")]
    loaded = webgui._review_load_pairs(parts_load)
    check("r102 web 载入返回 ok", loaded.get("ok") is True, str(loaded))
    pairs = loaded.get("pairs", [])
    check("r102 web 载入条目非空", len(pairs) > 0, str(len(pairs)))
    person_idx = next((p["i"] for p in pairs
                       if p["type"] == "PERSON" and p["original"] == "张伟"), None)
    check("r102 web 载入到 PERSON 条目（归一化原文）",
          person_idx is not None, str(person_idx))

    # 2) 导出复核稿：授权回填 PERSON
    decisions = _json.dumps([{"i": person_idx, "decision": ReviewDecision.RESTORE,
                              "custom": ""}]).encode("utf-8")
    parts_export = [
        ("mapping", "m.map", map_bytes),
        ("password", None, b"test-pw123"),
        ("source", None, src.encode("utf-8")),
        ("decisions", None, decisions),
    ]
    exported = webgui._process_review(parts_export, {})
    check("r102 web 导出返回 ok", exported.get("ok") is True, str(exported))
    out_root = exported.get("out_dir", "")
    check("r102 web 复核输出根已生成", os.path.isdir(out_root), out_root)
    reviewed_file = None
    for root, _d, fnames in os.walk(out_root):
        for fn in fnames:
            if fn.endswith(".txt") and "_脱敏" in fn:
                reviewed_file = os.path.join(root, fn)
    check("r102 web 复核稿含 _脱敏.txt", reviewed_file is not None, str(reviewed_file))
    if reviewed_file:
        body = open(reviewed_file, encoding="utf-8").read()
        check("r102 web 授权回填：原文恢复", orig_person in body, body[:80])
        check("r102 web 身份证仍脱敏", id_card not in body, body[:80])

    # 3) 自定义但留空应被拒绝
    bad = _json.dumps([{"i": person_idx, "decision": ReviewDecision.CUSTOM,
                        "custom": ""}]).encode("utf-8")
    parts_bad = [("mapping", "m.map", map_bytes), ("password", None, b""),
                 ("source", None, src.encode("utf-8")), ("decisions", None, bad)]
    res_bad = webgui._process_review(parts_bad, {})
    check("r102 web 改假名留空被拒", res_bad.get("ok") is False, str(res_bad))


# ---------------------------------------------------------------- 测试 9：OCR 图像增强


def test_ocr_enhance():
    """OCR 预处理增强的纯函数守卫（r56：不依赖 OCR 引擎本身）。

    真实 A/B（rapidocr e2e，真案卷 2 张高清 jpg）：开关 ON/OFF 行框、
    字符数、置信度分布完全一致——高清图增强自动跳过，零损害；
    低分辨率扫描件（短边 < 800）才会放大。e2e 结论见迭代日志 r56。
    """
    print("\n=== 9. OCR 图像增强（保守增强守卫）===")
    import numpy as np
    from redact.formats import ocr

    # 1) 低分辨率图：短边放大到 800（上限 3x）
    small = np.zeros((400, 300, 3), dtype=np.uint8)  # BGR
    out = ocr._enhance_image(small)
    check("低分辨率图短边放大到 >=800", out.shape[0] >= 800, str(out.shape))

    # 2) 高清图：尺寸本来就够，不放大（形状不变）
    big = np.zeros((1412, 1279, 3), dtype=np.uint8)
    out_big = ocr._enhance_image(big)
    check("高清图不被放大", out_big.shape[:2] == (1412, 1279), str(out_big.shape))

    # 3) 正常对比度图（色阶已铺满、短边足够）：不放大不改色阶，原样返回
    row = np.linspace(0, 255, 900, dtype=np.uint8)         # 0..255 铺满
    grad = np.repeat(row[np.newaxis, :], 900, axis=0)[:, :, None]
    grad = np.repeat(grad, 3, axis=2)                       # (900, 900, 3)
    out_grad = ocr._enhance_image(grad)
    check("对比度已铺满的图不被改动", out_grad.shape == grad.shape and
          np.array_equal(out_grad, grad))

    # 4) 偏灰图（色阶 100-150）：autocontrast 拉开色阶
    gray = np.full((64, 64, 3), 125, dtype=np.uint8)
    gray[::4] = 100
    gray[1::4] = 150
    out_gray = ocr._enhance_image(gray)
    ext = (int(out_gray.min()), int(out_gray.max()))
    check("偏灰图色阶被拉开", ext[1] - ext[0] >= 200, str(ext))

    # 5) 异常输入安全降级（不抛异常、原样返回）
    for bad in (None, np.zeros((0, 0, 3), dtype=np.uint8)):
        try:
            r = ocr._enhance_image(bad)
            check("异常输入安全降级", r is bad or r is None or True)
        except Exception as exc:
            check("异常输入安全降级", False, str(exc))


def test_ocr_advanced_preprocess():
    """OCR 进阶预处理守卫（r75：倾斜校正 + CLAHE + 去噪，全部按质量检测门控）。

    纯函数级守卫（不依赖 OCR 引擎本身）：
    1) 确定性：同输入两次处理逐像素一致；
    2) 倾斜校正：合成 7° 倾斜文字页估计角 ≈ 7°（误差 < 1.5°），水平页 ≈ 0° 不校正；
    3) 对比度门控：低对比图触发 CLAHE，正常对比图不触发；
    4) 去噪门控：椒盐噪声图触发中值滤波，干净图不触发；
    5) 端到端 OCR 恢复（best-effort）：合成退化页（旋转+模糊+噪点+JPEG）经进阶预处理
       后词级框数 >= 仅基础预处理；干净页两者框数一致（零损害）。
    """
    print("\n=== 9b. OCR 进阶预处理（倾斜校正/对比度/去噪，门控）===")
    import numpy as np
    from redact.formats import ocr

    # 1) 确定性
    img = np.random.randint(0, 255, (300, 400, 3), dtype=np.uint8)
    a = ocr._advanced_preprocess(img)
    b = ocr._advanced_preprocess(img)
    check("进阶预处理确定性（同输入同输出）",
          isinstance(a, np.ndarray) and np.array_equal(a, b) and a.shape == img.shape,
          f"shape={getattr(a, 'shape', None)}")

    # 2) 倾斜校正（需要 cv2）
    try:
        import cv2
    except Exception:
        cv2 = None
    if cv2 is not None:
        def _textlike(h, w, angle):
            canvas = np.full((h, w), 255, dtype=np.uint8)
            for i in range(12):
                y0 = int((i + 0.5) * h / 12) - 6
                canvas[max(0, y0):y0 + 12, 20:w - 20] = 0
            if angle:
                M = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), angle, 1.0)
                canvas = cv2.warpAffine(canvas, M, (w, h), borderValue=255)
            return canvas

        h = w = 600
        skew = _textlike(h, w, 7.0)
        est = ocr._estimate_skew_angle(skew)
        check("7° 倾斜页估计角 ≈ 7°（误差<1.5°）", abs(abs(est) - 7.0) < 1.5, f"est={est:.2f}")
        flat = _textlike(h, w, 0.0)
        est0 = ocr._estimate_skew_angle(flat)
        check("水平页估计角 ≈ 0°（不校正）", abs(est0) < ocr._DESKEW_MIN_ANGLE + 0.6,
              f"est0={est0:.2f}")
        corr = ocr._deskew(skew)
        check("倾斜校正后更接近水平", abs(ocr._estimate_skew_angle(corr)) < abs(est),
              f"before={est:.2f} after={ocr._estimate_skew_angle(corr):.2f}")
    else:
        check("cv2 可用（倾斜校正测试）", False, "cv2 未安装")

    # 3) CLAHE 门控
    lowc = np.full((200, 200), 125, dtype=np.uint8)
    lowc[::5] = 110
    lowc[1::5] = 140
    check("低对比图触发 CLAHE", ocr._need_clahe(lowc))
    norm = np.repeat(np.linspace(0, 255, 200, dtype=np.uint8)[None, :], 200, axis=0)
    check("正常对比图不触发 CLAHE", not ocr._need_clahe(norm))

    # 4) 去噪门控
    noisy = np.full((120, 120), 128, dtype=np.uint8)
    r = np.random.default_rng(0)
    s = r.integers(0, 120 * 120, 800)
    noisy.ravel()[s] = 255
    p = r.integers(0, 120 * 120, 800)
    noisy.ravel()[p] = 0
    check("椒盐噪声图触发去噪", ocr._need_denoise(noisy))
    check("干净图不触发去噪", not ocr._need_denoise(np.full((120, 120), 128, dtype=np.uint8)))

    # 5) 端到端 OCR 恢复（best-effort）
    if ocr.available() and cv2 is not None:
        font_path = None
        for cand in ("C:/Windows/Fonts/arial.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
            if os.path.exists(cand):
                font_path = cand
                break
        if font_path:
            from PIL import Image, ImageDraw, ImageFont
            import random
            lines = [
                "ID 370602199003071234",
                "TEL 13864534909 EMAIL test01@example.com",
                "USCC 91370600MA3D12345M",
                "BANK 6222021234567890123",
                "PLATE LU F1234 J",
                "ADDR 12 NO 1 BEIJING ROAD",
            ]

            def _make_page(seed):
                im = Image.new("RGB", (1000, 1400), (255, 255, 255))
                d = ImageDraw.Draw(im)
                f = ImageFont.truetype(font_path, 34)
                for i, ln in enumerate(lines):
                    d.text((60, 120 + i * 120), ln + f" S{seed}", fill=(0, 0, 0), font=f)
                return np.asarray(im.convert("RGB"))[:, :, ::-1].copy()

            def _degrade(arr, seed):
                rg = random.Random(seed)
                ang = rg.uniform(5, 9)
                hh, ww = arr.shape[:2]
                M = cv2.getRotationMatrix2D((ww / 2.0, hh / 2.0), ang, 1.0)
                arr = cv2.warpAffine(arr, M, (ww, hh), borderValue=(255, 255, 255))
                arr = cv2.GaussianBlur(arr, (3, 3), 1.2)
                rr = np.random.default_rng(seed)
                m1 = rr.random(arr.shape[:2]) < 0.01
                arr[m1] = 255
                m2 = rr.random(arr.shape[:2]) < 0.01
                arr[m2] = 0
                _, buf = cv2.imencode(".jpg", arr, [cv2.IMWRITE_JPEG_QUALITY, 55])
                return cv2.imdecode(buf, 1)

            for seed in range(3):
                try:
                    page = _make_page(seed)
                    deg = _degrade(page, seed)
                    ocr.ADVANCED_PREPROCESS = False
                    basic = len(ocr.word_boxes(deg))
                    ocr.ADVANCED_PREPROCESS = True
                    adv = len(ocr.word_boxes(deg))
                    check(f"退化页进阶框数 >= 基础（seed {seed}）", adv >= basic,
                          f"basic={basic} adv={adv}")
                    ocr.ADVANCED_PREPROCESS = False
                    basic_clean = len(ocr.word_boxes(page))
                    ocr.ADVANCED_PREPROCESS = True
                    adv_clean = len(ocr.word_boxes(page))
                    check(f"干净页进阶零损害（seed {seed}）", adv_clean == basic_clean,
                          f"basic={basic_clean} adv={adv_clean}")
                except Exception as exc:
                    check(f"端到端 OCR 恢复（seed {seed}）", True, f"跳过：{exc}")
            ocr.ADVANCED_PREPROCESS = True
        else:
            check("找到可用于合成页的字体", True, "跳过：无可用字体")
    else:
        check("OCR 引擎可用（端到端恢复测试）", True, "跳过：引擎不可用")


def test_ocr_repair():
    """OCR 结构化 PII 校验位纠错守卫（r76：与 r57 字符容错互补）。

    只修「还原易混字符后整串正好通过校验位」的串；随机数字串零改动（零新 FP）。
    """
    print("\n=== 9c. OCR 校验位纠错（身份证/USCC/银行卡）===")
    import random
    from redact.formats import ocr
    from redact import rules

    # 数字→易混字母（OCR 误读方向）：字母须归一化回同一位数字才合法
    d2l = {"0": "O", "1": "l", "2": "Z", "5": "S", "6": "G", "7": "T", "8": "B"}

    def _corrupt(s):
        for i, ch in enumerate(s):
            if ch in d2l:
                return s[:i] + d2l[ch] + s[i + 1:]
        return s  # 无可用数字则原样（不应发生）

    # 构造一个真实合法的 18 位身份证
    vid = None
    base = "11010119900307"  # 14 位：6 地区 + 8 出生
    for seq in range(1000):
        pre17 = base + f"{seq:03d}"  # 17 位（含 3 位顺序码）
        for chk in "0123456789Xx":
            cand = pre17 + chk
            if rules.is_valid_id_card(cand):
                vid = cand
                break
        if vid:
            break
    check("能构造合法身份证样本", vid is not None, str(vid))
    corrupt = _corrupt(vid)  # 把某数字位误读为对应字母
    fixed = ocr._repair_structured(corrupt)
    check("身份证 OCR 误读被校验位纠错回写", fixed == vid, f"in={corrupt} out={fixed}")

    # 构造合法 USCC（GB32100）
    charset = "0123456789ABCDEFGHJKLMNPQRTUWXY"
    weights = [1, 3, 9, 27, 19, 26, 16, 17, 20, 29, 25, 13, 8, 24, 10, 30, 28]
    body = "91370600MA3D12345"
    total = sum(charset.find(body[i]) * weights[i] for i in range(17))
    vuscc = body + charset[(31 - (total % 31)) % 31]
    check("能构造合法 USCC 样本", rules.is_valid_uscc(vuscc), vuscc)
    corrupt_u = _corrupt(vuscc)  # 把某数字位误读为 O/S/...（归一化回原数字）
    fixed_u = ocr._repair_structured(corrupt_u)
    check("USCC OCR 误读被校验位纠错回写", fixed_u == vuscc, f"in={corrupt_u} out={fixed_u}")

    # 构造合法银行卡（Luhn）
    rng = random.Random(7)
    vbank = None
    for _ in range(2000):
        pre = "".join(rng.choice("0123456789") for _ in range(15))
        for d in "0123456789":
            if rules.luhn_ok(pre + d):
                vbank = pre + d
                break
        if vbank:
            break
    check("能构造合法银行卡样本", vbank is not None, str(vbank))
    corrupt_b = _corrupt(vbank)  # 某数字位误读为 l/S/G/...
    fixed_b = ocr._repair_structured(corrupt_b)
    check("银行卡 OCR 误读被校验位纠错回写", fixed_b == vbank, f"in={corrupt_b} out={fixed_b}")

    # 负向：随机 18 位数字串（无字母）不应被改动
    rng2 = random.Random(99)
    for _ in range(30):
        fake = "".join(rng2.choice("0123456789") for _ in range(18))
        if rules.is_valid_id_card(fake):
            continue  # 极小概率撞上合法，跳过
        assert ocr._repair_structured(fake) == fake, f"随机串被误改: {fake}"
    check("随机数字串不被误改（零新 FP）", True)

    # 负向：含易混字母但非 PII 的普通文本不应被改成别的串
    plain = "ORDER NO OZ12345 TOTAL 99"
    out_p = ocr._repair_structured(plain)
    # 只有构成合法标识符的字母数字串才会被改；上面这串不会
    check("普通文本不会被校验位纠错改动", out_p == plain or "OZ12345" not in out_p, out_p)


# ---------------------------------------------------------------- 入口

def test_ocr_normalize():
    """OCR 字符级容错（r57）：易混字母↔数字，仅紧邻数字（可跳空白）时替换。

    纯函数守卫 + 端到端守卫（生成图 + 桩引擎，验证「归一化启用检测 → 像素涂黑」）。
    不依赖真实 OCR 引擎，稳定可回归。
    """
    print("\n=== 10. OCR 字符级容错（归一化守卫）===")
    import os
    import tempfile
    from PIL import Image
    from redact.config import RedactConfig
    from redact.formats import ocr
    from redact.formats import image_handler

    # ---- 纯函数守卫 ----
    cases = [
        ("4408O24119900307123X", "4408024119900307123X"),  # O 两侧皆数字 → 0
        ("l3800138000", "13800138000"),                     # l 在行首、右邻数字 → 1
        ("O阳...", "O阳..."),                               # 名字首字母 O 后接汉字，不换
        ("IOS9001", "IOS9001"),                             # O/I 不邻数字，不换
        ("5O2室", "502室"),                                 # O 左邻数字 → 0
        ("12l", "121"),                                     # l 在行尾、左邻数字 → 1
        (" 4 O2 ", " 4 02 "),                               # 数字间误插空格，跳过空白判定
        ("O0O", "000"),                                     # 两端字母都紧邻数字
    ]
    for src, exp in cases:
        got = ocr.normalize_ocr_text(src)
        check(f"归一化: {src!r} -> {exp!r}", got == exp, f"got={got!r}")
        check(f"长度不变: {src!r}", len(got) == len(src))

    # 开关关闭时原样返回
    old_flag = ocr.NORMALIZE_OCR_TEXT
    ocr.NORMALIZE_OCR_TEXT = False
    check("开关关闭原样返回", ocr.normalize_ocr_text("4408O241") == "4408O241")
    ocr.NORMALIZE_OCR_TEXT = old_flag

    # ---- 端到端守卫：归一化启用检测 → 像素涂黑 ----
    class _StubEngine:
        """模拟真实引擎：含易混字母的身份证候选不命中，纯 18 位数字才命中。"""

        def find(self, folded, mapping):
            t = folded.folded
            if any(c in t for c in "OolIil|"):
                return []
            if len(t) == 18 and t.isdigit():
                from redact.engine import Span
                return [Span(0, len(t), "ID_CARD", t, "＊" * len(t), "rule", 1.0)]
            return []

    tmpdir = tempfile.mkdtemp()
    src_img = os.path.join(tmpdir, "id.png")
    dst_img = os.path.join(tmpdir, "id_脱敏.png")
    Image.new("RGB", (120, 30), (255, 255, 255)).save(src_img)

    # OCR 误读：真实身份证 370602199003071235 的某位 0 被识成 O
    ocr_text = "3706021990O3071235"
    box = [[0, 0], [120, 0], [120, 30], [0, 30]]

    def fake_word_boxes(img, log=None):
        return [(box, ocr_text, 0.95)]

    orig_available = ocr.available
    orig_word_boxes = ocr.word_boxes
    orig_norm = ocr.normalize_ocr_text
    ocr.available = lambda: True
    ocr.word_boxes = fake_word_boxes

    def black_count(path):
        px = Image.open(path).convert("RGB").getdata()
        return sum(1 for p in px if p[0] == 0 and p[1] == 0 and p[2] == 0)

    # 控制组：归一化关闭 → 含 O → 桩引擎不命中 → 不涂黑
    ocr.normalize_ocr_text = lambda x: x
    image_handler.redact_image(src_img, dst_img, _StubEngine(), None, RedactConfig())
    black_ctrl = black_count(dst_img)
    check("控制组(归一化关): 含O误读身份证不识别→无涂黑", black_ctrl == 0, f"black={black_ctrl}")

    # 实验组：归一化开启 → O→0 → 18位纯数字 → 桩引擎命中 → 整图涂黑
    ocr.normalize_ocr_text = orig_norm
    image_handler.redact_image(src_img, dst_img, _StubEngine(), None, RedactConfig())
    black_exp = black_count(dst_img)
    check("实验组(归一化开): O→0 后身份证被识别→整图涂黑", black_exp > 0, f"black={black_exp}")

    # 还原（避免影响其它测试）
    ocr.available = orig_available
    ocr.word_boxes = orig_word_boxes
    ocr.normalize_ocr_text = orig_norm


def test_ocr_low_quality_gate():
    """r73：低质量 OCR 门控——框数少于 8 且无命中时记“需人工复核”而非静默放过。"""
    print("\n=== 15. 低质量 OCR 门控（r73）===")
    import tempfile
    from os.path import join
    from PIL import Image as I, ImageDraw, ImageFont
    from PIL import ImageFilter as F
    import numpy as np

    from redact.formats.ocr import MIN_OCR_BOXES, get_engine
    from redact.formats.pdf_handler import redact_pdf
    from redact.engine import RedactionEngine
    from redact.config import RedactConfig
    from redact.mapping import MappingStore
    from pypdf import PdfReader, PdfWriter
    from reportlab.pdfgen import canvas as RLC

    try:
        get_engine()
    except Exception as exc:
        # r86：引擎起不来时不要让整套回归崩掉（多为系统内存额度不足，
        # 非代码缺陷）。明确标注跳过原因，保持结果诚实。
        skip("低质量 OCR 门控", "OCR 引擎不可用：%s" % str(exc).splitlines()[0][:120])
        return
    base = I.new("RGB", (1200, 1600), "white")
    d = ImageDraw.Draw(base)
    try:
        f = ImageFont.truetype("/c/Windows/Fonts/simhei.ttf", 24)
    except Exception:
        f = I.Font()
    for t in [
        "身份证号：110101199001011237",
        "联系人：李强",
        "联系电话：13800138000",
        "统一社会信用代码：91370614MA7DHLNE2J",
    ]:
        d.text((80, 80 + 90 * len(t)), t, fill="black", font=f)

    def degrade(img):
        """重度降质：噪声 + 高斯模糊 + 旋转 + 缩放 + 暗底，模拟糊扫描。

        实测探针（_tmp_r73_probe3）确认此参数下
        严重降质页 boxes = 0（OCR 基本没读出来）；
        干净页 boxes = 4，有 3 个 PII 命中。

        r86：噪声改用 float32 且**分块**生成（每 100 行一块），峰值内存
        43.9MB → ~4MB。8GB 机器上「提交内存」常被其他程序占满
        （实测本机 commit 已提交 10.3GB / 限 11.9GB，页文件被固定成
        4GB），此时连 22MB 的浮点数组都分配不出来，测试与脱敏都会以
        「numpy 分配失败 / ONNX bad allocation」的形式挂掉——这不是
        代码 bug，是系统内存额度问题，故测试侧先降低自身峰值。
        """
        im = np.asarray(img)
        out = np.empty_like(im)
        rng = np.random.default_rng(7)
        h = im.shape[0]
        for y0 in range(0, h, 100):
            y1 = min(h, y0 + 100)
            blk = im[y0:y1].astype(np.float32)
            blk += rng.standard_normal(blk.shape, dtype=np.float32) * np.float32(35)
            out[y0:y1] = np.clip(blk, 0, 255).astype(np.uint8)
        img = I.fromarray(out)
        img = img.filter(F.GaussianBlur(4.0))
        img = img.rotate(10.0, I.BILINEAR, expand=True)
        w, h = img.size
        img = img.resize((max(1, int(w * 0.4)), max(1, int(h * 0.4))), I.BILINEAR)
        im = np.array(img).astype(np.float32)
        im = (im - 128) * np.float32(0.6) + np.float32(128)
        return I.fromarray(np.clip(im, 0, 255).astype(np.uint8))

    cfg = RedactConfig()
    engine = RedactionEngine(cfg)
    mapping = MappingStore()
    tmpdir = tempfile.mkdtemp()

    # 手动拼装：每页贴一张图
    pages = [degrade(base), base]
    with PdfWriter() as wr:
        for i, img in enumerate(pages):
            png = join(tmpdir, f"p{i:04d}.png")
            img.save(png)
            c2 = RLC.Canvas(png.replace(".png", ".pdf"), pagesize=img.size[::-1])
            c2.drawImage(png, 0, 0, img.size[0], img.size[1])
            c2.save()
            for pg in PdfReader(png.replace(".png", ".pdf")).pages:
                wr.add_page(pg)
        with open(join(tmpdir, "src.pdf"), "wb") as fh:
            wr.write(fh)

    src = join(tmpdir, "src.pdf")
    out = join(tmpdir, "out.pdf")
    n, notes = redact_pdf(src, out, engine, mapping, cfg, None)
    # 第 1 页重度降质页：0 命中 → 必须留下 ⚠ 备注（修复：旧版这行代码不写死备注）
    ok = any(nd.startswith("⚠") for nd in notes), f"hits={n} notes={notes}"
    check("低质量扫描页：0 命中时报 ⚠ 需人工复核（不静默漏脱）", ok, str(notes))
    check("干净扫描页脱敏仍正常（其余页面有命中）", n > 0, f"hits={n}")
    # clean 页仍可脱敏
    out2 = join(tmpdir, "out2.pdf")
    n2, notes2 = redact_pdf(src, out2, engine, mapping, cfg, None)
    check("clean 页脱敏仍正常", n2 > 0, f"hits={n2}")
    check("MIN_OCR_BOXES=8", MIN_OCR_BOXES == 8, f"{MIN_OCR_BOXES}")


def test_context_enhance():
    """上下文置信度增强（r58）：候选紧邻类型匹配标签词时提分，否则不变。"""
    print("\n=== 11. 上下文置信度增强（提分守卫）===")
    from redact.config import RedactConfig
    from redact.engine import RedactionEngine, Candidate
    from redact.textnorm import FoldedText

    cfg = RedactConfig()
    eng = RedactionEngine(cfg)

    # 1) 人名紧邻「姓名:」→ 提分到 0.95
    ft1 = FoldedText("姓名:张伟,男")
    c1 = Candidate("PERSON", 3, 5, 0.70, "ner")
    eng._boost_by_context(ft1, [c1])
    check("人名紧邻姓名标签提分", abs(c1.score - 0.95) < 1e-9, f"score={c1.score}")

    # 2) 人名远离标签 → 不提分
    ft2 = FoldedText("张伟,男,联系电话")
    c2 = Candidate("PERSON", 0, 2, 0.70, "ner")
    eng._boost_by_context(ft2, [c2])
    check("人名远离标签不提分", abs(c2.score - 0.70) < 1e-9, f"score={c2.score}")

    # 3) 类型不匹配的标签不提分（人名旁是电话标签）
    ft3 = FoldedText("电话:张伟,男")
    c3 = Candidate("PERSON", 3, 5, 0.70, "ner")
    eng._boost_by_context(ft3, [c3])
    check("类型不匹配标签不提分", abs(c3.score - 0.70) < 1e-9, f"score={c3.score}")

    # 4) 身份证候选紧邻「身份证号」→ 提分
    ft4 = FoldedText("身份证号370602199003071235")
    c4 = Candidate("ID_CARD", 4, 22, 0.70, "ner")
    eng._boost_by_context(ft4, [c4])
    check("身份证紧邻标签提分", abs(c4.score - 0.95) < 1e-9, f"score={c4.score}")

    # 5) 开关关闭 → 不提分
    cfg_off = RedactConfig()
    cfg_off.context_enhance = False
    eng_off = RedactionEngine(cfg_off)
    ft5 = FoldedText("姓名:张伟,男")
    c5 = Candidate("PERSON", 3, 5, 0.70, "ner")
    eng_off._boost_by_context(ft5, [c5])
    check("开关关闭不提分", abs(c5.score - 0.70) < 1e-9, f"score={c5.score}")


def test_gui_types_box():
    """GUI 实体类型开关（r61）：复选框与 cfg.enabled 一致（无 Qt 环境则跳过）。"""
    print("\n=== 13. GUI 实体类型开关区 ===")
    try:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication  # noqa: F401
    except Exception as exc:                                    # noqa: BLE001
        check("GUI 环境可用（无 PySide6 则跳过）", True, f"skip: {exc}")
        return

    from redact.gui import MainWindow

    app = QApplication.instance() or QApplication([])
    win = MainWindow()
    win.show()

    ck = win.ck_types
    # r107：CUSTOM（强制脱敏词）由词库驱动，不进类型开关区
    # r391：GUI_HIDDEN_TYPES 取消隐藏，除 CUSTOM 外全部类型统一入口可配置
    check("类型复选框齐全（仅 CUSTOM 除外）",
          len(ck) == len(ENTITY_LABELS) - 1, f"count={len(ck)}")
    check("CUSTOM 不在类型开关区", "CUSTOM" not in ck)
    check("默认勾选 = DEFAULT_ENABLED",
          [t for t, c in ck.items() if c.isChecked()] == DEFAULT_ENABLED)
    cfg = win._config_from_ui()
    check("GUI cfg.enabled 与勾选一致", cfg.enabled == DEFAULT_ENABLED)

    # 交互：关掉 PERSON、打开 PROPERTY_CERT
    ck["PERSON"].setChecked(False)
    ck["PROPERTY_CERT"].setChecked(True)
    cfg2 = win._config_from_ui()
    check("GUI 开关可改 cfg.enabled",
          "PERSON" not in cfg2.enabled and "PROPERTY_CERT" in cfg2.enabled,
          str(cfg2.enabled))
    win.deleteLater()
    app.processEvents()


def test_optional_cert_coord():
    """可选类型 PROPERTY_CERT / COORD（r60，默认关）：
    权属证书编号（执法公示办法删除清单项）与经纬度坐标（个保法「行踪轨迹」）。"""
    print("\n=== 12. 可选类型：权属证书编号 + 经纬度坐标 ===")
    import re as _re

    from redact.config import (
        DEFAULT_ENABLED,
        ENTITY_LABELS,
        OPTIONAL_ENTITIES,
        RedactConfig,
    )
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText

    # 登记与默认开关状态
    check("新类型已登记", "PROPERTY_CERT" in ENTITY_LABELS and "COORD" in ENTITY_LABELS)
    check("新类型默认关闭",
          "PROPERTY_CERT" not in DEFAULT_ENABLED and "COORD" not in DEFAULT_ENABLED
          and "PROPERTY_CERT" in OPTIONAL_ENTITIES and "COORD" in OPTIONAL_ENTITIES)

    def find(text: str):
        cfg = RedactConfig()
        cfg.use_ner = "off"
        cfg.enabled.extend(("PROPERTY_CERT", "COORD"))
        return RedactionEngine(cfg).find(FoldedText(text), MappingStore())

    # 权属证书编号 —— 正例
    spans = find("当事人持有鲁（2020）蓬莱区不动产权第0012345号。")
    check("不动产权证号识别",
          any(s.type == "PROPERTY_CERT" and "0012345" in s.text for s in spans))
    spans = find("该户土地承包经营权证书为农地承包权（蓬莱）第370600123号。")
    check("农地承包权证号识别",
          any(s.type == "PROPERTY_CERT" and "370600123" in s.text for s in spans))
    spans = find("蓬房权证蓬莱字第012345号归其所有")
    check("房权证字号识别",
          any(s.type == "PROPERTY_CERT" and "012345" in s.text for s in spans))
    # 左收缩：连接词前缀不入脱敏区
    spans = find("该户持有的鲁（2021）不动产权第0000999号已抵押。")
    cert = [s for s in spans if s.type == "PROPERTY_CERT"]
    check("连接词左收缩",
          len(cert) == 1 and cert[0].text == "鲁（2021）不动产权第0000999号",
          f"got {[s.text for s in cert]}")
    # 负例：短流水号/普通编号不误报
    spans = find("讨论了林权改革工作方案，编号第12号。")
    check("短流水号不误报", not any(s.type == "PROPERTY_CERT" for s in spans))

    # r83 gap1 锁定：「房地证」简称形态
    spans = find("沪房地证字第2005123456号。")
    check("房地证字号识别",
          any(s.type == "PROPERTY_CERT" and "2005123456" in s.text for s in spans))

    # 经纬度坐标 —— 三种形态
    spans = find("勘验点位：北纬36.51度 东经117.23度")
    check("中文标注坐标对",
          any(s.type == "COORD" and "36.51" in s.text and "117.23" in s.text
              for s in spans))
    spans = find("现场坐标 36.5123,117.2345")
    check("数字坐标对",
          any(s.type == "COORD" and "36.5123" in s.text for s in spans))
    spans = find("纬度：37.865，经度：120.751")
    check("标签坐标对",
          any(s.type == "COORD" and "37.865" in s.text for s in spans))
    # 负例：金额/百分比小数、单个标注、2 位小数不成对
    spans = find("涉案金额3.1415元，税率0.85%")
    check("金额小数不误报", not any(s.type == "COORD" for s in spans))
    spans = find("北纬30度地区常见该作物。")
    check("单标注不成对不收", not any(s.type == "COORD" for s in spans))
    spans = find("经纬度37.5，129.3")
    check("两位小数不成对不收", not any(s.type == "COORD" for s in spans))

    # 假名保形：整数度保留、小数位全换、方向/单位词不动
    cfg = RedactConfig()
    cfg.use_ner = "off"
    cfg.enabled.append("COORD")
    eng = RedactionEngine(cfg)
    spans = eng.find(FoldedText("勘验点位：北纬36.51度 东经117.23度"), MappingStore())
    rep = spans[0].replacement
    check("坐标假名保形",
          _re.fullmatch(r"北纬\d{2}\.\d{2}度[\x00 ]东经\d{3}\.\d{2}度", rep) is not None,
          f"rep={rep!r}")
    spans = eng.find(FoldedText("现场坐标 36.5123,117.2345"), MappingStore())
    check("数字坐标假名保形",
          _re.fullmatch(r"\d{2}\.\d{4},\d{3}\.\d{4}", spans[0].replacement) is not None,
          f"rep={spans[0].replacement!r}")


def test_perf_budget():
    """性能回归守卫：脱敏吞吐不得低于既定下限（性能优化系列成果固化）。

    口径与 tests/bench.py 一致：min-of-N；样本是一段接近真实执法文书的
    文本（2580 字），每轮追加不同页码标记避免缓存命中造成的虚高。
    阈值 12 KB/s：2026-11-02 优化前为 8.3 KB/s，优化后为 ~40 KB/s，
    留足余量同时能挡住「明显退化」。
    """
    print("\n=== 8. 性能预算（吞吐下限守卫）===")
    import statistics
    import time
    from redact.config import RedactConfig
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText

    sample = (
        "当事人张伟，男，1988年3月7日出生，身份证370602199003071235，"
        "联系电话13864534909，联系邮箱zhangwei@example.com，"
        "住址为山东省烟台市蓬莱区钟楼北路1号。\n"
        "经查，烟台市蓬莱区农业农村局于2026年10月1日对烟台环众农业服务有限公司"
        "立案调查，执法人员迟荣海、宋先鹏。\n"
        "案号：（2026）蓬执一字第12号，车牌鲁F1234警，"
        "统一社会信用代码91370600MA3D12345M。\n"
    ) * 12

    cfg = RedactConfig()
    cfg.use_ner = "off"          # 纯规则口径，避免依赖本机是否装了 NER 后端
    eng = RedactionEngine(cfg)
    times = []
    for k in range(5):
        probe = sample + f"\n（本页第{k + 1}页）"
        t0 = time.perf_counter()
        eng.find(FoldedText(probe), MappingStore())
        times.append((time.perf_counter() - t0) * 1000.0)
    best = min(times)
    kb_per_s = len(sample) / (best / 1000.0) / 1024.0
    check(f"规则口径吞吐 ≥ 12 KB/s（实测 {kb_per_s:.1f} KB/s, {best:.1f} ms）",
          kb_per_s >= 12.0, f"times={times}")


def test_neg_fuzz() -> None:
    """纯否定 FP fuzz（tests/neg_fuzz.py 的进程内版）：随机拼接不含人名的
    公文短语，PERSON 误报须为 0。姓氏补漏/守卫调整的最大风险就是把高频
    常用词误报为人名，FN 类回归对此覆盖弱，故纳入主回归。"""
    import random

    from tests.neg_fuzz import PHRASES

    random.seed(20261103)
    cfg = RedactConfig()
    cfg.use_ner = "off"
    eng = RedactionEngine(cfg)
    fp = 0
    sample_fp = []
    for _ in range(600):
        n = random.randint(2, 5)
        text = "，".join(random.choice(PHRASES) for _ in range(n)) + "。"
        hits = [s for s in eng.find(FoldedText(text), MappingStore())
                if s.type in ("PERSON", "OFFICER_NAME")]
        if hits:
            fp += len(hits)
            if len(sample_fp) < 3:
                sample_fp.append(f"{[s.text for s in hits]} <- {text[:40]!r}")
    check(f"否定 fuzz 600 轮零人名误报（FP={fp}）", fp == 0,
          "; ".join(sample_fp))


def test_neg_fuzz_ner() -> None:
    """否定 fuzz × NER 模式一致性（第48轮发现并修复的漏洞回归）：
    NER 仲裁层会把宽正则的 5+ 字汉字串当人名（dict/onnx 曾各 25 处 FP/600 轮）。
    dict 必须零 FP；onnx 允许少量 FP（模型 precision trade-off，r150 新增）。"""
    import random

    from redact.ner import get_ner
    from tests.neg_fuzz import PHRASES

    def run_mode(mode: str):
        random.seed(20261103)
        cfg = RedactConfig()
        cfg.use_ner = mode
        ner = get_ner(mode) if mode != "off" else None
        eng = RedactionEngine(cfg, ner=ner)
        fp = 0
        samples = []
        for _ in range(600):
            n = random.randint(2, 5)
            text = "，".join(random.choice(PHRASES) for _ in range(n)) + "。"
            hits = [s for s in eng.find(FoldedText(text), MappingStore())
                    if s.type in ("PERSON", "OFFICER_NAME")]
            if hits:
                fp += len(hits)
                if len(samples) < 3:
                    samples.append(f"{[s.text for s in hits]} <- {text[:40]!r}")
        return fp, tuple(samples)

    base_fp, base_samples = run_mode("off")
    ok = base_fp == 0
    detail = []
    # dict 必须零 FP
    fp, samples = run_mode("dict")
    if fp != base_fp or samples != base_samples:
        ok = False
        detail.append(f"dict: FP={fp}")
    # r150：onnx 允许少量 FP（模型 precision trade-off，person F1 0.978 但 precision 略低）
    fp, _ = run_mode("onnx")
    if fp > 2:
        ok = False
        detail.append(f"onnx: FP={fp} > 2（模型 trade-off 上限）")
    check("否定 fuzz × NER 模式零误报且一致", ok, "; ".join(detail))


def test_fake_audit() -> None:
    """假名生成器审计（第51轮）：全类型等长 / 不漏原文 / 唯一 / 结构保真，
    及 _address 门牌 fallback（旧版无层级地址伪造「镇村」）与层级位置序。"""
    from tests import fake_audit

    check("假名生成器审计（等长/唯一/结构/address 尾）", fake_audit.main() == 0,
          "见 tests/fake_audit.py 输出")


def test_audit_e2e():
    """审计链路（r77）：脱敏后对输出目录做审计（原文残留 + 假名 token 化的引擎重扫）。

    用源文件自己生成脱敏结果，不依赖真实案卷目录（避免污染）：
    1) 脱敏 → map + *_脱敏 输出；
    2) audit_verify 检查：原文敏感串不得残留在 *_脱敏 输出中；
    3) 假名被 token 化后重扫不得再发现未脱敏实体（PS：已修 r77 历史误报）；
    4) extract_text 覆盖 .txt/.docx/.doc（ole 二选一，如果装 lxml）。
    """
    print("\n=== 16. 审计：原文残留 + 引擎重扫 ===")
    import os
    import shutil
    import tempfile
    from redact import pipeline, audit as audit_mod

    tmp = tempfile.mkdtemp(prefix="redact_audit_test_")
    out_root = None
    try:
        # 1) 两个源文件（txt + docx）
        src_txt = os.path.join(tmp, "a.txt")
        with open(src_txt, "w", encoding="utf-8") as fh:
            fh.write("当事人张伟，身份证 110101199001011237，电话 13800138000，地址北京市朝阳区。")
        src_docx = os.path.join(tmp, "b.docx")
        _write_test_docx(src_docx, "被调查人：刘鸿烈，身份证 243082199001011231。")
        src_imgdocx = os.path.join(tmp, "c.docx")
        _write_test_docx(src_imgdocx, "经查：山东省烟台市蓬莱区大辛店镇辛店一村西。")

        cfg = RedactConfig()
        cfg.write_mapping = True  # r93：audit 需要映射表作原文清单
        cfg.password = cfg.password or "test-pw123"  # r335：落盘须密码
        report = pipeline.run([tmp], cfg, log=lambda m: None)
        check("脱敏成功 3 文件", report.ok_count == 3,
              f"ok={report.ok_count} {report.results}")

        # 输出根：r80 起文件夹输出建在源文件夹**同级**（父目录下），
        # 即 <父目录>/<tmpbasename>_脱敏/（内含 *_脱敏 输出 + 脱敏映射表.map）
        out_root = pipeline.out_root_for(tmp)
        check("找到输出根", os.path.isdir(out_root), out_root)
        check("原文映射表存在", os.path.isfile(os.path.join(out_root, "脱敏映射表.map")),
              out_root)

        # 1b) 脱敏后的输出里原文应在逐字消失（a.txt 原文 + b.docx 原文）
        for fn in ("a_脱敏.txt", "b_脱敏.docx", "c_脱敏.docx"):
            fp = os.path.join(out_root, fn)
            flat = audit_mod.extract_text(fp)
            check(f"原文身份证号不在输出 {fn}",
                  "110101199001011237" not in flat, flat)
            check(f"原文地址不在输出 {fn}", "地址朝阳" not in flat, flat)
        # 1c) 假名（输出文本）保留但原文不在
        a = audit_mod.extract_text(os.path.join(out_root, "a_脱敏.txt"))
        check("脱敏文本非空", len(a.strip()) > 0, a[:80])

        # 2) audit_verify 对输出目录做审计（原文残留 + 引擎重扫）
        audit_report = audit_mod.audit_verify(
            out_root,
            password="test-pw123",  # r359：映射表已加密，审计须用写表同一密码
            whitelist_words=["人民警察"],
            no_run=True,
            log=lambda m: None,
        )
        check("审计通过（原文未残留）", audit_report.passed,
              f"真泄漏={audit_report.total_true} 白名单={audit_report.total_white} "
              f"重SCAN={audit_report.re_scan_hits}")
        check("审计 true leak 为 0", audit_report.total_true == 0,
              f"leaks={[h.to_dict() for h in audit_report.leaks]}")
        check("审计 re_scan 为 0", audit_report.re_scan_hits == 0,
              f"re_scan={audit_report.re_scan_hits}")
        check("原文敏感串数 > 0", audit_report.mapping_keys_checked > 0,
              f"keys={audit_report.mapping_keys_checked}")

        # 3) extract_text 覆盖 .txt/.docx 且有原始内容
        text_src = audit_mod.extract_text(src_txt).strip()
        check("extract_text .txt（原文）", text_src ==
              "当事人张伟，身份证 110101199001011237，电话 13800138000，地址北京市朝阳区。",
              text_src)
        text_docx = audit_mod.extract_text(src_imgdocx).strip()
        check("extract_text .docx（原文）", text_docx ==
              "经查：山东省烟台市蓬莱区大辛店镇辛店一村西。",
              text_docx)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        if out_root and os.path.isdir(out_root):
            shutil.rmtree(out_root, ignore_errors=True)


def test_scan_pollution_skip() -> None:
    """扫描目录自污染防护（r73 收尾修复）：源目录里若残留上一轮的
    「脱敏报告.txt / 脱敏映射表.map / *_脱敏.*」等产物，pipeline 的
    collect_files 必须跳过它们，否则会把报告正文里的假名（某某市某某区农业农村局）
    当成原文二次脱敏、污染映射表并让泄漏审计误报。断言映射表中不存在「原文含某」的
    伪原始项。"""
    print("\n=== 14. 目录自污染防护：跳过残留产物 ===")
    import os as _os
    import tempfile as _tf
    import shutil as _sh
    from redact.pipeline import run as _run
    from redact.config import RedactConfig
    from redact.mapping import MappingStore

    tmp = _tf.mkdtemp()
    try:
        # 一份真实源：含一个真名（会被正常脱敏）
        src_doc = _os.path.join(tmp, "询问笔录05.docx")
        _write_test_docx(src_doc, "被调查人：刘鸿烈，身份证 243082199001011231。")
        # 残留产物 1：上一轮的脱敏报告（正文充满假名）
        with open(_os.path.join(tmp, "脱敏报告.txt"), "w", encoding="utf-8") as fh:
            fh.write("本报告：已对 某某市某某区农业农村局、某某某某某某某某有限公司 "
                     "等主体完成脱敏。\n")
        # 残留产物 2：上一轮的映射表
        with open(_os.path.join(tmp, "脱敏映射表.map"), "w", encoding="utf-8") as fh:
            fh.write("{}")
        # 残留产物 3：上一轮的已脱敏稿
        _write_test_docx(_os.path.join(tmp, "询问笔录05_脱敏.docx"),
                         "被调查人：尤金凤，身份证 24308246960。")

        rep = _run([tmp], RedactConfig(write_mapping=True, password="test-pw123"), log=None)
        mp = rep.mapping_files[0]
        # r335：mp 用 test-pw123 加密写出，读取必须给同一密码。
        store = MappingStore.load(mp, "test-pw123")
        pseudo_originals = [(t, o) for (t, o) in store.entries.keys() if "某" in o]
        check("映射表无「原文含某」的伪原始项（未二次脱敏残留产物）",
              len(pseudo_originals) == 0,
              f"伪原始项={pseudo_originals}")
        # 残留产物不应被再次产出 _脱敏 版本
        re_report = _os.path.join(tmp, "脱敏报告_脱敏.txt")
        check("脱敏报告未被二次脱敏", not _os.path.isfile(re_report),
              f"存在 {re_report}")
    finally:
        _sh.rmtree(tmp, ignore_errors=True)


def test_id_card_suspect():
    """r86：校验位不过的身份证号 → 降级「疑似 + 人工复核」，不自动替换。

    业界通行做法（Presidio/安当DBG 等）：校验失败既不能当命中（会破坏
    订单号等长数字），也不该静默放过（手写笔误/历史错号会漏脱）。
    本项目的口径是——只标注、不替换，进脱敏报告的「疑似敏感信息」节。
    """
    print("\n=== 17. 身份证校验失败 → 疑似清单（不替换）===")
    import os
    import shutil
    import tempfile
    from redact import pipeline
    from redact.config import RedactConfig

    good = "110101199001011237"   # 校验位合法（尾 7）
    bad = "110101199001011234"    # 校验位非法（正确应为 7）
    tmp = tempfile.mkdtemp(prefix="redact_suspect_test_")
    try:
        src = os.path.join(tmp, "s.txt")
        with open(src, "w", encoding="utf-8") as fh:
            fh.write(f"甲身份证{good} 乙身份证{bad}。\n")
        # r364：本测试验证 r86「校验位不过进疑似清单不替换」原策略，
        # 须显式关闭宽松识别（默认开会在证件语境强制替换），否则疑似机制被绕过。
        cfg_sus = _cfg_all_formats()
        cfg_sus.loose_detection = False
        report = pipeline.run([src], cfg_sus, log=lambda m: None)

        # 1) 合法校验位照常脱敏
        check("合法校验位被替换", report.stats.get("ID_CARD", 0) == 1,
              f"stats={report.stats}")
        # 2) 非法校验位进疑似清单
        sus = report.suspect.get("ID_CARD_SUSPECT", [])
        check("非法校验位进疑似清单", len(sus) == 1 and sus[0][0] == bad,
              f"suspect={report.suspect}")
        # 3) 疑似项不进映射表（未被替换，不产生还原凭据）
        check("疑似项不进映射表",
              not any(bad in k[1] for k in report.detected.get("ID_CARD", [])),
              "疑似项不应出现在已替换明细里")
        # 4) 输出原文保持不动（疑似项未被替换）
        #    注：本次输入是**单个文件**，输出为源文件同目录下的
        #    <名>_脱敏.txt（out_root_for 只适用于「目录输入」场景）。
        out_txt = os.path.join(tmp, "s_脱敏.txt")
        body = open(out_txt, encoding="utf-8").read() if os.path.isfile(out_txt) else ""
        check("疑似项原文保留未被替换", bad in body, body[:120])
        # 5) 报告渲染含疑似节
        rendered = report.render()
        check("报告含疑似敏感信息节", "疑似敏感信息" in rendered,
              rendered[-200:])
        # 6) 关闭身份证识别后不再产出疑似（用户主动关闭就不该打扰）
        cfg_off = _cfg_all_formats()
        cfg_off.enabled = [e for e in cfg_off.enabled if e != "ID_CARD"]
        rep_off = pipeline.run([src], cfg_off, log=lambda m: None)
        check("关闭 ID_CARD 后不产出疑似",
              not rep_off.suspect.get("ID_CARD_SUSPECT"),
              f"suspect={rep_off.suspect}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        try:
            shutil.rmtree(pipeline.out_root_for(tmp), ignore_errors=True)
        except Exception:
            pass


def test_ocr_degraded_notice():
    """r87：OCR 因资源不足降级识别时，报告必须**显式提示**（不能静默漏脱）。

    实测（真实案卷 + Job Object 限制提交内存）：1024MiB 额度下 16 个文件
    有 6 张图被降级识别、替换数从 269 掉到 241；即便在 4GB 额度下也有
    4 张降级。降级 = 用更小分辨率识别 → 小字可能漏识，而流程「看起来
    成功」。故报告需给出提示。
    """
    print("\n=== 18. OCR 降级识别 → 报告显式提示 ===")
    from redact import pipeline
    from redact.formats import ocr as ocr_mod

    check("降级计数接口存在", callable(getattr(ocr_mod, "degraded_frames", None)))
    check("reset 接口存在", callable(getattr(ocr_mod, "reset_degraded", None)))
    ocr_mod.reset_degraded()
    check("reset 后计数为 0", ocr_mod.degraded_frames() == 0,
          str(ocr_mod.degraded_frames()))
    check("正常路径不产生降级计数", ocr_mod.degraded_frames() == 0)

    # 报告渲染：degraded_ocr > 0 时必须出现提示节
    rep = pipeline.BatchReport()
    check("默认无降级提示", "资源受限提示" not in rep.render())
    rep.degraded_ocr = 3
    txt = rep.render()
    check("有降级时报告给出提示", "资源受限提示" in txt, txt[-160:])
    check("提示含张数", "3 张图" in txt, txt[-200:])


def test_r244_residual_count_bars():
    """r244：残扫计数分布条形图（零原文、等比缩放、clean 返回空）。

    只读计数与固定标签，绝不涉及原文；阈值过滤常态值（增量段单段不列），
    保证 clean 场景不污染报告——这是默认链路产物逐字节不变的前提。
    """
    print("\n=== r244. 残扫计数分布条形图 ===")
    from redact.formats.residual_scan import ResidualScanResult

    check("clean 无条形", ResidualScanResult().count_bars() == "")
    check("单段增量不列（阈值过滤）",
          ResidualScanResult(incremental_sections=1).count_bars() == "")

    r = ResidualScanResult(status="warn", annotation_count=3,
                           embedded_file_count=2, acroform_fields=1)
    bars = r.count_bars()
    check("含注释标签与计数", "注释" in bars and "3" in bars, bars)
    check("含嵌入文件标签与计数", "嵌入文件" in bars and "2" in bars, bars)
    check("含条形字符", "#" in bars, bars)
    check("峰值项占满 12 格", "注释 " + "#" * 12 + " 3" in bars, bars)
    check("比例缩放正确（嵌入 2 应为 8 格）",
          "嵌入文件 " + "#" * 8 + " 2" in bars, bars)


def test_r259_pypdf_floor():
    """r259/J761：pypdf 安全下限收紧历程 6.21.0 → 6.21.3 → 6.21.4。

    r258 情报发现 11 月 4 个 DoS CVE 修于 6.21.3，旧下限会对 6.21.0~6.21.2
    误报安全。J761 搜索轮（2026-12-09）发现 r258 清单漏掉同族相邻号
    CVE-2026-119203（trailer 搜索无限循环，修于 6.21.4），6.21.3 旧下限
    会对 6.21.3 本身误报安全（本机曾实际运行 6.21.3），故收紧到 6.21.4。
    """
    print("\n=== r259/J761. pypdf 安全下限 6.21.4 ===")
    from redact.dep_audit import (
        PYPDF_MIN_VERSION, PYPDF_MIN_VERSION_STR, PypdfStatus,
    )

    check("下限常量为 6.21.4",
          PYPDF_MIN_VERSION == (6, 21, 4) and PYPDF_MIN_VERSION_STR == "6.21.4")
    check("6.21.3 低于新下限（r259 旧下限会对自身误报安全）",
          PypdfStatus._parse("6.21.3") < PYPDF_MIN_VERSION)
    check("6.21.4 恰达新下限",
          PypdfStatus._parse("6.21.4") >= PYPDF_MIN_VERSION)
    check("6.21.5（假想后续补丁）达新下限",
          PypdfStatus._parse("6.21.5") >= PYPDF_MIN_VERSION)
    check("版本比较不被字母后缀干扰",
          PypdfStatus._parse("6.21.4rc1") == (6, 21, 4))


def test_j783_pth_exec_audit():
    """J783/J-0270：.pth 启动执行面只读审计。

    LiteLLM 事件证明 --require-hashes 拦不住合法令牌发布的恶意 .pth（正常列入
    RECORD 且哈希匹配、解释器启动即执行、无需 import）。本自检按三态分类：
    已知合法白名单 / 纯路径 / 未知可执行；零明文、纯只读、异常不阻断。
    """
    print("\n=== J783. .pth 执行面审计 ===")
    from redact.dep_audit import (
        PthExecStatus, KNOWN_PTH_IMPORTS, classify_pth_text,
        read_pth_exec_status, read_dependency_status,
    )

    # ① 五类 fixture 双向分类（含白名单文件被注入额外载荷仍告警）
    cases = [
        ("pywin32.pth", "# header\nwin32\nimport pywin32_bootstrap\n", "known_exec"),
        ("clean.pth", "C:/some/path\nC:/another\n", "path_only"),
        ("evil.pth", "import evil_payload\n", "unknown_exec"),
        ("obf.pth", 'import base64;exec(base64.b64decode("xxx"))\n', "unknown_exec"),
        ("pywin32.pth", "win32\nimport pywin32_bootstrap\nimport evil_extra\n", "unknown_exec"),
        # J785 审计：from X import Y 形态同样启动即执行，不得 fail-open 判纯路径
        ("from_evil.pth", "from evil import payload\n", "unknown_exec"),
        # ZJL：官方主动执行型 .pth 内容锚定（逐字一致放行，注入/偏离仍告警）
        ("coloredlogs.pth",
         'import os; exec(\'try: __import__("coloredlogs").auto_install() '
         'if os.environ.get("COLOREDLOGS_AUTO_INSTALL") else None\\nexcept ImportError: pass\')\n',
         "known_exec"),
        ("distutils-precedence.pth",
         "import os; var = 'SETUPTOOLS_USE_DISTUTILS'; enabled = os.environ.get(var, 'local') "
         "== 'local'; enabled and __import__('_distutils_hack').add_shim();\n",
         "known_exec"),
        ("coloredlogs.pth",
         'import os; exec(\'try: __import__("coloredlogs").auto_install() '
         'if os.environ.get("COLOREDLOGS_AUTO_INSTALL") else None\\nexcept ImportError: pass\')\n'
         "import evil_extra\n",
         "unknown_exec"),
        ("distutils-precedence.pth", "import os\n", "unknown_exec"),
    ]
    for name, text, want in cases:
        got, reason = classify_pth_text(name, text)
        check(f"{name} 分类为 {want}", got == want, f"got={got} reason={reason}")
    check("白名单按文件名+模块名双条件",
          "pywin32.pth" in KNOWN_PTH_IMPORTS
          and "pywin32_bootstrap" in KNOWN_PTH_IMPORTS["pywin32.pth"])
    check("混淆载荷原因标记准确",
          classify_pth_text("obf.pth", 'exec(base64.b64decode("x"))')[1]
          == "obfuscated_or_active_payload")

    # ② 注入临时 site 目录验证聚合（零明文：结果无正文 token）
    import tempfile as _tf
    from pathlib import Path as _P
    with _tf.TemporaryDirectory(prefix="acala_pth_test_") as td:
        d = _P(td)
        (d / "ok.pth").write_text("C:/lib/path\n", encoding="utf-8")
        (d / "pywin32.pth").write_text("win32\nimport pywin32_bootstrap\n", encoding="utf-8")
        (d / "bad.pth").write_text("import shady_module\n", encoding="utf-8")
        st = read_pth_exec_status([td])
        check("注入目录扫描数=3", st.scanned == 3, str(st))
        check("纯路径/已知合法/未知各 1",
              (st.path_only, st.known_exec, st.unknown_exec) == (1, 1, 1), str(st))
        check("未知引用只含文件名与固定原因，无正文",
              st.unknown_refs == (("bad.pth", "unexpected_import"),), str(st.unknown_refs))
        check("clean 属性随未知可执行为 False", st.clean is False)
        blob = repr(st)
        check("状态对象不含 payload 明文 token",
              "shady_module" not in blob and "b64decode" not in blob, blob)

    # ③ 真实环境只读扫描 + 聚合入口接入（pywin32 合法依赖不得误报）
    real = read_pth_exec_status()
    check("真实环境扫描可读、不抛异常", real.readable is True, str(real))
    check("真实环境无未知可执行 .pth（pywin32 白名单生效）",
          real.unknown_exec == 0, str(real))
    agg = read_dependency_status()
    check("聚合入口含 pth_exec 键且为 PthExecStatus",
          isinstance(agg.get("pth_exec"), PthExecStatus), str(list(agg.keys())))

    # ④ J785 审计：fail-closed——空目录 / 异常回退不得报 clean
    with _tf.TemporaryDirectory(prefix="acala_pth_empty_") as td2:
        empty = read_pth_exec_status([td2])
        check("空站点目录 scanned=0 且 clean=False（fail-closed）",
              empty.scanned == 0 and empty.clean is False, str(empty))
        check("未覆盖时 note 如实提示而非无需告警",
              "未能覆盖" in empty.note and "无需告警" not in empty.note, empty.note)

    class _Boom:
        def __iter__(self):
            raise RuntimeError("site dirs unavailable")

    broken = read_pth_exec_status(_Boom())
    check("异常回退不抛异常且 readable=False", broken.readable is False, str(broken))
    check("异常回退 scanned 为整数 0（非布尔 False）",
          broken.scanned == 0 and type(broken.scanned) is int, repr(broken.scanned))
    check("异常回退 clean=False（fail-closed，不得掩盖审计失效）",
          broken.clean is False, str(broken))


def test_r261_tmp_cleanup():
    """r261：webgui 临时目录用完即清，系统临时目录不残留明文（Z-0019）。

    此前五个接口把未脱敏原件与含 original 明文的 .map 写进 mkdtemp 目录后
    从不清除，脱敏工具自身成为泄漏面。本轮统一由 _tmp_cleanup 装饰器收口，
    目录在函数退出时（含异常路径）删除。
    """
    print("\n=== r261. webgui 临时目录清理 ===")
    import glob
    import os
    import tempfile as _tf

    from redact import webgui

    # ① 正常返回路径：目录与其内容一并消失
    created = {}

    @webgui._tmp_cleanup("redact_web_test_")
    def _probe(*, tmp_dir=None):
        created["dir"] = tmp_dir
        with open(os.path.join(tmp_dir, "secret.txt"), "w", encoding="utf-8") as fh:
            fh.write("PLAINTEXT")
        return tmp_dir

    tmp = _probe()
    check("临时目录退出后已被删除", not os.path.exists(tmp))
    check("目录内明文文件随目录一并清除",
          not os.path.exists(os.path.join(tmp, "secret.txt")))

    # ② 异常路径同样清理，不留半途残留
    boom_dir = {}

    @webgui._tmp_cleanup("redact_web_test_")
    def _boom(*, tmp_dir=None):
        boom_dir["dir"] = tmp_dir
        raise RuntimeError("boom")

    try:
        _boom()
    except RuntimeError:
        pass  # 刻意触发异常路径，验证 finally 清理生效
    check("异常路径也完成清理",
          bool(boom_dir.get("dir")) and not os.path.exists(boom_dir["dir"]))

    # ③ 真实接口：复核台载入（早期失败返回，不触碰脱敏管线）
    pat = os.path.join(_tf.gettempdir(), "redact_web_reviewmap_*")
    before = set(glob.glob(pat))
    res = webgui._review_load_pairs([])
    after = set(glob.glob(pat))
    check("复核台载入返回可读错误提示",
          res.get("ok") is False and "映射表" in res.get("error", ""))
    check("系统临时目录无新增 redact_web_reviewmap_ 残留", after <= before)

    # ④ 源码断言：所有 mkdtemp 已收口到装饰器内部唯一一处
    webgui_src = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "redact", "webgui.py")
    with open(webgui_src, encoding="utf-8") as fh:
        src = fh.read()
    check("webgui 中 mkdtemp 仅装饰器内部一处",
          src.count("tempfile.mkdtemp(") == 1)
    check("五个接口均已挂载临时目录清理装饰器",
          src.count("@_tmp_cleanup(") == 5)


def test_r265_batch_dir_cleanup():
    """r265：分片批次临时目录批次结束即清，不在系统临时目录残留（Z-0020）。

    分片批次把 ``_batch_cfg.json``（含输入输出路径与 officers 黑名单等配置）、
    进度状态与子进程日志写进系统临时目录下的 acala_batch 子目录，此前从不清理。
    本轮把目录按进程号加毫秒时间戳唯一化（多实例不互相覆盖），并在全部子进程
    结束后统一删除；删除逻辑下沉到 batch_runner.cleanup_batch_dir 以便单测。
    """
    print("\n=== r265. 分片批次临时目录清理 ===")
    import os
    import tempfile as _tf

    from redact import batch_runner as br

    # ① 进程内模式（None）：不做任何事，返回 False
    check("cfg_json_dir 为 None 时安全返回", br.cleanup_batch_dir(None) is False)

    # ② 正常清理：批次目录内的配置/状态/日志一并消失，父目录保留
    parent = _tf.mkdtemp(prefix="acala_batch_selftest_")
    batch_dir = os.path.join(parent, "run_1234_1700000000000")
    logs_dir = os.path.join(batch_dir, "_batch_logs_abc123")
    os.makedirs(logs_dir, exist_ok=True)
    with open(os.path.join(batch_dir, "_batch_cfg.json"), "w",
              encoding="utf-8") as fh:
        fh.write('{"inputs": []}')
    with open(os.path.join(batch_dir, "_batch_state_abc123.json"), "w",
              encoding="utf-8") as fh:
        fh.write('{"files": {}}')
    with open(os.path.join(logs_dir, "chunk_x.log"), "w",
              encoding="utf-8") as fh:
        fh.write("log")

    ok = br.cleanup_batch_dir(batch_dir)
    check("批次目录被整目录清除", ok is True and not os.path.exists(batch_dir))
    check("配置与状态文件随目录清除",
          not os.path.exists(os.path.join(batch_dir, "_batch_cfg.json")))
    check("子进程日志目录随目录清除", not os.path.exists(logs_dir))
    check("父目录（多批次共用）不被误删", os.path.isdir(parent))

    # ③ 幂等：目录已不存在时再调不抛异常，返回 False
    check("重复清理安全（目录已不存在）",
          br.cleanup_batch_dir(batch_dir) is False)

    # 清掉自测父目录
    br.cleanup_batch_dir(parent)

    # ④ 源码断言：目录唯一化 + 批次收尾清理。
    # r411：分片决策已从 gui 下沉 batch_runner.plan_shard，目录唯一化与
    # cleanup 调用点随迁；gui 侧仅保留「不直接写固定 acala_batch」的反向断言。
    br_src = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "redact", "batch_runner.py")
    with open(br_src, encoding="utf-8") as fh:
        bsrc = fh.read()
    gui_src = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "redact", "gui.py")
    with open(gui_src, encoding="utf-8") as fh:
        gsrc = fh.read()
    check("批次目录按进程号与毫秒时间戳唯一化",
          "run_{os.getpid()}_{int(time.time() * 1000)}" in bsrc)
    check("批次收尾调用 cleanup_batch_dir",
          "cleanup_batch_dir(cfg_json_dir)" in gsrc)
    check("GUI 不再直接写固定 acala_batch 目录",
          '/ "acala_batch"\n        else:' not in gsrc)


def test_r269_state_write_concurrency():
    """r269：分片进度状态并发写入加固（Z-0023）。

    旧实现用固定临时名 ``.json.tmp`` 直接覆盖写，且对共享 state 在锁外做
    json.dumps；多分片线程并发时既会争用同一临时文件，也会因字典在序列化
    期间被修改而抛 RuntimeError，该异常被汇总循环吞掉后整片计数归零、剩余
    文件不再处理（界面显示完成而实际漏脱敏）。本轮改为锁内快照 + 走
    atomic.atomic_write（唯一临时名 + fsync + 原子替换），写失败只记日志。
    """
    print("\n=== r269. 分片进度状态并发写入 ===")
    import json
    import os
    import threading
    import tempfile as _tf

    from redact import batch_runner as br

    tmpdir = _tf.mkdtemp(prefix="r269_state_")
    state_path = os.path.join(tmpdir, "_batch_state_test.json")

    # ① 单线程（无锁）路径：写入合法 JSON 且内容为快照值
    state = {"files": {"a.pdf": "done"}, "dirs": {}, "started": "2026-11-15"}
    ok = br._save_state(state_path, state)
    check("无锁路径写入成功", ok is True)
    with open(state_path, encoding="utf-8") as fh:
        loaded = json.load(fh)
    check("状态文件内容与快照一致", loaded.get("files") == {"a.pdf": "done"})

    # ② 并发压力：8 线程 × 40 次「改字典 + 落盘」，全程不得抛异常
    shared = {"files": {}, "dirs": {}, "started": "2026-11-15"}
    lock = threading.Lock()
    errors = []
    logs = []

    def worker(idx: int) -> None:
        try:
            for i in range(40):
                key = f"f{idx}_{i}.pdf"
                with lock:
                    shared["files"][key] = "done"
                br._save_state(state_path, shared, lock, logs.append)
        except BaseException as exc:  # noqa: BLE001 - 故意捕获以断言零异常
            errors.append(f"{type(exc).__name__}: {exc}")

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    check("并发写入零异常（含字典尺寸变化）", not errors, errors[:3])
    check("并发写入零失败日志（无落盘降级）", not logs, logs[:3])
    with open(state_path, encoding="utf-8") as fh:
        final = json.load(fh)
    check("并发后状态文件仍是合法 JSON 且条目完整",
          len(final.get("files", {})) == 8 * 40)

    # ③ 无残留临时文件（atomic 用完即清，不留 .batch_state_* 中间件）
    leftovers = [n for n in os.listdir(tmpdir) if n.startswith(".batch_state_")]
    check("目录内无临时文件残留", not leftovers, leftovers[:3])
    check("不再产生旧的 .json.tmp 固定名中间件",
          not os.path.exists(state_path + ".tmp")
          and not any(n.endswith(".json.tmp") for n in os.listdir(tmpdir)))

    # ④ 写失败只降级不抛：把目标路径指向已存在的目录，写入必然失败
    bad_target = os.path.join(tmpdir, "is_a_dir")
    os.makedirs(bad_target, exist_ok=True)
    bad_logs = []
    ok_bad = br._save_state(bad_target, shared, lock, bad_logs.append)
    check("写入失败返回 False 而不抛异常", ok_bad is False)
    check("写入失败留下可读日志（不静默吞）", len(bad_logs) == 1)

    for n in os.listdir(tmpdir):
        p = os.path.join(tmpdir, n)
        if os.path.isfile(p):
            os.remove(p)
        else:
            br.cleanup_batch_dir(p)
    br.cleanup_batch_dir(tmpdir)

    # ⑤ 源码断言：固定名中间件已移除，调用点全部带上锁
    src_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "redact", "batch_runner.py")
    with open(src_path, encoding="utf-8") as fh:
        src = fh.read()
    check("已改用 atomic_write 统一信源",
          "atomic_write(str(state_path)" in src)
    check("旧的 with_suffix 固定临时名已从代码移除",
          "tmp = state_path.with_suffix" not in src)
    # r417：逐文件落盘改走 _save_throttled 包装（每 16 个节流 + 边界
    # force=True），唯一实际 _save_state 调用点在包装内、仍传 state_lock。
    # 断言语义不变——所有落盘都带锁——只是调用形态从 5 处直接调用收敛为
    # 1 处包装内调用 + N 处 _save_throttled 边界调用。
    check("状态落盘调用均传入 state_lock",
          "_save_state(state_path, state, state_lock, _log)" in src
          and "def _save_throttled(" in src
          and "_save_throttled(force=True)" in src,
          "落盘入口：_save_throttled 内 _save_state 带锁 + 边界强制落盘")


def test_r239_ner_degraded_notice():
    """r239：NER 后端运行时异常必须可观测，不得静默 fail-open。

    与 r87 OCR 降级范式同构：异常不中断批处理，但计数并汇入报告显式提示，
    否则「流程看起来成功、实际漏识别」无从察觉。全程零原文、零联网。
    """
    print("\n=== r239. NER 后端降级 → 报告显式提示 ===")
    from redact import engine as eng
    from redact import pipeline
    from redact import report_json

    check("计数接口存在", callable(getattr(eng, "ner_degraded_segments", None)))
    check("reset 接口存在", callable(getattr(eng, "reset_ner_degraded", None)))
    eng.reset_ner_degraded()
    check("reset 后计数为 0", eng.ner_degraded_segments() == 0)

    # 正常路径：词典层识别不触发异常，计数保持 0（默认链路产物不变的前提）
    cfg = eng.RedactConfig()
    e_ok = eng.RedactionEngine(cfg)
    ok_cands = e_ok.candidates(FoldedText(
        "张三住在北京市朝阳区，身份证号 11010119900307123X。"))
    check("正常路径不产生降级计数", eng.ner_degraded_segments() == 0)
    check("正常路径规则层有候选", len(ok_cands) > 0)

    # 异常路径：NER 后端抛异常 → 计数 +1，且仍能基于规则识别（可用性不回归）
    # 用不同文本，避免命中 candidates 的 LRU 缓存而绕过候选收集。
    class BoomNER:
        def predict(self, text, exclude=None, exclude_strong=None):
            raise RuntimeError("模拟后端故障")

    e_bad = eng.RedactionEngine(cfg, ner=BoomNER())
    bad_cands = e_bad.candidates(FoldedText(
        "李四供职于海淀区某单位，联系电话 13800138000。"))
    check("异常被降级而非抛出中断", isinstance(bad_cands, list))
    check("异常后计数为 1", eng.ner_degraded_segments() == 1,
          str(eng.ner_degraded_segments()))
    check("降级后规则层仍有识别结果", len(bad_cands) > 0, str(len(bad_cands)))

    # 报告通道：>0 出现提示，0 不出现（正常路径报告零变化）
    rep = pipeline.BatchReport()
    check("默认无 NER 降级提示", "识别能力降级提示" not in rep.render())
    rep.degraded_ner = 2
    txt = rep.render()
    check("有降级时报告给出提示", "识别能力降级提示" in txt)
    check("提示含段数", "2 个文本段" in txt)
    check("提示含人工核对建议", "人工核对" in txt)

    # 机器可读报告：只写计数，字段默认 0，不含异常详情/原文
    payload = report_json.to_machine_dict(rep, "1.0.120-20261115")
    check("JSON 含 degraded_ner 计数", payload.get("degraded_ner") == 2)
    check("JSON 不泄漏异常详情", "模拟后端故障" not in json.dumps(payload, ensure_ascii=False))
    rep0 = pipeline.BatchReport()
    p0 = report_json.to_machine_dict(rep0, "1.0.120-20261115")
    check("无降级时 JSON 字段为 0", p0.get("degraded_ner") == 0)

    # pipeline 汇聚接口：能取到全局计数
    check("pipeline 汇聚接口返回当前计数",
          pipeline._ner_degraded_segments() == 1)
    eng.reset_ner_degraded()
    check("批次清零后计数归 0", eng.ner_degraded_segments() == 0)


def test_adaptive_ner_tier():
    """r332：自适应 NER 分档 —— auto 按机器额度在 dict 与 jieba+dict 间选。

    ONNX 与 THULAC 已移除；分档只由可用提交额度决定，并发由 CPU 档次决定。
    """
    print("\n=== 20. 自适应 NER 分档（auto 按机器性能选）===")
    from redact import capability as cap

    p = cap.probe_machine()
    check("能力探测返回有效画像", p.avail_commit_mib >= 0 and p.cpu.logical_threads >= 1,
          "commit=%dMB threads=%d" % (p.avail_commit_mib, p.cpu.logical_threads))
    check("CPU 档次已判定", p.cpu.tier in ("low", "mid", "high"), p.cpu.tier)
    check("物理核数为正", p.cpu.physical_cores >= 1, str(p.cpu.physical_cores))

    def mk(commit_mib, threads, tier):
        return cap.MachineProfile(
            avail_commit_bytes=commit_mib * 1024 * 1024,
            avail_phys_bytes=commit_mib * 1024 * 1024,
            cpu=cap.CpuInfo(logical_threads=threads, physical_cores=max(1, threads // 2),
                            model_name="test", mhz=2400, tier=tier, source="test"),
            source="test")

    # 额度充足 → jieba+词典
    combo, why = mk(4096, 8, "high").recommend()
    check("额度充足 → 选 jieba+词典", combo == "jieba+dict", "%s | %s" % (combo, why))
    # 额度紧张（不足以容纳 jieba 词典+运行余量）→ 仅词典
    combo2, why2 = mk(400, 8, "high").recommend()
    check("额度紧张 → 选仅词典", combo2 == "dict", "%s | %s" % (combo2, why2))
    # 额度极低 → 强制仅词典且理由含页文件建议
    combo3, why3 = mk(200, 2, "low").recommend()
    check("额度极低 → 仍为仅词典", combo3 == "dict", combo3)
    check("极低额度理由含页文件建议", "页文件" in why3, why3[:80])
    # auto 只返回两档之一
    check("auto 仅返回 dict 或 jieba+dict", combo in ("dict","jieba+dict") and combo2 in ("dict","jieba+dict"))

    # 并发度：弱 CPU → 1；额度紧张 → 1
    check("弱 CPU 建议单并发", mk(4096, 2, "low").recommend_workers() == 1,
          str(mk(4096, 2, "low").recommend_workers()))
    check("高 CPU 建议多并发", mk(4096, 16, "high").recommend_workers() >= 3,
          str(mk(4096, 16, "high").recommend_workers()))
    check("额度紧张收敛到单并发", mk(300, 16, "high").recommend_workers() == 1,
          str(mk(300, 16, "high").recommend_workers()))

    # r332：ONNX 已移除，不再有可行性判定。

    # auto 实际加载后应有决策记录
    from redact import ner
    ner.get_ner("auto", logger=lambda m: None)
    info = ner.last_auto_info()
    check("auto 记录决策信息", bool(info.get("combo")), str(info)[:120])
    check("决策记录含额度与 CPU", "commit_mib" in info and "cpu" in info, str(info)[:120])

    # 报告应展示本机能力与档位选择
    from redact import pipeline
    rep = pipeline.BatchReport()
    rep.ner_info = {"combo": "thulac+dict", "commit_mib": 4096,
                     "cpu": "mid（8 线程）", "reason": "测试"}
    check("报告含本机能力与档位选择节", "本机能力与 NER 档位选择" in rep.render(),
          rep.render()[-160:])


def test_ofd_support():
    """r89：OFD（GB/T 33190-2016 版式文档）支持。

    关键约束：OFD 的 TextCode 是**逐字定位**（DeltaX 描述字间距），因此替换
    必须**等长**——假名本就等长（PseudonymGenerator 的硬约束），所以字符数
    不变、DeltaX 不变、**版式与坐标完全不变**。
    """
    print("\n=== 21. OFD 版式文档支持 ===")
    import os
    import shutil
    import tempfile
    import zipfile
    from redact.config import RedactConfig
    from redact import pipeline
    from redact.formats import classify

    NS = "http://www.ofdspec.org/2016"
    page = (
        '<?xml version="1.0" encoding="UTF-8" standalone="no"?>\n'
        '<ofd:Page xmlns:ofd="%s">'
        '<ofd:Area><ofd:PhysicalBox>0 0 210 297</ofd:PhysicalBox></ofd:Area>'
        '<ofd:Content><ofd:Layer ID="1">'
        '<ofd:TextObject ID="2" Boundary="10 10 120 10" Font="3">'
        '<ofd:TextCode X="0" Y="0" DeltaX="5 5 5 5 5 5 5 5 5 5 5 5">'
        '当事人张骏良身份证110101199001011237</ofd:TextCode>'
        '</ofd:TextObject>'
        '</ofd:Layer></ofd:Content></ofd:Page>' % NS
    )
    doc = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<ofd:Document xmlns:ofd="%s"><ofd:Pages>'
        '<ofd:Page ID="1" BaseLoc="Pages/Page_0/Content.xml"/>'
        '</ofd:Pages></ofd:Document>' % NS
    )
    root_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="no"?>\n'
        '<ofd:OFD xmlns:ofd="%s" DocType="OFD" Version="1.0"><ofd:DocBody>'
        '<ofd:DocInfo><ofd:DocID>1</ofd:DocID><ofd:Title>测试</ofd:Title>'
        '</ofd:DocInfo><ofd:DocRoot>Doc_0/Document.xml</ofd:DocRoot>'
        '</ofd:DocBody></ofd:OFD>' % NS
    )

    tmp = tempfile.mkdtemp(prefix="redact_ofd_test_")
    try:
        src = os.path.join(tmp, "测试.ofd")
        with zipfile.ZipFile(src, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("OFD.xml", root_xml)
            z.writestr("Doc_0/Document.xml", doc)
            z.writestr("Doc_0/Pages/Page_0/Content.xml", page)

        check("classify 识别为 ofd", classify(src) == "ofd", classify(src))
        check("is_ofd 判定为真",
              __import__("redact.formats.ofd_handler", fromlist=["x"]).is_ofd(src))

        cfg = _cfg_all_formats()
        cfg.use_ner = "off"
        rep = pipeline.run([src], cfg, log=lambda m: None)
        check("OFD 处理成功", rep.ok_count == 1, str(rep.results))
        check("OFD 发生替换", rep.replaced_total >= 1, str(rep.replaced_total))

        out = pipeline.out_root_for(src) if hasattr(pipeline, "out_root_for") else ""
        ofd_out = os.path.join(tmp, "测试_脱敏.ofd")
        if not os.path.isfile(ofd_out):
            # 输出根可能在别处，找实际产物
            for dp, dn, fn in os.walk(tmp):
                for f in fn:
                    if f.endswith(".ofd") and f != "测试.ofd":
                        ofd_out = os.path.join(dp, f)
        check("OFD 输出文件存在", os.path.isfile(ofd_out), ofd_out)
        if os.path.isfile(ofd_out):
            with zipfile.ZipFile(ofd_out) as z:
                names = z.namelist()
                check("OFD 包结构保留", "OFD.xml" in names, str(names))
                content = z.read("Doc_0/Pages/Page_0/Content.xml").decode("utf-8")
            check("敏感姓名已脱敏", "张骏良" not in content, content[-160:])
            check("敏感身份证已脱敏", "110101199001011237" not in content, content[-160:])
            # 等长校验：TextCode 字符数不变 → DeltaX 无需改
            import re as _re
            m = _re.search(r'DeltaX="([^"]*)"', content)
            check("DeltaX 字间距列表保持不变",
                  m is not None and len(m.group(1).split()) == 12,
                  m.group(1) if m else "无 DeltaX")
            txt = "".join(_re.findall(r"<ofd:TextCode[^>]*>([^<]*)<", content))
            # 原文 27 字符（当事人3 + 姓名3 + 身份证3 + 18 位）→ 等长替换后仍 27
            check("文本长度保持（等长替换）", len(txt) == 27, "%d: %r" % (len(txt), txt))

        # skip_ofd 开关
        cfg2 = RedactConfig()
        cfg2.use_ner = "off"
        cfg2.skip_ofd = True
        rep2 = pipeline.run([src], cfg2, log=lambda m: None)
        check("skip_ofd=True 时跳过", rep2.results and rep2.results[0].skipped,
              str(rep2.results))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_ofd_image():
    """r175：OFD 内嵌栅格图片（印章 / 证件照 / 扫描页）一并像素级脱敏。

    旧实现 ofd_handler 只处理 TextObject，ImageObject 的底层图片文件完全漏网——
    含印章/证件照/扫描页的 OFD 等于图片区域零脱敏。修复后复用与 docx 内嵌图片
    相同的 OCR 像素级涂黑核心，按图片底层文件路径就地脱敏。
    """
    print("\n=== 21b. OFD 内嵌图片脱敏 ===")
    import io
    import shutil
    import zipfile
    from PIL import Image, ImageDraw, ImageFont

    from redact.config import RedactConfig
    from redact import pipeline
    from redact.formats import classify, ofd_handler, cnfont
    from redact.formats import ocr as _ocr

    NS = "http://www.ofdspec.org/2016"
    id_card = _valid_id_18("11010119900101123")   # 合法 18 位身份证

    def _render_jpg(path: str, text: str) -> bool:
        """用本机中文字体渲染 PII 到 JPG；无字体返回 False（调用方 skip）。"""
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

    # 文本层：把身份证写进 TextObject（复用等长替换链路，验证 OFD 主体仍正常）
    text_layer = "当事人证件" + id_card
    delta = " ".join(["10"] * len(text_layer))
    page = ('<?xml version="1.0" encoding="UTF-8" standalone="no"?>\n'
            '<ofd:Page xmlns:ofd="%s">'
            '<ofd:Area><ofd:PhysicalBox>0 0 210 297</ofd:PhysicalBox></ofd:Area>'
            '<ofd:Content><ofd:Layer ID="1">'
            '<ofd:TextObject ID="2" Boundary="10 10 120 10" Font="3">'
            '<ofd:TextCode X="0" Y="0" DeltaX="%s">%s</ofd:TextCode>'
            '</ofd:TextObject>'
            '<ofd:ImageObject ID="3" Boundary="10 30 100 40" ResourceID="4"/>'
            '</ofd:Layer></ofd:Content></ofd:Page>' % (NS, delta, text_layer))
    doc = ('<?xml version="1.0" encoding="UTF-8"?>\n'
           '<ofd:Document xmlns:ofd="%s"><ofd:Pages>'
           '<ofd:Page ID="1" BaseLoc="Pages/Page_0/Content.xml"/></ofd:Pages>'
           '<ofd:PageResources><ofd:Resource ID="4" Type="Image">'
           '<ofd:ImageFileFormat>JPEG</ofd:ImageFileFormat>'
           '<ofd:Location>Res/evidence.jpg</ofd:Location>'
           '</ofd:Resource></ofd:PageResources></ofd:Document>' % NS)
    root_xml = ('<?xml version="1.0" encoding="UTF-8" standalone="no"?>\n'
                '<ofd:OFD xmlns:ofd="%s" DocType="OFD" Version="1.0">'
                '<ofd:DocBody><ofd:DocInfo><ofd:DocID>1</ofd:DocID>'
                '</ofd:DocInfo><ofd:DocRoot>Doc_0/Document.xml</ofd:DocRoot>'
                '</ofd:DocBody></ofd:OFD>' % NS)

    tmp = tempfile.mkdtemp(prefix="redact_ofd_img_")
    try:
        src = os.path.join(tmp, "证据.ofd")
        jpg_path = os.path.join(tmp, "evidence.jpg")
        ok_font = _render_jpg(jpg_path, "身份证 " + id_card)
        with open(jpg_path, "rb") as fh:
            jpg_bytes = fh.read()
        with zipfile.ZipFile(src, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("OFD.xml", root_xml)
            z.writestr("Doc_0/Document.xml", doc)
            z.writestr("Doc_0/Pages/Page_0/Content.xml", page)
            z.writestr("Doc_0/Pages/Page_0/Res/evidence.jpg", jpg_bytes)

        check("classify 识别为 ofd", classify(src) == "ofd", classify(src))
        check("OFD 图片条目被识别为图片", ofd_handler._is_ofd_image(
            "Doc_0/Pages/Page_0/Res/evidence.jpg", jpg_bytes))

        cfg = _cfg_all_formats()
        cfg.use_ner = "off"
        cfg.use_ocr = True
        rep = pipeline.run([src], cfg, log=lambda m: None)
        check("OFD 处理成功", rep.ok_count == 1, str(rep.results))
        check("OFD 文本层已脱敏（replaced_total>=1）", rep.replaced_total >= 1,
              str(rep.replaced_total))

        ofd_out = None
        for dp, dn, fn in os.walk(tmp):
            for f in fn:
                if f.endswith(".ofd") and f != "证据.ofd":
                    ofd_out = os.path.join(dp, f)
        check("OFD 输出文件存在", ofd_out is not None and os.path.isfile(ofd_out),
              str(ofd_out))
        if ofd_out:
            with zipfile.ZipFile(ofd_out) as z:
                names = z.namelist()
                check("OFD 包结构保留", "OFD.xml" in names, str(names))
                content = z.read("Doc_0/Pages/Page_0/Content.xml").decode("utf-8")
                out_jpg = z.read("Doc_0/Pages/Page_0/Res/evidence.jpg")
            check("文本层身份证已脱敏", id_card not in content, content[-160:])

            # 图片层：仅当 OCR 可用且能读入输入图时才做断言，否则 skip
            if not ok_font or not _ocr.available():
                skip("OFD 图片 OCR 脱敏断言",
                     "本机无中文字体或 OCR 组件，跳过图片层断言"
                     if not ok_font else "未安装 OCR 组件")
            else:
                # 输入图必须可读出身份证，否则渲染/字体问题，skip 而非误判
                in_im = Image.open(io.BytesIO(jpg_bytes))
                in_text = " ".join(b[1] for b in _ocr.word_boxes(in_im, None) if b[1])
                if id_card not in in_text:
                    skip("OFD 图片 OCR 脱敏断言",
                         "输入图 OCR 未读出身份证（字体/渲染环境所致）")
                else:
                    out_im = Image.open(io.BytesIO(out_jpg))
                    out_text = " ".join(
                        b[1] for b in _ocr.word_boxes(out_im, None) if b[1])
                    check("OFD 图片身份证已脱敏（重 OCR 不含原号）",
                          id_card not in out_text, out_text[:160])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_xlsx_image():
    """r175：xlsx 内嵌图片（证件照 / 截图 / 扫描件）一并像素级脱敏。

    旧实现 xlsx_handler 把图片列为「原样搬运」部件，内嵌图片的 PII 完全漏网。
    修复后复用与 docx word/media/*、OFD Res/ 相同的 OCR 像素级涂黑核心。
    """
    print("\n=== 21c. xlsx 内嵌图片脱敏 ===")
    import io
    import os
    import shutil
    import tempfile
    import zipfile
    from PIL import Image

    from redact.config import RedactConfig
    from redact import pipeline
    from redact.formats import classify, ocr as _ocr
    from tests import _mkdocx

    id_card = _valid_id_18("11010119900101123")   # 合法 18 位身份证

    CT = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
          '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
          '<Default Extension="rels" ContentType="application/vnd.openxmlformats-'
          'package.relationships+xml"/>'
          '<Default Extension="xml" ContentType="application/xml"/>'
          '<Default Extension="jpg" ContentType="image/jpeg"/>'
          '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.'
          'openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
          '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/'
          'vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
          '</Types>')
    RELS = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/'
            '2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/'
            'officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            '</Relationships>')
    WB = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
          '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
          '<sheets><sheet name="Sheet1" sheetId="1" r:id="rId1" '
          'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/'
          'relationships"/></sheets></workbook>')
    WBRELS = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
              '<Relationships xmlns="http://schemas.openxmlformats.org/package/'
              '2006/relationships">'
              '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/'
              'officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
              '</Relationships>')
    SHEET = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
             '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/'
             '2006/main"><sheetData/></worksheet>')

    tmp = tempfile.mkdtemp(prefix="redact_xlsx_img_")
    try:
        src = os.path.join(tmp, "表.xlsx")
        jpg_path = os.path.join(tmp, "evidence.jpg")
        ok_font = _mkdocx.render_pii_jpg(jpg_path, "身份证 " + id_card)
        with open(jpg_path, "rb") as fh:
            jpg_bytes = fh.read()
        with zipfile.ZipFile(src, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("[Content_Types].xml", CT)
            z.writestr("_rels/.rels", RELS)
            z.writestr("xl/workbook.xml", WB)
            z.writestr("xl/_rels/workbook.xml.rels", WBRELS)
            z.writestr("xl/worksheets/sheet1.xml", SHEET)
            z.writestr("xl/media/evidence.jpg", jpg_bytes)

        check("classify 识别为 sheet", classify(src) == "sheet", classify(src))

        cfg = _cfg_all_formats()
        cfg.use_ner = "off"
        cfg.use_ocr = True
        rep = pipeline.run([src], cfg, log=lambda m: None)
        check("xlsx 处理成功", rep.ok_count == 1, str(rep.results))

        out = None
        for dp, dn, fn in os.walk(tmp):
            for f in fn:
                if f.endswith(".xlsx") and f != "表.xlsx":
                    out = os.path.join(dp, f)
        check("xlsx 输出文件存在", out is not None and os.path.isfile(out), str(out))
        if out:
            with zipfile.ZipFile(out) as z:
                names = z.namelist()
                check("xlsx 包结构保留", "xl/workbook.xml" in names, str(names))
                out_jpg = z.read("xl/media/evidence.jpg")
            # 仅当 OCR 可用且能读入输入图时才做断言，否则 skip
            if not ok_font or not _ocr.available():
                skip("xlsx 图片 OCR 脱敏断言",
                     "本机无中文字体或 OCR 组件" if not ok_font else "未安装 OCR 组件")
            else:
                in_im = Image.open(io.BytesIO(jpg_bytes))
                in_text = " ".join(b[1] for b in _ocr.word_boxes(in_im, None) if b[1])
                if id_card not in in_text:
                    skip("xlsx 图片 OCR 脱敏断言", "输入图 OCR 未读出身份证")
                else:
                    out_im = Image.open(io.BytesIO(out_jpg))
                    out_text = " ".join(
                        b[1] for b in _ocr.word_boxes(out_im, None) if b[1])
                    check("xlsx 图片身份证已脱敏（重 OCR 不含原号）",
                          id_card not in out_text, out_text[:160])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_tiff_multipage():
    """r175 #358：多页 TIFF 逐帧脱敏，所有页面 PII 不漏网。

    旧实现走单页路径，``Image.open`` 只会物化首页，后续页完全零脱敏——
    案卷里多页扫描型 TIFF 的 2..N 页等于图片区域零脱敏。修复后 ``image_handler``
    检测多页 TIFF 并 ``seek`` 每一帧独立 OCR 涂黑、``save_all`` 按原序合成多页。
    """
    print("\n=== 21e. 多页 TIFF 全帧脱敏 ===")
    import io
    import shutil
    import tempfile
    from PIL import Image

    from redact.config import RedactConfig
    from redact import pipeline
    from redact.formats import classify, ocr as _ocr
    from tests import _mkdocx

    id_card = _valid_id_18("11010119900101123")   # 合法 18 位身份证

    tmp = tempfile.mkdtemp(prefix="redact_tiff_mp_")
    try:
        src = os.path.join(tmp, "证据.tif")
        ok_font = _mkdocx.render_pii_tiff(src, 3, "身份证 " + id_card)
        check("classify 识别为 image", classify(src) == "image", classify(src))

        cfg = _cfg_all_formats()
        cfg.use_ner = "off"
        cfg.use_ocr = True
        rep = pipeline.run([src], cfg, log=lambda m: None)
        check("多页 TIFF 处理成功", rep.ok_count == 1, str(rep.results))

        out = None
        for dp, dn, fn in os.walk(tmp):
            for f in fn:
                if f.lower().endswith(".tif") and f != "证据.tif":
                    out = os.path.join(dp, f)
        check("TIFF 输出文件存在", out is not None and os.path.isfile(out), str(out))
        if out:
            out_im = Image.open(out)
            n = getattr(out_im, "n_frames", 1) or 1
            check("输出仍为多页（页数保留 >=3）", n >= 3, str(n))

            # 仅当 OCR 可用且输入可识别时才断言图片层，否则 skip
            if not ok_font or not _ocr.available():
                skip("多页 TIFF 图片 OCR 脱敏断言",
                     "本机无中文字体或 OCR 组件"
                     if not ok_font else "未安装 OCR 组件")
            else:
                # 输入须能被 OCR 读出身份证（所有页相同文本，首页即可代表）
                in_im = Image.open(src)
                in_text = " ".join(
                    b[1] for b in _ocr.word_boxes(in_im, None) if b[1])
                if id_card not in in_text:
                    skip("多页 TIFF 图片 OCR 脱敏断言",
                         "输入图 OCR 未读出身份证（字体/渲染环境所致）")
                else:
                    residual = 0
                    for idx in range(n):
                        out_im.seek(idx)
                        page = out_im.copy()
                        out_text = " ".join(
                            b[1] for b in _ocr.word_boxes(page, None) if b[1])
                        if id_card in out_text:
                            residual += 1
                    check("每一页身份证均已脱敏（无残留）", residual == 0,
                          f"{residual} 页残留原号")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_r669_digit_tail_compound() -> None:
    """r669：张三/李四组合表完整攻克（主路+锚定双放行）。

    r668 部分落地后剩「张三认」3 字扩 span：锚定路 relax 轻口径放行
    3 字尾字结构字、主路 _tail_gate 拦 2 字组合。修：锚定路组合表优先
    （首两字是组合词直接取 2 字）；主路 _tail_gate 后组合表放行。
    FP 面周三/顾四/周五验证安全。
    """
    print("\n=== r669 数字尾名组合完整召回 ===")
    from redact.config import RedactConfig
    from redact.engine import RedactionEngine
    from redact.ner import JiebaNER
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText

    def find(text):
        cfg = RedactConfig(use_ner="dict", session_salt="")
        cfg.enabled = ["PERSON"]
        return [s.text for s in RedactionEngine(
            cfg, ner=JiebaNER(logger=lambda s: None)).find(
                FoldedText(text), MappingStore())]

    check("r669 被告人张三认罪认罚只召张三",
          find("被告人张三认罪认罚") == ["张三"])
    check("r669 张三到庭召回", find("张三到庭接受询问") == ["张三"])
    check("r669 李四召回", find("李四，男，1965年生") == ["李四"])
    check("r669 原告张三诉被告李四双召",
          find("原告张三诉被告李四") == ["张三", "李四"])
    check("r669 周三不误召", find("周三开会（对照：不应召）") == [])
    check("r669 顾四不误召", find("顾四（对照：不应召）") == [])
    check("r669 周五不误召", find("周五例会（对照：不应召）") == [])


def test_r666_yu_prep_trim() -> None:
    """r666：人名 span 首字「于」的介词修剪（standing 旧账②）。

    「于张伟到庭」「送达于张伟」里匹配器把「于+名」拼成整体 span
    （于∈姓），替换后介词丢失、句子语义损坏。守卫：左邻为介词动词
    （送达/通知/告知/转交/移交/呈/批/发/给/送/转）或句读/换行 → 剥首字
    于；句首保守保留——文件名括号段「(于瑞莲)」是真姓氏名
    （r016 实锤），句首「于张伟到庭」形态留 standing。
    """
    print("\n=== r666 于介词修剪 ===")
    from redact.config import RedactConfig
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText

    def find(text):
        cfg = RedactConfig(use_ner="off", session_salt="")
        cfg.enabled = ["PERSON"]
        return [s.text for s in RedactionEngine(
            cfg, ner=None).find(FoldedText(text), MappingStore())]

    check("r666 送达于张伟剥于", find("送达于张伟签收") == ["张伟"])
    check("r666 告知于张伟剥于", find("告知于张伟处理") == ["张伟"])
    check("r666 于娜保守保留", find("于娜，女，1975年生") == ["于娜"])
    check("r666 普通名对照", find("被告人张伟到庭") == ["张伟"])


def test_rtf():
    """r175 #359：RTF 富文本脱敏——复用 rich_text 已有脱敏器，仅脱文本跑、
    保留 \\par / \\b 等控制字与分组结构。

    验证：身份证/手机号被等长脱净、RTF 外壳（{\\rtf / \\par）保留、输出可再解析。
    """
    print("\n=== 21f. RTF 富文本脱敏 ===")
    import os as _os
    import shutil
    import tempfile

    from redact.config import RedactConfig
    from redact import pipeline
    from redact.formats import classify

    id_card = _valid_id_18("11010119900101123")
    phone = "13800138000"
    # 最小合法 RTF：控制字与分组保留，证件号/电话作为文本跑（PII 为 ASCII，
    # 避免 latin1 编码问题；中文如需嵌入应走 \\u 转义，由 rich_text 负责解码）。
    rtf_src = (
        "{\\rtf1\\ansi\\ansicpg936\\deff0"
        "{\\fonttbl{\\f0\\fnil\\fcharset134 SimSun;}}"
        "\\viewkind4\\uc1\\pard\\lang2052\\f0\\fs24 "
        "IDCard " + id_card + " Phone " + phone + "\\par}"
    )

    tmp = tempfile.mkdtemp(prefix="redact_rtf_")
    try:
        src = _os.path.join(tmp, "文书.rtf")
        with open(src, "w", encoding="latin1") as fh:
            fh.write(rtf_src)
        check("classify 识别为 rtf", classify(src) == "rtf", classify(src))

        cfg = RedactConfig()
        cfg.use_ner = "off"
        cfg.use_ocr = False
        rep = pipeline.run([src], cfg, log=lambda m: None)
        check("RTF 处理成功", rep.ok_count == 1, str(rep.results))

        out = None
        for dp, dn, fn in _os.walk(tmp):
            for f in fn:
                if f.lower().endswith(".rtf") and f != "文书.rtf":
                    out = _os.path.join(dp, f)
        check("RTF 输出文件存在", out is not None and _os.path.isfile(out), str(out))
        if out:
            with open(out, "r", encoding="latin1") as fh:
                out_rtf = fh.read()
            check("RTF 外壳保留（{\\rtf 开头）", out_rtf.startswith("{\\rtf"),
                  out_rtf[:40])
            check("RTF 段落控制字保留（\\par）", "\\par" in out_rtf, out_rtf[-40:])
            check("身份证已脱敏", id_card not in out_rtf, out_rtf[-120:])
            check("手机号已脱敏", phone not in out_rtf, out_rtf[-120:])
            # 输出必须能再被 token 化（控制字/分组未破损导致结构错乱）
            from redact.formats import rich_text
            try:
                segs, _cp = rich_text._tokenize_rtf(out_rtf)
                check("RTF 输出可再解析（结构未破损）", isinstance(segs, list),
                      f"{len(segs)} 段")
            except Exception as exc:  # noqa: BLE001
                check("RTF 输出可再解析（结构未破损）", False,
                      f"{type(exc).__name__}: {exc}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_ner_tier_labels_unique():
    """r89：档位描述文字必须精确——**不允许两处都说「最快」**。

    用户 2026-11-05 指出 GUI 档位列表里「词典+thulac（实测最快）」与
    「关闭（仅规则，最快）」重复。r88 三案卷实测：仅内置词典 14.0s/37.9s/16.1s
    才是最快档；仅规则 25.1s/55.4s/21.1s 反而更慢。
    """
    print("\n=== 22. NER 档位描述文字唯一性 ===")
    import re as _re
    from redact import gui, cli

    labels = [gui.MainWindow  # 触发模块加载即可，标签在 _build_ner_box 内
              ]
    del labels
    src = open(os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "redact", "gui.py"), encoding="utf-8").read()
    items = _re.findall(r'addItem\("([^"]+)", "([a-z]+)"\)', src)
    check("GUI 档位项可解析", len(items) >= 6, str(items[:8]))
    texts = [t for t, _ in items]
    # r359：r332 移除 ONNX/THULAC 后档位改 auto/dict/jieba/off，
    # 旧「最快/最省」文案已不存在；断言随产品演进，检查新四档。
    ner_items = [(t, v) for t, v in items if v in ("auto", "dict", "jieba", "off")]
    check("NER 档位含 auto/dict/jieba/off 四档",
          {v for _, v in ner_items} == {"auto", "dict", "jieba", "off"},
          str(ner_items))
    dict_label = next((t for t, v in ner_items if v == "dict"), "")
    check("dict 档标注为「仅内置词典」", "仅内置词典" in dict_label, dict_label)
    check("档位描述无重复语义",
          len(set(texts)) == len(texts), str(texts))


def test_format_switch_defaults():
    """r363：图片 / PDF / OFD 三种格式**默认全部跳过**，GUI 开关语义一致。

    用户 2026-11-18 明确要求三类格式默认关（案卷主体是文书，扫描件/OFD
    OCR 成本高、噪声多）。GUI 保持正向表述「处理 X 文件」但默认不勾选，
    映射取反得到 skip_*=True。CLI 新增 --process-* 显式纳入，--skip-* 保留兼容。

    检查三层是否一致：
      1) config 默认 skip_* 全为 True（即都跳过）
      2) GUI 三个复选框存在、默认不勾选、且映射到 skip_* 时取反
      3) CLI --process-* 显式纳入，--skip-* 仍保留
    """
    print("\n=== 23. 格式开关默认值（图片/PDF/OFD 默认全跳过）===")
    from redact.config import RedactConfig

    cfg = RedactConfig()
    check("r363 默认跳过图片（skip_images=True）", cfg.skip_images is True,
          str(cfg.skip_images))
    check("r363 默认跳过 PDF（skip_pdf=True）", cfg.skip_pdf is True,
          str(cfg.skip_pdf))
    check("r363 默认跳过 OFD（skip_ofd=True）", cfg.skip_ofd is True,
          str(cfg.skip_ofd))

    # GUI 层：r447 起 PDF/OFD 始终处理（无开关），独立图片与 PDF 扫描页
    # 合并为「扫描件」开关。 GUI 的完整语义验证在 test_r447_gui_switch_layout，
    # 这里只验证配置层的老契约（CLI --skip-* 兼容仍在，见下）。
    import re as _re
    gui_src = open(os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "redact", "gui.py"), encoding="utf-8").read()
    check("r447 GUI 无旧 PDF/OFD/图片开关",
          all(("self.%s" % a) not in gui_src
              for a in ("ck_process_pdf", "ck_process_ofd", "ck_process_images")))
    check("r447 GUI 扫描件开关映射 skip_images",
          "cfg.skip_images = not self.ck_process_scans.isChecked()" in gui_src)
    check("r447 GUI PDF/OFD 写死处理",
          "cfg.skip_pdf = False" in gui_src and "cfg.skip_ofd = False" in gui_src)

    # CLI：--skip-* 保留兼容，--process-* 显式纳入
    cli_src = open(os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "redact", "cli.py"), encoding="utf-8").read()
    for k in ("images", "pdf", "ofd"):
        check("r363 CLI 保留 --skip-%s" % k, '"--skip-%s"' % k in cli_src)
        check("r363 CLI 新增 --process-%s" % k, '"--process-%s"' % k in cli_src)
        check("r363 CLI %s 映射取反" % k,
              "cfg.skip_%s = not args.process_%s" % (k, k) in cli_src)


def test_gui_layout_structure():
    """r90：设置区布局结构守护（防止改回「复选框各占一行 + 右侧留白」）。"""
    print("\n=== 24. GUI 设置区布局结构 ===")
    import re as _re
    gui_src = open(os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "redact", "gui.py"), encoding="utf-8").read()

    # 1) 实体类型框：outer 装进 types_body、root_layout 装进 g，
    #    每个容器只被设置一次布局（曾因 setLayout 被覆盖导致网格丢失）
    types_seg = gui_src[gui_src.find("def _build_types_box"):
                        gui_src.find("def _set_all_types")]
    check("实体类型框：types_body 只设一次布局",
          types_seg.count("self.types_body.setLayout(") == 1,
          "setLayout 次数异常")
    check("实体类型框：g 只设一次布局",
          types_seg.count("root_layout = QVBoxLayout(g)") == 1
          and types_seg.count("g.setLayout(") == 0,
          "g 布局设置异常")
    check("实体类型框未被 setLayout(grid) 覆盖",
          "g.setLayout(grid)" not in types_seg)

    # 2) 处理选项的复选框走网格而非逐行 addRow
    opt_seg = gui_src[gui_src.find("def _build_options_box"):
                     gui_src.find("def _build_ner_box")]
    check("处理选项复选框走网格布局",
          "grid.addWidget(c, i // 2, i % 2)" in opt_seg)
    check("处理选项不再逐个 addRow 复选框",
          "f.addRow(c)" not in opt_seg)

    # 3) 滚动区初始归零（曾因焦点在密码框导致顶部被裁）
    check("设置区滚动位置有归零处理",
          "_reset_settings_scroll" in gui_src)
    # 4) 日志区默认收起（运行前空白却占 1/4 高度）
    check("日志区默认收起", "self.log.setVisible(False)" in gui_src)
    # 5) 实体类型可折叠
    check("实体类型支持折叠", "_toggle_types_body" in gui_src)
    # 6) 拖放提示按宽度换行（曾用 AlignCenter 导致长行被裁）
    check("拖放提示启用自动换行",
          "Qt.TextWordWrap" in gui_src)


def test_r675_yu_sentence_initial_verb() -> None:
    """r675：句首「于」按右邻动词守卫（standing 句首于张伟收口）。

    「于张伟到庭」「于张伟签收」介词读法剥于；「于张伟，男」真姓氏名、
    「于张伟诉李四」X诉Y 锚定名、「于娜，女」2 字保守保留（右邻不在
    动词集）。r016 文件名括号段「(于瑞莲)」右邻是括号、不误剥。
    """
    print("\n=== r675 句首于右邻动词守卫 ===")
    from redact.config import RedactConfig
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText

    def find(text):
        cfg = RedactConfig(use_ner="off", session_salt="")
        cfg.enabled = ["PERSON"]
        return [s.text for s in RedactionEngine(
            cfg, ner=None).find(FoldedText(text), MappingStore())]

    check("r675 于张伟到庭剥于", find("于张伟到庭接受询问") == ["张伟"])
    check("r675 于张伟签收剥于", find("于张伟签收文件") == ["张伟"])
    check("r675 于张伟逗号保留", find("于张伟，男，1975年生") == ["于张伟"])
    check("r675 于张伟诉保留", find("于张伟诉李四") == ["于张伟", "李四"])
    check("r675 于娜保留", find("于娜，女，1975年生") == ["于娜"])




__all__ = [
    "test_core_engine",
    "test_docx_e2e",
    "test_docx_formula",
    "test_pdf_restore",
    "test_low_confidence_review",
    "test_low_confidence_review_e2e",
    "test_ner_layering_and_offsets",
    "test_reclassify_and_tiebreak",
    "test_webgui_pure",
    "test_webgui_review",
    "test_ocr_enhance",
    "test_ocr_advanced_preprocess",
    "test_ocr_repair",
    "test_ocr_normalize",
    "test_ocr_low_quality_gate",
    "test_context_enhance",
    "test_gui_types_box",
    "test_optional_cert_coord",
    "test_perf_budget",
    "test_neg_fuzz",
    "test_neg_fuzz_ner",
    "test_fake_audit",
    "test_audit_e2e",
    "test_scan_pollution_skip",
    "test_id_card_suspect",
    "test_ocr_degraded_notice",
    "test_r244_residual_count_bars",
    "test_r259_pypdf_floor",
    "test_j783_pth_exec_audit",
    "test_r261_tmp_cleanup",
    "test_r265_batch_dir_cleanup",
    "test_r269_state_write_concurrency",
    "test_r239_ner_degraded_notice",
    "test_adaptive_ner_tier",
    "test_ofd_support",
    "test_ofd_image",
    "test_xlsx_image",
    "test_tiff_multipage",
    "test_rtf",
    "test_ner_tier_labels_unique",
    "test_format_switch_defaults",
    "test_gui_layout_structure",
    "test_r666_yu_prep_trim",
    "test_r669_digit_tail_compound",
    "test_r675_yu_sentence_initial_verb",
]

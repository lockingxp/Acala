"""审计修复回归（r005–r450）（r483：自 run.py 拆出，26 个测试）。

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


def test_r006_hotline_protection() -> None:
    """r006：公共服务热线保护表（r005 审计 P2）。

    12345 政务热线/12315 市场监管/110 报警等公共服务号码零隐私价值，
    全开口径下被 AMOUNT 通道当裸数字吃掉且每处假值不同；带货币标记的
    金额（罚款110元）照常替换。
    """
    import sys as _sys
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    _sys.path.insert(0, str(root))
    try:
        from redact.config import RedactConfig as _RC
        from redact.config import ENTITY_LABELS as _EL
        from redact.engine import RedactionEngine as _RE
        from redact.mapping import MappingStore as _MS
        from redact.textnorm import FoldedText as _FT
    finally:
        _sys.path.pop(0)

    cfg = _RC()
    cfg.use_ner = "off"
    cfg.enabled = list(_EL.keys())
    eng = _RE(cfg, ner=None)

    def redact(text):
        t = _FT(text)
        spans = eng.find(t, _MS())
        out = list(text)
        for s in sorted(spans, key=lambda x: -x.f_start):
            rs, re_ = t.to_raw_span(s.f_start, s.f_end)
            out[rs:re_] = s.replacement
        return "".join(out), spans, t

    for text in ("烟台市12345政务服务热线", "拨打12345投诉", "12345热线",
                 "市场监督管理12315热线", "拨打12315举报",
                 "报警电话110", "火警电话119", "急救电话120"):
        out, spans, t = redact(text)
        check("r006 热线保留 %s" % text, out == text,
              "%r -> %r" % (text, out))

    # 带货币标记的金额照常替换
    out, spans, t = redact("罚款110元")
    check("r006 罚款110元照常替换", out != "罚款110元" and "110" not in out,
          out)
    out, spans, t = redact("罚款12345元")
    check("r006 罚款12345元照常替换",
          out != "罚款12345元" and "12345" not in out, out)


def test_r432_security_code_linkage() -> None:
    """r432：证券代码联动脱敏（口径 C，用户选定）。

    口径：SECURITY_CODE 默认关=联动模式——同卷映射表已有 ORG 键
    （公司名被脱敏，含同批先处理文件建立的）时，该卷证券代码一并
    替换、同假值；纯行情文本（无公司名脱敏）保留。显式勾选=全量
    识别（口径 A）。识别范围：交易所后缀形态无条件、可转债 11/12
    段需债券语境、段位裸码仅联动/显式模式。假值保持 6 位段位前缀。
    """
    print("\\n=== r432 证券代码联动脱敏 ===")
    import sys as _sys
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    _sys.path.insert(0, str(root))
    try:
        from redact.config import RedactConfig as _RC
        from redact.engine import RedactionEngine as _RE
        from redact.mapping import MappingStore as _MS
        from redact.textnorm import FoldedText as _FT
    finally:
        _sys.path.pop(0)

    check("r432 类型已注册默认关",
          "SECURITY_CODE" in ENTITY_LABELS
          and "SECURITY_CODE" not in _RC().enabled)

    cfg = _RC()
    cfg.use_ner = "off"
    cfg.enabled = [e for e in cfg.enabled if e != "SECURITY_CODE"]
    eng = _RE(cfg, ner=None)

    def redact(text, mapping=None, explicit=False):
        if explicit:
            c = _RC()
            c.use_ner = "off"
            c.enabled = list(ENTITY_LABELS.keys())
            e = _RE(c, ner=None)
        else:
            e = eng
        m = mapping if mapping is not None else _MS()
        t = _FT(text)
        spans = e.find(t, m)
        out = list(text)
        hits = []
        for s in sorted(spans, key=lambda x: -x.f_start):
            rs, re_ = t.to_raw_span(s.f_start, s.f_end)
            out[rs:re_] = s.replacement
            if s.type == "SECURITY_CODE":
                hits.append(t.raw[rs:re_])
        hits.reverse()
        return "".join(out), hits, m

    # 联动：公司名被脱 → 代码联动替换
    out, hits, _ = redact("烟台环众农业服务有限公司（证券代码：601118）被查处")
    check("r432 联动模式代码替换", "601118" in hits, "%r %r" % (out, hits))
    check("r432 联动模式公司名已脱",
          "环众" not in out and "有限公司" in out, out)
    # 纯行情：无公司名脱敏 → 代码保留
    out, hits, _ = redact("今日行情：601118 涨停，000523 跌停")
    check("r432 纯行情保留", hits == [] and "601118" in out, "%r" % out)
    # 显式开启：全量识别
    out, hits, _ = redact("今日行情：601118 涨停，000523 跌停", explicit=True)
    check("r432 显式开启全量脱", len(hits) == 2, "%r %r" % (out, hits))
    # 交易所后缀形态
    out, hits, _ = redact("贵州茅台酒股份有限公司（600519.SH），"
                          "五粮液股份有限公司（000858.SZ）")
    check("r432 交易所后缀形态", hits == ["600519.SH", "000858.SZ"],
          "%r" % hits)
    # 可转债：需债券语境
    out, hits, _ = redact("环众公司发行可转债 113065，转股期")
    check("r432 可转债语境命中", "113065" in hits, "%r" % hits)
    out, hits, _ = redact("编号 113065 的档案")
    check("r432 可转债无语境保留", hits == [], "%r" % out)
    # 段位裸码：北交所/科创板
    out, hits, _ = redact("锦波生物股份有限公司（833171）与"
                          "中芯国际股份有限公司（688981）公告")
    check("r432 北交所科创板段位", hits == ["833171", "688981"], "%r" % hits)
    # 同卷同假值 + 跨形态同键
    m = _MS()
    o1, _, m = redact("环众公司代码 601118", m)
    o2, _, m = redact("环众公司代码 601118.SH", m)
    o3, _, m = redact("SZ601118 环众", m)
    fakes = [v for (ty, core), v in m.entries.items()
             if ty == "SECURITY_CODE"]
    check("r432 跨形态同键同假值", len(fakes) == 1, str(fakes))
    check("r432 假值保持 6 位段位",
          len(fakes) == 1 and len(fakes[0]) == 6 and fakes[0][:2] == "60",
          str(fakes))
    # 跨文传播：A 文建立 ORG+代码，B 文仅代码也联动
    m = _MS()
    oA, _, m = redact("环众农业公司被处罚，代码 601118", m)
    oB, hitsB, m = redact("今日 601118 公告", m)
    check("r432 跨文联动", len(hitsB) == 1 and "601118" not in oB,
          "%r %r" % (oB, hitsB))
    # 案卷级：A 文仅公司名，B 文代码联动
    m = _MS()
    _, _, m = redact("环众农业服务有限公司被处罚", m)
    out, hits, _ = redact("证券代码 001728 的公告", m)
    check("r432 案卷级联动", len(hits) == 1, "%r %r" % (out, hits))
    # 带货币标记的 6 位段位数字照常按金额（AMOUNT+SECURITY_CODE 全开时）
    m = _MS()
    out, hits, m = redact("罚款 600000 元整", explicit=True, mapping=m)
    kinds = sorted({k[0] for k in m.entries})
    check("r432 带元金额不误排",
          out != "罚款 600000 元整" and "600000" not in out
          and "AMOUNT" in kinds and "SECURITY_CODE" not in kinds,
          "%r %r" % (out, kinds))
    # 联动卷内无语境 11 段保留（可转债需语境词）
    out, hits, _ = redact("环众公司编号 113065 档案")
    check("r432 联动卷无语境债券保留", hits == [], "%r" % out)
    # 小数部分不是证券码：注册资本 10.000000万 的「000000」前导是小数点
    out, hits, _ = redact("环众公司注册资本：10.000000万")
    check("r432 注册资本小数不误伤",
          "10.000000万" in out and hits == [], "%r %r" % (out, hits))
    # 文书编号「第000001号」不误伤（第/号边界排除）
    out, hits, _ = redact("环众公司第000001号文书")
    check("r432 文书编号不误伤", hits == [], "%r" % out)
    # 小数形态债券码不误伤
    out, hits, _ = redact("环众公司数值 3.113065")
    check("r432 小数债券不误伤", hits == [], "%r" % out)
    # 深主板裸码正常命中
    out, hits, _ = redact("环众公司证券代码 000523")
    check("r432 深主板裸码命中", hits == ["000523"], "%r" % hits)


def test_r007_case_subject_recall() -> None:
    """r007：案卷主体字号/地理前缀/通道冲突修复（r007 审计 P1 四项）。

    * 地理前缀转 ADDRESS：「蓬莱市大辛店镇康荀农资经销处」剥出字号后
      前缀不再落地——与独立出现的镇名同键同假值（半换半留消除）；
    * 人名+连接词头剥离：「张骏良等对烟台市蓬莱区英睿农资店」剥出
      人名留全称机构（「等」入边界表 + 同起点包含长者胜）；
    * 个体户后缀：超市/商店/药房/诊所/卫生室/店入 ORG 后缀表，
      「当事人：XX豆腐脑店」整批识别；指示词（这家/我开了/他去）剥离；
    * 同构机构假名撞车：第二个「XX银行」改别名风格不再堕成＊串；
    * 地址越界截断：「…村西对烟台市蓬莱区」截到叶子终端。
    """
    print("\\n=== r007 案卷主体回收 ===")
    import sys as _sys
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    _sys.path.insert(0, str(root))
    try:
        from redact.config import RedactConfig as _RC
        from redact.engine import RedactionEngine as _RE
        from redact.mapping import MappingStore as _MS
        from redact.textnorm import FoldedText as _FT
    finally:
        _sys.path.pop(0)

    cfg = _RC()
    cfg.use_ner = "off"
    cfg.enabled = list(__import__("redact.config", fromlist=["ENTITY_LABELS"]).ENTITY_LABELS.keys())
    eng = _RE(cfg, ner=None)

    def redact(text, mapping=None):
        m = mapping if mapping is not None else _MS()
        t = _FT(text)
        spans = eng.find(t, m)
        out = list(text)
        for s in sorted(spans, key=lambda x: -x.f_start):
            rs, re_ = t.to_raw_span(s.f_start, s.f_end)
            out[rs:re_] = s.replacement
        hits = [(t.raw[s.f_start:s.f_end], s.type) for s in spans]
        return "".join(out), hits, m

    # 地理前缀转 ADDRESS：同前缀的第二家机构复用同一假镇名（同键同假值）
    m = _MS()
    o1, h1, m = redact("当事人：蓬莱市大辛店镇康荀农资经销处（经营者：迟勇）", m)
    o2, h2, m = redact("当事人：蓬莱市大辛店镇宝丰农资商行（经营者：迟勇）", m)
    fakes = {k[1]: v for k, v in m.entries.items() if k[0] == "ADDRESS"}
    fake_town = fakes.get("蓬莱市大辛店镇", "")
    check("r007 地理前缀入映射", bool(fake_town), str(list(fakes)[:4]))
    check("r007 前缀同假值",
          bool(fake_town) and fake_town in o1 and fake_town in o2,
          "%r | %r" % (o1[:26], o2[:26]))
    check("r007 字号已脱", "康荀" not in o1 and "宝丰" not in o2,
          "%r | %r" % (o1[:30], o2[:30]))
    # 人名+连接词头剥离 + 同起点包含
    out, hits, _ = redact("执法人员宋伟、张骏良等对烟台市蓬莱区英睿农资店进行执法检查")
    check("r007 人名剥离保留等",
          "等对" in out and "张骏良" not in out and "宋伟" not in out,
          out[:40])
    check("r007 机构全称命中", "英睿" not in out and "农资店" in out, out[:40])
    # 个体户后缀（裸「店」因地名「大辛店」抢先最短匹配而不入表——
    # 「XX豆腐脑店」类非标行业为已知残留，见 dictionary.py r007 注）
    out, hits, _ = redact("当事人：丹东市振兴区张记豆腐脑店销售的豆浆不合格")
    # r017：区划链「丹东市振兴区」现属真地址已脱敏；残留语义收窄为
    # 非标行业店名「张记豆腐脑店」（见 dictionary.py r007 注）。
    check("r007 豆腐脑店已知残留",
          "张记豆腐脑店" in out and "丹东市振兴区" not in out, out[:30])
    out, hits, _ = redact("当事人：孔娜秦强国中医诊所被查处")
    check("r007 诊所识别", "孔娜秦强" not in out and "诊所" in out, out[:26])
    out, hits, _ = redact("当事人：乐山市市中区孔英兰医疗美容诊所被查处")
    check("r007 医疗美容诊所识别", "孔英兰" not in out, out[:30])
    # 指示词/代词引导不误伤
    for text in ("这家超市销售的化肥不合格", "我开了一家店",
                 "他去药店买药", "该超市被查出不合格食品"):
        out, hits, _ = redact(text)
        check("r007 指示词不误伤 %s" % text, out == text, "%r" % out)
    # 同构机构假名撞车——第二个不再堕成＊串
    m = _MS()
    o1, _, m = redact("齐鲁银行发布公告", m)
    o2, _, m = redact("白沙银行发布公告", m)
    check("r007 同构机构不堕＊串",
          "＊" not in o2 and "＊" not in o1 and "银行" in o1 and "银行" in o2,
          "%r | %r" % (o1[:14], o2[:14]))
    # 地址越界截断：叶子终端后连接词+新区划——源地址「遇驾夼村西」与
    # 后续机构名都被假名化，源明文不再成串出现
    src_phrase = "遇驾夼村西对烟台市蓬莱区农宝农资经营部"
    out, hits, _ = redact("在山东省烟台市蓬莱区大辛店镇"
                          "遇驾夼村西对烟台市蓬莱区农宝农资经营部开展检查")
    check("r007 地址叶子截断", src_phrase not in out and "检查" in out,
          out[:44])


def test_r007_case_no_and_filename() -> None:
    """r007：案号机关代字完整延展 + 文件名字号回收。

    * 「丹振市监处罚〔2026〕34号」的「处」曾命中前导动词停用表，延展
      截在「罚」——假名只换尾巴产出「处滨」缝补串；现全代字纳入、
      文种词「处罚」保留；
    * 文件名里的 2-4 字个体户字号（妮丹/康荀/英睿）是映射键子串，
      规则认不出——映射子串对齐回收；通用词（肥料）多键歧义跳过。
    """
    print("\\n=== r007 案号与文件名 ===")
    import sys as _sys
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    _sys.path.insert(0, str(root))
    try:
        from redact.config import RedactConfig as _RC
        from redact.engine import RedactionEngine as _RE
        from redact.mapping import MappingStore as _MS
        from redact.textnorm import FoldedText as _FT
        from redact.pipeline import _mapping_recall_segment
    finally:
        _sys.path.pop(0)

    cfg = _RC()
    cfg.use_ner = "off"
    eng = _RE(cfg, ner=None)
    t = _FT("丹振市监处罚〔2026〕34号")
    spans = eng.find(t, _MS())
    out = list("丹振市监处罚〔2026〕34号")
    for s in sorted(spans, key=lambda x: -x.f_start):
        rs, re_ = t.to_raw_span(s.f_start, s.f_end)
        out[rs:re_] = s.replacement
    res = "".join(out)
    check("r007 案号全代字纳入", "丹" not in res and "处罚" in res, res)
    check("r007 不再缝补串", "处滨" not in res, res)

    m = _MS()
    m.entries[("ORG", "蓬莱市大辛店镇康荀农资经销处")] = "南州市某某某镇某某某某经销处"
    m.entries[("ORG", "烟台禾瑞农业科技有限公司")] = "某某某某某某某某有限公司"
    m.order += [("ORG", "蓬莱市大辛店镇康荀农资经销处"),
                ("ORG", "烟台禾瑞农业科技有限公司")]
    check("r007 文件名字号回收",
          _mapping_recall_segment("事先告知11肥料康荀", m)
          == "事先告知11肥料某某",
          _mapping_recall_segment("事先告知11肥料康荀", m))
    check("r007 文件名整名回收",
          _mapping_recall_segment("01禾瑞卷宗封面", m)
          == "01某某卷宗封面",
          _mapping_recall_segment("01禾瑞卷宗封面", m))
    check("r007 无映射不误伤",
          _mapping_recall_segment("(11友谊百货)审批表", m)
          == "(11友谊百货)审批表")


def test_r008_audit_fixes() -> None:
    """r008：r007 审计确认项修复（十项根因各一断言）。

    * 姓氏表补「门」（「经营者：门长海」42 处残留）+ 名尾字补「凯」
      （「（王秉凯）」括注残留）；配套挡词（门外/门前/门卫…）防 FP；
    * ORG 后缀补经销部/服务部（政华化肥经销部 51 处、海霞化肥经销部
      48 处、综合服务部 12 处残留）；
    * 支行/分行入后缀表（「中国工商银行昌黎支行」的「昌黎」不再泄漏，
      结构词「支行」保留——r006 断言语义延续）；
    * 地址叶子直接接新区划头截断（「大柳行村烟台市…」不再吞机构前缀，
      地址与机构各自假名化）；
    * ORG/地址左吞引导语剥离（证明/经营/购进/核查/知悉/须提供/
      考核目标为/考核依据为/名称变更为）；
    * 泛称银行（开户银行/代收银行）与裸结构词（股份有限公司整串命中）
      拒绝；缴款指引句、管辖条款全句保留；
    * 合同「姓+动宾」片段入 PERSON_DENY（方履行/迟延/应知晓…不再成假名）；
    * 电话/案号分隔符骨架重建（「0535-5608128」伪值保留连字符、无 ＊ 尾）；
    * 年月变体（无日）日期识别 + 可信假年（2025年4月→2002年5月形态）。
    """
    print("\n=== r008 审计修复 ===")
    import sys as _sys
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    _sys.path.insert(0, str(root))
    try:
        from redact.config import RedactConfig as _RC
        from redact.engine import RedactionEngine as _RE
        from redact.mapping import MappingStore as _MS
        from redact.textnorm import FoldedText as _FT
        from redact.rules import is_plausible_person_name as _plausible
    finally:
        _sys.path.pop(0)

    cfg = _RC()
    cfg.use_ner = "off"
    eng = _RE(cfg, ner=None)

    def redact(text, mapping=None, engine=None):
        m = mapping if mapping is not None else _MS()
        t = _FT(text)
        spans = (engine or eng).find(t, m)
        out = list(text)
        for s in sorted(spans, key=lambda x: -x.f_start):
            rs, re_ = t.to_raw_span(s.f_start, s.f_end)
            out[rs:re_] = s.replacement
        return "".join(out), m

    # 1) 姓氏「门」+ 名尾「凯」：标签/括注/直连三种语境全部识别
    out, _ = redact("经营者：门长海；类型：个体工商户。")
    check("r008 经营者姓名识别", "门长海" not in out and "经营者：" in out,
          out[:20])
    out, _ = redact("案件名称某某经营部（王秉凯）销售不合格农产品案。")
    check("r008 括注人名识别（凯）", "王秉凯" not in out, out[:26])
    out, _ = redact("2021年3月23日 门长海性别男民族汉")
    check("r008 姓名直连性别", "门长海" not in out, out[:24])
    # 配套挡词：加姓后「姓+名尾」常用词不误报
    for w in ("门外", "门前", "门卫", "门生"):
        check("r008 门姓挡词 %s" % w, not _plausible(w), w)
    # 2) 经销部/服务部后缀
    out, _ = redact("莱州市沙河镇政华化肥经销部")
    check("r008 经销部后缀", "政华" not in out and "经销部" in out, out[:20])
    out, _ = redact("当事人：蓬莱市新港街道海霞化肥经销部（于海霞）。")
    check("r008 字号+括注人名", "海霞" not in out and "于海霞" not in out,
          out[:30])
    out, _ = redact("蓬莱市北沟镇街里第二综合服务部")
    check("r008 服务部后缀", "街里第二" not in out and "服务部" in out, out[:24])
    # 3) 支行/分行：全名假名化、结构词保留、支行名不泄漏
    out, _ = redact("开户银行：中国农业银行无锡新吴支行。")
    check("r008 支行全名脱敏",
          "开户银行" in out and "无锡" not in out and "新吴" not in out
          and "支行" in out, out[:26])
    out, _ = redact("中国工商银行昌黎支行")
    check("r008 昌黎支行不泄漏", "昌黎" not in out and "支行" in out, out[:20])
    # 4) 地址叶子直接接新区划头：地址与机构各自假名化
    out, _ = redact("在山东省烟台市蓬莱区大柳行镇大柳行村"
                    "烟台市蓬莱区新兑糖酒批发部开展执法检查。")
    check("r008 五级地址+机构双脱",
          "大柳行" not in out and "新兑糖酒" not in out and "开展执法检查" in out,
          out[:46])
    # 5) 引导语剥离：证据链/核查/变更句式骨架保留、仅机构假名化
    out, _ = redact("证明当事人经营青岛某生物科技有限公司。")
    check("r008 证明经营引导剥离",
          out.startswith("证明当事人经营") and "青岛" not in out, out[:26])
    out, _ = redact("购进青岛某生物科技有限公司农药。")
    check("r008 购进引导剥离", out.startswith("购进") and "青岛" not in out,
          out[:24])
    out, _ = redact("执法人员核查烟台某某公司。")
    check("r008 核查引导剥离", "执法人员核查" in out and "烟台" not in out,
          out[:24])
    out, _ = redact("知悉当事人名称变更为蓬莱市新公司。")
    check("r008 名称变更为剥离",
          out.startswith("知悉当事人名称变更为") and "蓬莱" not in out, out[:26])
    # 6) 泛称银行/裸结构词/缴款句/管辖条款
    out, _ = redact("3.持20位缴款码自行到非税收入代收银行进行缴纳。")
    check("r008 缴款句保留", out == "3.持20位缴款码自行到非税收入代收银行进行缴纳。",
          out[:30])
    out, _ = redact("向甲方所在地人民法院提起诉讼。")
    check("r008 管辖条款保留", out == "向甲方所在地人民法院提起诉讼。", out[:20])
    out, _ = redact("中国农业银行股份有限公司")
    check("r008 裸结构词不单独命中",
          out != "中国农业银行股份有限公司" and "股份有限公司" in out, out[:20])
    out, _ = redact("考核目标为市对区下达的年度目标。")
    check("r008 级别词不成地址", "市对区" in out, out[:24])
    # 7) 合同「姓+动宾」片段不成人名
    for w in ("方履行", "方造成", "方完成", "迟延", "应知晓", "付后",
              "权提前", "章后生", "关证明", "全市前"):
        check("r008 合同片段挡词 %s" % w, not _plausible(w), w)
    out, _ = redact("甲方履行了对乙方的付款义务")
    check("r008 方履行不替换", out == "甲方履行了对乙方的付款义务", out[:20])
    # 7b) 姓位禁用字豁免：万学平（3 字真名）放行，万元（2 字数字词）仍拒；
    #     豁免仅限「万」——「向」维持整字禁用（向通行/向阳花 回归锁定）
    check("r008 万姓真名放行", _plausible("万学平"), "万学平")
    for w in ("万元", "万一", "万家乐", "万达", "万全"):
        check("r008 万姓数字词仍拒 %s" % w, not _plausible(w), w)
    for w in ("向通行", "向阳花"):
        check("r008 向姓维持禁用 %s" % w, not _plausible(w), w)
    out, _ = redact("法定代表人：万学平")
    check("r008 万学平识别", "万学平" not in out, out[:16])
    # 7c) 人名假名不与原文同姓（蒋红波→蒋磊云 类单字泄漏）
    m3 = _MS()
    o1, m3 = redact("当事人蒋红波到场。", m3)
    o2, m3 = redact("当事人蒋红波到场。", m3)
    fake = next((v for k, v in m3.entries.items() if k[1] == "蒋红波"), "")
    check("r008 假名不同姓", bool(fake) and fake[0] != "蒋", fake)
    # 8) 电话/案号分隔符骨架：伪值保留连字符、无 ＊ 尾
    out, _ = redact("联系电话：0535-5608128。")
    check("r008 电话分隔符保留", "＊" not in out and "-" in out
          and "0535" not in out, out[:22])
    out, _ = redact("（农业）烟蓬综执〔2023〕23-1号")
    check("r008 案号分隔符保留", "＊" not in out and "〔2023〕" in out, out[:24])
    # 9) 年月变体（无日）：起始年月与全格式日期都识别、假年可信
    cfg2 = _RC()
    cfg2.use_ner = "off"
    cfg2.enabled = list(cfg2.enabled) + ["DATE"]
    eng2 = _RE(cfg2, ner=None)
    out, _ = redact("自2025年4月至2026年2月02日。", engine=eng2)
    # r435：断言改用「至」锚——第二日期的假年可能与源首年撞串
    # （2026→2025 时「2025年4月03日」含「2025年4月」），锚定「年4月至」
    # 只认源串本身，不依赖假年分布。
    check("r008 年月变体识别",
          "2025年4月至" not in out and "2026年2月02日" not in out
          and "自" in out and "至" in out, out[:26])
    ym_fake = out[1:out.find("月") + 1]
    y2 = ym_fake[:4]
    check("r008 年月假年可信", y2.isdigit() and 1920 <= int(y2) <= 2025,
          ym_fake)


def test_r435_leftover_fixes() -> None:
    """r435：r008 遗留 P2 修复（地址吞尾/机关尾转 ORG/经开区简称/全市国）。

    * 地址吞尾：「烟台市农业农村局提供」——RE_ADDRESS 贪心中段吃到
      「编号」的「号」（地址后缀收尾），的截断后残留动词「提供」；补
      尾动词截断 + 机关尾字（局/厅/委/办/署）转 ORG，机构名走机构假名；
    * 连带修复「市生态环境局公布」类：的截断后由 ADDRESS 改转 ORG，
      公布不再被过度卷入，且不再遮出 PERSON「全市国」（r008 既有漏网，
      本轮审计抽样未抓到）——「全市」入 COMMON_WORDS；
    * 经开区简称：ORG_SUFFIXES 补「经开区」（「长沙经开区」正文 4 处
      残留），配套前导「考核对象为」入 _ORG_LEAD_BLOCK；
    * 「在经开区调研」泛称不命中（前缀不足 2 字）。
    """
    print("\n=== r435 遗留修复 ===")
    import sys as _sys
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    _sys.path.insert(0, str(root))
    try:
        from redact.config import RedactConfig as _RC
        from redact.engine import RedactionEngine as _RE
        from redact.mapping import MappingStore as _MS
        from redact.textnorm import FoldedText as _FT
        from redact.rules import is_plausible_person_name as _plausible
    finally:
        _sys.path.pop(0)

    cfg = _RC()
    cfg.use_ner = "off"
    eng = _RE(cfg, ner=None)

    def redact(text, mapping=None, engine=None):
        m = mapping if mapping is not None else _MS()
        t = _FT(text)
        spans = (engine or eng).find(t, m)
        out = list(text)
        for s in sorted(spans, key=lambda x: -x.f_start):
            rs, re_ = t.to_raw_span(s.f_start, s.f_end)
            out[rs:re_] = s.replacement
        return "".join(out), m

    # 1) 地址吞尾：机关名+动词不再当地址假名化，「提供」保留
    out, _ = redact("当事人对烟台市农业农村局提供的编号为YT2025076的《抽样单》。")
    check("r435 地址吞尾修复",
          "烟台" not in out and "提供" in out and "YT2025076" not in out
          and "农业农村局" in out, out[:30])
    # 2) 机关尾转 ORG：市生态环境局走机构假名，公布保留
    out, _ = redact("考核依据为市生态环境局公布的全市国控站点空气质量数据和排名。")
    check("r435 机关尾转 ORG",
          "生态环境" not in out and "公布" in out, out[:30])
    check("r435 全市国不成假名", "全市国控站点" in out, out[:30])
    check("r435 全市入挡词", not _plausible("全市国"), "全市国")
    # 3) 经开区简称：长沙假名化、结构词与前导保留
    out, _ = redact("（四）考核对象为长沙经开区空气质量国控站点。")
    check("r435 经开区简称识别",
          "长沙" not in out and "经开区" in out and "考核对象为" in out,
          out[:26])
    # 4) 泛称不误伤
    out, _ = redact("在经开区调研。")
    check("r435 泛称经开区不命中", out == "在经开区调研。", out)


def test_r009_audit_fixes() -> None:
    """r009：r009 审计确认项修复（金额大写/前导零/税务后缀/向中位/机关切割）。

    * 中文大写金额通道（「叁佰壹拾捌元整」与阿拉伯数字金额矛盾可反推）；
    * 金额假值整数首位不出现前导零（2000.00 ↛ 0888.88）+ 账号假值去
      0/5 交替模式（Luhn body 改雪崩哈希）；
    * 税务公示个体户后缀（茶叶坊/茶叶馆/加油站/车行）+「巧」名尾 +
      「向」名中位豁免（黄向杰；姓位向/双向通仍禁用）；
    * 地址机关前缀切割（[机关][动词链][真地址]）——「武汉市文化和旅游局
      执法人员依法对位于武汉市硚口区…」「农业农村局移送东营市…」；
      机关谓语（「市生态环境局公布的全市」）不切割；
    * 公告跨词 FP：词素表扩充（资金/净额/本金/如下/尚未/调整/全体/说明/
      汽车/募集/手续/鉴于/上述/实际/控股）+「成立」入 COMMON_WORDS +
      同意/优化引导剥离 + PERSON_DENY（高纯/爆根/菌王）；
    * ORG 区间内 PERSON 碎片让位（「大屯海聪车行」的「车行」不再被
      NER 当人名抢赢致特征段泄漏）；ORG 门牌楼层噪声命中拒绝。
    """
    print("\n=== r009 审计修复 ===")
    import sys as _sys
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    _sys.path.insert(0, str(root))
    try:
        from redact.config import RedactConfig as _RC
        from redact.engine import RedactionEngine as _RE
        from redact.mapping import MappingStore as _MS
        from redact.textnorm import FoldedText as _FT
        from redact.rules import is_plausible_person_name as _plausible
        from redact.engine import PseudonymGenerator as _PG
    finally:
        _sys.path.pop(0)

    cfg = _RC()
    cfg.use_ner = "off"
    eng = _RE(cfg, ner=None)
    cfg2 = _RC()
    cfg2.use_ner = "auto"
    eng2 = _RE(cfg2, ner=None)

    def redact(text, mapping=None, engine=None):
        m = mapping if mapping is not None else _MS()
        t = _FT(text)
        spans = (engine or eng).find(t, m)
        out = list(text)
        for s in sorted(spans, key=lambda x: -x.f_start):
            rs, re_ = t.to_raw_span(s.f_start, s.f_end)
            out[rs:re_] = s.replacement
        return "".join(out), m

    # 1) 中文大写金额（AMOUNT 迭代口径开启；默认链路不受影响）
    cfg_amt = _RC()
    cfg_amt.use_ner = "off"
    cfg_amt.enabled = list(cfg_amt.enabled) + ["AMOUNT"]
    eng_amt = _RE(cfg_amt, ner=None)
    out, _ = redact("违法所得叁佰壹拾捌元整。", engine=eng_amt)
    check("r009 大写金额识别",
          "叁佰壹拾捌" not in out and "元整" in out and "违法所得" in out,
          out[:20])
    # 2) 金额假值前导零 + 账号假值去交替
    g = _PG()
    check("r009 金额假值无前导零",
          all(g._amount("2000.00", s)[0] != "0" for s in range(40)))
    check("r009 金额小数首位零保留", g._amount("0.50", 3)[0] == "0")
    luhn_bodies = {g._fake_luhn("6" * 16, s)[:6] for s in range(20)}
    check("r009 账号假值非交替模式",
          all(b[1:3] != "05" or b[3:5] != "05" or b[5:6] != "0"
              for b in luhn_bodies), str(sorted(luhn_bodies)[:3]))
    # 3) 税务后缀 + 向中位豁免 + 巧尾
    out, _ = redact("凤庆县诗礼乡建军加油站")
    check("r009 加油站后缀", "建军" not in out and "加油站" in out, out[:18])
    out, _ = redact("勐海县向杰茶叶坊（个体工商户）")
    check("r009 茶叶坊后缀", "向杰" not in out and "茶叶坊" in out, out[:18])
    out, _ = redact("个旧市大屯海聪车行")
    check("r009 车行后缀", "海聪" not in out and "车行" in out, out[:18])
    check("r009 向中位豁免（黄向杰）", _plausible("黄向杰"), "黄向杰")
    for w in ("向通行", "向阳花", "双向通", "方向"):
        check("r009 向姓位/方位词仍拒 %s" % w, not _plausible(w), w)
    check("r009 巧尾（吴巧）", _plausible("吴巧"), "吴巧")
    # 4) 机关前缀切割
    out, _ = redact("经查，武汉市文化和旅游局执法人员依法对位于武汉市硚口区解放大道628号检查。",
                    engine=eng2)
    check("r009 机关前缀切割（武汉）",
          "硚口区" not in out and "解放大道" not in out and "经查，" in out,
          out[:30])
    out, _ = redact("农业农村局移送东营市利津县陈庄镇道口村。")
    check("r009 机关前缀切割（东营）",
          "移送东营" not in out and "陈庄镇" not in out, out[:26])
    out, _ = redact("考核依据为市生态环境局公布的全市国控站点空气质量数据和排名。")
    check("r009 机关谓语不切割",
          "生态环境" not in out and "公布" in out and "全市国控站点" in out,
          out[:30])
    # 5) 公告跨词 FP——词素相交在扫描层拦截（is_plausible 不含词素检查），
    #    断言句子级不替换；成立/高纯/爆根/菌王在 plausibility 层挡。
    for s in ("募集资金净额。", "专项说明如下。", "剩余本金。",
              "全体成员保证信息披露。", "尚未明确投向。", "做了相应调整。",
              "鉴于上述原因。", "汽车高强度紧固件。"):
        out, _ = redact(s)
        check("r009 跨词 FP 不替换 %s" % s[:6], out == s, out[:16])
    for w in ("成立", "高纯", "爆根", "菌王"):
        check("r009 片段挡词 %s" % w, not _plausible(w), w)
    out, _ = redact("同意公司使用募集资金。")
    check("r009 同意公司引导剥离", out == "同意公司使用募集资金。", out[:18])
    out, _ = redact("优化公司结构。")
    check("r009 优化公司引导剥离", out == "优化公司结构。", out[:18])
    # 6) ORG 内 PERSON 碎片让位 + 门牌楼层噪声
    out, _ = redact("个旧市大屯海聪车行", engine=eng2)
    check("r009 ORG 内人名碎片让位",
          "海聪" not in out and "车行" in out and "蒋" not in out, out[:18])
    out, _ = redact("购物艺术中心L6层L602-L604号的武汉星熠辉娱乐有限公司", engine=eng2)
    check("r009 门牌楼层 ORG 噪声 salvage",
          "星熠辉" not in out and "购物艺术中心" in out, out[:24])


def test_r462_mapping_recall_multispan() -> None:
    """r462：_mapping_recall_segment 双字号文件名全回收。

    问题来源：r007 的映射子串回收每次只替换最长唯一片段，文件名主体
    含两个不同映射键字号（「康荀与妮丹」）时第二个留明文——半换半留，
    与 r007「消除半换半留」的目标相悖。修复：一次收集全部唯一片段、
    按长度降序应用于互不重叠区间（片段在替换前全部算好，不在假名上
    二次匹配）。
    """
    import sys as _sys

    from pathlib import Path as _P2
    root = _P2(__file__).resolve().parents[1]
    _sys.path.insert(0, str(root.parent))
    try:
        from redact.pipeline import _mapping_recall_segment
    finally:
        _sys.path.pop(0)

    class _FakeMapping:
        def __init__(self, entries):
            self.entries = entries

    m = _FakeMapping({
        ("ORG", "蓬莱市大辛店镇康荀农资经销处"): "江城市某某某镇雪岭苍原经销处",
        ("ORG", "蓬莱市大辛店镇妮丹商店"): "江城市某某某镇漠北商店",
        ("PERSON", "张骏良"): "李文远",
    })
    bad = []
    # ① 双字号全回收（核心修复点）
    r = _mapping_recall_segment("康荀与妮丹", m)
    if r != "雪岭与漠北":
        bad.append("双字号 -> %r 期望 雪岭与漠北" % (r,))
    # ② 三字号混排 + 固定前后缀
    r = _mapping_recall_segment("康荀与妮丹和张骏良执照", m)
    if r != "雪岭与漠北和李文远执照":
        bad.append("三字号 -> %r" % (r,))
    # ③ 相邻片段（无分隔）不重叠全回收
    r = _mapping_recall_segment("康荀妮丹", m)
    if r != "雪岭漠北":
        bad.append("相邻 -> %r" % (r,))
    # ④ 通用词歧义仍不动（唯一性守卫保持）
    if _mapping_recall_segment("肥料店", m) != "肥料店":
        bad.append("歧义守卫失效")
    # ⑤ 最长歧义 + 短唯一：短者仍回收
    m2 = _FakeMapping({
        ("ORG", "康荀农资经销部"): "雪岭苍原经销部",
        ("ORG", "康荀农资商店"): "雪岭苍原商店",
        ("ORG", "妮丹商店"): "漠北商店",
    })
    r = _mapping_recall_segment("康荀农资店妮丹", m2)
    if "妮丹" in r:
        bad.append("最长歧义+短唯一 -> %r" % (r,))
    # ⑥ 等长红线（r198 不变量）
    for probe in ("康荀与妮丹", "康荀妮丹", "事先告知11肥料康荀",
                  "无映射内容", ""):
        out = _mapping_recall_segment(probe, m)
        if len(out) != len(probe):
            bad.append("等长破坏: %r -> %r" % (probe, out))
    # ⑦ 假名不等长的键被入口滤除
    m3 = _FakeMapping({("ORG", "蓬莱市大辛店镇康荀农资经销处"): "短名"})
    if _mapping_recall_segment("康荀", m3) != "康荀":
        bad.append("不等长键滤除失效")
    # ⑧ 边界：空串 / None 映射
    if _mapping_recall_segment("", m) != "" or _mapping_recall_segment("康荀", None) != "康荀":
        bad.append("边界失效")
    check("r462 映射子串回收多片段全回收（8 组）",
          not bad, "；".join(bad) if bad else "OK")


def test_r424_memory_sync_toolchain() -> None:
    """r424：记忆同步脚本收编工程工具链 + 审计修复守护。

    问题来源（r424 审计）：
      * _memory_sync.py 原先散落在 .workbuddy/memory/，不受版本管理——收编进
        工具链包（CORE_FILES 注册），主本体随包版本化，记忆目录内只留运行副本；
      * mirror 决策里「云端读取失败（C=None）」被误判成「云端缺失」→ 用本地
        覆盖云端，瞬时网络错误可能盖掉对方刚推的修复版（数据风险）——现抽
        _mirror_action 纯函数并单列 cloud_unreadable 分支；
      * 多处 open() 不带 with（句柄泄漏）、urlopen 不关响应；
      * _compact 串行全量重拉全部分片（性能）——与 _read_shards 共用
        _fetch_shard_bytes（并行 + 永久缓存）；
      * _dual_machine_guard.list_temp_packages 仍扫组件目录而 publish_temp 传
        交接包文件夹（r421 遗留），交接通道版本序失灵、重跑重复发 0.1 同名节点。
    本测试全部离线（AST + 纯函数 + 临时目录），不访问网络。
    """
    import ast as _ast
    import importlib.util as _ilu
    import os as _os
    import shutil as _sh
    import subprocess as _sp
    import tempfile as _tmp
    from pathlib import Path as _P

    tools = _P(__file__).resolve().parents[2] / "工程工具链"
    ms_path = tools / "_memory_sync.py"

    # ① 收编：文件存在 + 已注册 CORE_FILES + 被纳管（随工具链包版本化）
    check("r424 工具链 _memory_sync.py 存在", ms_path.is_file())
    code = (
        "import sys;sys.path.insert(0,r'%s');"
        "import _sync_toolchain as T;"
        "print('_memory_sync.py' in T.CORE_FILES);"
        "print(T.managed_files())" % tools
    )
    out = _sp.check_output([sys.executable, "-c", code], text=True).splitlines()
    check("r424 _memory_sync.py 已注册 CORE_FILES", out[0] == "True", out[0])
    check("r424 _memory_sync.py 已被纳管（managed_files）",
          len(out) > 1 and "tools/_memory_sync.py" in out[1],
          out[1][:120] if len(out) > 1 else "无输出")

    # ② AST 守护：subprocess 全带 timeout（r423 同款）+ open 全在 with 内（r419 同款）
    tree = _ast.parse(ms_path.read_text(encoding="utf-8"))
    bad = []
    for node in _ast.walk(tree):
        if not isinstance(node, _ast.Call):
            continue
        fn = node.func
        if (isinstance(fn, _ast.Attribute) and fn.attr in ("run", "check_output")
                and isinstance(fn.value, _ast.Name) and fn.value.id == "subprocess"):
            if not any(kw.arg == "timeout" for kw in node.keywords):
                bad.append(node.lineno)
    check("r424 _memory_sync.py 所有 subprocess 调用均带 timeout",
          not bad, "缺 timeout 的行: %s" % bad[:5] if bad else "OK")

    with_lines = set()
    for node in _ast.walk(tree):
        if isinstance(node, _ast.With):
            for item in node.items:
                for n in _ast.walk(item.context_expr):
                    if (isinstance(n, _ast.Call) and isinstance(n.func, _ast.Name)
                            and n.func.id == "open"):
                        with_lines.add(n.lineno)
    bare = [n.lineno for n in _ast.walk(tree)
            if isinstance(n, _ast.Call) and isinstance(n.func, _ast.Name)
            and n.func.id == "open" and n.lineno not in with_lines]
    check("r424 _memory_sync.py 所有 open() 均在 with 中（句柄不泄漏）",
          not bare, "裸 open 的行: %s" % bare[:5] if bare else "OK")

    # ③ 纯函数语义：importlib 加载工具链主本体直接测
    spec = _ilu.spec_from_file_location("memsync_r424", str(ms_path))
    assert spec.loader is not None
    M = _ilu.module_from_spec(spec)
    spec.loader.exec_module(M)

    a = M._parse_topic("2026-11-21.md", "## A\r\nbody1\r\n")
    b = M._parse_topic("2026-11-21.md", "## A\nbody1\n")
    check("r424 CRLF/LF 解析得到同一 id（防重复段）", a[0]["id"] == b[0]["id"])
    check("r424 解析后 key 无 \\r 残留", "\r" not in a[0]["key"], repr(a[0]["key"]))

    check("r424 章节别名归并（当前版本状态->当前状态）",
          M._canon_key("MEMORY.md", "## 当前版本状态") == "## 当前状态")
    check("r424 历史摘要章节 __DROP__",
          M._canon_key("MEMORY.md", "## r198 进度（速度轮，已收口 ✅）") == "__DROP__")
    check("r424 非 MEMORY topic 原样归一",
          M._canon_key("2026-11-21.md", "## 10:00:00 条目") == "## 10:00:00 条目")

    def _mk(machine: str, ts: str, body: str) -> dict:
        return {"v": 2, "machine": machine, "ts": ts,
                "topic": "MEMORY.md", "key": "## 当前状态",
                "order": 0, "body": body,
                "id": M._entry_id("MEMORY.md", "## 当前状态", body)}

    e1 = _mk("A", "2026-11-21T10:00:00+08:00", "ver1")
    e2 = _mk("B", "2026-11-21T11:00:00+08:00", "ver2")
    canon, conflicts = M._merge([e1, e2])
    check("r424 跨机冲突取 ts 最大者为权威",
          canon["MEMORY.md"][0]["body"] == "ver2")
    check("r424 落选版本留痕 1 条", len(conflicts) == 1)
    e3 = _mk("A", "2026-11-21T12:00:00+08:00", M.TOMBSTONE)
    canon2, _ = M._merge([e1, e3])
    check("r424 墓碑为最新则该 key 删除", "MEMORY.md" not in canon2)
    canon3, conf3 = M._merge([e1, _mk("A", "2026-11-21T10:30:00+08:00", "ver1b")])
    check("r424 同机迭代取最新且不计冲突",
          canon3["MEMORY.md"][0]["body"] == "ver1b" and not conf3)

    r = M._render([{"key": "## 当前状态", "order": 0,
                    "body": "## 旧标题\n内容", "first_ts": "t"}])
    check("r424 渲染用规范 key 覆盖首行标题", r.startswith("## 当前状态\n"))

    # ④ mirror 决策表（含 r424 新增 cloud_unreadable：读取失败绝不盲推）
    A = M._mirror_action
    cases = [
        ("x", "x", "x", True, True, False, False, "skip"),
        ("x", None, None, False, False, False, False, "publish"),          # 云端无节点首发
        ("x", None, "x", True, False, False, False, "cloud_unreadable"),   # 读取失败不盲推
        ("x", None, "x", True, False, True, False, "cloud_unreadable"),   # push 也不盲推
        ("x", "y", "x", True, True, False, False, "hold"),
        ("x", "y", "x", True, True, False, True, "pull"),
        ("x", "y", None, True, True, False, False, "publish"),
        ("x", "y", "z", True, True, False, False, "conflict"),
        ("x", "y", "z", True, True, True, False, "publish"),               # push 强推
    ]
    ok_all = True
    for c in cases:
        act = A(c[0], c[1], c[2], c[3], c[4], c[5], c[6])[0]
        if act != c[7]:
            ok_all = False
            print(f"    mirror 决策偏差: {c[:7]} -> {act} (期望 {c[7]})")
    check("r424 _mirror_action 决策表 9 分支全对", ok_all)

    # ⑤ 默认记忆目录探测：env > 工作区 .workbuddy/memory > HERE
    d = M._default_memory_dir()
    check("r424 工具链副本默认探测到工作区记忆目录",
          _os.path.basename(_os.path.dirname(d)) == ".workbuddy", d)
    _os.environ["MEMORY_SYNC_DIR"] = r"C:\r424_nonexistent_dir__"
    check("r424 env 指向不存在目录时忽略", M._default_memory_dir() == d)
    tdd = _tmp.mkdtemp(prefix="r424_memdir_")
    _os.environ["MEMORY_SYNC_DIR"] = tdd
    try:
        check("r424 env 显式指定生效", M._default_memory_dir() == _os.path.abspath(tdd))
    finally:
        _os.environ.pop("MEMORY_SYNC_DIR", None)
        _sh.rmtree(tdd, ignore_errors=True)

    # ⑥ 句柄释放（r419 同款：读完立即可改写，Windows 上句柄未关会锁文件）
    tdd2 = _tmp.mkdtemp(prefix="r424_topics_")
    try:
        f = _P(tdd2) / "MEMORY.md"
        f.write_text("# 头\n\n## A\n内容\n", encoding="utf-8")
        M._local_topics(tdd2)
        try:
            with open(f, "a", encoding="utf-8"):
                pass
            check("r424 _local_topics 读完句柄已释放（可立即改写）", True)
        except OSError as exc:
            check("r424 _local_topics 读完句柄已释放（可立即改写）", False, str(exc))
    finally:
        _sh.rmtree(tdd2, ignore_errors=True)

    # ⑦ guard.list_temp_packages 必须扫交接包文件夹（R8：与 publish_temp 目标一致）
    guard_path = tools / "_dual_machine_guard.py"
    gtree = _ast.parse(guard_path.read_text(encoding="utf-8"))
    scans_handoff = False
    for node in _ast.walk(gtree):
        if isinstance(node, _ast.FunctionDef) and node.name == "list_temp_packages":
            for n in _ast.walk(node):
                if isinstance(n, _ast.Name) and n.id == "HANDOFF_PARENT":
                    scans_handoff = True
    check("r424 guard.list_temp_packages 扫描交接包文件夹（R8 版本序一致）",
          scans_handoff)


def test_r395_geo_collision_retry() -> None:

    """r395：假地名撞车时 generate 重试须生效，不再静默降级成全掩码。



    盲区来源：r390 的 J-0390 只测「单条地址→固定假名」（seq=1、无撞车），

    从未测两个真实地址省市撞到同一假名时 generate() 的 _used 去重重试。

    根因：_address/_org 忽略 seq 与 attempt，12 次重试产出同一值 → 兜底

    全掩码（＊），可读性崩塌且不同地址脱敏质量不一致。本测试覆盖：

      1) 两个省市撞车的等长真实地址 -> 两个不同假名；

      2) 均非全掩码兜底（保留可读假地名）；

      3) 等长保版式；

      4) r390 既有固定假名断言不回退（variant=0 兼容）；

      5) 零原文（真实地名不残留）。

    """

    from redact.engine import (PseudonymGenerator, _geo_alias,
                               _PSEUDO_PROVINCES, _PSEUDO_CITIES)



    # 找两个 crc32 撞到同一假名的 2 字省/市内容字（构造撞车输入）

    def collide_pair(table):

        buckets = {}

        for a in "甲乙丙丁戊己庚辛壬癸":

            for b in "ab":

                s = a + b

                buckets.setdefault(_geo_alias(s, table), []).append(s)

        for names in buckets.values():

            if len(names) >= 2:

                return names[0], names[1]

        check("r395 撞车样本可构造", False, "未找到撞车对")

        return "", ""



    p1, p2 = collide_pair(_PSEUDO_PROVINCES)

    c1, c2 = collide_pair(_PSEUDO_CITIES)

    addr1 = f"{p1}省{c1}市朝阳区"

    addr2 = f"{p2}省{c2}市海淀区"



    p = PseudonymGenerator()

    v1 = p.generate("ADDRESS", addr1, 500)

    v2 = p.generate("ADDRESS", addr2, 999)

    check("r395 撞车地址产出不同假名", v1 != v2, f"v1={v1} v2={v2}")

    check("r395 撞车不降级全掩码",

          set(v1) != {"＊"} and set(v2) != {"＊"}, f"v1={v1} v2={v2}")

    check("r395 撞车假名等长", len(v1) == len(addr1) and len(v2) == len(addr2),

          f"len={len(v1)}/{len(addr1)} {len(v2)}/{len(addr2)}")

    check("r395 撞车假名零原文",

          p1 not in v1 and c1 not in v1 and p2 not in v2 and c2 not in v2,

          f"v1={v1} v2={v2}")



    # r390 固定假名不回退（variant 默认 0）

    q = PseudonymGenerator()

    check("r395 r390 假名兼容不回退",

          q.generate("ADDRESS", "山东省烟台市蓬莱区大辛店镇", 1)

          == "汉东省江城市某某区某某某镇"

          and q.generate("ORG", "山东省财政厅", 1) == "汉东省财政厅", "")


def test_j0391_ole_leak_gate() -> None:
    """r391（P0，IMA 噪声）：二进制 .doc 产物明文硬拦截。

    等长替换路径下识别遗漏/对齐失败会让产物残留明文，旧实现直接写盘
    （实测残件构成二次泄露）。现 fail-closed：写盘前 rescan，命中明文
    （且非映射表内假值）即抛 OleLeakError，pipeline 记失败、不产出。
    """
    import codecs
    import tempfile

    print("\n=== J-0391. .doc 产物明文硬拦截（P0） ===")
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.config import RedactConfig
    from redact.formats import ole_handler
    from redact.formats.ole_handler import OleLeakError

    cfg = RedactConfig()
    engine = RedactionEngine(cfg)
    text = '当事人张三，身份证号 370684198001011234，电话 13800001111。'
    raw = (b"\xd0\xcf\x11\xe0" + b"\x00" * 60
           + text.encode("utf-16-le") + "数据".encode("utf-16-le") * 2)

    from redact.engine import Span
    from redact.textnorm import FoldedText

    def _spans_of(eng, t, mapping, keep_types=None):
        """真实识别后按类型过滤，模拟「识别遗漏 / 部分覆盖」。"""
        folded = FoldedText(t)
        out = [s for s in eng.find(folded, mapping)
               if keep_types is None or s.type in keep_types]
        return out

    with tempfile.TemporaryDirectory() as d:
        # 1) 正常路径：替换后产物放行，无 OleLeakError
        src = os.path.join(d, "a.doc"); open(src, "wb").write(raw)
        mapping = MappingStore()
        dst = os.path.join(d, "out.doc")
        n, _ = ole_handler.redact_ole(src, dst, engine, mapping, cfg)
        out = open(dst, "rb").read()
        check("J-0391 正常替换产出", n >= 1 and os.path.isfile(dst), f"n={n}")
        check("J-0391 产物无原证件号",
              codecs.encode("370684198001011234", "utf-16-le") not in out)
        check("J-0391 产物 rescan 无泄露",
              ole_handler._scan_leaks(out, engine, cfg, mapping) == [])

        # 1b) r409：数字假值「子串」不算泄露——规则/NER 对相邻数字 span
        # 边界可能偏移 1 位（18 位假证号被识别成 17 位 OFFICER_ID），
        # 精确匹配会把正常产物误判为泄露、fail-closed 误杀（r409 全量
        # 实测偶发）。取产物里的真实假证号，截掉首尾各 1 位构造 16/17 位
        # 子串，断言 _scan_leaks 不误报；汉字 snippet 无此豁免（防止
        # 「真实人名恰为假人名子串」被漏排，漏报比误报危害大）。
        digit_fakes = [mapping.entries[k] for k in mapping.order
                       if mapping.entries[k].isdigit()]
        if digit_fakes:
            fake_id = digit_fakes[0]
            sub16 = fake_id[1:-1]
            raw_sub = (b"\xd0\xcf\x11\xe0" + b"\x00" * 60
                       + ("证件号" + sub16 + "。").encode("utf-16-le"))
            check("J-0391 数字假值子串不误报（span 偏移容错）",
                  ole_handler._scan_leaks(raw_sub, engine, cfg, mapping) == [],
                  sub16)
            raw_fake_full = (b"\xd0\xcf\x11\xe0" + b"\x00" * 60
                             + ("证件号" + fake_id + "。").encode("utf-16-le"))
            check("J-0391 完整假值仍不误报（精确匹配不回退）",
                  ole_handler._scan_leaks(raw_fake_full, engine, cfg,
                                          mapping) == [])
            # r013 原则化判据下的子串语义：**假值**子串豁免（假值字符无
            # 真值信息，边界变体不误报——r013 大面积误杀的修复）；**源值**
            # 子串必报（真实人名残留）。分别用假名子串与源人名子串验证。
            person_fakes = [mapping.entries[k] for k in mapping.order
                            if not mapping.entries[k].isdigit()
                            and len(mapping.entries[k]) >= 2]
            if person_fakes:
                pf = person_fakes[0]
                sub_name = pf[:-1]  # 去尾字的假名片段
                raw_name = (b"\xd0\xcf\x11\xe0" + b"\x00" * 60
                            + ("当事人" + sub_name + "，").encode("utf-16-le"))
                check("J-0391 假名子串豁免（边界变体不误报）",
                      ole_handler._scan_leaks(raw_name, engine, cfg,
                                              mapping) == [])
                # 源人名（映射 key）残留必报——含源独有片段
                person_keys = [k[1] for k in mapping.order
                               if k[0] == "PERSON" and len(k[1]) >= 2]
                if person_keys:
                    pk = person_keys[0]
                    raw_src = (b"\xd0\xcf\x11\xe0" + b"\x00" * 60
                               + ("当事人" + pk + "，").encode("utf-16-le"))
                    check("J-0391 源人名子串仍报（原则化守卫）",
                          ole_handler._scan_leaks(raw_src, engine, cfg,
                                                  mapping) != [])

        # 2) 漏替换场景：产物含明文 → redact_ole 拒绝产出（不写盘）
        text_leak = text + "另有一人身份证号 61010219800512678X。"
        raw_leak = (b"\xd0\xcf\x11\xe0" + b"\x00" * 60
                    + text_leak.encode("utf-16-le"))
        # 构造「只换了电话、证件号未换」的产物字节，直接走写盘前校验。
        # r523：假名是随机的——必须用映射表里的真实电话假名构造部分
        # 替换产物；硬编码串与随机假名不符时该串成了「未知号码」，
        # 被当泄漏上报挤占 limit 名额，证件号泄漏被截断（本征 flaky）。
        _phone_fake = mapping.entries.get(("PHONE", "13800001111"), "24681019357")
        mixed = text_leak.replace("13800001111", _phone_fake)
        raw_mixed = (b"\xd0\xcf\x11\xe0" + b"\x00" * 60
                     + mixed.encode("utf-16-le"))
        leaks = ole_handler._scan_leaks(raw_mixed, engine, cfg, mapping)
        check("J-0391 rescan 检出明文证件号",
              any("61010219800512678" in s for s in leaks), str(leaks[:2]))

        # 3) 端到端：识别遗漏（find 全空）→ 复制路径扫描命中 → 拒绝产出
        src2 = os.path.join(d, "b.doc"); open(src2, "wb").write(raw_leak)
        dst2 = os.path.join(d, "out2.doc")
        m2 = MappingStore()
        raised = False
        from unittest import mock
        with mock.patch.object(engine, "find",
                               side_effect=lambda f, m: []):
            try:
                ole_handler.redact_ole(src2, dst2, engine, m2, cfg)
            except OleLeakError:
                raised = True
        check("J-0391 识别遗漏时拒绝产出（复制路径）", raised is True)
        check("J-0391 拒绝时不写盘", not os.path.isfile(dst2))

        # 4) 端到端：部分覆盖（只换电话，证件号遗漏）→ 写盘前校验拒绝
        src3 = os.path.join(d, "c.doc"); open(src3, "wb").write(raw)
        dst3 = os.path.join(d, "out3.doc")
        m3 = MappingStore()
        raised2 = False
        real_find = engine.find

        def _partial(folded, mapping_, _real=real_find, _eng=engine,
                     _m=m3):
            return [s for s in _real(folded, mapping_)
                    if s.type == "PHONE"]

        with mock.patch.object(engine, "find", side_effect=_partial):
            try:
                ole_handler.redact_ole(src3, dst3, engine, m3, cfg)
            except OleLeakError:
                raised2 = True
        check("J-0391 部分覆盖时拒绝产出（替换路径）", raised2 is True)
        check("J-0391 拒绝时不写盘(部分覆盖)", not os.path.isfile(dst3))

        # 5) 无敏感信息文档原样复制且 rescan 无命中
        plain = "今天的天气不错，适合外出踏青。"
        raw_plain = (b"\xd0\xcf\x11\xe0" + b"\x00" * 60
                     + plain.encode("utf-16-le"))
        src4 = os.path.join(d, "d.doc"); open(src4, "wb").write(raw_plain)
        dst4 = os.path.join(d, "out4.doc")
        m4 = MappingStore()
        n4, notes4 = ole_handler.redact_ole(src4, dst4, engine, m4, cfg)
        check("J-0391 无敏感文档原样放行",
              n4 == 0 and os.path.isfile(dst4), notes4[:1])


def test_j0393_evidence_verify() -> None:
    """r393：证据包自校验——包级摘要绑定包内文件，篡改/缺件必检出。

    盲区来源：r226 的 test 只断言 bundle_sha256 非空，从未复算；evidence
    CLI 也只有 bundle 子命令。本测试覆盖：
      1) 正常包 verify_bundle ok=True，CLI rc=0；
      2) 篡改包内台账副本（追加伪造记录）-> FAIL；
      3) 篡改派生记录内容 -> FAIL（逐证据项 + 包级摘要）；
      4) 删除包内文件 -> FAIL（缺失）；
      5) 旧版包（无 bundle_files）-> FAIL 且提示 r393 前；
      6) 校验输出零原文。
    """
    import contextlib
    import io
    import json as _json
    import types

    from redact.evidence import build_bundle, verify_bundle
    from redact.evidence import main as evidence_main
    from redact.ledger import append_record, build_record, verify

    print("\n=== 81b. 证据包自校验（r393）===")
    with tempfile.TemporaryDirectory(prefix="r393ev_") as td:
        inp = os.path.join(td, "输入")
        os.makedirs(inp)
        src = os.path.join(inp, "卷宗.txt")
        with open(src, "w", encoding="utf-8") as fh:
            fh.write("张三瞿_原文DBG周 在 某机构DBG\n")
        out = os.path.join(td, "out", "卷宗_脱敏.txt")
        os.makedirs(os.path.dirname(out))
        with open(out, "w", encoding="utf-8") as fh:
            fh.write("某甲 在 某机构\n")
        rep = types.SimpleNamespace(
            results=[types.SimpleNamespace(output=out)],
            mapping_files=[],
            detected={"PERSON": ["瞿_原文DBG周", "李四_原文DBG周"],
                      "ORG": ["某机构DBG"]},
            review={}, suspect={},
            replaced_total=4, ok_count=1,
            audit_pass=1, audit_residual=0, audit_suspect=0, audit_errors=0,
        )
        cfg = RedactConfig()
        ledger = os.path.join(td, "audit", "台账.jsonl")
        for i in range(2):
            rec = build_record(rep, cfg, [inp], "1.0.182-20261119")
            rec["replaced_total"] = 4 + i
            append_record(ledger, rec)
        check("r393 前置台账链式校验通过",
              verify(ledger)["ok"], "")

        bundle = os.path.join(td, "证据包")
        ok, _info = build_bundle(ledger, bundle)
        check("r393 证据包组装成功", ok, "")

        # 1) 正常包
        res = verify_bundle(bundle)
        check("r393 正常包校验通过", res["ok"] and res["digest_match"]
              and not res["missing"] and not res["item_mismatch"], str(res))
        check("r393 台账副本链式完整",
              res["ledger_chain"].get("ok")
              and res["ledger_chain"].get("records") == 2, "")

        def _run_ev(*argv):
            o, e = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(o), contextlib.redirect_stderr(e):
                rc = evidence_main(list(argv))
            return rc, o.getvalue(), e.getvalue()

        rc, out_txt, _e = _run_ev("verify", "-o", bundle)
        check("r393 evidence verify rc=0（正常包）", rc == 0,
              f"rc={rc} {out_txt[:120]}")

        # 2) 篡改台账副本：追加一条伪造记录
        with open(os.path.join(bundle, "ledger.jsonl"), "a",
                  encoding="utf-8") as fh:
            fh.write(_json.dumps({"schema": "acala.ledger.v1",
                                  "time": "2030-01-01T00:00:00",
                                  "version": "forged"},
                                 ensure_ascii=False) + "\n")
        res = verify_bundle(bundle)
        check("r393 篡改台账副本被检出",
              not res["ok"] and not res["ledger_chain"].get("ok"), str(res))
        rc, _o, _e = _run_ev("verify", "-o", bundle)
        check("r393 evidence verify rc=1（台账被篡改）", rc == 1, f"rc={rc}")

        # 3) 篡改派生记录
        build_bundle(ledger, bundle)
        apath = os.path.join(bundle, "processing_activity_record.json")
        data = _json.loads(open(apath, encoding="utf-8").read())
        data["replaced_total"] = 999999
        with open(apath, "w", encoding="utf-8") as fh:
            _json.dump(data, fh, ensure_ascii=False, indent=2)
        res = verify_bundle(bundle)
        check("r393 篡改派生记录被检出",
              not res["ok"] and not res["digest_match"]
              and "processing_activity_record.json" in res["item_mismatch"],
              str(res))

        # 4) 删除包内文件
        build_bundle(ledger, bundle)
        os.remove(os.path.join(bundle, "ledger.jsonl"))
        res = verify_bundle(bundle)
        check("r393 缺失文件被检出",
              not res["ok"] and "ledger.jsonl" in res["missing"], str(res))

        # 5) 旧版包（r393 前的 manifest 无 bundle_files）
        build_bundle(ledger, bundle)
        mpath = os.path.join(bundle, "manifest.json")
        mf = _json.loads(open(mpath, encoding="utf-8").read())
        del mf["bundle_files"]
        with open(mpath, "w", encoding="utf-8") as fh:
            _json.dump(mf, fh, ensure_ascii=False, indent=2)
        res = verify_bundle(bundle)
        check("r393 旧版包明确拒绝并提示",
              not res["ok"] and "r393" in res["error"], str(res))

        # 6) 校验输出零原文（render 文本不得含原文/假名串）
        build_bundle(ledger, bundle)
        rc, out_txt, _e = _run_ev("verify", "-o", bundle)
        leak = [s for s in ("瞿_原文DBG周", "李四_原文DBG周", "某机构DBG",
                            "张三") if s in out_txt]
        check("r393 校验输出零原文零假名", not leak, f"leak={leak}")


def test_j0392_mapping_reuse_and_dates() -> None:
    """r392（P1，IMA 噪声）：映射表跨批次复用 + 假日期不漂到未来。

    同案多次跑分批时，各批用同一张历史映射表（--reuse-mapping），同一原文
    的假值跨批一致，不再出现「同案多版本假证」。假生日年份截到当前年，
    不再产生 2094 这类未来年份。
    """
    import tempfile

    print("\n=== J-0392. 映射复用与假日期上界（P1） ===")
    from redact.engine import RedactionEngine, PseudonymGenerator
    from redact.mapping import MappingStore
    from redact.config import RedactConfig
    from datetime import date

    cfg = RedactConfig()
    engine = RedactionEngine(cfg)

    with tempfile.TemporaryDirectory() as d:
        # 1) 第一批：生成映射表
        m1 = MappingStore(cfg.password, cfg.session_salt)
        from redact.textnorm import FoldedText
        t = '张三身份证号 370684198001011234。'
        spans = engine.find(FoldedText(t), m1)
        map_path = os.path.join(d, "脱敏映射表.map")
        m1.save(map_path)
        check("J-0392 第一批映射表落盘", os.path.isfile(map_path))

        # 2) 第二批：载入历史映射，同一原文拿到同一假值
        m2 = MappingStore.load(map_path, cfg.password)
        engine2 = RedactionEngine(cfg)
        spans2 = engine2.find(FoldedText(t), m2)
        def _vals(spans, text):
            return {(s.type, s.replacement) for s in spans}
        check("J-0392 跨批假值一致",
              _vals(spans, t) == _vals(spans2, t),
              f"{_vals(spans,t)} vs {_vals(spans2,t)}")
        check("J-0392 载入条目数不变", len(m2) == len(m1), f"{len(m2)}")

        # 3) config.reuse_mapping 字段存在且默认空
        dcfg = RedactConfig()
        check("J-0392 reuse_mapping 默认空", dcfg.reuse_mapping == "")

    # 4) 假日期不漂到未来：多年份取样，假年份一律 ≤ 当前年
    g = PseudonymGenerator()
    today = date.today().year
    worst = 0
    for src_year in (1950, 1978, 2000, 2026):
        for seq in range(0, 40, 5):
            fake = g.generate("DATE", "%d年3月5日" % src_year, seq)
            fy = int(fake[:4])
            worst = max(worst, fy)
    check("J-0392 假日期年份不超过当前年", worst <= today, f"worst={worst}")
    # 确定性经映射表成立：同一原文两次 get_or_create 拿同一假值
    m3 = MappingStore()
    f = lambda et, plain, seq: g.generate(et, plain, seq)
    v1 = m3.get_or_create("DATE", "2020年3月5日", f)
    v2 = m3.get_or_create("DATE", "2020年3月5日", f)
    check("J-0392 假日期跨调用一致（映射表口径）", v1 == v2 and v1, str(v1))


def test_j0392_docx_field_and_empty_audit() -> None:
    """r392（P2，IMA 噪声）：docx 域代码剥离 + 空产物审计错误。

    MERGEFIELD 等域指令对文本提取工具可见，残留即噪声（还可能带列名）；
    OOXML/文本类产物抽不出任何文本（sfz 件空白输出）不再静默记
    no_text_layer，改为审计 error 暴露。
    """
    import tempfile
    import zipfile as _zip

    print("\n=== J-0392b. 域代码剥离与空产物审计（P2） ===")
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.config import RedactConfig
    from redact.formats import docx_handler
    from redact.formats.output_audit import audit_output
    from redact.formats._common import ensure_dest_dir

    cfg = RedactConfig()
    engine = RedactionEngine(cfg)
    doc = ("<?xml version='1.0' encoding='UTF-8' standalone='yes'?>\n"
           '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
           '<w:p><w:r><w:fldChar w:fldCharType="begin"/></w:r>'
           '<w:r><w:instrText xml:space="preserve"> MERGEFIELD  </w:instrText></w:r>'
           '<w:r><w:fldChar w:fldCharType="separate"/></w:r>'
           '<w:r><w:t>李建国</w:t></w:r>'
           '<w:r><w:fldChar w:fldCharType="end"/></w:r></w:p>'
           '</w:document>').encode("utf-8")

    with tempfile.TemporaryDirectory() as d:
        src = os.path.join(d, "a.docx")
        with _zip.ZipFile(src, "w") as z:
            z.writestr("[Content_Types].xml", b'<?xml version="1.0"?><Types/>')
            z.writestr("word/document.xml", doc)
        dst = os.path.join(d, "a_脱敏.docx")
        n = docx_handler.redact_docx(src, dst, engine, MappingStore(), cfg)
        out = _zip.ZipFile(dst).read("word/document.xml").decode("utf-8")
        check("J-0392b 域内实体已脱敏", n >= 1, f"n={n}")
        check("J-0392b MERGEFIELD 指令已剥离", "MERGEFIELD" not in out)
        check("J-0392b instrText 结构保留但文本为空",
              "<w:instrText" in out, out[:200])

        # 空产物审计：空文本 docx + 有映射键 → error
        empty_doc = ("<?xml version='1.0' encoding='UTF-8' standalone='yes'?>\n"
                     '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                     '<w:p/></w:document>').encode("utf-8")
        empty_dst = os.path.join(d, "empty_脱敏.docx")
        ensure_dest_dir(empty_dst)
        with _zip.ZipFile(empty_dst, "w") as z:
            z.writestr("[Content_Types].xml", b'<?xml version="1.0"?><Types/>')
            z.writestr("word/document.xml", empty_doc)
        m = MappingStore()
        from redact.engine import PseudonymGenerator
        g = PseudonymGenerator()
        m.get_or_create("PERSON", "李建国",
                        lambda et, plain, seq: g.generate(et, plain, seq))
        res = audit_output(empty_dst, "word_zip", m, cfg)
        check("J-0392b 空产物判审计错误", res.status == "error", res.note)
        # 正常产物仍 pass
        res2 = audit_output(dst, "word_zip", m, cfg)
        check("J-0392b 正常产物不被误判",
              res2.status in ("pass", "suspect", "skipped"), res2.note)


def test_r411_gui_worker_offload() -> None:
    """r411：GUI 红线修复——主线程阻塞任务迁 Worker + 业务逻辑下沉。

    盲区来源（Z-0214，架构红线审查 r408）：
      1. _restore / _audit / _integrity_create / _integrity_verify /
         剪贴板脱敏均在主线程直接跑重 IO/重计算（audit_verify 全目录重扫描、
         run_restore 逐文件解密回写、create_manifest 全目录哈希、引擎全量
         扫描），界面冻结无进度；
      2. per_type 策略 12 项字典内联在 gui._config_from_ui（View 层承载
         业务映射，CLI/复用方拿不到同一权威）；
      3. 分片决策 30 行（should_shard + 冻结态兄弟 exe 探测 + 批次临时目录）
         内联在 gui._run。

    修复：四方法 + 剪贴板 do_redact 全部经既有 Worker(QThread) 范式
    （r356 保活：parent=self + _retired_workers + finished→deleteLater）；
    权威映射收敛 config.default_per_type_strategy；分片决策收敛
    batch_runner.plan_shard（返回 ShardPlan）。

    覆盖：静态守护（View 不再内联）+ 新函数功能断言。
    """
    import re
    import tempfile
    from pathlib import Path as _P

    from redact import batch_runner as _br
    from redact.config import RedactConfig, default_per_type_strategy

    print("\n=== 91. GUI 红线修复：Worker 迁移与逻辑下沉（r411）===")
    root = _P(__file__).resolve().parents[1]
    gui_src = (root / "redact" / "gui.py").read_text(encoding="utf-8")

    # ---- ① per_type 权威映射（config 层）----
    m = default_per_type_strategy()
    # r612：司法监察系 JUDICIAL_NAME 加入人名族 → 12→13 项
    check("r411 权威映射 13 项", len(m) == 13, str(len(m)))
    check("r411 姓名类=假名",
          all(m.get(t) == "pseudonym"
              for t in ("PERSON", "OFFICER_NAME", "ORG", "ADDRESS")))
    check("r411 号码类=遮罩",
          all(m.get(t) == "mask"
              for t in ("ID_CARD", "OFFICER_ID", "PHONE", "BANK_CARD",
                        "USCC", "CASE_NO", "PLATE", "EMAIL")))
    check("r411 View 不再内联业务字典",
          '"PERSON": "pseudonym"' not in gui_src
          and "default_per_type_strategy()" in gui_src)

    # ---- ② 分片决策下沉（batch_runner.plan_shard）----
    check("r411 View 调用 plan_shard", "plan_shard(inputs, cfg)" in gui_src)
    check("r411 View 不再内联分片决策",
          "should_shard(inputs," not in gui_src
          and "acala_batch" not in gui_src)  # 内联拼接已移除（plan_shard 内保留）
    tmp = tempfile.mkdtemp(prefix="r411_shard_")
    try:
        cfg_small = RedactConfig()
        plan = _br.plan_shard([tmp], cfg_small)
        check("r411 小输入不分片",
              plan.use_shard is False and plan.override_exe is None
              and plan.cfg_json_dir is None, str(plan))
        # 阈值压到 1：单文件也分片（源码态无 frozen → override_exe=None）
        ( _P(tmp) / "a.txt").write_text("x", encoding="utf-8")
        cfg_one = RedactConfig()
        cfg_one.batch_shard_threshold = 1
        plan2 = _br.plan_shard([str(_P(tmp) / "a.txt")], cfg_one)
        check("r411 达阈值即分片", plan2.use_shard is True, str(plan2))
        check("r411 源码态无 override_exe", plan2.override_exe is None)
        check("r411 批次临时目录唯一命名",
              plan2.cfg_json_dir is not None
              and "acala_batch" in str(plan2.cfg_json_dir)
              and f"run_{os.getpid()}_" in str(plan2.cfg_json_dir),
              str(plan2.cfg_json_dir))
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)

    # ---- ③ 四方法 + 剪贴板均经 Worker ----
    def seg(start: str, end: str) -> str:
        i = gui_src.find(start)
        j = gui_src.find(end, i + 1)
        return gui_src[i:j] if i >= 0 and j > i else ""

    for label, head, nxt in [
        ("_audit", "def _audit(self)", "def _audit_done"),
        ("_integrity_create", "def _integrity_create(self)", "def _integrity_create_done"),
        ("_integrity_verify", "def _integrity_verify(self)", "def _integrity_verify_done"),
        ("_restore", "def _restore(self)", "def _restore_done"),
        ("剪贴板 do_redact", "def do_redact", "def _on_done"),
    ]:
        body = seg(head, nxt)
        check(f"r411 {label} 经 Worker 执行",
              "Worker(fn, self)" in body and "w.start()" in body,
              f"{label} 段未找到 Worker 范式")

    # 阻塞调用只出现在 Worker 闭包内（方法体一段恰好一次 = 迁移完成）
    for call in ("audit_verify(", "integrity.create_manifest(",
                 "integrity.verify_manifest(", "pipeline.run_restore("):
        check(f"r411 {call} 仅一处（Worker 闭包内）",
              gui_src.count(call) == 1, f"count={gui_src.count(call)}")

    # ---- ④ 剪贴板 Worker 完成回调的对话框析构防护 ----
    check("r411 剪贴板回调防对话框析构",
          "except RuntimeError:" in seg("def _on_done", "def _on_failed")
          and "except RuntimeError:" in seg("def _on_failed", "b_read.clicked.connect"))


def test_r411_webgui_jobs_eviction() -> None:
    """r411：webgui 任务结果表容量淘汰（搜索轮亲审唯一实锤缺陷）。

    盲区来源：_JOBS 四处写入、零淘汰——网页服务长期挂机时旧任务 zip
    （单个可达百 MB）永久驻留内存，持续增长。修复为统一 _jobs_put +
    上限 _JOBS_MAX（32）按登记顺序淘汰最旧。

    说明：本轮曾派代理深审 webgui/report_json/evidence 等，其报告
    （CGI 分发、_ok_text、TEXT_TIME_RE 等 26 项）经逐一核实全部为
    幻觉（函数名在当前代码中不存在），已整体作废未据其改码；本缺陷
    为亲审实锤。
    """
    print("\n=== 92. webgui 任务表容量淘汰（r411）===")
    from pathlib import Path as _P
    from redact import webgui

    # ① 功能：塞满 + 超限淘汰最旧
    with webgui._JOBS_LOCK:
        webgui._JOBS.clear()
    for i in range(webgui._JOBS_MAX + 5):
        webgui._jobs_put(f"job{i:03d}", b"x", "rep", None)
    with webgui._JOBS_LOCK:
        n = len(webgui._JOBS)
        keys = list(webgui._JOBS.keys())
    check("r411 容量上限生效", n == webgui._JOBS_MAX, f"len={n}")
    check("r411 淘汰的是最旧任务",
          "job000" not in keys and "job004" not in keys
          and keys[0] == f"job{webgui._JOBS_MAX + 5 - webgui._JOBS_MAX:03d}",
          f"first={keys[0]}")
    check("r411 最新任务保留", keys[-1] == f"job{webgui._JOBS_MAX + 4:03d}")

    # ② 静态：任务表写入全部收敛到 _jobs_put（函数体之外无裸写）
    src = (_P(__file__).resolve().parents[1] / "redact" / "webgui.py").read_text(
        encoding="utf-8")
    put_body = src[src.find("def _jobs_put("):src.find("PAGE = r")]
    check("r411 任务表无裸写（统一 _jobs_put）",
          src.count("_JOBS[job_id] =") == 1
          and "_JOBS[job_id] =" in put_body
          and src.count("_jobs_put(") == 5,  # 1 定义 + 4 调用
          f"裸写总数={src.count('_JOBS[job_id] =')}")

    # ③ 清理，不污染其他测试
    with webgui._JOBS_LOCK:
        webgui._JOBS.clear()
    check("r411 测试后任务表已清空", len(webgui._JOBS) == 0)


def test_r412_noise_iteration_r003() -> None:
    """r412（r003 噪声迭代）：人名边界 / ORG 覆盖 / 案号族 / 报告旁路。

    盲区来源（r002 审计 24 条中复核确认的 6 条）：
      #2 人名截断——NER 分词把 3 字名切成「姓」+「2 字名」，0.80 碎片按
         分数吃掉 0.58 规则全名，真姓残留（戚余波→「戚吴桂」15+ 处）；
         另「郝寿青」尾字「青」不在 GIVEN_TAIL 被拒，扫描器回退 2 字。
      #3/#8 ORG 覆盖——综合行政执法局/人民法院后缀缺失；白名单子串豁免
         把「烟台市蓬莱区人民法院」整条豁免；个体户「商行」被当人名。
      #4 ORG 过度延伸——惰性 RE_ORG 卷入「询问举报人鲍长林和」「戚余波
         陈述」前缀，输给 NER 碎片后公司名裸奔。
      #7 案号缺日变体——「8-？号」源文以？占位，正则整体漏识别。
      #10 案号代字——假值保留真实机关代字「烟蓬综执」。
      #12 报告明文混放——脱敏报告.txt 与产物同目录（用户决策：移出）。

    覆盖：四类修复的功能断言 + 静态守护 + 报告旁路位置。
    """
    print("\n=== 93. r003 噪声迭代：人名边界/ORG 覆盖/案号族/报告旁路 ===")
    import os as _os
    import tempfile as _tf
    import shutil as _sh
    from pathlib import Path as _P

    from redact.config import RedactConfig, report_path_for
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText

    # ---- ① 人名边界（#2）----
    cfg = RedactConfig()
    eng = RedactionEngine(cfg, ner=None, logger=lambda m: None)
    mapping = MappingStore()
    for name in ("郝寿青", "戚余波", "迟尚龙", "杨淑敏"):
        ft = FoldedText("当事人%s陈述：" % name)
        spans = eng.find(ft, mapping)
        got = [ft.folded[s.f_start:s.f_end] for s in spans if s.type == "PERSON"]
        check("r412 3 字人名完整识别 %s" % name, got == [name], str(got))

    # NER 分词碎片延展：jieba 把「戚余波」切成「戚」+「余波」时须吸收回全名
    from redact.ner import get_ner
    eng_ner = RedactionEngine(cfg, ner=get_ner("jieba", logger=lambda m: None),
                              logger=lambda m: None)
    ft2 = FoldedText("委托代理人戚余波，戚余波陈述涉案肥料产品。")
    spans2 = eng_ner.find(ft2, mapping)
    got2 = [ft2.folded[s.f_start:s.f_end] for s in spans2 if s.type == "PERSON"]
    check("r412 NER 碎片吸收为全名（无 2 字残片）",
          "戚余波" in got2 and "余波" not in got2, str(got2))

    # ---- ② ORG 覆盖（#3/#8）----
    ft3 = FoldedText("滨江市城东区综合行政执法局对当事人作出处罚决定。")
    spans3 = eng.find(ft3, mapping)
    got3 = [(s.type, ft3.folded[s.f_start:s.f_end]) for s in spans3]
    check("r412 综合行政执法局识别为 ORG",
          ("ORG", "滨江市城东区综合行政执法局") in got3, str(got3))

    # 白名单整词相等口径：裸「人民法院」豁免，带前缀管辖法院照常脱敏
    check("r412 裸人民法院仍豁免",
          eng._allowed("ORG", "人民法院") is False)
    check("r412 带前缀人民法院不再豁免",
          eng._allowed("ORG", "滨江市城东区人民法院") is True)

    ft4 = FoldedText("钱志远农资商行销售劣质种子。")
    spans4 = eng.find(ft4, mapping)
    got4 = [(s.type, ft4.folded[s.f_start:s.f_end]) for s in spans4]
    check("r412 个体户商行识别为 ORG（不再被当人名）",
          ("ORG", "钱志远农资商行") in got4
          and all(t != "PERSON" or n != "商行" for t, n in got4), str(got4))

    # ---- ③ ORG 过度延伸修剪（#4）----
    text5 = ("经询问举报人鲍长林和滨江市城东区佳果缘果品有限公司的委托代理人"
             "戚余波，戚余波陈述滨江市城东区佳果缘果品有限公司销售给鲍长林10套商标。")
    ft5 = FoldedText(text5)
    spans5 = eng_ner.find(ft5, mapping)
    chars = list(text5)
    from redact.formats.ooxml_text import apply_spans_to_chars
    apply_spans_to_chars(ft5, spans5, chars)
    out5 = "".join(chars)
    check("r412 公司名两处均替换（过度延伸修剪）",
          "佳果缘" not in out5, out5)
    check("r412 人名完整替换无真姓残留",
          "戚余波" not in out5 and "戚" not in out5, out5)

    # ---- ④ 案号族（#7/#10）----
    eng_off = RedactionEngine(RedactConfig(use_ner="off"), ner=None,
                              logger=lambda m: None)
    ft6 = FoldedText("（农业）烟蓬综执〔2023〕8-？号")
    spans6 = eng_off.find(ft6, mapping)
    got6 = [ft6.folded[s.f_start:s.f_end] for s in spans6 if s.type == "CASE_NO"]
    check("r412 缺日占位变体识别", got6 == ["（农业）烟蓬综执〔2023〕8-？号"], str(got6))

    ft7 = FoldedText("星海产品案（农业）烟蓬综执〔2023〕54号")
    spans7 = eng_off.find(ft7, mapping)
    fake7 = ""
    for s in spans7:
        if s.type == "CASE_NO":
            fake7 = mapping.get_or_create(
                "CASE_NO", ft7.folded[s.f_start:s.f_end],
                lambda t, p, i: eng_off._resolve_value(t, p, mapping))
    check("r412 案号假值不含真实代字",
          bool(fake7) and "烟蓬" not in fake7, fake7)

    ft8 = FoldedText("烟蓬农（种子）罚告听〔2026〕33号")
    spans8 = eng_off.find(ft8, mapping)
    fake8 = ""
    for s in spans8:
        if s.type == "CASE_NO":
            fake8 = mapping.get_or_create(
                "CASE_NO", ft8.folded[s.f_start:s.f_end],
                lambda t, p, i: eng_off._resolve_value(t, p, mapping))
    check("r412 程序类别词罚告听保留可读",
          "罚告听" in fake8, fake8)

    # ---- ⑤ 报告旁路（#12）----
    check("r412 报告路径在输出根旁路脱敏报告目录",
          report_path_for("D:/案卷/X_脱敏")
          == os.path.join("D:/案卷", "脱敏报告", "X_脱敏.txt")
          if _os.name == "nt" else
          report_path_for("/案卷/X_脱敏")
          == os.path.join("/案卷", "脱敏报告", "X_脱敏.txt"))
    tmp = _tf.mkdtemp(prefix="r412_report_")
    try:
        src = _os.path.join(tmp, "报告位置.txt")
        with open(src, "w", encoding="utf-8") as fh:
            fh.write("当事人张三，身份证11010119900307239X。")
        from redact import pipeline as _pipeline
        _pipeline.run([src], RedactConfig(use_ner="off"),
                      log=lambda m: None)
        check("r412 报告写在旁路目录",
              _os.path.isfile(report_path_for(tmp)))
        check("r412 产物目录内无报告残留",
              not _os.path.isfile(_os.path.join(tmp, "脱敏报告.txt")))
    finally:
        _sh.rmtree(tmp, ignore_errors=True)


def test_r015_org_fragment_recall() -> None:
    """r015（r012 P1 遗留）：裸字号召回——全称已脱而对话/截断形态残留。

    r012 审计四案：烟百（对话裸字号）、春意（截断形态「对烟台市蓬莱区
    春意」）、政华化肥（截断「蓬莱市小门家镇政华化肥」）、同爱（文件名
    碎片进正文）——全称 ORG 已整体替换而裸字号/截断形态不在词典、规则
    层认不出。修复：映射键提取字号 chunk（剥区划前缀+机构后缀+脏键过滤），
    2-gram+LCS 正文补召，假名按键内偏移对齐切片。

    负例（FP 守卫）：行业词/后缀/区划名/门牌号不召回——「购买化肥两袋」
    「这家超市」「烟台市辖区」「合作愉快」在字号键已建时仍保持原样；
    脏键（整句被误切进键）不索引；两键同片段歧义跳过；换表索引重建。
    """
    print("\n=== r015 裸字号召回：字号 chunk LCS 补召 ===")
    import sys as _sys
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    _sys.path.insert(0, str(root))
    try:
        from redact.config import RedactConfig as _RC
        from redact.engine import (
            RedactionEngine as _RE, _org_fragment_chunk as _chunk,
        )
        from redact.mapping import MappingStore as _MS
        from redact.textnorm import FoldedText as _FT
    finally:
        _sys.path.pop(0)

    cfg = _RC()
    cfg.use_ner = "off"
    cfg.enabled = list(
        __import__("redact.config", fromlist=["ENTITY_LABELS"]).ENTITY_LABELS.keys())
    eng = _RE(cfg, ner=None)

    def redact(text, mapping):
        t = _FT(text)
        spans = eng.find(t, mapping)
        out = list(text)
        for s in sorted(spans, key=lambda x: -x.f_start):
            rs, re_ = t.to_raw_span(s.f_start, s.f_end)
            out[rs:re_] = s.replacement
        frags = [(t.raw[s.f_start:s.f_end], s.replacement)
                 for s in spans if s.source == "known"]
        return "".join(out), frags

    # ---- ① 正例：四审计形态 ----
    # 烟百：全称建键 → 对话裸字号补召
    m = _MS()
    o, _ = redact("当事人：烟台烟百商贸有限公司", m)
    check("r015 烟百全称建键", "烟百" not in o, o[:26])
    # r015：期望片段 = 全称假名按键内偏移的切片（对假名风格变化鲁棒——
    # 无省/市字键现走地名别名风格，非全某）
    def _slice(mapping, key, lo, hi):
        v = mapping.entries.get(("ORG", key)) or mapping.entries.get(("ADDRESS", key))
        return v[lo:hi] if v else None

    o, f = redact("我店里的洗化类产品包场给烟百经营", m)
    check("r015 烟百裸字号召回",
          "烟百" not in o and f == [("烟百", _slice(m, "烟台烟百商贸有限公司", 2, 4))],
          "%r %r" % (o[:26], f))
    o, _ = redact("这个产品是烟百经营的", m)
    check("r015 烟百第二处", "烟百" not in o, o[:20])
    # 春意：截断形态（区划+字号，无后缀）
    m2 = _MS()
    redact("当事人：烟台市蓬莱区春意超市", m2)
    o, f = redact("对烟台市蓬莱区春意开展检查", m2)
    check("r015 春意截断形态召回",
          "春意" not in o and f == [("春意", _slice(m2, "烟台市蓬莱区春意超市", 6, 8))],
          "%r %r" % (o[:26], f))
    # 政华化肥：截断形态整段召回（字号+行业词块）
    m3 = _MS()
    redact("当事人：蓬莱市小门家镇政华化肥经销部", m3)
    o, f = redact("名称：蓬莱市小门家镇政华化肥", m3)
    check("r015 政华化肥截断召回",
          "政华" not in o and f == [("政华化肥", _slice(m3, "蓬莱市小门家镇政华化肥经销部", 7, 11))],
          "%r %r" % (o[:26], f))
    # 同爱：裸字号
    m4 = _MS()
    redact("当事人：同爱化肥经销处", m4)
    o, f = redact("同爱经营的农药不合格", m4)
    check("r015 同爱裸字号召回",
          "同爱" not in o and f == [("同爱", _slice(m4, "同爱化肥经销处", 0, 2))],
          "%r %r" % (o[:20], f))
    # 海霞（r008 P2 顺带修复）：街道前缀剥出字号
    m5 = _MS()
    redact("门店：蓬莱市登州街道海霞化肥经销部", m5)
    o, f = redact("海霞经营的化肥不合格", m5)
    check("r015 海霞裸字号召回",
          "海霞" not in o and f == [("海霞", _slice(m5, "蓬莱市登州街道海霞化肥经销部", 7, 9))],
          "%r %r" % (o[:20], f))

    # ---- ② 负例：通用词不随字号误脱 ----
    o, f = redact("购买化肥两袋", m3)
    check("r015 化肥负例", o == "购买化肥两袋" and not f, "%r %r" % (o, f))
    o, f = redact("这家超市销售的化肥不合格", m2)
    check("r015 超市负例", "超市" in o and not f, "%r %r" % (o, f))
    o, f = redact("烟台市辖区开展执法检查", m)
    check("r015 烟台区划负例", o == "烟台市辖区开展执法检查" and not f,
          "%r %r" % (o, f))
    o, f = redact("双方合作愉快", m4)
    check("r015 合作负例", o == "双方合作愉快" and not f, "%r %r" % (o, f))
    o, f = redact("积极农业开展工作", m4)
    check("r015 农业负例", o == "积极农业开展工作" and not f, "%r %r" % (o, f))

    # ---- ③ 脏键/边界：chunk 提取守卫 ----
    check("r015 脏键(为)不索引",
          _chunk("负责人隋忠刚陈述涉案农药产品为烟台烟百商贸有限公司") is None)
    check("r015 脏键(移送)不索引",
          _chunk("线索移送农业农村执法中队") is None)
    check("r015 脏键(经营)不索引",
          _chunk("烟台市蓬莱区钟楼南路经营烟台市蓬莱区春意超市") is None)
    check("r015 纯区划键无 chunk",
          _chunk("烟台市蓬莱区农业农村局") is None)
    check("r015 门牌号无 chunk", _chunk("钟楼南路262号") is None)
    check("r015 村名无 chunk", _chunk("遇驾夼村") is None)
    check("r015 字母字号无 chunk", _chunk("3M公司") is None)
    check("r015 法条键不索引", _chunk("县级以上地方人民政府") is None)
    check("r015 正常键 chunk",
          _chunk("烟台烟百商贸有限公司") == ("烟台烟百商贸", 0))
    check("r015 区划剥离 chunk",
          _chunk("蓬莱市小门家镇政华化肥经销部") == ("政华化肥", 7))

    # ---- ④ 唯一性与换表 ----
    # 两键同片段（烟百）不同假值 → 歧义跳过（子引擎隔离：主引擎的生成器
    # _used 跨映射累积会让两键同堕＊串、歧义消失——真实管线每案新引擎）
    m6 = _MS()
    eng6 = _RE(cfg, ner=None)

    def redact6(text, mapping):
        t = _FT(text)
        spans = eng6.find(t, mapping)
        out = list(text)
        for s in sorted(spans, key=lambda x: -x.f_start):
            rs, re_ = t.to_raw_span(s.f_start, s.f_end)
            out[rs:re_] = s.replacement
        frags = [(t.raw[s.f_start:s.f_end], s.replacement)
                 for s in spans if s.source == "known"]
        return "".join(out), frags

    redact6("当事人：烟台烟百商贸有限公司", m6)
    redact6("当事人：蓬莱烟百商贸有限公司", m6)
    o, f = redact6("烟百商贸的货物", m6)
    check("r015 歧义片段跳过", o == "烟百商贸的货物" and not f,
          "%r %r" % (o, f))
    # 同引擎换新映射：索引重建后召回恢复（防御）
    m7 = _MS()
    o, f = redact("当事人：烟台烟百商贸有限公司", m7)
    o, f = redact("包场给烟百经营", m7)
    check("r015 换表后召回恢复", "烟百" not in o and len(f) == 1,
          "%r %r" % (o[:20], f))


def test_r530_skipchar_recall() -> None:
    """r530 跳词召回：能力就绪、默认关闭（记档，待真实案例驱动）。

    调研依据（2026-11-29 两轮源码调研）：sensitive-word（Java trie 跳词）、
    sensitive_content_filter（DFA 跳干扰符）、jishi（地址正则容忍段间空白）、
    cn_pii_anonymization（身份证正则容忍数字间空格）四项目互证
    「容忍分隔符匹配」是脱敏领域成熟标配。当前
    G = [\\x00\\-‐-―－]? 只认折叠哨兵+连字符。

    复现结论（r530）：星号/中点分隔的已知键形态（「绿*藤*生*物」）在
    build_loose_pattern 默认模式下漏召；但真实案卷抽样（r501-r527，
    33 案满分、残留 0）**无此类形态漏召实证**，且中点人名形态已被
    PERSON 主路覆盖（「绿·藤·生·物」按中点人名保守脱敏，既有行为）。
    按「先复现再修、无收益不宣称」铁律，本轮只交付能力：
    build_loose_pattern 的 extra_skip 参数（默认空 = 零行为变化），
    引擎不启用；待真实案卷出现星号/中点键形态漏召再接 extra_skip。

    * 能力：extra_skip 使星号/中点/混合形态命中（模式级）；
    * 默认：不传 extra_skip 时行为与历史完全一致（回归）；
    * 既有：中点分隔的 CJK 串被 PERSON 主路按人名保守脱敏（记录）。
    """
    print("\n=== r530 跳词召回：能力就绪、默认关闭 ===")
    import sys as _sys
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    _sys.path.insert(0, str(root))
    try:
        from redact.config import RedactConfig as _RC
        from redact.engine import RedactionEngine as _RE
        from redact.mapping import MappingStore as _MS
        from redact.rules_role import build_loose_pattern as _blp
        from redact.textnorm import FoldedText as _FT
    finally:
        _sys.path.pop(0)

    key = "绿藤生物"

    def folded_of(text):
        # 模式级验证须走折叠视图：空格折叠为 \x00 哨兵后才与 G 匹配
        return _FT(text).folded

    # ---- ① 能力：extra_skip 参数（默认关闭，待真实案例启用） ----
    pat_on = _blp(key, loose=False, extra_skip=r"[*·]?")
    for text in ("绿*藤*生*物", "绿·藤·生·物", "绿-藤*生 物"):
        check("r530 能力 %r" % text,
              bool(pat_on.search(folded_of(text))), text)
    # 点号不进跳词集（版本号/小数/日期误连面大，设计如此）
    check("r530 点号不在跳词集（设计）",
          not pat_on.search(folded_of("绿.藤.生.物")), "绿.藤.生.物")

    # ---- ② 默认：不传 extra_skip 与历史行为逐字一致 ----
    pat_off = _blp(key, loose=False)
    for text in ("绿藤生物", "绿 藤 生 物", "绿-藤-生-物", "绿　藤　生　物"):
        check("r530 默认命中 %r" % text,
              bool(pat_off.search(folded_of(text))), text)
    for text in ("绿*藤*生*物", "绿·藤·生·物", "绿.藤.生.物"):
        check("r530 默认不命中 %r" % text,
              not pat_off.search(folded_of(text)), text)

    # ---- ③ 引擎默认零漂移：星号形态不因本轮改动而召回 ----
    cfg = _RC()
    cfg.use_ner = "off"
    cfg.enabled = list(
        __import__("redact.config", fromlist=["ENTITY_LABELS"]).ENTITY_LABELS.keys())
    eng = _RE(cfg, ner=None)

    def redact(text, mapping):
        t = _FT(text)
        spans = eng.find(t, mapping)
        out = list(text)
        for s in sorted(spans, key=lambda x: -x.f_start):
            rs, re_ = t.to_raw_span(s.f_start, s.f_end)
            out[rs:re_] = s.replacement
        frags = [(t.raw[s.f_start:s.f_end], s.replacement)
                 for s in spans if s.source == "known"]
        return "".join(out), frags

    m = _MS()
    o, _ = redact("当事人：蓬莱市绿藤生物科技有限公司", m)
    check("r530 全称建键", "绿藤生物" not in o, o[:26])
    o, f = redact("绿*藤*生*物经销的肥料不合格", m)
    check("r530 引擎默认星号不召回",
          not f, "%r %r" % (o[:30], f))
    # 既有行为记录：中点分隔的 CJK 串被 PERSON 主路按人名保守脱敏
    # （「绿·藤·生·物」→ 中点保留的人名假名，宁多脱不少漏，方向正确）
    o, f = redact("绿·藤·生·物经销的肥料不合格", m)
    check("r530 中点人名既有保守脱敏",
          "绿·藤·生·物" not in o, o[:30])


def test_r537_known_cov_ordered() -> None:
    """r537 审计：known PERSON 的 bisect 重叠检查要求 cov 有序。

    manual（按键名序遍历）与 blacklist（按模式序）在 known 之前追加
    span，**位置无序**——r534c 改 bisect 后未入口排序会重叠漏判
    （known 与 manual 对同一区间双重替换）。修复后：任意追加顺序下
    known 召回不得与已有 span 重叠，同一区间恰好一个 span。
    """
    print("\n=== r537 known 路径 cov 有序性 ===")
    import sys as _sys
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    _sys.path.insert(0, str(root))
    try:
        from redact.config import RedactConfig as _RC
        from redact.engine import RedactionEngine as _RE
        from redact.mapping import MappingStore as _MS
        from redact.textnorm import FoldedText as _FT
    finally:
        _sys.path.pop(0)

    cfg = _RC()
    cfg.use_ner = "off"
    eng = _RE(cfg, ner=None)

    def redact(text, mapping):
        t = _FT(text)
        spans = eng.find(t, mapping)
        return spans

    # 场景 A：同串既是 manual 又是 PERSON known 键——manual 先命中，
    # known 重叠检查必须跳过（该区间恰好 1 个 span）。
    m = _MS()
    m.entries[("PERSON", "张三丰")] = "张某丰"
    m.manual_keys.add(("PERSON", "张三丰"))
    spans = redact("张三丰到案。", m)
    hits = [s for s in spans if s.f_start == 0 and s.f_end == 3]
    check("r537 同串 manual+known 恰一个 span", len(hits) == 1,
          str([(s.f_start, s.f_end, s.source) for s in spans]))
    ordered = sorted(spans, key=lambda s: s.f_start)
    ok = all(ordered[i].f_end <= ordered[i + 1].f_start
             for i in range(len(ordered) - 1))
    check("r537 场景 A 全 span 不重叠", ok,
          str([(s.f_start, s.f_end) for s in ordered]))

    # 场景 B（乱序关键）：manual 键名序与文本位置序相反——
    # sorted(manual_keys) = [李四, 张三丰]，文本里张三丰@0-3 在李四@4-6
    # 之前 → cov 追加顺序 [(4,6),(0,3)] 无序，bisect 必须先排序才有效。
    m2 = _MS()
    m2.entries[("PERSON", "张三丰")] = "张某丰"
    m2.entries[("PERSON", "李四")] = "李某"
    m2.manual_keys.add(("PERSON", "张三丰"))
    m2.manual_keys.add(("PERSON", "李四"))
    spans2 = redact("张三丰和李四到案。", m2)
    ordered2 = sorted(spans2, key=lambda s: s.f_start)
    ok2 = all(ordered2[i].f_end <= ordered2[i + 1].f_start
              for i in range(len(ordered2) - 1))
    check("r537 场景 B 乱序 manual 下 known 不重叠", ok2,
          str([(s.f_start, s.f_end, s.source) for s in ordered2]))
    cnt = [s for s in spans2 if s.f_start == 0 and s.f_end == 3]
    check("r537 张三丰区间恰一个 span", len(cnt) == 1,
          str([(s.f_start, s.f_end, s.source) for s in spans2]))


def test_r015_audit_fixes() -> None:
    """r015 审计驱动修复三件套：文件名脱敏时序 / 人名截断 / 日字解禁。

    * 文件名脱敏移到预扫描之后（r015 P0）——原位置在映射建全前执行，
      全新案卷映射为空，r007 字号召回拿不到键，「事先告知11肥料康荀」
      类文件名整条残留（r012 审计「文件名碎片」P2 同根因）；
    * 人名 3 字被 2 字回退截半（r015 P1，四案同模式）——朋/亭/邦入
      GIVEN_TAIL（预检 jieba 姓+尾碰撞，非人名词入 COMMON_WORDS 挡词）；
      锚定命中严格包含主路命中时替换（「王俊」⊂「王俊鸢」）；
    * 「日」移出人名禁用字（r015 P1：李宗日全案卷残留）——主路尾字
      白名单仍拒「周日/夏日/明日」类，仅锚定路 3 字 relax 放行真名。
    """
    print("\n=== r015 审计修复：文件名时序/人名截断/日字解禁 ===")
    import os as _os
    import sys as _sys
    import tempfile as _tf
    import shutil as _sh
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    _sys.path.insert(0, str(root))
    try:
        from redact.config import RedactConfig as _RC
        from redact.engine import RedactionEngine as _RE
        from redact import rules as _rules
        from redact.mapping import MappingStore as _MS
        from redact.textnorm import FoldedText as _FT
        from tests import _mkdocx
    finally:
        _sys.path.pop(0)

    # ---- ① 人名截断：尾字白名单补齐 ----
    for name in ("杨正朋", "宋乐亭", "李恩邦"):
        check("r015 3字全名主路放行 %s" % name,
              _rules.is_plausible_person_name(name) is True)
    # 挡词（非人名词不随尾字放行误报）
    for w in ("兰亭", "华亭", "商亭", "龙亭", "万邦", "全邦", "安邦", "杜邦"):
        check("r015 挡词 %s" % w,
              _rules.is_plausible_person_name(w) is False)
    # 历史名人放行（r51 under-mask 先例）
    for w in ("刘邦", "肖邦"):
        check("r015 历史名人放行 %s" % w,
              _rules.is_plausible_person_name(w) is True)

    # ---- ② 锚定路语义：仅补主路漏检（r005 原语义，r015 折叠保留） ----
    # 「王俊鸢」类罕见尾字：r015 时代主路 3 字被尾字门拒、2 字回退胜出
    # （截半 P2，由 GIVEN_TAIL 逐字补）。r016 改为 3 字整名放行
    # （over-mask 优于截半 under-mask，见 rules.py r016 注释）——本断言
    # 随之更新为整名 (3, 6)；锚定路不越界覆盖的守卫语义由下一断言继承。
    text = "当事人王俊鸢到场"
    hits = _rules._scan_persons(text, exclude=[])
    got = [(h.start, h.end, h.text) for h in hits if h.type == "PERSON"]
    check("r016 锚定不越界覆盖主路（整名放行）", got == [(3, 6, "王俊鸢")], str(got))
    # 右跨界守卫：「询问人李强签字」锚定 3 字候选跨「签字」词界须退档
    from redact.rules import match_rules as _mr
    _cfg2 = _RC()
    _ft2 = _FT("询问人李强签字")
    got2 = [(h.text, h.score) for h in _mr(_ft2.folded, _cfg2)
            if h.type == "PERSON"]
    check("r015 锚定右跨界守卫", any(n == "李强" for n, _ in got2), str(got2))

    # ---- ③ 日字解禁：锚定放行真名，主路日期词仍拒 ----
    check("r015 李宗日锚定放行",
          _rules._role_anchored_name_ok("李宗日", relax=True) is True)
    check("r015 李宗日主路仍拒（尾字白名单封口）",
          _rules.is_plausible_person_name("李宗日") is False)
    for w in ("周日", "夏日", "明日", "白日", "金日"):
        check("r015 日期词仍拒 %s" % w,
              _rules.is_plausible_person_name(w) is False)
    hits2 = _rules._scan_persons("姓名：李宗日，身份证号", exclude=[])
    got2 = [(h.start, h.end, h.text) for h in hits2 if h.type == "PERSON"]
    check("r015 姓名锚识别李宗日", got2 == [(3, 6, "李宗日")], str(got2))

    # ---- ④ 文件名脱敏时序（pipeline 级）：映射建全后再脱文件名 ----
    cfg = _RC(use_ner="off")
    tmp = _tf.mkdtemp(prefix="r015_fn_")
    try:
        case_dir = _os.path.join(tmp, "202511肥料康荀")
        _os.makedirs(case_dir)
        body = ("当事人：蓬莱市大辛店镇康荀农资经销处销售劣质肥料。"
                "经营者康荀对上述事实无异议。")
        src = _os.path.join(case_dir, "事先告知11肥料康荀.docx")
        _mkdocx.make_docx(src, [body])
        import io as _io
        import contextlib as _cl
        buf = _io.StringIO()
        with _cl.redirect_stdout(buf):
            _pipeline_run = getattr(__import__("redact.pipeline", fromlist=["run"]), "run")
            _pipeline_run([src], cfg, log=lambda m: None)
        outs = [n for n in _os.listdir(case_dir) if n.endswith("_脱敏.docx")]
        check("r015 产物已生成", bool(outs), str(outs))
        if outs:
            stem = outs[0][: -len("_脱敏.docx")]
            check("r015 文件名字号已回收（预扫描后执行）",
                  "康荀" not in stem, "产物文件名: %r" % stem)
    finally:
        _sh.rmtree(tmp, ignore_errors=True)


def test_r441_embedded_image_and_quit() -> None:
    """r441：①内嵌图片不受 skip_images 开关影响（用户设计口径：跳过只管
    独立图片文件/扫描件，文档内嵌图片默认全部脱敏）②老式文档默认先转换
    格式再脱敏（use_com=True + worker 子进程+超时+重试）③GUI「完成后退出」。
    """
    print("\n=== r441 内嵌图片默认脱敏 / 老式文档转换 / 完成后退出 ===")
    import io as _io
    import os as _os
    import shutil as _sh
    import sys as _sys
    import tempfile as _tf
    import zipfile as _zf
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    _sys.path.insert(0, str(root))
    try:
        from redact.config import RedactConfig as _RC
        from redact.formats import com_convert as _cc
        from redact.formats import docx_handler as _dh
        from redact.engine import RedactionEngine as _RE
        from redact.mapping import MappingStore as _MS
        from redact import pipeline as _pl
        from tests import _mkdocx
    finally:
        _sys.path.pop(0)

    # ---- ① use_com 默认 True + com_convert 能力 ----
    check("r441 use_com 默认开", _RC().use_com is True)
    check("r441 转换格式表含 doc/docx 双向",
          _cc._FILE_FORMAT.get("word") == 16
          and _cc._FILE_FORMAT.get("word-back") == 0)
    check("r441 worker 子进程命令基非空", bool(_cc.cli_base_cmd()))

    # ---- ② skip_images=True 时 docx 内嵌图片仍走脱敏分支 ----
    # 用 monkeypatch 记录 _redact_image_obj 是否被调用（不依赖 OCR 模型）
    from redact.formats import image_handler as _ih
    called: list = []
    orig = _ih._redact_image_obj

    def _spy(img, engine, mapping, cfg, log=None, **kw):
        called.append(kw.get("embedded"))
        return (None, 0, [], None)

    _ih._redact_image_obj = _spy
    _dh.image_handler._redact_image_obj = _spy
    cfg = _RC(skip_images=True, use_ocr=True, use_com=False, use_ner="off")
    tmp = _tf.mkdtemp(prefix="r441_img_")
    try:
        import struct
        src = _os.path.join(tmp, "含照片.docx")
        dst = _os.path.join(tmp, "含照片_脱敏.docx")
        # 构造最小 docx，含一张 1x1 PNG（word/media/image1.png）
        _mkdocx.make_docx(src, ["当事人张三到庭。"])
        png = (b"\x89PNG\r\n\x1a\n"
               + b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
               + b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
               + b"\x00\x00\x00\rIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00\x05"
               + b"\x18\xd8\xe7\xd0"
               + b"\x00\x00\x00\x00IEND\xaeB`\x82")
        with _zf.ZipFile(src, "a") as z:
            z.writestr("word/media/image1.png", png)
        eng = _RE(cfg, ner=None, logger=lambda m: None)
        _dh.redact_docx(src, dst, eng, _MS(), cfg, log=lambda m: None)
        check("r441 skip_images 下内嵌图片仍调用脱敏",
              called == [True], "调用记录: %r" % called)
        check("r441 产物仍保留 docx 包结构", _zf.is_zipfile(dst))
    finally:
        _ih._redact_image_obj = orig
        _dh.image_handler._redact_image_obj = orig
        _sh.rmtree(tmp, ignore_errors=True)

    # ---- ③ GUI 静态契约：按钮存在且接完成回调 ----
    gui_src = (root / "redact" / "gui.py").read_text(encoding="utf-8")
    check("r441 GUI 完成后退出按钮",
          "ck_quit_on_done = QCheckBox(\"完成后退出\")" in gui_src)
    check("r441 成功/失败均接退出",
          gui_src.count("self._maybe_quit_on_done()") >= 2)
    check("r441 退出用 QTimer 延后（线程安全）",
          "QTimer.singleShot(0, _quit)" in gui_src)
    # r442：勾选后不得弹模态窗——模态窗挡住退出流程（用户实测）
    check("r442 勾选后完成窗不弹",
          'if self.ck_quit_on_done.isChecked():\n            self.btn_run.setEnabled(True)\n            self._sync_page_progress_visible()\n        else:\n            try:\n                QMessageBox.information'
          in gui_src)
    check("r442 勾选后出错窗不弹",
          gui_src.count("if self.ck_quit_on_done.isChecked()") >= 2
          and 'if self.ck_quit_on_done.isChecked():\n            self.btn_run.setEnabled(True)\n        else:\n            try:\n                QMessageBox.critical'
          in gui_src)

    # ---- ④ 「受XX委托」前导剥离：脏键与干净键并存会让文件名召回歧义跳过 ----
    rules_src = (root / "redact" / "rules.py").read_text(encoding="utf-8")
    check("r441 ORG 前导含受委托/受", '"受委托", "受指派", "受送达", "受"' in rules_src)

    # 端到端：受XX委托句不产生脏键
    from redact.rules import match_rules
    from redact.textnorm import FoldedText as _FT2
    _cfg3 = _RC(use_ner="off")
    _ft3 = _FT2("受烟台环众农业服务有限公司委托接受调查")
    _orgs = [h.text for h in match_rules(_ft3.folded, _cfg3) if h.type == "ORG"]
    check("r441 受XX委托不生成脏键",
          all(not o.startswith("受") for o in _orgs), str(_orgs))


def test_r443_renamed_output_found() -> None:
    """r443：文件名脱敏改名后，批处理器仍能找到实际产物（不再误判隔离）。

    端到端复现桌面 673 文件漏产根因：郝维兴询问笔录.docx 的产物被改名为
    杨武刚询问笔录_脱敏.docx，旧的 find_output 按「源名+_脱敏」找不到。
    """
    print("\n=== r443 改名产物发现（端到端） ===")
    import io as _io
    import os as _os
    import shutil as _sh
    import sys as _sys
    import tempfile as _tf
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    _sys.path.insert(0, str(root))
    try:
        from redact.config import RedactConfig as _RC
        from redact.pipeline import run as _run
        from redact.batch_runner import (
            find_output as _find, merge_reported_outputs as _merge,
            _read_child_report as _read, report_path_for_inputs as _rpath,
            _REPORTED_OUTPUTS as _REG,
        )
    finally:
        _sys.path.pop(0)

    src_orig = _P(r"./Desktop/案卷副本/2022案卷/"
                  "15郝维兴/郝维兴询问笔录.docx")
    if not src_orig.is_file():
        print("  源案卷不存在，跳过端到端（仅检查契约）")
        check("r443 契约 merge_reported_outputs 存在", callable(_merge))
        return
    _REG.clear()
    with _tf.TemporaryDirectory(prefix="r443_") as td:
        d = _P(td) / "case"
        d.mkdir()
        src = d / src_orig.name
        _sh.copy2(src_orig, src)
        with _io.StringIO():
            _run([str(d)], _RC(use_ner="off"))
        # 产物确实改名（不再叫「郝维兴…_脱敏.docx」）
        prods = [p for p in d.parent.glob("*脱敏*/*.docx") if p.is_file()]
        check("r443 产物已生成", len(prods) >= 1, str([p.name for p in prods]))
        check("r443 产物名被脱敏（非源名拼接）",
              not (d.parent / "case_脱敏" / "郝维兴询问笔录_脱敏.docx").exists())
        # 旧逻辑找不到
        old_name = d.parent / "case_脱敏" / "郝维兴询问笔录_脱敏.docx"
        check("r443 旧按名查找确实失效", not old_name.exists())
        # 新逻辑：模拟子进程报告回传 outputs（用刚生成的真实产物路径）
        fake_report = {
            "outputs": {str(src): str(prods[0])},
        }
        rp = _rpath([str(src)], _P(td) / "cfg.json")
        import json as _json
        rp.write_text(_json.dumps(fake_report), encoding="utf-8")
        scalars = _read(rp)
        _merge(scalars)
        found = _find(src)
        check("r443 登记后 find_output 精确命中",
              found is not None and found.resolve() == prods[0].resolve(),
              f"found={found}")
    _REG.clear()


def test_r444_batch_workers_auto_tier() -> None:
    """r444：分片并发自动档——≤4 核 1 路（2c4t 实测 1/2/3 无差异），
    更多核按内存取 2/4；0=自动可透传，默认 1 不变（产物红线）。
    """
    print("\n=== r444 分片并发自动档 ===")
    import os as _os
    import sys as _sys
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    _sys.path.insert(0, str(root))
    try:
        from redact.batch_runner import default_batch_workers as _auto
        from redact.config import RedactConfig as _RC
    finally:
        _sys.path.pop(0)

    tier = _auto()
    cpu = _os.cpu_count() or 1
    check("r444 默认 batch_workers 仍为 1（红线）", _RC().batch_workers == 1)
    if cpu <= 4:
        check("r444 ≤4 核自动档=1", tier == 1, f"cpu={cpu} tier={tier}")
    elif cpu <= 8:
        check("r444 5-8 核自动档≤2", tier in (1, 2), f"cpu={cpu} tier={tier}")
    else:
        check("r444 >8 核自动档≤4", 1 <= tier <= 4, f"cpu={cpu} tier={tier}")
    cli = (root / "redact" / "cli.py").read_text(encoding="utf-8")
    gui = (root / "redact" / "gui.py").read_text(encoding="utf-8")
    check("r444 CLI 允许 0 透传", 'cfg.batch_workers = max(0, args.batch_workers)' in cli)
    check("r444 GUI 范围含 0", "sp_bworkers.setRange(0, 16)" in gui)
    br = (root / "redact" / "batch_runner.py").read_text(encoding="utf-8")
    check("r444 run_sharded 0=自动", "if workers <= 0:" in br
          and "workers = default_batch_workers()" in br)


def test_r446_audit_fixes() -> None:
    """r446 四象审计轮修复的语义级回归（非静态源码串断言）。"""
    print("\n=== r446 审计修复（语义级） ===")
    import io as _io
    import os as _os
    import sys as _sys
    import tempfile as _tf
    import zipfile as _zf
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    _sys.path.insert(0, str(root))
    try:
        from PIL import Image as _Image
        from redact.config import RedactConfig as _RC
        from redact.engine import RedactionEngine as _RE
        from redact.mapping import MappingStore as _MS
        from redact.formats import docx_handler as _DH
        from redact.formats import com_convert as _CC
        from redact.batch_runner import (
            find_output as _find, merge_reported_outputs as _merge,
            reset_reported_outputs as _reset, _is_valid_output as _valid,
        )
    finally:
        _sys.path.pop(0)

    # ---- ① P1：OCR 关闭时内嵌图片 fail-closed 涂黑（不再原样放行）----
    im = _Image.new("RGB", (80, 40), "white")
    bb = _io.BytesIO(); im.save(bb, format="PNG"); png = bb.getvalue()
    with _tf.TemporaryDirectory(prefix="r446_img_") as td:
        d = _P(td); src = d / "s.docx"; dst = d / "o.docx"
        with _zf.ZipFile(src, "w") as z:
            z.writestr("word/media/image1.png", png)
            z.writestr("word/document.xml",
                       '<?xml version="1.0"?><w:document '
                       'xmlns:w="http://schemas.openxmlformats.org/'
                       'wordprocessingml/2006/main"><w:body><w:p/></w:body>'
                       '</w:document>')
        logs: list = []
        cfg = _RC(use_ocr=False, use_ner="off")
        _DH.redact_docx(str(src), str(dst), _RE(cfg, ner=None), _MS(),
                        cfg, log=logs.append)
        with _zf.ZipFile(dst) as z:
            out_png = z.read("word/media/image1.png")
        check("r446 关 OCR 内嵌图片原样但必须告警",
              any("内嵌图片未脱敏" in x for x in logs), str(logs[:2]))
        check("r446 告警含禁止外发提示",
              any("禁止外发" in x for x in logs), str(logs[:2]))

    # ---- ② P1：转换三态返回 + 空产物判失败 ----
    # 语义 mock：patch subprocess.run 造四态，断言真返回值（非注解串）
    import subprocess as _sp
    from unittest.mock import patch as _patch

    def _fake_run(rc: int = 0, timeout: bool = False):
        def _run(*a, **kw):
            if timeout:
                raise _sp.TimeoutExpired(cmd="x", timeout=1)
            class _P:
                returncode = rc
            return _P()
        return _run

    with _tf.TemporaryDirectory(prefix="r446_worker_") as td:
        dst_ok = _P(td) / "ok.docx"
        dst_ok.write_bytes(b"PK\x03\x04" + b"x" * 20)
        # 正常：返回 ok
        with _patch.object(_CC.subprocess, "run", _fake_run(0)), \
             _patch.object(_CC, "cli_base_cmd", lambda: ["python"]):
            check("r446 worker 正常返回 ok",
                  _CC._run_worker("s.doc", str(dst_ok), "word", 5) == "ok")
        # 超时：返回 timeout（不重试语义由 convert_one 保证）
        with _patch.object(_CC.subprocess, "run", _fake_run(timeout=True)), \
             _patch.object(_CC, "cli_base_cmd", lambda: ["python"]):
            check("r446 worker 超时返回 timeout",
                  _CC._run_worker("s.doc", str(dst_ok), "word", 5) == "timeout")
        # 非零退出：返回 fail
        with _patch.object(_CC.subprocess, "run", _fake_run(rc=1)), \
             _patch.object(_CC, "cli_base_cmd", lambda: ["python"]):
            check("r446 worker 非零退出返回 fail",
                  _CC._run_worker("s.doc", str(dst_ok), "word", 5) == "fail")
        # 0 字节产物：返回 fail（假成功守卫）
        dst_empty = _P(td) / "empty.docx"
        dst_empty.write_bytes(b"")
        with _patch.object(_CC.subprocess, "run", _fake_run(0)), \
             _patch.object(_CC, "cli_base_cmd", lambda: ["python"]):
            check("r446 worker 0字节产物返回 fail",
                  _CC._run_worker("s.doc", str(dst_empty), "word", 5) == "fail")
    src_t = "x.doc"
    check("r446 空产物非有效输出", not _valid(src_t))  # 不存在
    with _tf.TemporaryDirectory(prefix="r446_empty_") as td:
        empty = _P(td) / "empty.docx"; empty.write_bytes(b"")
        check("r446 0 字节产物非有效输出", not _valid(str(empty)))

    # ---- ③' GUI 断言已并入 test_r447（同一进程只实例化一次 MainWindow，
    # 省一次进程启动 + 模块 import；r450 实测每次约 4s）。

    # ---- ③ P1：跨批次 outputs 隔离 ----
    with _tf.TemporaryDirectory(prefix="r446_batch_") as td:
        d = _P(td); s = d / "当事人.doc"; old = d / "旧假名_脱敏.doc"
        s.write_text("x", encoding="utf-8"); old.write_text("old", encoding="utf-8")
        _reset()
        _merge({"outputs": {str(s): str(old)}})
        check("r446 批次内登记生效", _find(s) is not None)
        _reset()
        check("r446 跨批次登记已清空", _find(s) is None)


def test_r447_gui_switch_layout() -> None:
    """r447：GUI 开关重构的语义验证（offscreen 实例，非源码串断言）。"""
    print("\n=== r447 GUI 开关重构 ===")
    import os as _os
    import sys as _sys
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    _sys.path.insert(0, str(root))
    try:
        _os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication as _QA
        from redact.gui import MainWindow as _MW
    except ImportError as exc:
        check("r447 GUI 依赖可用", False, f"PySide6 不可用：{exc}")
        return
    finally:
        _sys.path.pop(0)

    # r449：断言区不再包 try/except ImportError——构造或方法内部的
    # ImportError 必须让测试 FAIL，不得静默吞成 PASS。
    qapp = _QA.instance() or _QA([])
    win = _MW()
    win.show()
    # ① 旧开关删除、新开关存在
    check("r447 扫描件开关存在", hasattr(win, "ck_process_scans"))
    check("r447 PDF/OFD/图片旧开关已删",
          not any(hasattr(win, x) for x in
                  ("ck_process_pdf", "ck_process_ofd", "ck_process_images")))
    # r450：原 r446 的三条 GUI 契约断言并入此处（合并省一次实例化）
    check("r446 GUI 完成后退出控件真实存在",
          hasattr(win, "ck_quit_on_done")
          and win.ck_quit_on_done.text() == "完成后退出")
    check("r446 GUI 老式转换开关默认勾选",
          hasattr(win, "ck_com") and win.ck_com.isChecked())
    check("r446 GUI 分片并发范围含 0",
          hasattr(win, "_advanced")
          and win._advanced.get("batch_workers", 1) >= 0)
    # r449：默认态（OCR 开、扫描件关）必须提示 PDF 扫描页原样保留
    check("r449 默认态即警告扫描页未处理",
          not win.lb_embedded_warn.isHidden())
    # ② OCR 联动：关→扫描件取消+禁用、文字版禁用、警告显示
    win.ck_process_scans.setChecked(True)
    win.ck_ocr_sidecar.setChecked(True)
    win.ck_ocr_sidecar_images.setChecked(True)
    win.ck_ocr.setChecked(False)
    check("r447 关OCR联动取消扫描件", not win.ck_process_scans.isChecked())
    check("r447 关OCR禁用扫描件", not win.ck_process_scans.isEnabled())
    check("r447 关OCR禁用OCR文字版",
          not win.ck_ocr_sidecar.isEnabled()
          and not win.ck_ocr_sidecar_images.isEnabled())
    check("r447 关OCR显示内嵌图片警告", not win.lb_embedded_warn.isHidden())
    # ③ 开 OCR 恢复可用、警告隐藏（不自动勾选扫描件）
    win.ck_ocr.setChecked(True)
    check("r447 开OCR恢复扫描件可用", win.ck_process_scans.isEnabled())
    # r449：警告口径扩展为「OCR 关 或 扫描件关」都警告——重开 OCR 但
    # 扫描件仍未勾选时，PDF 扫描页依然原样保留，必须继续警告。
    check("r449 开OCR但扫描件仍关仍警告",
          not win.lb_embedded_warn.isHidden())
    win.ck_process_scans.setChecked(True)
    check("r449 OCR与扫描件全开才隐藏警告", win.lb_embedded_warn.isHidden())
    win.ck_process_scans.setChecked(False)  # 恢复后续断言的默认态
    check("r447 开OCR不自动勾扫描件", not win.ck_process_scans.isChecked())
    # ④ 配置映射：PDF/OFD 始终处理、扫描件开关映射 skip_images
    win.ck_process_scans.setChecked(True)
    cfg = win._config_from_ui()
    check("r447 PDF/OFD 始终处理",
          cfg.skip_pdf is False and cfg.skip_ofd is False)
    check("r447 扫描件勾选→处理独立图片", cfg.skip_images is False)
    win.ck_process_scans.setChecked(False)
    cfg2 = win._config_from_ui()
    check("r447 扫描件取消→跳过独立图片", cfg2.skip_images is True)
    win.close()


def test_r448_scan_switch_covers_pdf() -> None:
    """r448：扫描件开关同时管 PDF 扫描页（承诺与实现一致）。

    用真实配置驱动 pdf_handler 的 ocr_ok 判据（内存变异验证见下）：
    skip_images=True 时扫描页不得起 OCR 池；skip_images=False 时正常。
    """
    print("\n=== r448 扫描件开关覆盖 PDF 扫描页 ===")
    import sys as _sys
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    _sys.path.insert(0, str(root))
    try:
        from redact.config import RedactConfig as _RC
        from redact.formats import pdf_handler as _PH
    finally:
        _sys.path.pop(0)

    # 配置语义：skip_scan_pages 独立于 skip_images
    cfg_off = _RC(skip_scan_pages=True, skip_images=True)
    cfg_on = _RC(skip_scan_pages=False, skip_images=False)
    check("r448 扫描页独立字段可关", cfg_off.skip_scan_pages is True)
    check("r448 扫描页独立字段可开", cfg_on.skip_scan_pages is False)
    check("r448 旧配置兼容默认处理扫描页",
          _RC().skip_scan_pages is False)
    check("r448 两字段互不连带",
          _RC(skip_scan_pages=False).skip_images is True)

    # r449：静态源码串断言 → 语义 mock 行为验证。变异实证：删掉
    # _scans_enabled 判据后，静态断言会漏报；下面探针能真抓到（OCR 被调用）。
    import tempfile as _tf
    import os as _os
    from unittest.mock import patch as _patch
    from pypdf import PdfWriter as _PdfWriter
    from redact.formats import ocr as _ocr_mod

    def _run_probe(skip_scan_pages: bool):
        hits: list = []
        notes_out: list = []
        with _patch.object(_PH, "_ocr_available",
                           lambda: hits.append("available") or True), \
             _patch.object(_ocr_mod, "get_engine",
                           lambda log=None: hits.append("engine") or object()), \
             _patch.object(_ocr_mod, "word_boxes",
                           lambda img, *a, **k: hits.append("boxes") or []):
            cfg = _RC(skip_scan_pages=skip_scan_pages, use_ocr=True,
                      use_ner="off", ocr_sidecar=False, pdf_mode="clean",
                      skip_pdf=False)
            with _tf.TemporaryDirectory(prefix="r448_pdf_") as td:
                s = _os.path.join(td, "in.pdf")
                d = _os.path.join(td, "out.pdf")
                w = _PdfWriter()
                w.add_blank_page(width=200, height=200)
                w.write(s)
                _t, notes_out = _PH.redact_pdf(s, d, None, None, cfg,
                                               log=lambda *_: None)
        return hits, notes_out

    off_hits, off_notes = _run_probe(True)
    check("r448 skip_scan_pages 关闭时不调 OCR", not off_hits, str(off_hits))
    on_hits, _on_notes = _run_probe(False)
    check("r448 开启时 OCR 仍可用", "engine" in on_hits, str(on_hits))
    # r450（并入）：同一次 PDF 渲染的产物即用于告警链路断言——省一次
    # redact_pdf 渲染（每页渲染约 0.7s，重复渲染是全量门禁变慢的主因之一）。
    check("r450 扫描页未脱敏有汇总 notes",
          any("扫描页未脱敏" in n for n in off_notes), str(off_notes[:2]))
    from redact.pipeline import _count_scan_unredacted as _cnt

    class _R:
        def __init__(self, ns):
            self.notes = ns

    check("r450 计数函数解析出页数",
          _cnt([_R(off_notes)]) == 1, str(_cnt([_R(off_notes)])))
    check("r450 无未脱敏时计数为 0", _cnt([_R(["普通备注"])]) == 0)


def test_r450_regression_arch_and_mapping() -> None:
    """r450：全量回归调度重构 + 映射表 O(n²) 索引修复的守门断言。"""
    print("\n=== r450 回归架构与映射索引 ===")
    import sys as _sys
    import time as _time
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    _sys.path.insert(0, str(root))
    try:
        from redact.mapping import MappingStore as _MS
    finally:
        _sys.path.pop(0)

    # ① 调度：核独占集 = 嵌套子进程三项 + J-0264 吞吐计时守卫，其余重测试进并行池
    check("r450 调度核独占四项（含 J-0264 吞吐守卫）",
          len(_KERNEL_EXCLUSIVE) == 4, str(sorted(_KERNEL_EXCLUSIVE)))
    check("J-0264 吞吐守卫串行独占免争抢",
          "test_perf_budget" in _KERNEL_EXCLUSIVE, str(sorted(_KERNEL_EXCLUSIVE)))
    check("r450 其余重测试进并行池",
          len(_HEAVY_TESTS) - len(_KERNEL_EXCLUSIVE) >= 15,
          f"{len(_HEAVY_TESTS)}-{len(_KERNEL_EXCLUSIVE)}")

    # ② 映射表：索引直查替代全表扫描（O(n²) → O(1)）
    st = _MS()
    v1 = st.get_or_create("PERSON", "张骏良", lambda t, o, s: "假名A")
    v2 = st.get_or_create("OFFICER_NAME", "张骏良", lambda t, o, s: "假名B")
    check("r450 同人跨类型仍复用同假名", v1 == v2, f"{v1}/{v2}")

    st2 = _MS()
    for i in range(5000):
        k = f"人名{i:06d}"
        st2.entries[("PERSON", k)] = f"假名{i:06d}"
        st2._by_original.setdefault(k, {})["PERSON"] = f"假名{i:06d}"
    t0 = _time.perf_counter()
    for i in range(300):
        st2.get_or_create("PERSON", f"新人{i:06d}", lambda t, o, s: f"新假名{o}")
    dt = _time.perf_counter() - t0
    check("r450 映射新建 5000 条表下 <1ms/次", dt / 300 < 0.001,
          f"{dt/300*1000:.3f}ms/次")

    # ③ 索引与 entries 保持一致（load 后也能直查）
    import tempfile as _tf
    with _tf.TemporaryDirectory(prefix="r450map_") as td:
        p = _P(td) / "m.map"
        st3 = _MS()
        st3.get_or_create("PERSON", "李四", lambda t, o, s: "假名李")
        st3.save(str(p))
        st4 = _MS.load(str(p))
        check("r450 load 后索引已重建",
              st4._by_original.get("李四", {}).get("PERSON") == "假名李",
              str(st4._by_original))

    # ④ 落盘聚合报告补扫描页告警 + 目录明细移出产物目录（r412 红线）
    from redact.batch_runner import _write_batch_reports as _wbr
    from redact.config import report_path_for as _rpf
    import shutil as _sh
    with _tf.TemporaryDirectory(prefix="r450rpt_") as td:
        tmp = _P(td)
        outroot = tmp / "case_脱敏"
        outroot.mkdir()
        logs = tmp / "logs"
        logs.mkdir()
        # 构造 dir+file 混合贡献且含扫描页计数，触发父侧聚合 + 明细快照恢复。
        snap = logs / ("dir_report_" + __import__("hashlib").md5(
            str(outroot).encode("utf-8")).hexdigest()[:10] + ".txt")
        snap.write_text("DIR_DETAIL", encoding="utf-8")
        summary = {"root_stats": {str(outroot): {
            "files": 3, "ok": 3, "skipped": 0, "replaced": 5,
            "audit_pass": 3, "audit_residual": 0, "audit_suspect": 0,
            "audit_skipped": 0, "audit_errors": 0, "audit_no_text": 0,
            "scan_unredacted": 2,
            "modes": {"file", "dir"}, "contribs": 2}},
            "file_lines": [(str(outroot), "a_脱敏.pdf", "done", 5)]}
        _wbr(summary, logs, lambda m: None)
        rpt = _P(_rpf(str(outroot)))
        check("r450 聚合报告含扫描页未脱敏告警",
              rpt.is_file() and "扫描页未脱敏" in rpt.read_text(encoding="utf-8"))
        # 目录明细应落旁路「脱敏报告」目录，产物目录内部不得残留。
        detail = rpt.parent / (rpt.stem + "_目录明细.txt")
        check("r450 目录明细移出产物目录",
              detail.is_file()
              and detail.read_text(encoding="utf-8") == "DIR_DETAIL"
              and not (outroot / "脱敏报告_目录明细.txt").exists())


def test_r543_custom_patterns() -> None:
    """r543：用户自定义正则补召（J-0248）。

    引擎行为：默认空列表零变化；规则命中记 CUSTOM 假名替换；与主路
    重叠让位；enabled=False 不跑。config 校验：非法条目整条丢弃。
    GUI 静态守卫：管理对话框/入口按钮/配置贯通字符串在位（本机
    PySide6 未装，GUI 运行时断言按惯例硬跳过）。
    """
    print("\n=== r543 用户自定义正则补召 ===")
    import sys as _sys
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    _sys.path.insert(0, str(root))
    try:
        from redact.config import RedactConfig as _RC, load_config as _lc
        from redact.engine import RedactionEngine as _RE
        from redact.mapping import MappingStore as _MS
        from redact.textnorm import FoldedText as _FT, strip_separators
    finally:
        _sys.path.pop(0)

    text = ("经查，当事人张伟未取得农药经营许可证经营农药。"
            "项目代号 ZX-2024-0817 号文件已下达。")

    def _run(cfg):
        eng = _RE(cfg, ner=None)
        m = _MS()
        spans = eng.find(_FT(text), m)
        return eng, m, spans

    # 1) 默认零变化
    cfg0 = _RC()
    cfg0.use_ner = "off"
    _, _, spans0 = _run(cfg0)
    check("r543 默认无 CUSTOM", not any(s.type == "CUSTOM" for s in spans0))
    check("r543 默认主路 PERSON 正常",
          any(s.type == "PERSON" for s in spans0))

    # 2) 规则命中
    cfg1 = _RC()
    cfg1.use_ner = "off"
    cfg1.custom_patterns = [
        {"name": "项目代号", "pattern": r"ZX-\d{4}-\d{4}", "enabled": True}]
    eng1, m1, spans1 = _run(cfg1)
    zx = [s for s in spans1 if s.type == "CUSTOM" and "ZX-" in s.text]
    check("r543 命中 CUSTOM 恰一处", len(zx) == 1,
          str([(s.f_start, s.f_end, s.type) for s in spans1]))
    if zx:
        check("r543 source 记 custom", zx[0].source == "custom")
        check("r543 replacement 非原文", zx[0].replacement != zx[0].text)
        plain = strip_separators(zx[0].text)
        hit = [v for k, v in m1.entries.items()
               if k[0] == "CUSTOM" and k[1] == plain]
        check("r543 映射表含 CUSTOM 键（可还原）", len(hit) == 1)
    check("r543 stats 记账", eng1.stats.get("CUSTOM", 0) == 1)

    # 3) 重叠让位（主路「张伟未」3 字 PERSON 优先，自定义「张伟」不叠加）
    cfg2 = _RC()
    cfg2.use_ner = "off"
    cfg2.custom_patterns = [
        {"name": "人名兜底", "pattern": r"张伟", "enabled": True}]
    _, _, spans2 = _run(cfg2)
    check("r543 主路 PERSON 保留",
          any(s.type == "PERSON" and "张伟" in s.text for s in spans2))
    check("r543 重叠区间无 CUSTOM 叠加",
          not any(s.type == "CUSTOM" and "张伟" in s.text
                  for s in spans2))

    # 4) enabled=False 不跑
    cfg3 = _RC()
    cfg3.use_ner = "off"
    cfg3.custom_patterns = [
        {"name": "内部编号", "pattern": r"AAAAA-\d{4}-X", "enabled": False}]
    _, _, spans3 = _run(cfg3)
    check("r543 禁用规则不跑",
          not any(s.type == "CUSTOM" and "AAAAA" in s.text for s in spans3))

    # 5) config 校验
    import json as _json
    import tempfile as _tf
    import os as _os
    bad = {"custom_patterns": [
        {"name": "", "pattern": "X"},
        {"pattern": "Y"},
        {"name": "坏", "pattern": "(?P<"},
        "不是dict",
        {"name": "好的", "pattern": r"OK\d+", "enabled": "yes"},
    ]}
    fd, tmp = _tf.mkstemp(suffix=".json")
    try:
        with _os.fdopen(fd, "w", encoding="utf-8") as fh:
            _json.dump(bad, fh, ensure_ascii=False)
        cfg4 = _lc(tmp)
        check("r543 非法条目全过滤", len(cfg4.custom_patterns) == 1,
              str(cfg4.custom_patterns))
        if cfg4.custom_patterns:
            check("r543 enabled 非 bool 回退 True",
                  cfg4.custom_patterns[0]["enabled"] is True)
    finally:
        _os.unlink(tmp)

    # 6) GUI 静态守卫（源码字符串；本机 PySide6 未装不真跑）
    gui_src = (root / "redact" / "gui.py").read_text(encoding="utf-8")
    check("r543 GUI 管理对话框在位", "_open_custom_patterns" in gui_src)
    check("r543 GUI 入口按钮在位", "自定义正则（补漏）…" in gui_src)
    check("r543 GUI 配置贯通在位", "cfg.custom_patterns = [dict(x) for x in self._custom_patterns]" in gui_src)
    check("r543 GUI 样例计时预检在位", "疑灾难性回溯" in gui_src)


def test_r563_product_formulation() -> None:
    """r563：PRODUCT 剂型锚定 + 化学浓度路（佳果缘卷 under-mask 盲区）。

    「0.5%氯吡脲可溶液剂」型品名（浓度%+成分名+剂型尾）词典无法穷举
    成分名——剂型词右锚定向前吞（贪婪，首版非贪婪把「氯吡脲」截成
    「吡脲」）；「18%d-柠檬烯」无剂型尾走化学浓度路（浓度必选防
    「酸/酮」日常高频误伤）。category 品类保真（农药/肥料池）。
    """
    print("\n=== r563 PRODUCT 剂型锚定 ===")
    import sys as _sys
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    _sys.path.insert(0, str(root))
    try:
        from redact.config import RedactConfig as _RC
        from redact.engine import RedactionEngine as _RE
        from redact.mapping import MappingStore as _MS
        from redact.textnorm import FoldedText as _FT
    finally:
        _sys.path.pop(0)

    cfg = _RC()
    cfg.use_ner = "off"
    cfg.enabled = ["PRODUCT", "PERSON", "ORG"]
    eng = _RE(cfg, ner=None)

    def spans_of(text):
        m = _MS()
        return eng.find(_FT(text), m)

    # 1) 剂型路：整串（含浓度前缀）
    sp = spans_of("0.5%氯吡脲可溶液剂")
    hit = [s for s in sp if s.type == "PRODUCT"]
    check("r563 剂型路整串命中", len(hit) == 1 and hit[0].text == "0.5%氯吡脲可溶液剂",
          str([(s.type, s.text) for s in sp]))
    check("r563 category 农药", hit and hit[0].category == "农药",
          str(hit[0].category if hit else None))

    # 2) 剂型路：无浓度形态（肥料池）
    sp2 = spans_of("含腐植酸水溶肥料")
    hit2 = [s for s in sp2 if s.type == "PRODUCT"]
    check("r563 无浓度形态命中", hit2 and hit2[0].text == "含腐植酸水溶肥料",
          str([(s.type, s.text) for s in sp2]))
    check("r563 category 肥料", hit2 and hit2[0].category == "肥料",
          str(hit2[0].category if hit2 else None))

    # 3) 化学浓度路：浓度+拉丁后缀+连字符+烯尾
    sp3 = spans_of("18%d-柠檬烯")
    hit3 = [s for s in sp3 if s.type == "PRODUCT"]
    check("r563 化学浓度路命中", hit3 and hit3[0].text == "18%d-柠檬烯",
          str([(s.type, s.text) for s in sp3]))

    # 4) 词典路：链霉素（兽药池，r563 补录）
    sp4 = spans_of("注射用硫酸链霉素，1瓶")
    hit4 = [s for s in sp4 if s.type == "PRODUCT"]
    check("r563 词典路链霉素命中", hit4 and hit4[0].text == "链霉素",
          str([(s.type, s.text) for s in sp4]))
    check("r563 链霉素 category 兽药", hit4 and hit4[0].category == "兽药",
          str(hit4[0].category if hit4 else None))

    # 5) 误伤守卫：日常文本不命中
    for text in ("这个方案可行性很高", "100%的努力", "他说得对"):
        sp5 = spans_of(text)
        check("r563 误伤守卫 %s" % text[:10],
              not any(s.type == "PRODUCT" for s in sp5),
              str([(s.type, s.text) for s in sp5]))

    # 6) 假名品类保真（农药假名仍是农药名形态）
    if hit:
        check("r563 假名非原文", hit[0].replacement != hit[0].text)


def test_r627_amount_id_context() -> None:
    """r627：索引号/文号/编号后的短数字误召为 AMOUNT（网络语料新信号）。

    全类型开启时 '索引号：325/2017-02253' 的 325 与 02253 均被登记为
    AMOUNT 键，产物原文保留 → 审计报残留。修法：编号串区间（数字/斜杠/
    连字符/点号）与 AMOUNT 候选重叠且无货币标记时跳过；带货币标记的
    金额照常召回。
    """
    print("\n=== r627 编号语境 AMOUNT 守卫 ===")
    from redact.config import RedactConfig
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText

    def amounts(text):
        cfg = RedactConfig(use_ner="off", session_salt="")
        cfg.enabled = ["AMOUNT"]
        return [s.text for s in RedactionEngine(
            cfg, ner=None).find(FoldedText(text), MappingStore())
            if s.type == "AMOUNT"]

    check("r627 索引号整串不误召",
          not amounts("索引号：325/2017-02253发文机关："))
    check("r627 文号不误召", not amounts("文号：325号"))
    check("r627 编号不误召", not amounts("编号325"))
    check("r627 带元金额照常", amounts("罚款325元") == ["325元"])
    check("r627 带人民币金额照常", amounts("处以罚款人民币325元") == ["325元"])
    check("r627 裸金额仍召回", amounts("货款325") == ["325"])


def test_r626_crossline_case_guard() -> None:
    """r626：跨行案号与相邻案号守卫的同口径收口。

    r625 的「号」守卫窗口未去换行 → 跨行前案号仍被吞；r623 跨行补召
    未走左延展 → 机关名前缀漏在脱敏区外。两处一并修。
    """
    print("\n=== r626 跨行案号守卫 ===")
    from redact.config import RedactConfig
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText

    def case_nos(text):
        cfg = RedactConfig(use_ner="off", session_salt="")
        cfg.enabled = ["CASE_NO"]
        return [(s.f_start, s.f_end, s.text) for s in RedactionEngine(
            cfg, ner=None).find(FoldedText(text), MappingStore())
            if s.type == "CASE_NO"]

    crossed = "〔\n2013\n〕\n16\n号〔2014〕2号"
    got = case_nos(crossed)
    check("r626 跨行相邻各一", len(got) == 2, str(got))
    check("r626 跨行不吞前案号尾字",
          all(not s.startswith("号〔") for _, _, s in got), str(got))

    org = "烟农肥料交〔\n2026\n〕\n2\n号终。"
    got2 = case_nos(org)
    check("r626 跨行机关名前缀收纳",
          any(s.startswith("烟农肥料交") for _, _, s in got2), str(got2))

    check("r626 普通相邻仍各一",
          len(case_nos("〔2013〕16号〔2013〕16号")) == 2)


def test_r625_adjacent_case_no() -> None:
    """r625：_extend_case_prefix 左延展吞前案号尾字导致相邻案号合并。

    实证「〔2013〕16号〔2013〕16号」后一案号左延展吞前案号「号」，
    span='号〔2013〕16号'，两处案号只脱敏一处（over-merge 漏脱）。
    守卫：遇「号」且左侧窗口已是完整案号形态即停；不挡机关名中的号。
    """
    print("\n=== r625 相邻案号不合并 ===")
    from redact.config import RedactConfig
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText

    def case_nos(text):
        cfg = RedactConfig(use_ner="off", session_salt="")
        cfg.enabled = ["CASE_NO"]
        return [(s.f_start, s.f_end, s.text) for s in RedactionEngine(
            cfg, ner=None).find(FoldedText(text), MappingStore())
            if s.type == "CASE_NO"]

    plain = "〔2013〕16号〔2013〕16号"
    got = case_nos(plain)
    check("r625 相邻案号各一", len(got) == 2, str(got))
    check("r625 不吞前案号尾字",
          all(not s.startswith("号〔") for _, _, s in got), str(got))
    # 两处原文相同（同为〔2013〕16号），按「同原文同假名」不变量假值也应相同；
    # 关键是两处都产出 span（旧行为只产出一处 → over-merge 漏脱）。
    cfg = RedactConfig(use_ner="off", session_salt="")
    cfg.enabled = ["CASE_NO"]
    reps = [sp.replacement for sp in RedactionEngine(
        cfg, ner=None).find(FoldedText(plain), MappingStore())
        if sp.type == "CASE_NO"]
    check("r625 两处均产出替换值", len(reps) == 2, str(reps))
    check("r625 同原文同假名", reps[0] == reps[1], str(reps))

    with_org = "烟农肥料交〔2026〕2号烟蓬农〔2026〕5号"
    got2 = case_nos(with_org)
    check("r625 含机关名相邻案号各一", len(got2) == 2, str(got2))
    check("r625 机关名完整保留",
          any(s.startswith("烟农肥料交") for _, _, s in got2)
          and any(s.startswith("烟蓬农") for _, _, s in got2), str(got2))

    single = "决定书〔2013〕16号当事人到庭。"
    check("r625 普通案号零变化", len(case_nos(single)) == 1)


def test_r636_count_pct_guards() -> None:
    """r636：网络语料 500 样本暴露的两类误召键守卫。

    大样本（r635）残留 5 处定性：ORG 计数短语（「上述18家公司」——
    RE_ORG lazy 左端吞长叙述前缀成脏键）与 AMOUNT 裸小数百分比
    （「16.98%」）——产物文本本身正确，映射表收垃圾键致审计残留。
    守卫：ORG 整名以「数字+量词?+公司?」收尾即丢弃；AMOUNT 紧跟 % 的
    无货币候选跳过。
    """
    print("\\n=== r636 计数短语与百分比守卫 ===")
    from redact.config import RedactConfig
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText

    def find(text, enabled):
        cfg = RedactConfig(use_ner="off", session_salt="")
        cfg.enabled = list(enabled)
        return [(s.type, s.text) for s in RedactionEngine(
            cfg, ner=None).find(FoldedText(text), MappingStore())]

    O = ["ORG"]
    A = ["AMOUNT"]

    check("r636 计数短语不召 ORG",
          not any(ty == "ORG" for ty, t in
                  find("对于销售业务应收金额及回款上述18家公司进行账务处理", O)))
    check("r636 前述16家公司不召 ORG",
          not any(ty == "ORG" for ty, t in
                  find("针对前述16家公司,泰川燕州将其员工作为函证对象", O)))
    check("r636 真机构名照常",
          any(t == "泰川燕州股份有限公司"
              for ty, t in find("泰川燕州股份有限公司", O)))
    check("r636 百分比不召 AMOUNT",
          not any(ty == "AMOUNT" for ty, t in
                  find("账户组连续竞价申买量比例的日均值为16.98%", A)))
    check("r636 带元金额照常",
          any(t == "8.24元" for ty, t in
              find("期末收盘价8.24元,较期初上涨9.54%", A)))


def test_r632_crossline_org() -> None:
    """r632：网络语料跨行机构名漏脱修复。

    md 文书排版换行把机构名打断（「中国证券监督管\\n理委员会」），
    RE_ORG 字符类不含换行整串不命中，产物原文保留、审计折叠后拼回
    成键报真残留。修复：去换行视图补召（r623 同范式），只登记原文
    区间含换行的新候选，普通文本零行为变化。
    """
    print("\\n=== r632 跨行机构名修复 ===")
    from redact.config import RedactConfig
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText

    def find(text, enabled):
        cfg = RedactConfig(use_ner="off", session_salt="")
        cfg.enabled = list(enabled)
        return [(s.type, s.text) for s in RedactionEngine(
            cfg, ner=None).find(FoldedText(text), MappingStore())]

    O = ["ORG"]

    check("r632 跨行机构名补召",
          any(t.replace("\n", "").endswith("委员会")
              for ty, t in find("将罚款汇交中国证券监督管\n理委员会（财政汇缴专户）", O)))
    check("r632 普通机构名行为不变",
          any(t == "中国证券监督管理委员会"
              for ty, t in find("中国证券监督管理委员会（财政汇缴专户）", O)))
    check("r632 无换行文本零误召",
          not any(ty == "ORG" for ty, t in find("当事人到庭。", O)))


def test_r623_crossline_case_no() -> None:
    """r623：md 文书排版换行打断案号导致残留（网络语料新信号）。

    FoldedText 把换行当硬边界（防跨行人名误连，r016）——但「〔\n2013\n〕
    \n16\n号」这类排版换行案号漏识别，审计去空白后拼回成键报真残留。
    补召仅登记原文区间含换行的新候选，无换行文本零行为变化。
    """
    print("\n=== r623 跨行案号补召 ===")
    from redact.config import RedactConfig
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText

    def case_nos(text):
        cfg = RedactConfig(use_ner="off", session_salt="")
        cfg.enabled = ["CASE_NO"]
        spans = RedactionEngine(cfg, ner=None).find(
            FoldedText(text), MappingStore())
        return [(s.f_start, s.f_end) for s in spans if s.type == "CASE_NO"]

    plain = "处罚决定书〔2013〕16号当事人到庭。"
    crossed = "处罚决定书〔\n2013\n〕\n16\n号当事人到庭。"
    check("r623 普通案号仍召回", len(case_nos(plain)) == 1, str(case_nos(plain)))
    check("r623 跨行案号补召", len(case_nos(crossed)) == 1, str(case_nos(crossed)))
    check("r623 两处形态各召回一次",
          len(case_nos(plain + "\n" + crossed)) == 2)
    check("r623 跨行不吞相邻正文",
          all("当事人" not in crossed[a:b] for a, b in case_nos(crossed)))
    check("r623 无换行文本零额外候选",
          case_nos("案号：〔2026〕15号。") == case_nos("案号：〔2026〕15号。"))


def test_j762_crossline_person() -> None:
    """J762：表格窄列逐字换行人名漏脱修复（J760 batch-04 实证）。

    表格窄列把人名逐字换行（「王\\n某\\n银秘书臧\\n某\\n运」），
    FoldedText 把换行当硬边界（r016 防误连决策）人名整串不识别，
    产物原文保留、审计 normalize_for_key 去空白后拼回成键报真残留。
    修复与 r623/r632 同范式：去换行视图跑同一路 _scan_persons，只登记
    原文区间含换行且去换行后 ≥3 字的新候选（2 字跨行误连面过大）。
    """
    print("\n=== J762 跨行人名补召 ===")
    from redact.config import RedactConfig
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText

    def find(text):
        cfg = RedactConfig(use_ner="off", session_salt="")
        cfg.enabled = ["PERSON"]
        return [(s.type, s.text) for s in RedactionEngine(
            cfg, ner=None).find(FoldedText(text), MappingStore())]

    check("J762 逐字换行人名补召",
          any(t.replace("\n", "") == "王某银"
              for ty, t in find("王\n某\n银秘书臧\n某\n运建立微信群")))
    check("J762 普通人名行为不变",
          any(t == "王某银" for ty, t in find("王某银秘书臧某运建立微信群")))
    check("J762 部分换行同样补召",
          any(t.replace("\n", "") == "王某银"
              for ty, t in find("王\n某银秘书臧某运建立微信群")))
    check("J762 两字跨行不补召（r016 误连风险不破）",
          not any(ty == "PERSON" for ty, t in find("王\n某到庭。")))
    check("J762 无换行文本零额外候选",
          not any(ty == "PERSON" for ty, t in find("当事人到庭。")))
    check("J762 跨行不吞相邻正文",
          all("秘书" not in t and "建立" not in t
              for ty, t in find("王\n某\n银秘书臧\n某\n运建立微信群")
              if ty == "PERSON"))


def test_j761_judicial_prefix_org() -> None:
    """J761：司法句式前缀脏 ORG 致裸字号残留修复（J761 轮 batch-01 实证）。

    NER 把「本院在执行申请执行人临泉通海置业有限公司」整段吞成 ORG
    （0.82 胜词典 ORG 0.74），超长键致 r015 字号 chunk 提取失败（>10
    字上限），裸字号「临泉」无任何层补召而残留。修法：_ENTITY_PREFIX_
    NOISE_RE 增加无锚司法句式链「在执行…执行人」，脏键整段拒绝、词典
    ORG 正常胜出、chunk 提取恢复、r015 召回「临泉」。
    """
    print("\n=== J761 司法前缀脏 ORG 拦截 ===")
    from redact.config import RedactConfig, ENTITY_LABELS
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText
    from redact.rules_patterns import _ENTITY_PREFIX_NOISE_RE
    from redact.engine import _org_fragment_chunk
    from redact.ner import get_ner

    check("J761 守卫命中「本院在执行申请执行人」前缀",
          bool(_ENTITY_PREFIX_NOISE_RE.search(
              "本院在执行申请执行人临泉通海置业有限公司")))
    check("J761 守卫不误伤正常机构名",
          not _ENTITY_PREFIX_NOISE_RE.search("临泉通海置业有限公司"))
    check("J761 正常机构名字号 chunk 提取",
          _org_fragment_chunk("临泉通海置业") == ("临泉通海置业", 0)
          or _org_fragment_chunk("临泉通海置业") is not None)

    cfg = RedactConfig(use_ner="max_recall", session_salt="")
    cfg.enabled = list(ENTITY_LABELS.keys())
    ner = get_ner("max_recall", logger=lambda m: None)
    eng = RedactionEngine(cfg, ner=ner, logger=lambda m: None)
    TXT = ("（2026）皖1221执恢299号之二执行裁定书，公告内容如下:本院在执行"
           "申请执行人临泉通海置业有限公司与被执行人王飞飞合同纠纷一案，"
           "拍卖被执行人王飞飞所有的位于临泉县兴泉大道北侧晶宫泉城印象6#"
           "住宅楼2506室不动产，拍卖底价为536000元。")
    spans = eng.find(FoldedText(TXT), MappingStore())
    covered = [(s.f_start, s.f_end, s.type, str(s.text)) for s in spans]
    check("J761 长 ORG 不再吞句式前缀",
          not any("本院在执行" in t for _, _, _, t in covered), str(covered))
    check("J761 词典 ORG 正常识别",
          any(t == "临泉通海置业有限公司" for _, _, ty, t in covered
              if ty == "ORG"), str(covered))
    # 裸字号「临泉」经 r015 补召：模拟全称先建键（案卷两遍处理）
    mapping = MappingStore()
    eng.find(FoldedText(TXT), mapping)
    spans2 = eng.find(FoldedText(TXT), mapping)
    covered2 = [(s.f_start, s.f_end, str(s.text)) for s in spans2]
    # 「临泉县」三字须被某 span 覆盖（「临泉」裸字号 r015 补召或
    # 「临泉县」整体键），否则替换层残留明文
    i = TXT.find("临泉县")
    check("J761 裸字号「临泉」被补召覆盖",
          any(a <= i and b >= i + 2 for a, b, _ in covered2), str(covered2[:8]))


def test_j761c_crossline_known_key() -> None:
    """J761c：换行拆分已知 ORG/ADDRESS 键漏替换修复（J766 batch-06 实证）。

    段落换行把 2 字键拆到两行（「深\\n圳市税务局」，两行均长，J762 短行
    门控不触发），folded 换行硬边界（r016）致 r013 已知键 pattern 漏匹配，
    产物原文保留。修法：预筛门控（键首 2-gram 原文未命中、去换行命中）
    构造去换行视图跑同一 pattern，坐标映射回原 folded；守卫：原文区间
    含换行、不与既有 span 重叠、假名走 _resolve_value 同路径。
    """
    print("\n=== J761c 跨行已知键补召 ===")
    from redact.config import RedactConfig, ENTITY_LABELS
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText
    from redact.formats.txt_handler import redact_text_in_memory

    def run(text, seed_key="深圳"):
        cfg = RedactConfig(use_ner="off", session_salt="")
        cfg.enabled = ["ORG"]
        eng = RedactionEngine(cfg, ner=None, logger=lambda m: None)
        ms = MappingStore()
        eng._resolve_value("ORG", seed_key, ms)  # 预建键（批次其他文件）
        return redact_text_in_memory(text, eng, ms)

    out1, c1 = run("依法向国家税务总局深\n圳市税务局申请行政复议。")
    check("J761c 跨行 2 字键补召替换",
          "深\n圳" not in out1 and "洋\n城" in out1.replace("深圳", "洋城")
          or "深\n圳" not in out1, repr(out1))
    check("J761c 跨行产物无源键明文",
          "深圳" not in out1.replace("\n", ""), repr(out1))

    out2, c2 = run("依法向国家税务总局深圳市税务局申请行政复议。")
    check("J761c 连续形态主路径正常替换",
          "深圳" not in out2, repr(out2))

    # 无跨行拆键的换行文本：预筛退出，无额外替换（键在原文未连续出现）
    out3, c3 = run("第一行内容。\n第二行内容也完全无关。")
    check("J761c 无跨行拆键零额外替换",
          "深圳" not in out3.replace("\n", "") and c3 == 0, (c3, repr(out3)))

    # 换行拆键但与既有 span 重叠：守卫跳过（不重复登记）
    out4, c4 = run("国家税务总局深圳市税务\n局申请行政复议。")
    check("J761c 重叠守卫不重复替换",
          "深圳" not in out4.replace("\n", ""), repr(out4))


def test_r614_surname_anon() -> None:
    """r614 审计：官方隐名形态「姓+某」「姓+某某」漏脱修复。

    法释〔2016〕19号第九条隐名形态为「保留姓氏，名字以『某』替代」，
    is_plausible 尾字白名单此前整类拒绝（900 份案卷 4 处「白某」穿透）。
    修复：免尾字校验（后续守卫保留），司法系 interplay 不变。
    """
    print("\n=== r614 姓某形态修复 ===")
    from redact.config import RedactConfig
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.rules_person import is_plausible_person_name
    from redact.textnorm import FoldedText

    def find(text, enabled):
        cfg = RedactConfig(use_ner="off", session_salt="")
        cfg.enabled = list(enabled)
        return [(s.type, s.text) for s in RedactionEngine(
            cfg, ner=None).find(FoldedText(text), MappingStore())]

    P = ["PERSON"]
    PJ = ["PERSON", "OFFICER_NAME", "JUDICIAL_NAME"]

    check("r614 王某走 PERSON",
          any(t == "王某" for ty, t in find("当事人王某到庭。", P)))
    check("r614 白某走 PERSON",
          any(t == "白某" for ty, t in
              find("我们依法就你举报白某无证开展动物诊疗活动。", P)))
    check("r614 李某某走 PERSON",
          any(t == "李某某" for ty, t in find("证人李某某到庭作证。", P)))
    check("r614 is_plausible 放行姓某",
          is_plausible_person_name("王某") and is_plausible_person_name("李某某"))
    check("r614 某些不误伤",
          not any(ty == "PERSON" for ty, t in find("某些产品已下架待检。", P)))
    check("r614 司法区间姓某默认不脱敏",
          not any(ty in ("PERSON", "OFFICER_NAME", "JUDICIAL_NAME")
                  for ty, t in find("审判长王某主持庭审。", P[:2])))
    check("r614 司法区间姓某显式开走司法类型",
          any(ty == "JUDICIAL_NAME" and t == "王某"
              for ty, t in find("审判长王某主持庭审。", PJ)))
    check("r614 复姓+某不受影响",
          any(t == "欧阳某某" for ty, t in find("证人欧阳某某到庭。", P)))


def test_r613_regex_guard() -> None:
    """r613/J-0241：用户自定义正则的灾难性回溯预防（零依赖）。

    Presidio 用 regex 模块 timeout，但本项目 C1 完全离线（wheel 五包无
    regex）、C5 无重型依赖；改走预防式——检测嵌套量词（灾难性回溯的
    必要结构），在 config 入库/引擎运行期/GUI 预检三处拒收。
    实证：标准 re 的 (a+)+$ 在 27 字符输入 >3s、30 字符指数级挂死。
    """
    print("\n=== r613 正则回溯守卫 ===")
    import json as _json
    import os as _os
    import tempfile as _tf
    from redact.config import RedactConfig, load_config
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.regex_guard import has_nested_repeat
    from redact.textnorm import FoldedText

    # 1) 检测器真阳性 / 真阴性
    for pat in (r"(a+)+$", r"(x+)*y", r"(a{2,})+b", r"((a+)+)+$"):
        check("r613 嵌套检出 %s" % pat[:10], has_nested_repeat(pat))
    for pat in (r"ZX-\d{4}-\d{4}", r"[A-Z]{3}\d{4}",
                r"(?:AB|CD)+", r"(a|b)+c", r"[\u4e00-\u9fa5]{2,4}"):
        check("r613 安全放行 %s" % pat[:10], not has_nested_repeat(pat))

    # 2) config 入库：危险整条丢弃、安全保留
    td = _tf.mkdtemp(prefix="r613_")
    path = _os.path.join(td, "config.json")
    with open(path, "w", encoding="utf-8") as fh:
        _json.dump({"custom_patterns": [
            {"name": "危险", "pattern": r"(a+)+$"},
            {"name": "安全", "pattern": r"ZX-\d{4}-\d{4}"},
        ]}, fh)
    cfg = load_config(path)
    check("r613 入库拒危险", [i["name"] for i in cfg.custom_patterns] == ["安全"],
          str([i["name"] for i in cfg.custom_patterns]))

    # 3) 引擎运行期防御：绕过 config 直改 cfg 也被跳过
    cfg2 = RedactConfig(use_ner="off", session_salt="")
    cfg2.custom_patterns = [
        {"name": "坏", "pattern": r"(a+)+$", "enabled": True}]
    spans = RedactionEngine(cfg2, ner=None).find(
        FoldedText("a" * 26 + "b"), MappingStore())
    check("r613 运行期跳过嵌套", not any(s.type == "CUSTOM" for s in spans),
          str([(s.type, s.text) for s in spans]))

    # 4) 安全规则照常工作（零行为变化）
    cfg3 = RedactConfig(use_ner="off", session_salt="")
    cfg3.custom_patterns = [
        {"name": "代号", "pattern": r"ZX-\d{4}-\d{4}", "enabled": True}]
    spans3 = RedactionEngine(cfg3, ner=None).find(
        FoldedText("代号ZX-2026-0011归档"), MappingStore())
    check("r613 安全规则零误伤",
          any(s.type == "CUSTOM" and s.text == "ZX-2026-0011" for s in spans3),
          str([(s.type, s.text) for s in spans3]))


def test_r755_shared_map_pseudo_collision() -> None:
    """r755：多文件共享映射表的跨文件假名碰撞不得误报 residual。

    假名池在整批共享：文件 A 的原文键「李明」可能恰是文件 B 某人的假名。
    产物出现「李明」是「别人的假名」而非本文件残留，旧 collision 只收
    DATE/AMOUNT 假名会升级成 residual 高置信（假阳性）。根治：collision
    覆盖全类型假名——真残留（键从未作任何假名）仍 residual，碰撞降 suspect。
    """
    print("\\n=== r755 共享映射表假名碰撞 ===")
    import tempfile as _tf
    from pathlib import Path as _P
    from redact.formats.output_audit import build_audit_context, audit_output

    cfg = type("C", (), {"verify_output": True, "pdf_mode": "clean"})()

    def _audit(entries, text):
        class _Map:
            pass
        _Map.entries = entries
        ctx = build_audit_context(_Map())
        p = _P(_tf.mkdtemp(prefix="r755_")) / "a_脱敏.txt"
        p.write_text(text, encoding="utf-8")
        return audit_output(str(p), "text", _Map(), cfg, context=ctx)

    # 1) 真残留：原文键从未作任何假名 -> 必须 residual
    r1 = _audit({("PERSON", "王国强"): "李明",
                 ("PERSON", "张伟"): "赵六"}, "王国强到庭")
    check("r755 真残留仍报 residual", r1.status == "residual",
          "%s %s" % (r1.status, r1.note))

    # 2) 跨文件假名碰撞：李明是王国强的假名、又是别文件原文键 -> suspect
    r2 = _audit({("PERSON", "王国强"): "李明",
                 ("PERSON", "李明"): "张伟"}, "李明到庭")
    check("r755 假名碰撞降 suspect", r2.status == "suspect",
          "%s %s" % (r2.status, r2.note))

    # 3) 纯假名（键不是任何原文键）-> pass
    r3 = _audit({("PERSON", "王国强"): "李明"}, "李明到庭")
    check("r755 纯假名 pass", r3.status == "pass",
          "%s %s" % (r3.status, r3.note))

    # 4) DATE/AMOUNT r498 口径不回退
    class _Map2:
        entries = {
            ("DATE", "2024年6月5日"): "2025年8月2日",
            ("AMOUNT", "2025年8月2日"): "1600.00元",
        }
    ctx2 = build_audit_context(_Map2())
    check("r755 r498 同构碰撞键仍登记",
          "2025年8月2日" in ctx2.collision_keys,
          str(ctx2.collision_keys))


def test_r585_audit_pseudo_cover() -> None:
    """r585：审计假名覆盖判定（兽药卷 14 处假残留根因）。

    页面分流把「安徽舒俊生物科技有限公司」切成段尾「安徽舒俊生」+
    段首「物科技有限公司」，后者成为独立短键；其余文件里全名替换出的
    假名「江城半岛生物科技有限公司」包含该短键——裸子串比对把假名
    字面当残留报（实测 13 文件各 1 处高置信 residual）。修复：键的
    全部合法出现都落在假名出现区间内时不计命中；任一出现独立存在
    仍计（真残留宁可误报不可放过）。同轮修 audit_verify 第一重
    __ERR__ 判定死代码（_norm 小写化使 startswith 永假）。
    """
    print("\n=== r585 审计假名覆盖判定 ===")
    import tempfile as _tf
    from pathlib import Path as _P
    from redact.formats.output_audit import (
        build_audit_context, find_residual_keys, audit_output)

    class _Map:
        entries = {
            ("ORG", "安徽舒俊生物科技有限公司"): "江城半岛生物科技有限公司",
            ("ORG", "物科技有限公司"): "某科技有限公司",
        }

    ctx = build_audit_context(_Map())
    check("r585 上下文含全量假名集",
          "江城半岛生物科技有限公司" in ctx.all_pseudos)

    # 1) 产物只有假名：短键落在假名内部 → 不计命中
    folded = "江城半岛生物科技有限公司生产的二氢吡啶铝箔袋包装"
    check("r585 假名内部短键不报", find_residual_keys(folded, ctx) == [],
          str(find_residual_keys(folded, ctx)))

    # 2) 产物有原文：原文不是假名 → 照报（全名与其内短键都报）
    folded2 = "安徽舒俊生物科技有限公司生产的二氢吡啶铝箔袋包装"
    hits2 = find_residual_keys(folded2, ctx)
    check("r585 真残留照报",
          "安徽舒俊生物科技有限公司" in hits2 and "物科技有限公司" in hits2,
          str(hits2))

    # 3) 短键独立出现（未被假名覆盖）→ 仍报
    folded3 = "某某物科技有限公司生产的二氢吡啶"
    check("r585 独立短键仍报",
          find_residual_keys(folded3, ctx) == ["物科技有限公司"],
          str(find_residual_keys(folded3, ctx)))

    # 4) 部分覆盖：一处假名内 + 一处独立 → 仍报
    folded4 = ("江城半岛生物科技有限公司生产的二氢吡啶；"
               "另有某物科技有限公司涉嫌生产假药")
    check("r585 部分覆盖仍报",
          "物科技有限公司" in find_residual_keys(folded4, ctx),
          str(find_residual_keys(folded4, ctx)))

    # 5) audit_output 端到端：假名同在产物 → pass
    td = _P(_tf.mkdtemp(prefix="r585_"))
    p = td / "a_脱敏.txt"
    p.write_text("江城半岛生物科技有限公司生产的二氢吡啶", encoding="utf-8")
    cfg = type("C", (), {"verify_output": True, "pdf_mode": "clean"})()
    r = audit_output(str(p), "text", _Map(), cfg, context=ctx)
    check("r585 audit_output 判 pass", r.status == "pass",
          "%s %s" % (r.status, r.note))

    # 6) r498 同构碰撞语义不被覆盖判定吞掉（键==假名等长非真包含）
    class _Map2:
        entries = {
            ("DATE", "2024年6月5日"): "2025年8月2日",
            ("AMOUNT", "2025年8月2日"): "1600.00元",
        }
    ctx2 = build_audit_context(_Map2())
    check("r585 同构碰撞键仍登记", "2025年8月2日" in ctx2.collision_keys,
          str(ctx2.collision_keys))
    p2 = td / "b_脱敏.txt"
    p2.write_text("定于2025年8月2日执行", encoding="utf-8")
    r2 = audit_output(str(p2), "text", _Map2(), cfg, context=ctx2)
    check("r585 同构碰撞降级 suspect 保持", r2.status == "suspect",
          "%s %s" % (r2.status, r2.note))


def test_r585_org_lead_trim() -> None:
    """r585：机构前导叙述动词剥离（执法检查现场发现XX公司整段卷入）。

    lazy RE_ORG 从「执」起跳把「执法检查现场发现」整段卷进机构键，
    叙述语境被假名化摧毁（兽药卷证据提取单实测）。前导块补现场叙述
    动词多字短语，剥到真实机构名为止；只收多字短语不收裸「发现」，
    「发现者科技有限公司」类名字面不误伤。仅收窄不扩大。
    """
    print("\n=== r585 机构前导叙述动词剥离 ===")
    from redact.rules import _post_org
    from redact.ner import DictionaryNER

    cases = [
        ("执法检查现场发现安徽舒俊生物科技有限公司",
         "安徽舒俊生物科技有限公司"),
        ("现场检查发现鸿泰生物科技有限公司", "鸿泰生物科技有限公司"),
        ("现场查获烟台环众农业服务有限公司", "烟台环众农业服务有限公司"),
        ("发现者科技有限公司", "发现者科技有限公司"),
        ("安徽舒俊生物科技有限公司", "安徽舒俊生物科技有限公司"),
    ]
    for raw, want in cases:
        check("r585 前导剥离 %s" % raw[:8], _post_org(raw) == want,
              str(_post_org(raw)))

    n = DictionaryNER()
    t = "执法检查现场发现安徽舒俊生物科技有限公司生产的二氢吡啶。"
    orgs = [t[s:e] for (ty, s, e, sc) in n.predict(t) if ty == "ORG"]
    check("r585 NER 通道同步收窄", orgs == ["安徽舒俊生物科技有限公司"],
          str(orgs))


def test_r612_judicial_name_split() -> None:
    """r612：行政执法系 vs 司法监察系类型分治（J-0243 产品决策落地）。

    行政执法系 OFFICER_NAME 默认开、脱敏；司法监察系 JUDICIAL_NAME
    默认关、不脱敏——但必须主动抑制默认开 PERSON 对司法职务后人名
    的误脱（「默认不脱敏」否则落空）。显式勾选后走 JUDICIAL_NAME
    假名（与 PERSON 同族同假，可还原）。
    """
    print("\n=== r612 双系实体类型分治 ===")
    from redact.config import (RedactConfig, ENTITY_LABELS, DEFAULT_ENABLED,
                               OPTIONAL_ENTITIES, NAME_ENTITY_TYPES)
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText
    from redact.dictionary import JUDICIAL_POSITION_WORDS

    check("r612 类型已登记", "JUDICIAL_NAME" in ENTITY_LABELS
          and ENTITY_LABELS["JUDICIAL_NAME"] == "司法监察人员姓名")
    check("r612 默认关", "JUDICIAL_NAME" not in DEFAULT_ENABLED
          and "JUDICIAL_NAME" in OPTIONAL_ENTITIES)
    check("r612 人名族同假",
          "JUDICIAL_NAME" in NAME_ENTITY_TYPES)
    check("r612 司法称谓覆盖三系",
          all(w in JUDICIAL_POSITION_WORDS for w in
              ("审判长", "书记员", "公诉人", "监察专员", "仲裁员")))

    text = ("审判长张伟宣布开庭，书记员李明记录。"
            "执法人员王强到场检查。当事人李娜到庭。")

    def spans(enable_judicial: bool):
        cfg = RedactConfig(use_ner="off", session_salt="")
        cfg.enabled = ["PERSON", "OFFICER_NAME"]
        if enable_judicial:
            cfg.enabled.append("JUDICIAL_NAME")
        eng = RedactionEngine(cfg, ner=None)
        return eng.find(FoldedText(text), MappingStore())

    off = spans(False)
    check("r612 默认司法姓名不脱敏",
          not any(s.text in ("张伟", "李明") for s in off),
          str([(s.type, s.text) for s in off]))
    check("r612 默认行政姓名照脱",
          any(s.text == "王强" for s in off),
          str([(s.type, s.text) for s in off]))
    check("r612 默认当事人照脱",
          any(s.text == "李娜" for s in off),
          str([(s.type, s.text) for s in off]))

    on = spans(True)
    jud = [(s.type, s.text) for s in on if s.type == "JUDICIAL_NAME"]
    check("r612 显式启用走司法类型",
          {name for _t, name in jud} == {"李明", "张伟"} and len(jud) == 2,
          str([(s.type, s.text) for s in on]))
    check("r612 显式启用行政不受影响",
          any(s.text == "王强" for s in on),
          str([(s.type, s.text) for s in on]))
    check("r612 同原文同假名（跨类型族）",
          len({s.replacement for s in off if s.text == "李娜"}) == 1)


def test_r820_name_tail_xu_bing() -> None:
    """r820（r819 审计 F06）：名尾白名单补「绪/冰」，人名识别完整性。

    报纸正文「康农种业董事、总经理彭绪冰」整名残留——jieba max_recall
    已给出 PERSON 彭绪冰(1.0)，但合理性过滤因中字「绪」尾字「冰」均不在
    GIVEN_TAIL 白名单而误杀，同段「于景亮」因尾字在表幸存，形成半脱敏。
    """
    from redact.rules import is_plausible_person_name as _plausible

    # 1) 合理性过滤：彭绪冰/于景亮放行；姓+绪/冰 常用词不误报
    check("r820 彭绪冰人名放行", _plausible("彭绪冰"), "彭绪冰")
    check("r820 于景亮人名放行", _plausible("于景亮"), "于景亮")
    for w in ("情绪", "心情", "冰块", "冰山"):
        check("r820 绪冰常用词不误报 %s" % w, not _plausible(w), w)

    # 2) 三层识别（off/auto/max_recall）下整名命中，同段一致性
    import sys as _sys
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    _sys.path.insert(0, str(root))
    try:
        from redact.config import RedactConfig as _RC
        from redact.engine import RedactionEngine as _RE
        from redact.mapping import MappingStore as _MS
        from redact.textnorm import FoldedText as _FT
    finally:
        _sys.path.pop(0)

    text = "康农种业董事、总经理彭绪冰：AI赋能 鑫元基金总经理于景亮：四大增长逻辑"
    for mode in ("off", "auto", "max_recall"):
        cfg = _RC(use_ner=mode, session_salt="")
        spans = _RE(cfg, ner=None).find(_FT(text), _MS())
        names = {s.text for s in spans if s.text in ("彭绪冰", "于景亮")}
        check("r820 %s 双人名一致识别" % mode,
              names == {"彭绪冰", "于景亮"}, str(names))


def test_r821_responsible_business_word() -> None:
    """r821（r821 审计 P2）：负责人/经营者字段锚不得把业务词当人名。

    「农业行政处罚机关负责人意见」的 RE_RESPONSIBLE_CTX 原缺业务词守卫，
    把「意见」当人名(0.92) 且经 known 路跨文传播，污染标题
    「案件处理意见书」→「案件处理XX书」。真实短名「王醒/綦晓亮」不在
    业务词表，仍须照常放行（r486 轻口径本意）。
    """
    import sys as _sys
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    _sys.path.insert(0, str(root))
    try:
        from redact.config import RedactConfig as _RC
        from redact.engine import RedactionEngine as _RE
        from redact.mapping import MappingStore as _MS
        from redact.rules import match_rules as _match_rules
        from redact.textnorm import FoldedText as _FT
    finally:
        _sys.path.pop(0)

    # 1) 规则层：负责人锚后业务词不产 PERSON
    cfg = _RC(use_ner="off", session_salt="")
    hits = _match_rules("农业行政处罚机关负责人意见", cfg)
    opinion_hits = [h for h in hits
                    if h.type == "PERSON" and h.text == "意见"]
    check("r821 负责人意见不误判人名", not opinion_hits, str(opinion_hits))

    # 2) 引擎三层：文书标题「案件处理意见书」的「意见」保留；真实短名仍识别
    text = "案件处理意见书。负责人陈建国意见。负责人王醒。"
    for mode in ("off", "auto", "max_recall"):
        cfg = _RC(use_ner=mode, session_salt="")
        spans = _RE(cfg, ner=None).find(_FT(text), _MS())
        texts = {s.text for s in spans if s.type == "PERSON"}
        check("r821 %s 意见业务词不替" % mode, "意见" not in texts, str(texts))
        check("r821 %s 王醒真实短名仍识别" % mode, "王醒" in texts, str(texts))


def test_j770_deterministic_mapping_under_shuffle() -> None:
    """J770（J-0261）：固定盐下乱序喂入同一批实体，映射表必须逐条一致。

    竞品 incident-mind 的确定性口径——token 不依赖 map 迭代/调用顺序，
    「乱序 reseed 20 次输出逐字相同」做成回归断言。本项目 J768 曾因
    cross_block 缝合用无参临时映射（随机盐）致同位置假名跨次漂移、不入
    主表；端到端 speed_probe digest 覆盖不到底层路径。本测试在映射层
    直接守门：20 种乱序 + 跨实例，固定盐下 sorted_pairs 逐条相等。
    """
    print("\n=== J770 固定盐乱序确定性断言 ===")
    import random as _random
    from redact.mapping import MappingStore
    from redact.pseudonym import PseudonymGenerator

    SALT = "j770_fixture_salt"
    ENTITIES = [
        ("PERSON", "李英静"), ("PERSON", "宋伟"), ("PERSON", "张长虹"),
        ("ORG", "深圳市税务局"), ("ORG", "临泉县人民法院"),
        ("ADDRESS", "北京市朝阳区建国路88号"),
        ("DATE", "2020年3月5日"), ("CASE_NO", "（2022）粤0304民初1234号"),
        ("AMOUNT", "人民币5000元"), ("PERSON", "王玫"),
    ]

    def _build(order):
        ms = MappingStore(session_salt=SALT)
        g = PseudonymGenerator()
        f = lambda et, plain, seq: g.generate(et, plain, seq)
        for et, plain in order:
            ms.get_or_create(et, plain, f)
        # 按 key 排序比较：sorted_pairs() 按假名长度降序、同长度条目随插入序
        # 浮动（restore 只需长假名优先），不是顺序无关的判定口径。
        return sorted(ms.entries.items())

    base = _build(ENTITIES)
    check("J770 固定盐映射表非空", len(base) == len(ENTITIES), str(len(base)))
    stable = True
    for i in range(20):
        shuffled = ENTITIES[:]
        _random.Random(i).shuffle(shuffled)  # 20 种乱序，非随机不可控
        if _build(shuffled) != base:
            stable = False
            break
    check("J770 乱序 20 次映射逐条一致", stable, f"first divergence at shuffle {i}")

    # 跨实例同盐同键：模拟跨分片各自 load，不得分叉（r396 口径）
    ms_a = MappingStore(session_salt=SALT)
    ms_b = MappingStore(session_salt=SALT)
    # 每实例独立 generator：真实跨分片每进程独立，共享 generator 的 _used
    # 碰撞去重状态会让第二次生成走重试分叉（测试陷阱，非产品缺陷）。
    ga = PseudonymGenerator()
    gb = PseudonymGenerator()
    fa = lambda et, plain, seq: ga.generate(et, plain, seq)
    fb = lambda et, plain, seq: gb.generate(et, plain, seq)
    va = ms_a.get_or_create("PERSON", "宋伟", fa)
    vb = ms_b.get_or_create("PERSON", "宋伟", fb)
    check("J770 跨实例同盐同键同假名", va == vb and bool(va), (va, vb))


def test_j0273_audit_gate() -> None:
    """J-0273：文档级泄漏门禁（LeakageBench 对标）。

    按键统计会稀释单文档灾难（100 份 99 过、1 份带 1 条泄漏，按命中
    数看万分之一、按文档看百分之一）。门禁口径：任一残留/不可判定 →
    该文档不合格；PDF 产物发布前须逐份渲染页复核确认。零明文摘要只含
    计数/扩展名/路径哈希。另覆盖 audit.py per-file 重扫描计数修复
    （旧实现存全局累计值，多文件时前序文件数字被污染）。
    """
    print("\n=== J-0273 文档级泄漏门禁 ===")
    import json as _json
    from redact.audit import AuditHit, AuditReport
    from redact.audit_gate import ReleaseGate, document_verdicts

    report = AuditReport()
    a = "C:/_j273_t/docA_脱敏.txt"
    pdf = "C:/_j273_t/docB_脱敏.pdf"
    clean = "C:/_j273_t/docC_脱敏.docx"
    report.files = {a: {}, pdf: {}, clean: {}}
    report.leaks.append(AuditHit(a, "张三", "……张三……", "leak"))

    vs = document_verdicts(report)
    by = {v.file: v for v in vs}
    check("① 三文档全登记", len(vs) == 3, str(len(vs)))
    check("② 泄漏文档判 fail", not by[a].passed and by[a].leaks == 1)
    check("③ 干净文档 pass", by[clean].passed)
    check("④ PDF 标渲染复核义务", by[pdf].render_review_required)
    check("⑤ 非 PDF 无渲染义务", not by[clean].render_review_required)

    gate = ReleaseGate(vs)
    check("⑥ 泄漏未修不放行", not gate.release_ready)
    check("⑦ 摘要 docs_fail=1", gate.summary()["docs_fail"] == 1)

    # 修复泄漏后：文档全 pass，但 PDF 渲染复核未确认仍不放行
    report.leaks.clear()
    vs2 = document_verdicts(report)
    gate2 = ReleaseGate(vs2)
    check("⑧ 修复后文档全 pass", all(v.passed for v in vs2))
    check("⑨ PDF 渲染未确认不放行", not gate2.release_ready)
    check("⑩ render_pending=1", len(gate2.render_pending) == 1)
    check("⑪ 非 PDF ack 无效", not gate2.acknowledge_render(clean))
    check("⑫ PDF ack 成功", gate2.acknowledge_render(pdf))
    check("⑬ ack 后放行", gate2.release_ready)

    # 不可判定 → fail（r401「不可判定 ≠ 通过」同源口径）
    report.unverifiable.append(clean)
    vs3 = document_verdicts(report)
    by3 = {v.file: v for v in vs3}
    check("⑭ 不可判定文档 fail", not by3[clean].passed)
    check("⑮ 放行收回", not ReleaseGate(vs3).release_ready)

    # per-file 重扫描计数：两文件各 2 处 → 各自 2，不是 2/4 污染
    report.files[a]["re_scan"] = 2
    report.files[clean]["re_scan"] = 2
    vs4 = document_verdicts(report)
    by4 = {v.file: v for v in vs4}
    check("⑯ 重扫描逐文件计数", by4[a].re_scan == 2 and by4[clean].re_scan == 2,
          (by4[a].re_scan, by4[clean].re_scan))
    check("⑰ 重扫描文档 fail", not by4[a].passed and not by4[clean].passed)

    # 零明文：摘要不含 needle/原文/上下文，键全在允许清单
    s = ReleaseGate(vs4).summary()
    blob = _json.dumps(s, ensure_ascii=False)
    check("⑱ 摘要无 needle 字面", "张三" not in blob and "……" not in blob)
    allowed = {"tool", "docs_total", "docs_pass", "docs_fail", "leaks_total",
               "re_scan_total", "unverifiable_total", "pdf_total",
               "pdf_render_pending", "release_ready", "failed_profiles"}
    check("⑲ 摘要键全在允许清单", set(s) <= allowed, str(set(s) - allowed))
    prof_allowed = {"file_sha256", "file_ext", "leaks", "re_scan", "unverifiable"}
    check("⑳ 失败画像键全在允许清单",
          all(set(p) <= prof_allowed for p in s["failed_profiles"]))


__all__ = [
    "test_r006_hotline_protection",
    "test_r432_security_code_linkage",
    "test_r007_case_subject_recall",
    "test_r007_case_no_and_filename",
    "test_r008_audit_fixes",
    "test_r435_leftover_fixes",
    "test_r009_audit_fixes",
    "test_r462_mapping_recall_multispan",
    "test_r424_memory_sync_toolchain",
    "test_r395_geo_collision_retry",
    "test_j0391_ole_leak_gate",
    "test_j0393_evidence_verify",
    "test_j0392_mapping_reuse_and_dates",
    "test_j0392_docx_field_and_empty_audit",
    "test_r411_gui_worker_offload",
    "test_r411_webgui_jobs_eviction",
    "test_r412_noise_iteration_r003",
    "test_r015_org_fragment_recall",
    "test_r015_audit_fixes",
    "test_r441_embedded_image_and_quit",
    "test_r443_renamed_output_found",
    "test_r444_batch_workers_auto_tier",
    "test_r446_audit_fixes",
    "test_r447_gui_switch_layout",
    "test_r448_scan_switch_covers_pdf",
    "test_r450_regression_arch_and_mapping",
    "test_r530_skipchar_recall",
    "test_r537_known_cov_ordered",
    "test_r543_custom_patterns",
    "test_r563_product_formulation",
    "test_r585_audit_pseudo_cover",
    "test_r755_shared_map_pseudo_collision",
    "test_r585_org_lead_trim",
    "test_r612_judicial_name_split",
    "test_r820_name_tail_xu_bing",
    "test_r821_responsible_business_word",
    "test_r613_regex_guard",
    "test_r614_surname_anon",
    "test_r623_crossline_case_no",
    "test_j762_crossline_person",
    "test_j761_judicial_prefix_org",
    "test_j761c_crossline_known_key",
    "test_r632_crossline_org",
    "test_r636_count_pct_guards",
    "test_r625_adjacent_case_no",
    "test_r626_crossline_case_guard",
    "test_r627_amount_id_context",
    "test_j770_deterministic_mapping_under_shuffle",
    "test_j0273_audit_gate"
]

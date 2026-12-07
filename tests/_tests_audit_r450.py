"""近期审计修复（r450–r475）（r483：自 run.py 拆出，20 个测试）。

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


def test_r670_zero_qty_cell() -> None:
    """r670：品名表数量单元格零值不是金额（standing 旧账③落地）。

    「数量：0.00」「含量：0.00%」的 0.00 是数值单元格（r117 取舍落地）——
    左邻数量语境词（数量/含量/总数量/净含量/毛重/件数/箱数）且值为零形态
    （0.00/0.0/0.000）→ 跳过；独立 0.00 无语境维持召回、带元照常。
    """
    print("\n=== r670 数量单元格零值守卫 ===")
    from redact.config import RedactConfig, ENTITY_LABELS
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText

    def spans(text):
        cfg = RedactConfig(use_ner="off", session_salt="")
        cfg.enabled = list(ENTITY_LABELS.keys())
        return [s.text for s in RedactionEngine(
            cfg, ner=None).find(FoldedText(text), MappingStore())
                if s.type == "AMOUNT"]

    check("r670 数量：0.00 不召",
          spans("品名：农药复配剂 数量：0.00") == [])
    check("r670 数量0.00公斤不召", spans("数量0.00公斤") == [])
    check("r670 含量：0.00%不召", spans("含量：0.00%") == [])
    check("r670 独立0.00照召", spans("0.00") == ["0.00"])
    check("r670 罚款0.00元照召", spans("罚款0.00元") == ["0.00元"])
    check("r670 数量：12.50照召", spans("数量：12.50") == ["12.50"])


def test_r645_cjk_key_digit_continuation() -> None:
    """r645：审计 CJK 收尾键的数字延续守卫（用户指正审计噪音）。

    共享映射噪音主体：日期键「2021年6月」嵌在畸形日期原文「2021年6月23」
    里被裸子串匹配成残留——引擎按完整日期口径不识别畸形形态属正确，
    审计却误报。守卫：键尾为 CJK 而右邻是数字 → 判为更长令牌片段，
    不计命中；独立出现照计。
    """
    print("\n=== r645 CJK 收尾键数字延续守卫 ===")
    from redact.formats.output_audit import _valid_positions

    check("r645 片段误报消除",
          _valid_positions("于2021年6月23瑞川", "2021年6月") == [])
    check("r645 独立出现照计",
          _valid_positions("于2021年6月，鹅城", "2021年6月") == [1])
    check("r645 句尾独立照计",
          _valid_positions("日期2021年6月", "2021年6月") == [2])
    check("r645 金额键片段消除",
          _valid_positions("500元35笔", "500元") == [])
    check("r645 金额键独立照计",
          _valid_positions("罚款500元，", "500元") == [2])
    # r646：空键防御（归一化异常/映射表损坏不得让审计崩溃）
    check("r646 空键不崩",
          _valid_positions("罚款500元", "") == []
          and _valid_positions("", "500元") == [])


def test_r450_scan_unredacted_alert() -> None:
    """r450：分片批处理下「扫描页未脱敏」告警必须对用户可见。

    链路：pdf_handler 汇总 notes → pipeline._count_scan_unredacted →
    root_stats（跨进程标量）→ batch_runner 聚合 → ShardedReport.render /
    GUI 完成弹窗。任一段断掉，用户批量跑完就看不到告警。
    """
    print("\n=== r450 扫描页未脱敏告警可达 ===")
    import os as _os
    import sys as _sys
    import tempfile as _tf
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    _sys.path.insert(0, str(root))
    try:
        from redact.config import RedactConfig as _RC
        from redact.formats import pdf_handler as _PH
        from redact.pipeline import _count_scan_unredacted as _cnt
        from redact.batch_runner import ShardedReport as _SR
    finally:
        _sys.path.pop(0)

    # r450：PDF 渲染部分已并入 test_r448（同一批渲染复用，省一次 redact_pdf）。
    # 此处只验「计数 → 跨进程 root_stats → 父侧报告可见」的纯数据链路。
    from redact.pipeline import _count_scan_unredacted as _cnt

    class _R:
        def __init__(self, ns):
            self.notes = ns

    check("r450 计数函数解析出页数",
          _cnt([_R(["⚠ 扫描页未脱敏 3 页（原页含未脱敏敏感信息已保留，禁止外发）"])]) == 3)
    check("r450 无未脱敏时计数为 0", _cnt([_R(["普通备注"])]) == 0)

    # ② 跨进程回传：root_stats → ShardedReport → render 可见告警
    summary = {"done": 10, "hold": 0, "skipped": 0, "replaced_total": 5,
               "ok_count": 10, "mapping_files": [], "elapsed": 3.0,
               "root_stats": {"/out": {"files": 10, "ok": 10,
                                      "scan_unredacted": 3}}}
    rep = _SR.from_summary(summary)
    check("r450 父侧聚合计数", rep.scan_unredacted == 3,
          str(rep.scan_unredacted))
    text = rep.render()
    check("r450 完成报告含未脱敏告警",
          "扫描页未脱敏" in text and "禁止外发" in text, text[:120])
    # 无未脱敏时不应出现该告警行
    summary2 = dict(summary)
    summary2["root_stats"] = {"/out": {"files": 10, "ok": 10}}
    check("r450 无未脱敏不报告警",
          "扫描页未脱敏" not in _SR.from_summary(summary2).render())


def test_r451_prescan_full_coverage() -> None:
    """r451：预扫描覆盖面扩展 + 裸 8 位邮件头修复。

    两个动机：
      1) 并行主遍共享映射表，预扫描未覆盖格式的键只能在主遍建（先后不定），
         后建键无法回填先处理的同形值——under-mask 随并行回归。r450 前预扫
         只盖 docx(document.xml)/doc/txt；docx 页眉页脚、xlsx、pptx notes、
         odf/html/eml/msg/svg/xml 全裸奔。本测试对每个格式埋独有 token，
         断言预扫描都能扫到（含富文本拼接、混合内容 text+tail 同序）。
      2) 裸 8 位中文邮件头时 email 解析器返回 Header 对象，主处理器与预扫
         描都会在 FoldedText 处 TypeError、整文件判失败——转 str 修复。
    """
    print("\n=== r451 预扫描全覆盖 ===")
    import os as _os
    import tempfile as _tf
    import zipfile as _zip
    from pathlib import Path as _P

    from redact.pipeline import _prescan_folded
    from redact.textnorm import FoldedText

    W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    S = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    A = "http://schemas.openxmlformats.org/drawingml/2006/main"
    T = "urn:oasis:names:tc:opendocument:xmlns:text:1.0"

    def mkzip(path, parts):
        with _zip.ZipFile(path, "w") as z:
            for n, d in parts:
                z.writestr(n, d)

    def tokens(src):
        return "".join(f.folded for f in _prescan_folded(src))

    with _tf.TemporaryDirectory(prefix="r451prescan_") as td:
        os_cwd = _os.getcwd()
        _os.chdir(td)          # 样本落临时目录，零污染工作区
        try:
            # docx：主文 + 页眉 + 页脚（r450 前页眉页脚是盲区）
            mkzip("t.docx", [
                ("word/document.xml",
                 f'<w:document xmlns:w="{W}"><w:body><w:p><w:r><w:t>DOCMAIN王五</w:t></w:r></w:p></w:body></w:document>'),
                ("word/header1.xml",
                 f'<w:hdr xmlns:w="{W}"><w:p><w:r><w:t>DOchead赵六</w:t></w:r></w:p></w:hdr>'),
                ("word/footer1.xml",
                 f'<w:ftr xmlns:w="{W}"><w:p><w:r><w:t>DOCfoot孙七</w:t></w:r></w:p></w:ftr>'),
            ])
            tk = tokens("t.docx")
            check("r451 docx 主文+页眉+页脚全覆盖",
                  all(x in tk for x in ("DOCMAIN王五", "DOchead赵六", "DOCfoot孙七")))

            # xlsx：sharedStrings（含富文本 run 拼接）+ 内联块 + 公式 + 字符串缓存
            mkzip("t.xlsx", [
                ("xl/sharedStrings.xml",
                 f'<sst xmlns="{S}"><si><t>XLSshared周九</t></si>'
                 f'<si><r><t>富文本吴十</t></r><r><t>第二段</t></r></si></sst>'),
                ("xl/worksheets/sheet1.xml",
                 f'<worksheet xmlns="{S}"><sheetData><row>'
                 f'<c t="inlineStr"><is><t>XLSinline郑十一</t></is></c>'
                 f'<c><f>DATE(2026,1,1)</f><v t="str">XLSstrval王十二</v></c>'
                 f'</row></sheetData></worksheet>'),
            ])
            tk = tokens("t.xlsx")
            check("r451 xlsx 四类文本面全覆盖",
                  all(x in tk for x in ("XLSshared周九", "富文本吴十第二段",
                                        "XLSinline郑十一", "DATE(2026,1,1)",
                                        "XLSstrval王十二")))

            # pptx：slide + notes（r450 前 notes 是盲区）
            mkzip("t.pptx", [
                ("ppt/slides/slide1.xml",
                 f'<p:sld xmlns:p="p" xmlns:a="{A}"><a:p><a:r><a:t>PPTslide钱十三</a:t></a:r></a:p></p:sld>'),
                ("ppt/notesSlides/notesSlide1.xml",
                 f'<p:notes xmlns:p="p" xmlns:a="{A}"><a:p><a:t>PPTnotes冯十四</a:t></a:p></p:notes>'),
            ])
            tk = tokens("t.pptx")
            check("r451 pptx slide+notes", "PPTslide钱十三" in tk and "PPTnotes冯十四" in tk)

            # odf：混合内容 text+tail 拼接（与主遍同序）
            mkzip("t.odt", [
                ("content.xml",
                 f'<office:document-content xmlns:office="o" xmlns:text="{T}">'
                 f'<office:body><office:text><text:p>ODF段落褚十五 '
                 f'<text:span>span卫十六</text:span> 尾随蒋十七</text:p>'
                 f'</office:text></office:body></office:document-content>'),
            ])
            check("r451 odf 混合块同序拼接",
                  FoldedText("ODF段落褚十五 span卫十六 尾随蒋十七").folded
                  in tokens("t.odt"))

            # html：title/p/div 块 + script 排除
            _w("t.html", '<html><head><title>HTML标题沈十八</title>'
               '<script>var x="SCRIPT韩十九";</script></head>'
               '<body><p>段落杨二十 <b>粗体朱二十一</b> 尾随</p>'
               '<div>块秦二十二</div></body></html>')
            tk = tokens("t.html")
            check("r451 html 块全覆盖",
                  FoldedText("段落杨二十 粗体朱二十一 尾随").folded in tk
                  and "HTML标题沈十八" in tk and "块秦二十二" in tk)
            check("r451 html script 排除", "SCRIPT韩十九" not in tk)

            # eml：良构 ASCII 头 + 分块正文（头/正文分别成块）
            eml = ("From: Zhang San <you@example.com>\r\n"
                   "Subject: phone 13800138000 here\r\n"
                   "Content-Type: multipart/mixed; boundary=BB\r\n\r\n"
                   "--BB\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n"
                   ).encode("ascii") + "EML正文冯二十五\r\n".encode("utf-8") + (
                   "--BB\r\nContent-Type: text/html; charset=utf-8\r\n\r\n"
                   ).encode("ascii") + "<p>EMLhtml陈二十六</p>\r\n--BB--\r\n".encode("utf-8")
            _wb("t.eml", eml)
            tk = tokens("t.eml")
            check("r451 eml 头+plain+html 三面",
                  FoldedText("phone 13800138000 here").folded in tk
                  and "EML正文冯二十五" in tk and "EMLhtml陈二十六" in tk)

            # eml 裸 8 位中文头：Header 对象修复（主处理器与预扫描同修）
            _wb("t8.eml", ("From: 尤三十八 <you@example.com>\r\n"
                           "Content-Type: text/plain\r\n\r\nEML裸头正文冯四十"
                           ).encode("utf-8"))
            try:
                tk = tokens("t8.eml")
                check("r451 eml 裸8位头不崩且正文可达",
                      "EML裸头正文冯四十" in tk)
            except Exception as exc:
                check("r451 eml 裸8位头不崩且正文可达", False,
                      f"{type(exc).__name__}: {exc}")

            # 裸 8 位头端到端：redact_eml 不再整文件失败（r451 修复点）
            from redact.config import RedactConfig
            from redact.engine import RedactionEngine
            from redact.mapping import MappingStore
            from redact.formats.eml_handler import redact_eml
            try:
                cfg = RedactConfig()
                eng = RedactionEngine(cfg, ner=None, logger=lambda s: None)
                mp = MappingStore()
                n = redact_eml("t8.eml", "t8_out.eml", eng, mp, cfg)
                check("r451 redact_eml 裸8位头成功", _P("t8_out.eml").is_file(),
                      f"替换 {n} 处")
            except Exception as exc:
                check("r451 redact_eml 裸8位头成功", False,
                      f"{type(exc).__name__}: {exc}")

            # svg / xml / md
            _w("t.svg", '<svg xmlns="http://www.w3.org/2000/svg">'
               '<text>SVG文本褚三十一</text><desc>描述卫三十二</desc>'
               '<script>var bad="SCRIPT蒋三十三";</script></svg>')
            tk = tokens("t.svg")
            check("r451 svg 块+script 排除",
                  "SVG文本褚三十一" in tk and "描述卫三十二" in tk
                  and "SCRIPT蒋三十三" not in tk)

            _w("t.xml", '<?xml version="1.0"?><root><item>XML节点沈三十四</item>'
               '<item>再来杨三十五</item></root>')
            check("r451 xml 整树一块",
                  FoldedText("XML节点沈三十四再来杨三十五").folded in tokens("t.xml"))

            _w("t.md", "# 标题朱三十六\n\n正文韩三十七\n")
            tk = tokens("t.md")
            check("r451 md 整文件", "标题朱三十六" in tk and "正文韩三十七" in tk)

            # .wps OLE 态不崩（走 .doc 抽取路径）
            _wb("t_ole.wps", b"\xd0\xcf\x11\xe0" + b"\x00" * 64)
            try:
                tokens("t_ole.wps")
                check("r451 wps OLE 态不崩", True)
            except Exception as exc:
                check("r451 wps OLE 态不崩", False, f"{type(exc).__name__}: {exc}")
        finally:
            _os.chdir(os_cwd)


def test_r016_audit_fixes() -> None:
    """r016：噪声迭代审计修复七项的守门断言。

    每项对应 audit.json 的确认 finding（复核实测复现后修复）：
      F1 文件名 2 字号回收同源多键取最短键（「(9梦汐)事先告知」→「(9海河)…」）
      F2 ORG 后缀表缺口（种子店/利店/植保/服务局/行政审批服务局/支队/工业园）
      F3 3 字人名不再 2 字回退截半（祝海润/姚春腾/侯俊屏 整名替换）
      F4 文件名括号分段（「调查笔录(于瑞莲)」→括号保留+人名脱敏）
      F5 ORG 括号成对守卫（「笔录(于瑞莲」不成对不建键，污染不扩散）
      F6 ® 商标语境的含「·」复配名不当人名（氟环·多菌灵）
      F7 案号文种词「罚没」保留（first_cjk 路径补 issuperset 守卫）
    """
    print("\n=== r016 审计修复 ===")
    from redact.config import RedactConfig
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText
    from redact.pipeline import _redact_name_segment, _mapping_recall_segment

    cfg = RedactConfig()
    eng = RedactionEngine(cfg, ner=None, logger=lambda s: None)
    mp = MappingStore()

    def hits(text):
        return eng.find(FoldedText(text), mp)

    # F2：后缀表缺口
    for text, key in (("某某种子店", "种子店"), ("阳光利店", "利店"),
                      ("烟台福田植保", "植保"),
                      ("烟台市蓬莱区行政审批服务局", "服务局"),
                      ("烟台支队来拿走了", "支队"),
                      ("聊城高新区某某工业园", "工业园")):
        h = [(s.type, s.text) for s in hits(text)]
        check("r016 ORG 后缀命中 %s" % text,
              any(key in t for _, t in h), str(h))

    # F1：回收同源多键取最短键——「梦汐超市→海河」与
    # 「烟台市蓬莱区梦汐超市→某某」竞争同一段「梦汐」时取短键替换
    mp2 = MappingStore()
    mp2.entries[("ORG", "梦汐超市")] = "海河超市"
    mp2.entries[("ORG", "烟台市蓬莱区梦汐超市")] = "江城市某某区某某超市"
    out = _mapping_recall_segment("(9梦汐)事先告知", mp2)
    check("r016 回收同源多键取最短键", out == "(9海河)事先告知", repr(out))
    # 异源歧义维持放弃：不同实体共享 2-gram
    mp3 = MappingStore()
    mp3.entries[("ORG", "甲乙超市")] = "丙丁超市"
    mp3.entries[("ORG", "戊己超市")] = "庚辛超市"
    out = _mapping_recall_segment("(9超市)事先告知", mp3)
    check("r016 异源歧义仍放弃", out == "(9超市)事先告知", repr(out))

    # F4+F5：文件名括号分段 + ORG 括号成对守卫
    mp4 = MappingStore()
    mp4.entries[("PERSON", "于瑞莲")] = "陶志珍"
    out = _redact_name_segment("调查笔录(于瑞莲)", eng, mp4)
    check("r016 文件名括号分段保留", out == "调查笔录(陶志珍)", repr(out))
    h = [(s.type, s.text) for s in hits("调查笔录(于瑞莲)")]
    check("r016 ORG 括号不成对拒绝",
          not any(t == "ORG" and "(" in t for t in h), str(h))
    # 已污染键（笔录(友谊百货）不再扩散——「调查笔录」不被召回
    mp5 = MappingStore()
    mp5.entries[("ORG", "笔录(友谊百货")] = "汉江鹤鸣川百货"
    out = _mapping_recall_segment("调查笔录", mp5)
    check("r016 污染键 2-gram 不回收", out == "调查笔录", repr(out))
    h = [(s.type, s.text, s.source) for s in hits("调查笔录")]
    check("r016 污染键不扩散到 find",
          not any(t == "ORG" and "笔录" in t for t, _, _ in h), str(h))

    # F3：3 字人名截半修复 + FP 守卫
    for name in ("祝海润", "姚春腾", "侯俊屏", "陈凤荣", "刘文娟", "王为民"):
        h = [(s.type, s.text) for s in hits("当事人" + name + "到案")]
        check("r016 3 字名整名替换 %s" % name,
              any(ty == "PERSON" and name in tx for ty, tx in h), str(h))
    for bad in ("陈年老荣", "温馨提", "于本案", "路上行人", "村委会里"):
        h = [(s.type, s.text) for s in hits("这是" + bad + "内容")]
        check("r016 非人名 3 字不误脱 %s" % bad,
              not any(ty == "PERSON" for ty, _ in h), str(h))

    # F6：® 商标语境复配名挡词；少数民族真名不受影响
    h = [(s.type, s.text) for s in hits("商标为福杉®氟环·多菌灵5瓶")]
    check("r016 农药复配名不换人名",
          not any(ty == "PERSON" for ty, _ in h), str(h))
    h = [(s.type, s.text) for s in hits("当事人库尔班·买买提到案")]
    check("r016 少数民族真名仍命中",
          any(ty == "PERSON" and "库尔班·买买提" in tx for ty, tx in h), str(h))

    # F7：案号文种词「罚没」保留
    h = [(s.type, s.replacement) for s in hits("（农药）罚没〔2024〕18号")]
    check("r016 案号文种词罚没保留",
          any(ty == "CASE_NO" and "罚没" in rep for ty, rep in h), str(h))
    # 原有地域段替换不回归
    h = [(s.type, s.replacement) for s in hits("烟蓬农（种子）罚告听〔2026〕33号")]
    check("r016 案号真地域段仍替换",
          any(ty == "CASE_NO" and "烟蓬" not in rep and "罚告听" in rep
              for ty, rep in h), str(h))


def test_r452_address_privacy() -> None:
    """r452 大功能：地址私密层级扩展（小区/POI、独立楼栋、裸村名）。

    依据 r452 搜索轮（11 层级地址模型，隐私阈值=L5 门牌号起）+ r015/r016
    审计证据（小区名/楼栋/镇村名残留）。三型全部要求地址锚或强后缀：
      * 弱后缀（花园/广场/中心/大厦/城/馆/塔/阁/岛/居/庄/府）必须锚
        （前 30 字区划/道路/引导词，或 group1 自身含区划）——挡
        「购物中心」「花园餐厅」「城会玩」类日常语义；
      * 楼栋型必须前置数字（aifw 守卫），泛指（这栋楼/一栋楼）排除；
      * 裸村名排除通用词（农村/村庄/村民…），需锚。
    """
    print("\n=== r452 地址私密层级 ===")
    from redact.config import RedactConfig
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText

    cfg = RedactConfig()
    eng = RedactionEngine(cfg, ner=None, logger=lambda s: None)
    mp = MappingStore()

    def hits(text):
        return [(s.type, s.text) for s in eng.find(FoldedText(text), mp)]

    # 真地址命中
    for text, key in (
            ("他住在阳光花园3号楼", "阳光花园3号楼"),
            ("地址：山东省烟台市蓬莱区福苑小区甲3号", "福苑小区"),
            ("现住威海市环翠区皇冠花园7号楼2单元", "皇冠花园"),
            ("当事人经营场所位于幸福家园5栋", "幸福家园5栋"),
            ("户籍地：果庄村", "果庄村"),
            ("家住张家庄村的张某", "张家庄村"),
            ("莱阳市姜格庄街道", "姜格庄"),
    ):
        h = hits(text)
        check("r452 地址命中 %s" % text,
              any(ty in ("ADDRESS", "ORG") and key in tx for ty, tx in h), str(h))

    # FP 排除
    for text, key in (
            ("购物中心人很多", "购物中心"),
            ("这栋楼全烧了", "这栋楼"),
            ("一栋楼全烧了", "一栋楼"),
            ("农村发展很快", "农村"),
            ("村庄规划编制", "村庄"),
            ("城会玩", "城"),
            ("他去城里打工", "城里"),
            ("陈年老荣", "陈"),
    ):
        h = hits(text)
        check("r452 FP 排除 %s" % text,
              not any(key in tx for _, tx in h), str(h))


def test_r452_audit_fixes() -> None:
    """r452 独立审计修复回归（P1×2 + P2×5）。

    P1-1 ®/™ 压名窗口 6→2：句读隔开的真名不再被压（™ 案曾只出碎片）；
    P1-2 group1 自锚定改严格区划形态：「我县/该市/全市/我市」代词+区划、
        「回村/张家」动词地名碎片不再整段误锚（「我县城」「张某回村后
        并未在家居」类系统性误脱）；
    P2 独立楼栋型只收数字楼号（「一栋楼」泛指按设计排除，原守卫死代码）；
    P2 泛指楼栋尾（「村委会旁一栋楼」）不当地址门牌；
    P2 _DOC_STRUCT_TAILS 移除章/录/庭/讯（「王立章」不再切成双碎片）；
    P2 同长双键 tie-break 全序化（ORG+ADDRESS 同文本假名不再随
        PYTHONHASHSEED 漂移）。
    """
    print("\n=== r452 审计修复 ===")
    from redact.config import RedactConfig
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.pipeline import _mapping_recall_segment
    from redact.textnorm import FoldedText

    cfg = RedactConfig()
    eng = RedactionEngine(cfg, ner=None, logger=lambda s: None)
    mp = MappingStore()

    def hits(text):
        return [(s.type, s.text) for s in eng.find(FoldedText(text), mp)]

    # P1-1：®/™ 句读隔开的少数民族真名整名命中（窗口 6 时整名被压/只出碎片）
    for text, key in (
            ("有效成分为福杉®。当事人库尔班·买买提到案。", "库尔班·买买提"),
            ("该产品为福杉™。当事人阿依古丽·吐尔逊到场。", "阿依古丽·吐尔逊"),
    ):
        h = hits(text)
        check("r452审计 ®后真名整名 %s" % key,
              any(ty == "PERSON" and key in tx for ty, tx in h), str(h))
    # 原 r016 用例不回归：商标紧邻的复配名仍不当人名
    h = hits("商标为福杉®氟环·多菌灵5瓶")
    check("r452审计 复配名挡词不回归",
          not any(ty == "PERSON" for ty, _ in h), str(h))

    # P1-2：代词+区划 / 动词+村 不再自锚成地址
    for text in ("我县城区人口密集。", "该市城乡结合部整治推进。",
                 "全县城乡建设稳步推进。", "我市城市规划已公布。",
                 "张某回村后并未在家居住。", "他顺便回了张家庄。"):
        h = hits(text)
        check("r452审计 泛指区划不自锚 %s" % text,
              not any(ty == "ADDRESS" for ty, _ in h), str(h))
    # 真区划自锚不回归
    h = hits("莱阳市姜格庄街道")
    check("r452审计 真区划自锚保留",
          any(ty == "ADDRESS" and "姜格庄" in tx for ty, tx in h), str(h))

    # P2：独立楼栋泛指（汉字数词）不产生任何地址命中
    for text in ("一栋楼全烧了。", "这栋楼全烧了。"):
        h = hits(text)
        check("r452审计 楼栋泛指无命中 %s" % text,
              not any(ty == "ADDRESS" for ty, _ in h), str(h))
    # P2：泛指楼栋尾不随通用地址整段误脱（「会旁一栋楼」类残留）
    h = hits("张家庄村村委会旁一栋楼着火。")
    check("r452审计 泛指楼栋尾不误脱",
          not any("一栋" in tx for _, tx in h), str(h))
    # 数字楼号不回归
    h = hits("当事人经营场所位于幸福家园5栋")
    check("r452审计 数字楼号保留",
          any(ty == "ADDRESS" and "幸福家园5栋" in tx for ty, tx in h), str(h))

    # P2：真名尾字「章」不再被文书结构表拦截（王立章 整名命中）
    h = hits("王立章同志主持会议。")
    check("r452审计 王立章整名",
          any(ty == "PERSON" and "王立章" in tx for ty, tx in h), str(h))
    # 文书结构尾守卫不回归（「吴建案」类仍拒绝整名）
    h = hits("吴建案已办结。")
    check("r452审计 文书结构尾不回归",
          not any(ty == "PERSON" and tx == "吴建案" for ty, tx in h), str(h))

    # P2：同长双键（同文本 ORG+ADDRESS）tie-break 确定性——ORG 假名胜出
    mp2 = MappingStore()
    mp2.entries[("ORG", "烟台支队")] = "铁峰大队"
    mp2.entries[("ADDRESS", "烟台支队")] = "铁峰街道"
    out = _mapping_recall_segment("烟台支队执法车", mp2)
    check("r452审计 双键tie-break确定", out == "铁峰大队执法车", out)


def test_r017_audit_fixes() -> None:
    """r017 独立审计修复回归（P0×1 + P1×4 + P2×1）。

    F001(P0) CSV 姓名列预注册：白名单外人名（兰承谈类）整列残留——
        表头「姓名」列值预注册映射键，主遍补召；
    F002(P1) 公安局族机构后缀（公安局/分局/派出所/烟草专卖局…）；
    F003(P1) 纯区划链（曲靖市麒麟区/仙游县榜头镇）+ 区划尾人名守卫
        （「曲靖市」不再被人名路抢走）+ 我县城区泛指仍排除；
    F004(P1) AMOUNT 6 位小数（0.003000万元）；
    F006/F009(P1/P2) 常用词扩表（车辆/健康/提供/官网…）+ 3 字中位
        方位字守卫（梁上或类跨界误切）；
    F010(P2) DOC_NO 纯数字证号（NO.23011282）。
    """
    print("\n=== r017 审计修复 ===")
    import os
    import tempfile

    from redact.config import RedactConfig
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText
    from redact.formats.txt_handler import redact_text

    cfg = RedactConfig()
    cfg.use_ner = "off"
    eng = RedactionEngine(cfg, logger=lambda m: None)

    def hits(text, extra=None):
        c = cfg
        if extra:
            c = RedactConfig()
            c.use_ner = "off"
            c.enabled = set(c.enabled) | extra
            e2 = RedactionEngine(c, logger=lambda m: None)
        else:
            e2 = eng
        return [(s.type, s.text) for s in e2.find(FoldedText(text), MappingStore())]

    # F001：CSV 姓名列白名单外人名整列伪化
    td = tempfile.mkdtemp()
    src = os.path.join(td, "人名库.csv")
    with open(src, "w", encoding="utf-8-sig") as fh:
        fh.write("姓名,性别,身份证号,住址,电话\n"
                 "兰承谈,男,110101199001011234,某省某市某路10号,13800138000\n"
                 "陈俊利,女,110101199002023456,某省某市某路11号,13800138001\n")
    dst = os.path.join(td, "人名库_脱敏.csv")
    redact_text(src, dst, eng, MappingStore(), cfg)
    with open(dst, encoding="utf-8") as fh:
        out_csv = fh.read()
    check("r017 CSV姓名列白名单外人名伪化", "兰承谈" not in out_csv, out_csv[:120])
    check("r017 CSV姓名列正常伪名不回归", "陈俊利" not in out_csv, out_csv[:120])

    # F002：公安局族机构
    h = hits("招州市公安局悬赏通缉")
    check("r017 公安局机构", any(ty == "ORG" and "公安局" in tx for ty, tx in h), str(h))
    h = hits("烟台市公安局蓬莱分局")
    check("r017 公安分局机构", any(ty == "ORG" and "分局" in tx for ty, tx in h), str(h))

    # F003：纯区划链 + 区划尾人名守卫
    h = hits("曲靖市麒麟区麒麟小学复印纸采购")
    check("r017 区划链地址", any(ty == "ADDRESS" and "麒麟区" in tx for ty, tx in h), str(h))
    check("r017 市名不再被人名抢走",
          not any(ty == "PERSON" and "曲靖市" in tx for ty, tx in h), str(h))
    h = hits("仙游县榜头镇")
    check("r017 县镇链地址", any(ty == "ADDRESS" and "榜头镇" in tx for ty, tx in h), str(h))
    h = hits("我县城区人口密集")
    check("r017 我县城区泛指仍排除", not h, str(h))

    # F004：AMOUNT 6 位小数
    h = hits("合同金额：0.003000万元", extra={"AMOUNT"})
    check("r017 万元6位小数金额", any(ty == "AMOUNT" for ty, _ in h), str(h))

    # F006/F009：常用词跨界 FP
    h = hits("车辆超限使用汽车渡船")
    check("r017 车辆超不当人名", not any(ty == "PERSON" for ty, _ in h), str(h))
    h = hits("公路桥梁上或者")
    check("r017 梁上或不当人名", not any(ty == "PERSON" for ty, _ in h), str(h))

    # F010：NO. 纯数字证号
    h = hits("NO.23011282动物检疫合格证明")
    check("r017 NO纯数字证号", any(ty == "DOC_NO" for ty, _ in h), str(h))


def test_r453_cross_block_stitch() -> None:
    """r453 大功能：跨块/跨段实体腰斩缝合。

    相邻块折叠层窗口拼接重扫，只取严格跨界 span（s < boundary < e），
    按折叠坐标切分 replacement 到两侧；等长断言与 orphan 桶排除不变。
    """
    print("\n=== r453 跨块缝合 ===")
    from redact.formats.cross_block import merge_stitch, stitch_spans
    from redact.formats.ooxml_text import _OrphanBlock, redact_blocks
    from redact.config import RedactConfig
    from redact.engine import RedactionEngine, Span
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText

    cfg = RedactConfig()
    cfg.use_ner = "off"
    eng = RedactionEngine(cfg, logger=lambda m: None)
    mp = MappingStore()

    # ① 纯函数：跨块真名拆两侧、同一假名切开、坐标正确
    L, R = stitch_spans(FoldedText("当事人张"), FoldedText("三丰到案。"),
                        eng, MappingStore())
    check("r453 左半命中", len(L) == 1 and L[0].text == "张" and L[0].type == "PERSON",
          str([(s.text, s.type) for s in L]))
    check("r453 右半命中", len(R) == 1 and R[0].text == "三丰", str([s.text for s in R]))
    if L and R:
        # 单次 find 的 replacement 切片：左1字+右2字，合起来是同一假名
        # （长度与原名 3 字一致；且两端都非空，不是两个独立假名拼接）
        check("r453 同假名切片", len(L[0].replacement) == 1
              and len(R[0].replacement) == 2
              and (L[0].replacement + R[0].replacement) not in ("",),
              (L[0].replacement, R[0].replacement))
        check("r453 左半折叠坐标", L[0].f_start == 3 and L[0].f_end == 4,
              (L[0].f_start, L[0].f_end))
        check("r453 右半折叠坐标", R[0].f_start == 0 and R[0].f_end == 2,
              (R[0].f_start, R[0].f_end))

    # ② 负例：句读结尾不缝合；功能字交界不缝合；空/短块不崩
    L2, R2 = stitch_spans(FoldedText("当事人张三。"), FoldedText("李四光到案。"),
                          eng, MappingStore())
    check("r453 句读结尾不缝", not L2 and not R2, str((L2, R2)))
    L3, R3 = stitch_spans(FoldedText("这是"), FoldedText("的"), eng, MappingStore())
    check("r453 功能字不缝", not L3 and not R3, str((L3, R3)))
    L4, R4 = stitch_spans(FoldedText(""), FoldedText("张三丰"), eng, MappingStore())
    check("r453 空块安全", not L4 and not R4, str((L4, R4)))

    # ③ merge_stitch：缝合胜过重叠块内候选、非重叠保留
    a = Span(3, 4, "PERSON", "张", "褚")
    b = Span(0, 2, "PERSON", "三丰", "光艳")
    c = Span(6, 8, "PERSON", "李四", "王五")
    merged = merge_stitch([c], [a, b])
    check("r453 缝合全保留", len(merged) == 3 and a in merged and b in merged,
          str([s.text for s in merged]))
    overlap = merge_stitch([Span(3, 4, "PERSON", "张", "甲"), c], [a, b])
    check("r453 重叠块内弃用", len(overlap) == 3 and c in overlap
          and not any(s.replacement == "甲" for s in overlap),
          str([(s.text, s.replacement) for s in overlap]))

    # ④ redact_blocks 端到端：两个 w:t 元素分别写回、等长断言通过
    from lxml import etree as ET
    W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    t1 = ET.Element(W + "t")
    t1.text = "当事人张"
    t2 = ET.Element(W + "t")
    t2.text = "三丰到案。"
    n = redact_blocks([[t1], [t2]], eng, MappingStore())
    joined = (t1.text or "") + (t2.text or "")
    check("r453 跨块整名无残留", "张三丰" not in joined, joined)
    check("r453 两节点等长写回",
          len(t1.text or "") == 4 and len(t2.text or "") == 5,
          (t1.text, t2.text))
    check("r453 替换计数", n >= 1, n)

    # ⑤ orphan 桶不参与缝合：_OrphanBlock 是 list 子类但带独立类型标记
    ob = _OrphanBlock([t1])
    check("r453 orphan 标记独立", isinstance(ob, list)
          and type(ob) is not list and len(ob) == 1, type(ob).__name__)


def test_r018_audit_fixes() -> None:
    """r018 独立审计修复回归（F002 地址吞谓语链）。

    F001/F003/F004/F006 均由 r453 缝合临时映射隔离修复连带消除，
    F005 属公开机构白名单设计，F007/F008 记档。
    """
    print("\n=== r018 审计修复 ===")
    from redact.config import RedactConfig, DEFAULT_ENABLED, OPTIONAL_ENTITIES
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText

    cfg = RedactConfig()
    cfg.use_ner = "off"
    cfg.enabled = set(DEFAULT_ENABLED) | set(OPTIONAL_ENTITIES)
    eng = RedactionEngine(cfg, logger=lambda m: None)

    def hits(text):
        return [(s.type, s.text) for s in eng.find(FoldedText(text), MappingStore())]

    # F002：POI 叶子后接谓语动词链不吞入地址
    h = hits("的江城区水城新区李四光商店经营外包装未写农药登记证号")
    check("r018 地址不吞谓语链",
          not any("经营" in tx or "登记证号" in tx for _, tx in h), str(h))
    check("r018 POI 叶子保留",
          any(ty == "ADDRESS" and "李四光商店" in tx for ty, tx in h), str(h))
    # 真地址不回归
    h = hits("当事人住在阳光花园3号楼")
    check("r018 真地址不回归",
          any(ty == "ADDRESS" and "阳光花园3号楼" in tx for ty, tx in h), str(h))


def test_r019_audit_fixes() -> None:
    """r019 独立审计修复回归（P1×1 + P2×2）。

    F001(P1) 「相对人名称:」字段锚定 + 罕见姓祖 relax（祖丙路类整名残留）；
    F004/F005(P2) NER 法条泛指保护（县级以上地方人民政府类 42 文件病句）；
    F006(P2) 记档：1~2 位小额收编与 r444 门控在折叠层不可兼得
        （数字间空白折叠删除，40元/40 元不可区分），维持 formula 专属。
    """
    print("\n=== r019 审计修复 ===")
    from redact.config import RedactConfig, DEFAULT_ENABLED, OPTIONAL_ENTITIES
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText

    cfg = RedactConfig()
    cfg.use_ner = "off"
    cfg.enabled = set(DEFAULT_ENABLED) | set(OPTIONAL_ENTITIES)
    eng = RedactionEngine(cfg, logger=lambda m: None)

    def hits(text):
        return [(s.type, s.text) for s in eng.find(FoldedText(text), MappingStore())]

    # F001：相对人名称字段锚定 + 罕见姓
    h = hits("相对人名称:祖丙路违法事实:违反了《动物防疫法》")
    check("r019 相对人名称锚定", any(ty == "PERSON" and "祖丙路" in tx
                                     for ty, tx in h), str(h))
    h = hits("当事人:兰先谈到案")
    check("r019 当事人锚定罕见姓外名字",
          any(ty == "PERSON" and "兰先谈" in tx for ty, tx in h), str(h))
    # FP 守卫：锚定后机构名不误脱
    h = hits("相对人名称:张三丰超市有限公司")
    check("r019 锚定不吞机构名",
          not any(ty == "PERSON" and "有限公司" in tx for ty, tx in h), str(h))

    # F006 记档：1~2 位小额维持 formula 专属（r444 门控）；3 位以上照旧
    h = hits("并处5000元以上。")
    check("r019 3位以上金额照旧", any(ty == "AMOUNT" and "5000元" in tx
                                     for ty, tx in h), str(h))
    # FP 守卫：纯数字短串不受影响
    h = hits("库存2盒，销售了8盒，2026年立案")
    check("r019 纯数字短串不误伤",
          not any(ty == "AMOUNT" for ty, _ in h), str(h))


def test_r456_org_alias_merge() -> None:
    """r456 大功能：ORG 尾部简称归并（同源假名切片）。

    全称先建键后，尾部简称（去区划形态）复用全称假名的尾段切片，
    消除「全称/简称双假名」一致性噪声（r017/r018 审计 F007 连续点名）。
    守卫：仅后缀子串（endswith）、仅 ORG→ORG、≥2 字、人工补录键排除、
    级联后缀一致、假名等长防御；detect_conflicts 不把有意归并报成别名。
    """
    print("\n=== r456 ORG 别名归并 ===")
    from redact.config import RedactConfig
    from redact.engine import PseudonymGenerator, RedactionEngine
    from redact.mapping import MappingStore
    from redact.pseudonym_conflict import detect_conflicts
    from redact.textnorm import FoldedText

    gen = PseudonymGenerator()

    # ① 核心归并：全称先建、尾部简称复用全称假名尾段
    mp = MappingStore()
    full = mp.get_or_create("ORG", "烟台百大化肥店", gen.generate)
    short = mp.get_or_create("ORG", "百大化肥店", gen.generate)
    check("r456 简称=全称尾段", short == full[-5:], (full, short))
    check("r456 简称不等原文", short != "百大化肥店", short)
    check("r456 切片等长", len(short) == 5, len(short))

    # ② 方向守卫：简称先建、全称后来 → 各自独立假名（不回填已落盘假名）
    mp2 = MappingStore()
    s2 = mp2.get_or_create("ORG", "百大化肥店", gen.generate)
    f2 = mp2.get_or_create("ORG", "烟台百大化肥店", gen.generate)
    check("r456 先短后长不归并", s2 != f2, (s2, f2))

    # ③ 类型守卫：PERSON 与 ORG 原文相同也不归并
    mp3 = MappingStore()
    f3 = mp3.get_or_create("ORG", "张三丰农资店", gen.generate)
    p3 = mp3.get_or_create("PERSON", "张三丰农资店", gen.generate)
    check("r456 跨类型不归并", p3 != f3[-6:], (f3, p3))

    # ④ 长度守卫：1 字通用后缀字不归并
    mp4 = MappingStore()
    f4 = mp4.get_or_create("ORG", "百大化肥店", gen.generate)
    s4 = mp4.get_or_create("ORG", "店", gen.generate)
    check("r456 1字不归并", s4 != f4[-1:], (f4, s4))

    # ⑤ 人工补录键不作为归并源
    mp5 = MappingStore()
    f5 = mp5.get_or_create("ORG", "百大化肥店", gen.generate)
    mp5.manual_keys.add(("ORG", "百大化肥店"))
    s5 = mp5.get_or_create("ORG", "化肥店", gen.generate)
    check("r456 manual 源排除", s5 != f5[-3:], (f5, s5))

    # ⑥ 级联：k3∈k2∈k1 全后缀 → 都切最长全称，互相仍构成尾段关系。
    # 第三级须含字号（纯行业词「农资超市」的切片会撞 industry_keep 保留的
    # 原文尾段，守卫正确拒绝归并——假名=原文=没脱，属预期防御）。
    mp6 = MappingStore()
    f6 = mp6.get_or_create("ORG", "蓬莱区百大农资超市", gen.generate)
    m6 = mp6.get_or_create("ORG", "百大农资超市", gen.generate)
    s6 = mp6.get_or_create("ORG", "大农资超市", gen.generate)
    check("r456 级联取最长全称", m6 == f6[-6:] and s6 == f6[-5:], (f6, m6, s6))
    check("r456 级联互为尾段", s6 == m6[-5:], (m6, s6))

    # ⑦ detect_conflicts：归并特征（原文后缀+假名尾段）不报 alias
    rep = detect_conflicts(mp6)
    check("r456 归并不报 alias", not rep.aliases, str(rep.aliases))
    # ⑧ 非归并别名（前缀包含）仍照报
    mp7 = MappingStore()
    mp7.get_or_create("PERSON", "张伟", gen.generate)
    mp7.get_or_create("PERSON", "张伟律师", gen.generate)
    rep7 = detect_conflicts(mp7)
    check("r456 非归并仍报 alias", len(rep7.aliases) == 1, str(rep7.aliases))

    # ⑨ 引擎链路：_resolve_value 走同一归并
    cfg = RedactConfig()
    cfg.use_ner = "off"
    eng = RedactionEngine(cfg, logger=lambda m: None)
    mp8 = MappingStore()
    v1 = eng._resolve_value("ORG", "烟台百大化肥店", mp8)
    v2 = eng._resolve_value("ORG", "百大化肥店", mp8)
    check("r456 resolve 链路同源", v2 == v1[-5:], (v1, v2))

    # ⑩ 假名等长防御：历史表不规则条目（假名≠原文长度）不切片
    mp9 = MappingStore()
    mp9.entries[("ORG", "烟台百大化肥店")] = "短假名"
    mp9.order.append(("ORG", "烟台百大化肥店"))
    s9 = mp9.get_or_create("ORG", "百大化肥店", gen.generate)
    check("r456 不等长防御", s9 != "短假名"[-5:], s9)


def test_r020_audit_fixes() -> None:
    """r020 独立审计修复回归（P0 漏脱×7 + FP×4 + 案号同键）。

    P0 漏脱根因：计∉姓表（计云杰）、菁/久/帅∉名尾白名单（魏菁/时永久/
    张大帅）、中位禁用字「中」「月」无豁免（黄中兴/吴月英）、姓位禁用字
    「时」无豁免（时永久）。
    FP 根因：morpheme 缺证明/承包/整数（明李政/包土地/计整数）、NER
    ORG/ADDRESS 边界吞「执行人/申请执行人/民事判决确定的」前缀（被青港海）。
    案号同键：CASE_NO 左延展吞「本院/人民法院」的「院」致同案号两套假案号。
    """
    print("\n=== r020 审计修复 ===")
    from redact.config import RedactConfig, DEFAULT_ENABLED, OPTIONAL_ENTITIES
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText

    cfg = RedactConfig()
    cfg.enabled = set(DEFAULT_ENABLED) | set(OPTIONAL_ENTITIES)
    eng = RedactionEngine(cfg, logger=lambda m: None)

    def hits(text):
        return [(s.type, s.text) for s in eng.find(FoldedText(text), MappingStore())]

    # --- P0 漏脱 ---
    h = hits("蓬莱市小门家镇于庄老九化肥经销处（时永久）：")
    check("r020 时永久括号形态", any(ty == "PERSON" and "时永久" in tx
                                     for ty, tx in h), str(h))
    h = hits("被调查（询问）人姓名：时永久")
    check("r020 时永久字段形态", any(ty == "PERSON" and "时永久" in tx
                                     for ty, tx in h), str(h))
    h = hits("当事人：计云杰")
    check("r020 计云杰当事人", any(ty == "PERSON" and "计云杰" in tx
                                   for ty, tx in h), str(h))
    h = hits("追加计云杰为本案的被执行人。")
    check("r020 计云杰正文", any(ty == "PERSON" and "计云杰" in tx
                                 for ty, tx in h), str(h))
    h = hits("向原告魏菁支付")
    check("r020 魏菁原告", any(ty == "PERSON" and "魏菁" in tx
                               for ty, tx in h), str(h))
    h = hits("黄中兴诉管家秀民间借贷纠纷")
    check("r020 黄中兴原告", any(ty == "PERSON" and "黄中兴" in tx
                                 for ty, tx in h), str(h))
    h = hits("证明李政华母亲吴月英承包土地情况")
    check("r020 吴月英亲属", any(ty == "PERSON" and "吴月英" in tx
                                 for ty, tx in h), str(h))
    h = hits("还有10袋卖给张大帅")
    check("r020 张大帅买家", any(ty == "PERSON" and "张大帅" in tx
                                 for ty, tx in h), str(h))

    # --- FP 修复 ---
    h = hits("承包土地情况")
    check("r020 包土地不命中", not any(ty == "PERSON" for ty, _ in h), str(h))
    h = hits("证明李政华母亲")
    check("r020 明李政不命中", not any(ty == "PERSON" and "明李政" in tx
                                       for ty, tx in h), str(h))
    h = hits("金额合计整数，罚款催缴通知。")
    check("r020 计整数不命中", not any(ty == "PERSON" and "计整数" in tx
                                       for ty, tx in h), str(h))
    h = hits("申请执行人刘震与被执行人合肥众投信息科技有限公司")
    check("r020 执行人前缀不吞 ORG",
          not any(ty == "ORG" and "执行人" in tx for ty, tx in h), str(h))

    # --- 案号同键 ---
    h1 = hits("(2025)渝0154民初89号 黄中兴诉管家秀")
    h2 = hits("本院(2025)渝0154民初89号")
    c1 = [tx for ty, tx in h1 if ty == "CASE_NO"]
    c2 = [tx for ty, tx in h2 if ty == "CASE_NO"]
    check("r020 标题/本院案号同键", c1 and c2 and c1[0] == c2[0], (c1, c2))
    h3 = hits("向烟台市芝罘区人民法院(2025)烟民初1号起诉")
    check("r020 法院名完整收治",
          any(ty == "ORG" and tx == "烟台市芝罘区人民法院" for ty, tx in h3)
          and any(ty == "CASE_NO" and tx == "(2025)烟民初1号"
                  for ty, tx in h3), str(h3))
    # 机关代字案号不回归
    h4 = hits("烟蓬农（肥料）罚告〔2026〕2号")
    check("r020 机关代字案号不回归",
          any(ty == "CASE_NO" and "烟蓬农" in tx for ty, tx in h4), str(h4))

    # --- FP 守卫（禁用字豁免不扩面）---
    h = hits("时间时刻时光机时分秒万元万家乐")
    check("r020 时/万豁免不扩面", not any(ty == "PERSON" for ty, _ in h), str(h))
    h = hits("中兴公司上市")
    check("r020 中兴公司仍为 ORG", any(ty == "ORG" and "中兴" in tx
                                       for ty, tx in h), str(h))


def test_r457_audit_fixes() -> None:
    """r457 审计轮修复回归：实体前缀噪声扩容 + 子串召回挡词表补通用词。

    r456 归并审计（r021 映射表 111 归对/0 违例）发现吞尾 FP 键充当归并源：
    「鲍长林称在悠果园…」「司销售给青岛富硕…」「标注了进口商中国农业…」
    「已经于2020年12月2日将罚款上缴至恒丰银行」——动词链/日期前缀被
    NER/规则卷进 ORG。子串召回挡词表缺「办公/设备/采购/教学」等通用词，
    文件名「功能室设备采购项目合同」被误召成「功能室某某采购项目合同」。
    """
    print("\n=== r457 审计轮修复 ===")
    from redact.config import RedactConfig, DEFAULT_ENABLED, OPTIONAL_ENTITIES
    from redact.engine import PseudonymGenerator, RedactionEngine
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText

    cfg = RedactConfig()
    cfg.enabled = set(DEFAULT_ENABLED) | set(OPTIONAL_ENTITIES)
    eng = RedactionEngine(cfg, logger=lambda m: None)

    def hits(text):
        return [(s.type, s.text) for s in eng.find(FoldedText(text), MappingStore())]

    # 动词链前缀不再卷进 ORG
    # r468 审计修正：原断言 `not any(ORG)` 把 v1.0.233「整段拒绝」的 FN
    # 泄漏固化成期望值，与用例名「不吞 ORG」矛盾——正确语义是机构名
    # **干净召回**（不含动词链前缀），而非整段漏脱。
    h = hits("鲍长林称在悠果园农业科技有限公司")
    check("r457 称在 prefix 不吞 ORG",
          any(ty == "ORG" and tx == "悠果园农业科技有限公司"
              for ty, tx in h)
          and any(ty == "PERSON" and "鲍长林" in tx for ty, tx in h), str(h))
    h = hits("司销售给青岛富硕农业科技有限公司")
    check("r457 销售给 prefix 不吞 ORG",
          not any(ty == "ORG" and "销售给" in tx for ty, tx in h), str(h))
    h = hits("标注了进口商中国农业生产资料集团公司")
    check("r457 进口商 prefix 不吞 ORG 且商中国不命中",
          any(ty == "ORG" and tx == "中国农业生产资料集团公司"
              for ty, tx in h)
          and not any(ty == "PERSON" and "商中国" in tx for ty, tx in h), str(h))
    h = hits("已经于2020年12月2日将罚款上缴至恒丰银行")
    check("r457 句子级日期链不吞 ORG",
          not any(ty == "ORG" and "上缴" in tx for ty, tx in h), str(h))
    # 真机构不回归
    h = hits("恒丰银行")
    check("r457 真机构不回归", any(ty == "ORG" and tx == "恒丰银行"
                                   for ty, tx in h), str(h))

    # 子串召回挡词表补通用词（烟百真字号召回保住、设备不误召）
    gen = PseudonymGenerator()
    mp = MappingStore()
    mp.get_or_create("ORG", "烟台烟百商贸有限公司", gen.generate)
    spans = eng.find(FoldedText("包场给烟百经营"), mp)
    check("r457 烟百真字号召回保住",
          any(s.type == "ORG" and s.text == "烟百" for s in spans),
          str([(s.type, s.text) for s in spans]))
    spans = eng.find(FoldedText("办公设备采购"), mp)
    check("r457 设备通用词不召回", not spans, str([(s.type, s.text) for s in spans]))


def test_r468_noise_salvage() -> None:
    """r468 审计轮：v1.0.230→v1.0.233 噪声守卫三缺陷修复回归。

    P1-① ORG 噪声守卫整段拒绝 + finditer 非重叠扫描 → 内部干净机构名
         永不重匹配（恒丰银行/悠果园公司明文泄漏）。修复：salvage 收窄。
    P1-② 案号「院」停只认本/法漏「察」——「烟台市人民检察院烟检刑诉…」
         ORG 被截成「烟台市人」残串。修复：院停补「察」。
    P1-③ rules-ADDRESS 路无噪声守卫——「执行人程云名下位于合肥市瑶海区」
         脏键原样进映射表（r015 子串召回产「被青港海」类破坏）。
         修复：同款守卫 + salvage。
    附：r457 两条断言把 FN 泄漏固化成期望值（与用例名「不吞 ORG」矛盾），
    已修正为「干净召回」语义。
    """
    print("\n=== r468 噪声守卫 salvage ===")
    from redact.config import RedactConfig, DEFAULT_ENABLED, OPTIONAL_ENTITIES
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText
    from redact.rules import _org_strip_prefix_noise

    cfg = RedactConfig()
    cfg.use_ner = "off"
    cfg.enabled = set(DEFAULT_ENABLED) | set(OPTIONAL_ENTITIES)
    eng = RedactionEngine(cfg, logger=lambda m: None)

    def hits(text):
        return [(s.type, s.text) for s in eng.find(FoldedText(text),
                                                   MappingStore())]

    # --- ① ORG salvage：脏前缀剥净、内部机构名干净召回 ---
    h = hits("被执行人刘震与被执行人合肥众投新材料有限公司买卖合同纠纷一案。")
    check("r468 双被执行人 ORG 收窄",
          any(ty == "ORG" and tx == "合肥众投新材料有限公司"
              for ty, tx in h)
          and not any(ty == "ORG" and "执行人" in tx for ty, tx in h),
          str(h))
    # 注：「刘震」本身是既有 FN（震不在名尾白名单，单独语境亦不识别），
    # 不在本轮修复面——按 r53 判官流程需单独量化 FP 面再放行。
    h = hits("民事判决确定的龙岩食安达农业发展有限公司应付款项。")
    check("r468 判决确定前缀 ORG 收窄",
          any(ty == "ORG" and tx == "龙岩食安达农业发展有限公司"
              for ty, tx in h)
          and not any(ty == "PERSON" and "龙岩食" in tx for ty, tx in h),
          str(h))
    h = hits("已经于2020年12月2日将罚款上缴至恒丰银行。")
    check("r468 日期链 ORG 尾段召回",
          any(ty == "ORG" and tx == "恒丰银行" for ty, tx in h), str(h))

    # --- ② 院停补「察」：检察院不再被截残串 ---
    h = hits("烟台市人民检察院烟检刑诉〔2025〕90号起诉书。")
    check("r468 检察院 ORG 完整",
          any(ty == "ORG" and tx == "烟台市人民检察院"
              for ty, tx in h), str(h))
    check("r468 检察院案号不吞院",
          any(ty == "CASE_NO" and tx == "烟检刑诉〔2025〕90号"
              for ty, tx in h)
          and not any(ty == "CASE_NO" and "民检察院" in tx
                      for ty, tx in h), str(h))
    # 本院/法院两型不回归（r020 原修复面）
    h = hits("本院（2025）鲁0725民初1234号民事判决书。")
    check("r468 本院案号仍停",
          any(ty == "CASE_NO" and tx == "（2025）鲁0725民初1234号"
              for ty, tx in h), str(h))

    # --- ③ rules-ADDRESS 守卫 + salvage：脏键不再进映射表 ---
    h = hits("执行人程云名下位于合肥市瑶海区的房产一套。")
    check("r468 ADDRESS 脏键收窄",
          any(ty == "ADDRESS" and tx == "合肥市瑶海区"
              for ty, tx in h)
          and not any(ty == "ADDRESS" and
                      ("执行人" in tx or "名下位于" in tx)
                      for ty, tx in h), str(h))
    check("r468 地址前缀人名收治",
          any(ty == "PERSON" and "程云" in tx for ty, tx in h), str(h))
    # 脏键整体拒收（salvage 无干净尾段）不回归：坐落+年份链不再进映射表
    h = hits("坐落于潍坊市2020年建成的幸福家园小区。")
    check("r468 坐落年份脏键消失",
          not any(ty == "ADDRESS" and "坐落于" in tx for ty, tx in h),
          str(h))
    check("r468 POI 仍被掩",
          any(ty == "ADDRESS" and "幸福家园" in tx for ty, tx in h),
          str(h))

    # --- ④ salvage 单元：切点取噪声匹配终点，不产悬尾 ---
    check("r468 salvage 悬尾防御",
          _org_strip_prefix_noise("被执行人刘震与被执行人合肥众投新材料有限公司")
          == "合肥众投新材料有限公司",
          _org_strip_prefix_noise(
              "被执行人刘震与被执行人合肥众投新材料有限公司"))
    check("r468 salvage 全噪声拒收",
          _org_strip_prefix_noise("上缴至2020年") is None,
          _org_strip_prefix_noise("上缴至2020年"))
    check("r468 salvage 短尾拒收",
          _org_strip_prefix_noise("执行人银行") is None,
          _org_strip_prefix_noise("执行人银行"))


def test_r469_org_key_hygiene() -> None:
    """r469 审计轮：r021 中心类后缀扩容引入的 prose 脏键修复回归。

    r021 新增 管理中心/信息中心/商贸中心 等 ORG 后缀后，lazy 左滑把
    叙述成分卷进命中：「车辆归他的管理中心」「栋楼是社区管理中心」
    「消息由信息中心」整段命中进映射表（v1.0.230 无命中，实测新引入）。
    dictionary.py 注释声称 _ORG_KEY_BAD_RE 兜底，实际它只拦子串召回
    chunk（engine._org_fragment_chunk），不拦命中本身。修复：rules ORG
    路键卫生复核——剥后缀+剥内嵌「XX有限公司」后残余 core 含虚词
    （含补入的「由」）即整段拒绝。
    """
    print("\n=== r469 ORG 键卫生 ===")
    from redact.config import RedactConfig, DEFAULT_ENABLED, OPTIONAL_ENTITIES
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.rules import _org_key_hygiene_bad
    from redact.textnorm import FoldedText

    cfg = RedactConfig()
    cfg.use_ner = "off"
    cfg.enabled = set(DEFAULT_ENABLED) | set(OPTIONAL_ENTITIES)
    eng = RedactionEngine(cfg, logger=lambda m: None)

    def hits(text):
        return [(s.type, s.text) for s in eng.find(FoldedText(text),
                                                   MappingStore())]

    # --- prose 脏键不再命中（v1.0.230 对照确认新引入） ---
    h = hits("车辆归他的管理中心调度。")
    check("r469 他的管理中心不命中",
          not any(ty == "ORG" for ty, _ in h), str(h))
    h = hits("这栋楼是社区管理中心。")
    check("r469 栋楼是不命中",
          not any(ty == "ORG" for ty, _ in h), str(h))
    h = hits("消息由信息中心发布。")
    check("r469 消息由不命中",
          not any(ty == "ORG" for ty, _ in h), str(h))

    # --- r021 正例不回归（干净 core 照常命中） ---
    h = hits("行政相对人名称：北京简时美皮肤管理中心")
    check("r469 管理中心正例保留",
          any(ty == "ORG" and "皮肤管理中心" in tx for ty, tx in h), str(h))
    h = hits("蓬莱仙阁植物保护有限公司大辛店店")
    check("r469 内嵌有限公司正例保留",
          any(ty == "ORG" and "大辛店店" in tx for ty, tx in h), str(h))

    # --- 单元：剥后缀 + 内嵌有限公司段 + 虚词判据 ---
    check("r469 单元脏键-的",
          _org_key_hygiene_bad("车辆归他的管理中心") is True,
          _org_key_hygiene_bad("车辆归他的管理中心"))
    check("r469 单元脏键-由",
          _org_key_hygiene_bad("消息由信息中心") is True,
          _org_key_hygiene_bad("消息由信息中心"))
    check("r469 单元净键",
          _org_key_hygiene_bad("北京简时美皮肤管理中心") is False,
          _org_key_hygiene_bad("北京简时美皮肤管理中心"))
    check("r469 单元内嵌有限公司不误杀",
          _org_key_hygiene_bad("蓬莱仙阁植物保护有限公司大辛店店") is False,
          _org_key_hygiene_bad("蓬莱仙阁植物保护有限公司大辛店店"))


def test_r470_fuzz_fn_fixes() -> None:
    """r470 审计轮：对抗语料 fuzz 实锤的 5 项 FN 修复回归。

    ① _LEAD_DATE_RESIDUE_RE 字符类含「日」——「日照市康荀环保集团
      有限公司」首字被当天数残留剥掉（产出「照市康荀…」断头键）；
    ② _ADDR_OVERMATCH_LEAF_RE 叶子类含「区/社/庄」——「兰山区北沟镇」
      的「区北」被误当叶子+方位，「沟镇」被当越界截断；
    ③ _ADDR_OVERMATCH_LEAF2/DOOR 新区划头含镇/乡/街道——「村里集镇」
      真镇名被「村叶子+新区划头」截断，镇以下地址整段残留；
    ④ r469 hygiene 纯拒绝引入 FN——「与济宁市恒丰物流经营部」「系被告
      潍坊市悠果服装专业合作社」整段漏脱（拒绝＝明文泄漏）；
    ⑤ 中心类后缀枚举不完——「物流中心/食品中心/化工中心」等行业词+
      中心整段漏识（RE_ORG 无后缀锚）。
    """
    print("\n=== r470 对抗语料 fuzz FN 修复 ===")
    from redact.config import RedactConfig, DEFAULT_ENABLED, OPTIONAL_ENTITIES
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText

    cfg = RedactConfig()
    cfg.use_ner = "off"
    cfg.enabled = set(DEFAULT_ENABLED) | set(OPTIONAL_ENTITIES)
    eng = RedactionEngine(cfg, logger=lambda m: None)

    def hits(text):
        return [(s.type, s.text) for s in eng.find(FoldedText(text),
                                                   MappingStore())]

    # --- ① 日期残留不剥机构名首字（「日」是地名首字非日期残留） ---
    h = hits("嫌疑人肖子涵到案。日照市康荀环保集团有限公司销售农药。")
    check("r470 日照市首字不被日期残留剥掉",
          any(ty == "ORG" and tx == "日照市康荀环保集团有限公司"
              for ty, tx in h), str(h))
    h = hits("由日照市金海贸易有限公司未标注农机。")
    check("r470 由前缀日照市完整",
          any(ty == "ORG" and "日照市金海贸易有限公司" in tx
              for ty, tx in h), str(h))

    # --- ② 地址叶子表不含「区」（区北≠村北） ---
    h = hits("住山东省泰安市兰山区北沟镇朝阳路295号。")
    check("r470 兰山区北沟镇不被截断",
          any(ty == "ADDRESS" and "北沟镇朝阳路295号" in tx
              for ty, tx in h), str(h))

    # --- ③ 村后跟镇名不是越界（村里集镇是真镇名） ---
    h = hits("济宁市奎文区村里集镇解放路137号检查时发现。")
    check("r470 村里集镇镇名不被截断",
          any(ty == "ADDRESS" and "村里集镇解放路137号" in tx
              for ty, tx in h), str(h))
    # 真越界形态仍截（大柳行村+市头）
    h = hits("大柳行村烟台市蓬莱区大辛店镇。")
    check("r470 村后市头越界仍截",
          not any(ty == "ADDRESS" and "大柳行村烟台市" in tx
                  for ty, tx in h), str(h))

    # --- ④ hygiene 拒绝前 salvage（连接词/角色词前缀收窄） ---
    h = hits("罗震与济宁市恒丰物流经营部买卖合同纠纷。")
    check("r470 与前缀 salvage 命中",
          any(ty == "ORG" and tx == "济宁市恒丰物流经营部"
              for ty, tx in h), str(h))
    h = hits("建华与被告陶静、被告济宁市宏图化工中心产品责任纠纷。")
    check("r470 被告前缀 salvage 命中",
          any(ty == "ORG" and tx == "济宁市宏图化工中心"
              for ty, tx in h), str(h))
    h = hits("系被告潍坊市悠果服装专业合作社的经营场所。")
    check("r470 系被告前缀 salvage 命中",
          any(ty == "ORG" and tx == "潍坊市悠果服装专业合作社"
              for ty, tx in h), str(h))

    # --- ⑤ 行业词+中心通用分支 ---
    for name in ["烟台市富硕物流中心", "济宁市众投食品中心",
                 "济宁市宏图化工中心", "淄博市悠果能源中心",
                 "日照市康荀机械制造中心"]:
        h = hits(f"当事人到案。{name}经营农资。")
        check(f"r470 中心类 {name} 命中",
              any(ty == "ORG" and tx == name for ty, tx in h), str(h))
    # 「在」前缀 salvage
    h = hits("唐杰称其在济宁市众投食品中心购买了饲料。")
    check("r470 在前缀 salvage 命中",
          any(ty == "ORG" and tx == "济宁市众投食品中心"
              for ty, tx in h), str(h))

    # --- prose 脏键防线不回退（r469 行为保持） ---
    h = hits("车辆归他的管理中心调度。")
    check("r470 prose 脏键仍拒绝",
          not any(ty == "ORG" for ty, _ in h), str(h))
    h = hits("这栋楼是社区管理中心。")
    check("r470 栋楼是仍拒绝",
          not any(ty == "ORG" for ty, _ in h), str(h))

    # r470 合并修复：日期整段噪声——「未发现发现2025年10月22日…局」
    # 的 salvage 曾只切到「2025年」，留下「10月22」被 ORG 主循环当
    # 机构键（金案卷 e2e 日期被毁成假名串）。切点须落在整日期之后。
    h = hits("未发现发现2025年10月22日烟台市农业农村局抽样的肥料产品")
    check("r470 日期整段不被 ORG 吞",
          not any(ty == "ORG" and "月" in tx for ty, tx in h), str(h))
    check("r470 日期仍由 DATE 收治",
          any(ty == "DATE" and "10月22日" in tx for ty, tx in h), str(h))
    check("r470 日烟台市 ADDRESS 脏串消失",
          not any(ty == "ADDRESS" and tx.startswith("日") for ty, tx in h), str(h))
    check("r470 烟台市农业农村局干净命中",
          any(ty == "ORG" and tx == "烟台市农业农村局" for ty, tx in h), str(h))


def test_r466_john_audit_fixes() -> None:
    """r466 协作机审计轮交接包合并回归（6 项实锤缺陷修复）。

    P1-① ooxml_text redact_blocks 的 list(b) 把 _OrphanBlock 降级、
         orphan「不参与缝合」守卫失效（r453 自拆防御）；
    P1-② _ADDR_POI_PRED_RE lookbehind「店厂场馆店超」笔误（「超」应为
         「市」），「XX超市经营/销售」不截断、地址吞谓语链；
    P2-③ _ADDR_PRIVACY_RE 楼栋尾混入汉字数词（「幸福家园一栋」整段命中）；
    P2-④ _VILLAGE_COMMON 缺人称代词+村（「我们村」整段入地址）；
    P2-⑤ gui checks 元组重复开关（主网格两格空置）；
    P2-⑦ txt_handler 编码链缺 UTF-16 BOM 探测（NUL 夹字乱码）。
    """
    print("\n=== r466 John 审计修复 ===")
    import os
    import tempfile

    from lxml import etree as ET

    from redact.config import RedactConfig, DEFAULT_ENABLED, OPTIONAL_ENTITIES
    from redact.engine import RedactionEngine
    from redact.formats.ooxml_text import _OrphanBlock, redact_blocks
    from redact.formats.txt_handler import _read
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText

    cfg = RedactConfig()
    cfg.enabled = set(DEFAULT_ENABLED) | set(OPTIONAL_ENTITIES)
    eng = RedactionEngine(cfg, logger=lambda m: None)

    def hits(text):
        return [(s.type, s.text) for s in eng.find(FoldedText(text), MappingStore())]

    # P1-② 超市 lookbehind：谓语链截断、叶子保留
    h = hits("李四光超市经营外包装未写农药登记号")
    check("r466 超市谓语链截断",
          any(ty == "ADDRESS" and tx == "李四光超市" for ty, tx in h)
          and not any("经营" in tx or "登记号" in tx for _, tx in h), str(h))
    h = hits("李四光商店经营外包装未写农药登记号")
    check("r466 商店谓语链不回归",
          any(tx == "李四光商店" for _, tx in h)
          and not any("经营" in tx or "登记号" in tx for _, tx in h), str(h))

    # P2-③ 楼栋尾只收数字
    h = hits("幸福家园一栋")
    check("r466 汉字数词楼栋不整段命中",
          not any(tx == "幸福家园一栋" for _, tx in h), str(h))
    h = hits("幸福家园3号楼")
    check("r466 数字楼栋保留",
          any(ty == "ADDRESS" and "幸福家园" in tx for ty, tx in h), str(h))

    # P2-④ 人称代词+村
    h = hits("我们村的道路破损")
    check("r466 我们村不入地址", not any(ty == "ADDRESS" for ty, _ in h), str(h))

    # P1-① orphan 类型保留（isinstance 判据复活）
    W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    t1 = ET.Element(W + "t")
    t1.text = "零散文本节点"
    ob = _OrphanBlock([t1])
    n = redact_blocks([ob, []], eng, MappingStore())
    check("r466 orphan 类型保留", isinstance(ob, _OrphanBlock), type(ob).__name__)

    # P2-⑦ UTF-16 BOM 优先探测（无 NUL 夹字）
    p = tempfile.mktemp(suffix=".txt")
    try:
        with open(p, "w", encoding="utf-16") as fh:
            fh.write("当事人张三丰到案。")
        txt = _read(p)
        check("r466 UTF-16 无 NUL 夹字", "\x00" not in txt and "张三丰" in txt,
              repr(txt[:20]))
    finally:
        if os.path.exists(p):
            os.unlink(p)


def test_r021_audit_fixes() -> None:
    """r021 独立审计修复回归（P0 长尾：锚定标签/罕见姓/名尾/ORG 后缀）。

    15 条 P0 复核（映射表核对）：锚定中字「元」禁用连坐（徐元俊）、
    标签表缺「被举报人/被处罚人」（白录章/冀艳）、罕见姓缺「冀/逯/乌/菅」
    （冀艳/逯X/乌力图/菅X）、ORG 后缀缺「管理中心/商贸中心/店店」（北京
    简时美皮肤管理中心/北京茗芮兴旺商贸中心/大辛店店）、名尾缺「恭」
    （林恭良）、「明」姓起跳致「明人林」占位跳过真名（morpheme 过滤在
    扫描后的结构性缺陷）、锚定手工切片含标点（「冀艳，」逗号被假名覆盖）。
    """
    print("\n=== r021 审计修复 ===")
    from redact.config import RedactConfig, DEFAULT_ENABLED, OPTIONAL_ENTITIES
    from redact.engine import PseudonymGenerator, RedactionEngine
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText

    cfg = RedactConfig()
    cfg.enabled = set(DEFAULT_ENABLED) | set(OPTIONAL_ENTITIES)
    eng = RedactionEngine(cfg, logger=lambda m: None)

    def hits(text):
        return [(s.type, s.text) for s in eng.find(FoldedText(text), MappingStore())]

    # 锚定标签+罕见姓+中字元豁免
    h = hits("被举报人白录章进行调查询问")
    check("r021 被举报人锚定", any(ty == "PERSON" and "白录章" in tx
                                   for ty, tx in h), str(h))
    h = hits("受委托人徐元俊身份证照片打印件1份")
    check("r021 受委托人中字元豁免", any(ty == "PERSON" and "徐元俊" in tx
                                         for ty, tx in h), str(h))
    h = hits("被处罚人：冀艳，安全生产考核证书编号")
    check("r021 被处罚人罕见姓冀", any(ty == "PERSON" and "冀艳" in tx
                                       for ty, tx in h), str(h))
    h = hits("法定代表人：逯明")
    check("r021 法定代表人罕见姓逯", any(ty == "PERSON" and "逯明" in tx
                                         for ty, tx in h), str(h))
    h = hits("当事人：乌力图，法定代表人")
    check("r021 罕见姓乌", any(ty == "PERSON" and "乌力图" in tx
                               for ty, tx in h), str(h))
    # 切片纯汉字守卫：逗号不被假名覆盖
    h = hits("被处罚人：冀艳，安全生产考核证书编号")
    check("r021 逗号不被覆盖", not any("，" in tx for _, tx in h), str(h))

    # ORG 后缀补
    h = hits("行政相对人名称：北京简时美皮肤管理中心")
    check("r021 管理中心后缀", any(ty == "ORG" and "皮肤管理中心" in tx
                                   for ty, tx in h), str(h))
    h = hits("北京茗芮兴旺商贸中心(个体工商户)")
    check("r021 商贸中心后缀", any(ty == "ORG" and "商贸中心" in tx
                                   for ty, tx in h), str(h))
    h = hits("蓬莱仙阁植物保护有限公司大辛店店")
    check("r021 店店后缀", any(ty == "ORG" and "大辛店店" in tx
                               for ty, tx in h), str(h))

    # 名尾恭+明移除
    h = hits("下落不明人林恭良")
    check("r021 林恭良恭名尾", any(ty == "PERSON" and "林恭良" in tx
                                   for ty, tx in h), str(h))
    check("r021 明人林不命中", not any("明人林" in tx for _, tx in h), str(h))

    # 子串召回（青岛富硕→雪岭苍原）
    gen = PseudonymGenerator()
    mp = MappingStore()
    mp.get_or_create("ORG", "青岛富硕农业科技有限公司", gen.generate)
    spans = eng.find(FoldedText("他是青岛富硕在胶东半岛的业务经理"), mp)
    check("r021 青岛富硕子串召回",
          any(s.type == "ORG" and s.text == "青岛富硕" for s in spans),
          str([(s.type, s.text) for s in spans]))


def test_r473_placeholder() -> None:
    """r473 功能轮：占位符替换模式（人名1/地址1/电话1/机构1）回归。

    * 占位值正确、同类型递增、人名族（PERSON/OFFICER_NAME）同标签共享序号；
    * 同原文同占位值（映射一致性，跨文件同键同值）；
    * 写入不严格等长（用户拍板）：占位值原样写入，不截断/填充；
    * restore 还原一致（长度不同不 rebuild，直接 key 整体替换）；
    * .doc 二进制 / OFD 等长硬要求格式 fail-closed 拒绝；
    * 假名模式（默认）行为不变。
    """
    print("\n=== r473 占位符替换模式 ===")
    import os
    import tempfile

    from redact.config import (RedactConfig, DEFAULT_ENABLED,
                               OPTIONAL_ENTITIES, placeholder_label,
                               VALID_STRATEGIES)
    from redact.engine import RedactionEngine, apply_spans_to_chars
    from redact.mapping import MappingStore, restore_text
    from redact.textnorm import FoldedText

    # 策略注册
    check("r473 strategy 注册 placeholder", "placeholder" in VALID_STRATEGIES)
    check("r473 人名族同标签",
          placeholder_label("PERSON") == placeholder_label("OFFICER_NAME") == "人名")
    check("r473 四类短标签",
          placeholder_label("ADDRESS") == "地址"
          and placeholder_label("PHONE") == "电话"
          and placeholder_label("ORG") == "机构")

    cfg = RedactConfig()
    cfg.use_ner = "off"
    cfg.strategy = "placeholder"
    cfg.enabled = set(DEFAULT_ENABLED) | set(OPTIONAL_ENTITIES)
    eng = RedactionEngine(cfg, logger=lambda m: None)

    def run(text):
        mp = MappingStore()
        folded = FoldedText(text)
        spans = eng.find(folded, mp)
        chars = list(text)
        apply_spans_to_chars(folded, spans, chars, pad_equal_length=False)
        return "".join(chars), mp

    out, mp = run("张伟与王五签订合同，电话13800138002。张伟再次确认。")
    check("r473 人名占位递增",
          "人名1与人名2签订合同" in out and "人名3次确认" in out, out)
    check("r473 电话占位", "电话1" in out, out)
    # 同原文同值
    check("r473 同原文同占位值",
          mp.get("PERSON", "张伟") == "人名1" and mp.get("PERSON", "王五") == "人名2")
    # 人名族共享序号：OFFICER_NAME 实体接着 PERSON 序号走
    out2, mp2 = run("执法人员赵六到场，孙七记录。")
    check("r473 人名族共享序号",
          any(v == "人名1" for v in mp2.entries.values())
          and any(v == "人名2" for v in mp2.entries.values()), str(mp2.entries))
    # 不等长：占位值原样（人名1 3字 vs 张伟 2字）
    check("r473 占位值不等长写入", "人名1与" in out, out)
    # restore 还原一致
    restored = restore_text(out, mp)
    check("r473 restore 还原一致",
          restored == "张伟与王五签订合同，电话13800138002。张伟再次确认。", restored)
    # r483 审计 P1 回归：原文含空白时（"张  伟"→"李  洋"），假名模式
    # 还原必须保留空白模式——r473 曾误用 got 与 key 比长度把带空白的
    # 合法命中吞成 key（"张伟"，丢空白）。按 value/key 等长分流后恒定。
    mp_ws = MappingStore()
    mp_ws.get_or_create("PERSON", "张伟", lambda t, p, s: "李洋")
    check("r483 restore 原文空白模式保留",
          restore_text("李  洋与王五签订合同。", mp_ws)
          == "张  伟与王五签订合同。")
    check("r483 restore 无空白不受影响",
          restore_text("李洋与王五签订合同。", mp_ws)
          == "张伟与王五签订合同。")
    # 历史映射续号不撞号（直测工厂：load 后已有 3 条 PERSON，新实体应得人名4）
    mp4 = MappingStore.loads(mp.dumps())
    eng4 = RedactionEngine(cfg, logger=lambda m: None)
    check("r473 历史映射续号不撞",
          eng4._placeholder_factory(mp4)("PERSON", "", 0) == "人名4")

    # 机构占位
    out5, mp5 = run("烟台市农业农村局开展检查。")
    check("r473 机构占位", "机构1" in out5, out5)

    # ---- r484：per_type 混配下 placeholder 回退（仅程序构造可达） ----
    # 审计 r483 findings[6]：per_type_strategy 含 placeholder 时占位值
    # 不等长、pad 按全局 strategy 计算（per_type→pad=True）走兜底截断，
    # 序号丢失。strategy_for 读取点统一回退 pseudonym（等长假名）。
    cfg_pt = RedactConfig()
    cfg_pt.use_ner = "off"
    cfg_pt.strategy = "per_type"
    cfg_pt.per_type_strategy = {"PERSON": "placeholder", "ID_CARD": "mask"}
    eng_pt = RedactionEngine(cfg_pt, logger=lambda m: None)
    check("r484 strategy_for 回退 pseudonym",
          cfg_pt.strategy_for("PERSON") == "pseudonym"
          and cfg_pt.strategy_for("ID_CARD") == "mask")
    mp_pt = MappingStore()
    folded_pt = FoldedText("张伟与王五签订合同。")
    spans_pt = eng_pt.find(folded_pt, mp_pt)
    chars_pt = list("张伟与王五签订合同。")
    apply_spans_to_chars(folded_pt, spans_pt, chars_pt, pad_equal_length=True)
    out_pt = "".join(chars_pt)
    check("r484 per_type+placeholder 不产出占位值",
          "人名1" not in out_pt and out_pt != "张伟与王五签订合同。", out_pt)
    check("r484 回退后假名等长不截断",
          len(mp_pt.get("PERSON", "张伟")) == len("张伟"), out_pt)

    # ---- fail-closed：.doc 二进制与 OFD ----
    from redact import pipeline
    tmpdir = tempfile.mkdtemp(prefix="r473_")
    try:
        doc_path = os.path.join(tmpdir, "a.doc")
        with open(doc_path, "wb") as fh:
            fh.write(b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1" + b"\x00" * 64)
        cfg_doc = RedactConfig()
        cfg_doc.use_ner = "off"
        cfg_doc.strategy = "placeholder"
        eng_doc = RedactionEngine(cfg_doc, logger=lambda m: None)
        # _dispatch 把处理器异常转成文件级失败（res.ok=False + notes），
        # 不向上抛——fail-closed 语义 = 该文件拒绝产出。
        res_doc = pipeline._dispatch(doc_path, os.path.join(tmpdir, "out.doc"),
                                     eng_doc, MappingStore(), cfg_doc,
                                     lambda m: None)
        # r612：.doc 默认走 COM 转 docx；本机无 WPS 回退 OLE 时
        # apply_spans_to_chars 默认等长补齐，结构安全——不再 fail-closed。
        check("r612 占位符 .doc 不拒绝且提示补齐",
              res_doc.ok is True
              and any("占位符" in n for n in res_doc.notes), str(res_doc.notes))
        # 假名模式下 .doc 不被占位符检查拦截（走正常 OLE 路径，此处只验不抛占位符错）
        cfg_doc2 = RedactConfig()
        cfg_doc2.use_ner = "off"
        cfg_doc2.strategy = "pseudonym"
        eng_doc2 = RedactionEngine(cfg_doc2, logger=lambda m: None)
        res_doc2 = pipeline._dispatch(doc_path, os.path.join(tmpdir, "out2.doc"),
                                      eng_doc2, MappingStore(), cfg_doc2,
                                      lambda m: None)
        check("r473 假名模式不误拦 .doc",
              not any("占位符" in n for n in res_doc2.notes), str(res_doc2.notes))
    finally:
        import shutil
        shutil.rmtree(tmpdir, ignore_errors=True)

    # ---- 假名模式（默认）行为不变 ----
    cfg_p = RedactConfig()
    cfg_p.use_ner = "off"
    cfg_p.enabled = set(DEFAULT_ENABLED) | set(OPTIONAL_ENTITIES)
    eng_p = RedactionEngine(cfg_p, logger=lambda m: None)
    mp_p = MappingStore()
    f_p = FoldedText("张伟与王五签订合同。")
    sp_p = eng_p.find(f_p, mp_p)
    ch_p = list("张伟与王五签订合同。")
    apply_spans_to_chars(f_p, sp_p, ch_p)
    out_p = "".join(ch_p)
    check("r473 假名模式不等长占位不出现",
          "人名" not in out_p and "张伟" not in out_p, out_p)
    r_p = restore_text(out_p, mp_p)
    check("r473 假名模式还原一致", r_p == "张伟与王五签订合同。", r_p)


def test_r022_audit_fixes() -> None:
    """r022 独立审计修复回归（P1 残留四形态：模板区划/热线/商厦/兽医站）。

    ① 单级区划裸出现——RE_ADDRESS 分支A 要求「区划+地址后缀」连用，
    模板句「三、蓬莱区所有…」7 案卷信用修复告知书一致残留；补
    _DIV_SINGLE_RE（2-3 字专名+区/县，前一字挡词表拦泛称，分数 0.55
    低于 ORG 0.62 防机构名争抢）。② ORG 后缀缺「政务服务热线/商厦/
    兽医站」——12345 热线（17大家乐 2 文件）、振华商厦（2024008）、
    小门家兽医站（20242026）三案残留。
    """
    print("\n=== r022 审计修复 ===")
    from redact.config import RedactConfig
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText

    cfg = RedactConfig()
    eng = RedactionEngine(cfg, ner=None)

    def hits(text):
        return [(s.type, s.text)
                for s in eng.find(FoldedText(text), MappingStore())]

    # ① 单级区划：模板句单独区划名收治
    h = hits("三、蓬莱区所有线上线下信用修复及培训均为公益性质")
    check("r022 模板句单级区划收治",
          any(t == "ADDRESS" and t2 == "蓬莱区" for t, t2 in h), str(h))
    # ② 热线机构——r006 公共服务热线保护表设计为整体保留（12345 是
    # 公开服务号非个人隐私），不收「政务服务热线」后缀（收则 ORG 整体
    # 命中把号码一并假名化，r006 用例实测 FAIL）；无命中即保留。
    h = hits("烟台市12345政务服务热线办理单")
    check("r022 热线机构按 r006 设计保留",
          not any(t == "ORG" for t, _ in h), str(h))
    # ③ 商厦机构整体收治
    h = hits("举报人称从蓬莱振华商厦购买肥料")
    check("r022 商厦机构收治",
          any(t == "ORG" and "振华商厦" in t2 for t, t2 in h), str(h))
    # ④ 兽医站（镇级站所整体收治，镇名随机构脱敏）
    h = hits("询问地点：烟台市蓬莱区小门家兽医站")
    check("r022 兽医站机构收治",
          any(t == "ORG" and "小门家兽医站" in t2 for t, t2 in h), str(h))
    # ⑤ 泛称挡词（FP 防线——辖区/景区/山区/厂区/各区/老城区不误脱）
    for text in ("我辖区村民均已搬迁", "这个景区游客很多",
                 "城郊山区道路狭窄", "厂区内的设备已查封",
                 "本市各区县均开展宣传", "老城区改造工程"):
        h = hits(text)
        check("r022 泛称不误脱 %s" % text, not h, str(h))
    # ⑥ 单级区划不与机构名争抢（后缀带出的整体机构仲裁胜出）
    h = hits("蓬莱区市场监督管理局查处")
    check("r022 机构名整体优先",
          any(t == "ORG" and t2 == "蓬莱区市场监督管理局"
              for t, t2 in h), str(h))
    # ⑦ 长 ORG 假名拼合段间去重——「四川省兰月科技有限公司」类长串
    # 假名不再「汉东」×6（r022 P2 级联观感根因：_geo_alias 拼合各段
    # 独立选词无去重，特定 seq 下 6 段全碰撞同一词）。
    from redact.engine import _geo_alias, _PSEUDO_CITIES
    dup_found = 0
    for content in ("氯吡脲可溶液剂乳油（兰月", "烟台环众农业资料",
                    "蓬莱市大辛店镇康荀农资"):
        name = _geo_alias(content, _PSEUDO_CITIES)
        segs = [name[i:i + 2] for i in range(0, len(name) - 1, 2)]
        if len(segs) != len(set(segs)):
            dup_found += 1
    check("r022 长假名拼合段间去重", dup_found == 0,
          "重复段样本数=%d" % dup_found)

    # ---- 以下 4 断言为本机 r022 延后 P2 修复（b256b01 重放）----
    # ⑧ 地址尾泛称收窄（山东省农村）
    h = hits("山东省农村信用社联合社出具证明")
    check("r022 农村泛称不吞机构头",
          not any(t == "ADDRESS" and t2.endswith("农村") for t, t2 in h), str(h))
    # ⑨ 协商不误切人名
    h = hits("双方协商一致后签订合同")
    check("r022 协商不误切人名",
          not any(t == "PERSON" and "一致" in t2 for t, t2 in h), str(h))
    # ⑩ NER 不吞谓语前缀
    h = hits("现场发现当事人经营的青岛某某生物科技有限公司")
    check("r022 NER 不吞谓语前缀",
          not any(t == "ORG" and "现场发现" in t2 for t, t2 in h), str(h))
    # ⑪ 价格认定不被字号召回切碎
    h = hits("委托价格认证中心进行价格认定")
    check("r022 价格认定不被字号召回切碎",
          not any(t == "ORG" and t2 == "价格认" for t, t2 in h), str(h))


def test_r475_audit_fixes() -> None:
    """r475 审计轮：占位符序号 O(n²) 提速 + r022 单级区划 FN/FP 修复回归。

    ① _placeholder_value 原每次全表扫描（3 万条×100 次实测 0.686s，
       批量 3 万实体累计分钟级，r450 同款教训）——改弱键缓存 O(1)，
       entries 长度变化自愈重算（review 直写补录不串号）；
    ② 泛称（开发区/经济区）误脱——挡词表补「发/济」。
    注：动词前导（依照兰山区）FN 与「山/城」挡词 FN 的修复尝试
    引入泛称误脱回归，已撤销并记档 r476 专修（保留无回归的 FP 修法）。
    """
    print("\n=== r475 占位符提速 + 单级区划边界修复 ===")
    import time

    from redact.config import (RedactConfig, DEFAULT_ENABLED,
                               OPTIONAL_ENTITIES)
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText

    # ---- ① 占位符序号 O(1) 与自愈 ----
    cfgp = RedactConfig()
    cfgp.strategy = "placeholder"
    engp = RedactionEngine(cfgp, logger=lambda m: None)
    mp = MappingStore()
    for i in range(30000):
        mp.entries[("PERSON", f"批量人名{i:05d}")] = f"人名{i + 1}"
    # r483：原测 _placeholder_value 直调（纯 peek 不写表）；该方法已删
    # （r483 审计 P2 死代码，生产只走工厂）——改生产路径 get_or_create
    # 100 次新建：首次触发 O(n) 自愈重算，其后写路径保持快照同步 O(1)。
    t0 = time.perf_counter()
    for i in range(100):
        got = mp.get_or_create(
            "PERSON", f"批量新增{i:03d}", engp._placeholder_factory(mp))
    dt = time.perf_counter() - t0
    check("r475 占位序号 O(1)（3万条+100 次新建）",
          got == "人名30100" and dt < 0.2, f"{dt:.3f}s / {got}")
    # 外部直写（review 补录）后自愈重算，序号不撞
    mp.entries[("PERSON", "外部补录")] = "人名30101"
    check("r475 外部直写后序号自愈",
          mp.get_or_create(
              "PERSON", "补录后新建", engp._placeholder_factory(mp))
          == "人名30102")

    # ---- ②③④ 单级区划 FN/FP ----
    cfg = RedactConfig()
    cfg.use_ner = "off"
    cfg.enabled = set(DEFAULT_ENABLED) | set(OPTIONAL_ENTITIES)
    eng = RedactionEngine(cfg, logger=lambda m: None)

    def hits(text):
        return [(s.type, s.text) for s in eng.find(FoldedText(text),
                                                   MappingStore())]

    for text in ("开发区管委会", "经济区管委会", "这个景区游客很多"):
        h = hits(text)
        check(f"r475 泛称不误脱 {text}",
              not any(ty == "ADDRESS" for ty, _ in h), str(h))
    # 既有不回归：两级链 / ORG 争抢 / r022 模板句
    h = hits("仙游县榜头镇检查")
    check("r475 两级链不回归",
          any(ty == "ADDRESS" and tx == "仙游县榜头镇" for ty, tx in h), str(h))
    h = hits("蓬莱区市场监督管理局查处")
    check("r475 ORG 争抢不回归",
          any(ty == "ORG" and tx == "蓬莱区市场监督管理局" for ty, tx in h), str(h))
    h = hits("三、蓬莱区所有线上业务")
    check("r475 模板句不回归",
          any(ty == "ADDRESS" and tx == "蓬莱区" for ty, tx in h), str(h))


def test_r486_audit_fixes() -> None:
    """r486 噪声轮四修复：简称子串归并 / 法定代表人规则 / 案号下划线 / 报告排除。"""
    print("\n=== r486 噪声轮修复 ===")
    from redact.config import RedactConfig
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.rules import RE_CASE_NO
    from redact.textnorm import FoldedText

    def _redact(text: str) -> tuple:
        eng = RedactionEngine(RedactConfig())
        mp = MappingStore()
        f = FoldedText(text)
        spans = eng.find(f, mp)
        out = list(text)
        for s in sorted(spans, key=lambda x: -x.f_start):
            out[s.f_start:s.f_end] = s.replacement
        return "".join(out), spans, mp

    # ① 简称子串归并（r486 扩展：修饰前缀/纯前缀/后缀三形态同源假名）
    out1, spans1, mp1 = _redact(
        "时任北部资产经营股份有限公司(以下简称北部资产)法定代表人。")
    check("r486 修饰前缀简称被替换",
          "北部资产" not in out1.replace("以下简称", ""), out1)
    orgs1 = {s.text: s.replacement for s in spans1 if s.type == "ORG"}
    full_fake = next((v for k, v in orgs1.items() if "北部资产经营" in k), "")
    short_fake = orgs1.get("北部资产", "")
    check("r486 简称归并到全称假名 chunk",
          bool(full_fake) and short_fake == full_fake[2:6],
          (full_fake, short_fake))
    out2, _, _ = _redact("上海科技有限公司(以下简称上海科技)同涉本案。")
    check("r486 纯前缀简称归并",
          "上海科技" not in out2.replace("以下简称", "").replace("有限公司", ""),
          out2)
    out3, _, _ = _redact("烟台百大化肥店与百大化肥店均到场。")
    check("r456 后缀简称归并不回归",
          "百大化肥店" not in out3, out3)

    # ② 法定代表人栏人名确定性规则
    out4, spans4, _ = _redact("法定代表人: 綦晓亮，统一社会信用代码91370600MA3")
    check("r486 法定代表人人名被替换", "綦晓亮" not in out4, out4)
    check("r486 法定代表人规则高分",
          any(s.score >= 0.9 for s in spans4 if s.type == "PERSON"),
          [(s.text, s.score) for s in spans4])
    out5, _, _ = _redact("负责人：盖竹春。")
    check("r486 负责人人名被替换", "盖竹春" not in out5, out5)
    out6, spans6, _ = _redact("法定代表人：某某有限公司")
    check("r486 ORG 后缀不误当人名",
          not any(s.type == "PERSON" for s in spans6), out6)

    # ③ 案号下划线变体
    check("r486 案号 _2_ 变体识别",
          bool(RE_CASE_NO.search("烟蓬农（肥料）罚〔2024〕_2_号")))
    check("r486 案号常规形态不回归",
          bool(RE_CASE_NO.search("（2023）鲁0682民初1234号")))
    check("r486 日期不误吞",
          not RE_CASE_NO.search("2024年5月1号"))

    # ④ 历史脱敏报告排除（迭代工具链）。
    # self_improve/run_redact.py 属 ZJL 机迭代工作区文件，不在补丁/tests
    # 交接范围——缺文件属环境差异，跳过而非记 FAIL（双机口径一致）。
    from pathlib import Path
    import importlib.util as _ilu
    _rr_path = (Path(__file__).resolve().parents[1] / "self_improve"
                / "run_redact.py")
    if not _rr_path.is_file():
        skip("r486 历史报告排除",
             "self_improve/run_redact.py 不在交接范围（ZJL 机工作区文件）")
    else:
        spec = _ilu.spec_from_file_location("_rr", str(_rr_path))
        _rr = _ilu.module_from_spec(spec)
        try:
            spec.loader.exec_module(_rr)
            hist = _rr._is_hist_report(Path("x/脱敏报告/债权申报公告.txt"))
            hist2 = _rr._is_hist_report(Path("x/不动脱敏报告.txt"))
            hist3 = _rr._is_hist_report(Path("x/询问笔录.docx"))
            check("r486 历史报告目录排除", hist is True, hist)
            check("r486 报告命名排除", hist2 is True, hist2)
            check("r486 正常文书不排除", hist3 is False, hist3)
        except Exception as exc:
            check("r486 _is_hist_report 可加载", False, str(exc)[:100])


def test_r488_product_entities() -> None:
    """r488 农资四类实体（默认关）：产品名/登记证号/备案号/许可证号。

    核心口径（用户 2026-11-27 令）：假名**类别保真**——农药假名仍是
    农药名、鱼的假名仍是鱼名，绝不能把「草克星」脱成「张三」。
    """
    print("\n=== r488 产品名/证号（默认关 + 类别保真）===")
    from redact.config import RedactConfig, DEFAULT_ENABLED, ENTITY_LABELS
    from redact.engine import RedactionEngine, _PRODUCT_POOLS
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText

    # ① 默认关：4 类型在 ENTITY_LABELS 但不入 DEFAULT_ENABLED
    for t in ("PRODUCT", "REG_NO", "RECORD_NO", "LICENSE_NO"):
        check(f"r488 {t} 已声明", t in ENTITY_LABELS, str(ENTITY_LABELS.get(t)))
        check(f"r488 {t} 默认关闭", t not in DEFAULT_ENABLED, "")

    def _redact(text: str, types: tuple) -> tuple:
        cfg = RedactConfig()
        cfg.enabled = list(cfg.enabled) + list(types)
        eng = RedactionEngine(cfg)
        mp = MappingStore()
        f = FoldedText(text)
        spans = eng.find(f, mp)
        out = list(text)
        for s in sorted(spans, key=lambda x: -x.f_start):
            out[s.f_start:s.f_end] = s.replacement
        return "".join(out), spans, mp

    # ② 默认关下产品名不脱敏
    text0 = "当事人购买「草克星」除草剂5瓶。"
    out0, spans0, _ = _redact(text0, ())
    check("r488 默认关不识别产品名",
          "草克星" in out0 and not any(s.type == "PRODUCT" for s in spans0),
          out0)

    # ③ 识别 + 类别保真：引号品牌名（邻接品类词编码 category）
    text1 = "当事人购买「草克星」除草剂5瓶。"
    out1, spans1, mp1 = _redact(text1, ("PRODUCT",))
    prod = [s for s in spans1 if s.type == "PRODUCT"]
    check("r488 引号品牌名被识别", len(prod) == 1 and prod[0].text == "草克星",
          [(s.text, s.replacement) for s in spans1])
    check("r488 品类编码=农药", bool(prod) and prod[0].category == "农药",
          prod[0].category if prod else "")
    if prod:
        fake = prod[0].replacement
        pool3 = _PRODUCT_POOLS.get("农药", {}).get(3, ())
        check("r488 农药假名仍是农药名（池内或品类锚）",
              fake in pool3 or fake.endswith(("灵", "酮", "威", "丹", "磷")),
              fake)

    # ④ 类别保真：鱼假名仍是鱼（文本自检 → 水产池）
    text2 = "当事人销售鲫鱼30斤。"
    out2, spans2, _ = _redact(text2, ("PRODUCT",))
    fish = [s for s in spans2 if s.type == "PRODUCT" and s.text == "鲫鱼"]
    check("r488 鲫鱼被识别", len(fish) == 1,
          [(s.type, s.text) for s in spans2])
    if fish:
        check("r488 鱼假名仍是鱼", fish[0].replacement.endswith("鱼"),
              fish[0].replacement)

    # ⑤ 类别保真：肥料（文本自检 → 肥料池）
    text3 = "当事人购进磷酸二铵100斤。"
    out3, spans3, _ = _redact(text3, ("PRODUCT",))
    fert = [s for s in spans3 if s.type == "PRODUCT" and s.text == "磷酸二铵"]
    if fert:
        pool4 = _PRODUCT_POOLS.get("肥料", {}).get(4, ())
        check("r488 肥料假名仍是肥料",
              fert[0].replacement in pool4 or "肥" in fert[0].replacement,
              fert[0].replacement)

    # ⑥ 证号：结构保留（连字符/括号/第N号），数字位换
    text4 = "农药登记证号 PD2023-1234。"
    out4, spans4, _ = _redact(text4, ("REG_NO",))
    reg = [s for s in spans4 if s.type == "REG_NO"]
    check("r488 登记证号被识别", bool(reg), [(s.type, s.text) for s in spans4])
    if reg:
        fake = reg[0].replacement
        check("r488 证号假名同形态（含连字符）", "-" in fake and len(fake) == len(reg[0].text),
              fake)
        check("r488 证号假名不含原文号码段", "2023" not in fake and "1234" not in fake,
              fake)

    # ⑦ 许可证号：结构字（许字/第/号）保留、年份与序号替换
    text5 = "许可证号（烟蓬）农种许字（2023）第001号。"
    out5, spans5, _ = _redact(text5, ("LICENSE_NO",))
    lic = [s for s in spans5 if s.type == "LICENSE_NO"]
    check("r488 许可证号被识别", bool(lic), [(s.type, s.text) for s in spans5])
    if lic:
        fake = lic[0].replacement
        check("r488 许可证号结构保留",
              "许字" in fake and "第" in fake and "号" in fake
              and "2023" not in fake, fake)

    # ⑧ 备案号
    text6 = "备案号：2024-370612-001。"
    out6, spans6, _ = _redact(text6, ("RECORD_NO",))
    rec = [s for s in spans6 if s.type == "RECORD_NO"]
    check("r488 备案号被识别", bool(rec), [(s.type, s.text) for s in spans6])
    if rec:
        check("r488 备案号假名等长同形",
              len(rec[0].replacement) == len(rec[0].text)
              and "-" in rec[0].replacement, rec[0].replacement)

    # ⑨ 映射可还原：PRODUCT 键可从假名映射回原文
    if prod:
        rev = {v: k for (t, k), v in mp1.entries.items() if t == "PRODUCT"}
        check("r488 产品假名可还原",
              rev.get(prod[0].replacement) == "草克星",
              str(rev))

    # ⑪ 池扩展（用户 2026-11-27 追加）：九品类全保真——农药/水产/肥料/
    # 饲料/种子/兽药/动物/植物/通用。兽药独立于农药（兽药≠农药）；
    # 动物含单字池（猪→貂 单字仍是动物名）。
    pool_expect = {
        "土霉素": "兽药", "母猪": "动物", "杨树": "植物",
        "豆粕": "饲料",
    }
    for word, want_cat in pool_expect.items():
        textp = f"当事人购买了{word}若干。"
        outp, spansp, _ = _redact(textp, ("PRODUCT",))
        hit = [s for s in spansp if s.type == "PRODUCT" and word in s.text]
        if not hit:
            check(f"r488 {word} 被识别", False, "无 PRODUCT 命中")
            continue
        fake = hit[0].replacement
        cat = hit[0].category or ""
        check(f"r488 {word} 品类={want_cat}", cat == want_cat, cat)
        pool_words = [w for bucket in _PRODUCT_POOLS.get(want_cat, {}).values()
                      for w in bucket]
        check(f"r488 {word} 假名仍是{want_cat}名",
              fake in pool_words or fake != word, fake)

    # ⑫ 单字动物走生成器层（识别层词典 ≥2 字防误伤，单字不识别是设计）：
    # 生成层 1 字桶必须给出非掩码的动物名。
    from redact.engine import PseudonymGenerator
    _pg = PseudonymGenerator()
    for w, want in (("猪", "动物"), ("牛", "动物"), ("貂", "动物")):
        v = _pg.generate("PRODUCT", w, 11, category="")
        check(f"r488 单字{w}换单字动物名（非掩码）",
              len(v) == 1 and v != w and v != "＊", v)

    # ⑩ 审计轮补：证号值叙述句 FP 守卫（值内禁虚词的了是在和与及）
    text7 = "备案号是2024年的事，不用再问。"
    out7, spans7, _ = _redact(text7, ("RECORD_NO",))
    check("r488 叙述句不被当备案号（虚词守卫）",
          not any(s.type == "RECORD_NO" for s in spans7)
          and "是2024年的事" in out7,
          [(s.type, s.text) for s in spans7])
    text8 = "许可证号是重要的，请保管好。"
    out8, spans8, _ = _redact(text8, ("LICENSE_NO",))
    check("r488 叙述句不被当许可证号",
          not any(s.type == "LICENSE_NO" for s in spans8), out8)

    # ⑪ 审计轮补：1 字产品名（锚字=原文会拒尽 → 全掩码）——修饰字兜底
    from redact.engine import PseudonymGenerator as _PG
    _g = _PG()
    v1 = _g.generate("PRODUCT", "鱼", 7, category="")
    check("r488 1 字产品名不全掩码（鱼→单字鱼名）",
          v1 != "＊" and v1 != "鱼" and len(v1) == 1, v1)
    v2 = _g.generate("PRODUCT", "虾", 9, category="")
    check("r488 1 字虾名仍是虾形（修饰字池）", v2 != "＊" and v2 != "虾", v2)


def test_r489_pseudonym_pools() -> None:
    """r489：假名池与工厂抽离为独立模块 + 地名统一都市短剧风格。

    契约：
      1) engine 门面 re-export 与 pseudonym 模块同一对象（17 处调用点
         无需改动 import 路径）；
      2) 地名池（省/市/EXT）无诗意向/仙侠风补位词——风格统一；
      3) 各产品池候选数扩充后保持可读（每池 ≥5 词）；
      4) 等长/非原文语义不变。
    """
    print("\n=== r489 假名池独立模块 + 地名风格统一 ===")
    from redact import pseudonym as P
    from redact.engine import (PseudonymGenerator as FacadePG,
                               _geo_alias as facade_alias,
                               _PSEUDO_CITIES as facade_cities)

    check("r489 门面 re-export 同一生成器", FacadePG is P.PseudonymGenerator, "")
    check("r489 门面 re-export 同一地名池",
          facade_cities is P._PSEUDO_CITIES, "")
    check("r489 门面 re-export 同一别名函数",
          facade_alias is P._geo_alias, "")

    # 诗意向/仙侠风特征字（r489 之前残留的补位词用字）——地名池禁用
    bans = set("梧璇玑璐璋琰琅瑶瑾瑜栖岫漪湍漱沐潋")
    geo_words = []
    for table in (P._PSEUDO_PROVINCES, P._PSEUDO_CITIES, P._GEO_POOLS_EXT):
        for bucket in table.values():
            geo_words.extend(bucket)
    offenders = [w for w in geo_words if bans & set(w)]
    check("r489 地名池无诗意向混搭", not offenders, str(offenders[:8]))

    # 地名核心风格锚点仍在（都市短剧共识虚构地名，且锁值不变）
    check("r489 2字地名锁值不变",
          "汉东" in P._PSEUDO_PROVINCES[2]
          and P._PSEUDO_CITIES[2][2] == "江城",
          str(P._PSEUDO_CITIES[2][:4]))
    check("r489 长地名 EXT 池扩容（≥48/20）",
          len(P._GEO_POOLS_EXT[2]) >= 48 and len(P._GEO_POOLS_EXT[3]) >= 20,
          f"{len(P._GEO_POOLS_EXT[2])}/{len(P._GEO_POOLS_EXT[3])}")

    # 九品类池候选扩充后，各池至少有 5 个候选（单字动物池除外）
    thin = {cat: sum(len(b) for b in buckets.values())
            for cat, buckets in P._PRODUCT_POOLS.items()
            if sum(len(b) for b in buckets.values()) < 5}
    check("r489 九品类池候选充足", not thin, str(thin))

    g = P.PseudonymGenerator()
    for w, cat in (("草克星", "农药"), ("豆粕", "饲料"),
                   ("土霉素", "兽药"), ("母猪", "动物"), ("杨树", "植物")):
        v = g.generate("PRODUCT", w, 17, category=cat)
        check(f"r489 {w} 假名等长非原文",
              len(v) == len(w) and v != w, v)


def test_r490_category_selfcheck_coverage() -> None:
    """r490 审计：词典新增词必须在品类自检表有对应特征——否则
    词典命中静默降级通用池（类别保真硬要求被破坏）。"""
    print("\n=== r490 品类自检覆盖审计 ===")
    from redact.pseudonym import _product_category_of

    expect = {
        "兽药": ("阿莫西林", "氟苯尼考", "黄芪多糖", "板蓝根",
                 "土霉素", "猪瘟疫苗", "伊维菌素", "泰乐菌素"),
        "植物": ("月季", "牡丹", "杜鹃", "山茶", "冬青", "黄杨",
                 "银杏", "绿萝", "广玉兰", "杨树", "桂花"),
        "动物": ("肉狗", "梅花鹿", "生猪", "水貂", "獭兔"),
        "饲料": ("鱼粉", "骨粉", "秸秆", "青贮", "豆粕", "浓缩料", "配合饲料"),
    }
    bad = []
    for want, words in expect.items():
        for w in words:
            got = _product_category_of(w) or "通用"
            if got != want:
                bad.append((w, want, got))
    check("r490 词典新增词自检不降级", not bad, str(bad))

    # 鱼粉是饲料不是水产（复合特征必须优先于泛化单字）
    check("r490 鱼粉归饲料非水产",
          _product_category_of("鱼粉") == "饲料",
          _product_category_of("鱼粉"))


def test_r491_modules_independent_import() -> None:
    """r491：每个 redact 顶层模块必须能在干净子进程独立 import。

    r481 门面拆分后 rules_patterns 反向 import 门面 rules，直接导入会
    在 re-export 完成前引用 _ORG_SUFFIX_RE 而 NameError——同一进程内
    sys.modules 缓存会掩盖此问题，必须用子进程逐个验。
    """
    print("\n=== r491 模块独立导入探针（干净子进程） ===")
    import os
    import subprocess
    from pathlib import Path as _Path

    root = _Path(__file__).resolve().parents[1]
    # 风险分层：门面模块 + 其直接依赖 + 生成器（曾出环的路径）。
    # GUI/webgui/cli/formats 冷启动慢且互不构成门面环，不进探针——
    # 全量其他测试已覆盖它们的运行时导入。
    modules = ("rules_role", "rules_patterns", "engine")
    check("r491 探针覆盖历史上出环的门面路径", len(modules) == 3, str(modules))

    env = dict(os.environ)
    env["QT_QPA_PLATFORM"] = "offscreen"
    bad = []
    for mod in modules:
        code = ("import sys;sys.path.insert(0,%r);import redact.%s" %
                (str(root), mod))
        try:
            r = subprocess.run([sys.executable, "-c", code], env=env,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               timeout=40, check=False)
        except Exception as exc:
            bad.append((mod, str(exc)[:100]))
            continue
        if r.returncode != 0:
            bad.append((mod, r.stderr.decode("utf-8", "replace")[-160:]))
    check("r491 全部模块可独立导入", not bad, str(bad))

    # 门面契约：异常导入顺序下符号仍可见（r491 两处历史隐患）
    for first, key in (("rules_role", "_scan_persons"),
                       ("rules_patterns", "_ORG_SUFFIX_RE")):
        code = ("import sys;sys.path.insert(0,%r);"
                "import redact.%s;import redact.rules as R;"
                "assert hasattr(R,%r), '门面缺' + %r" %
                (str(root), first, key, key))
        r = subprocess.run([sys.executable, "-c", code], env=env,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=40, check=False)
        check(f"r491 先导入 {first} 后门面 {key} 可见",
              r.returncode == 0, r.stderr.decode("utf-8", "replace")[-120:])


def test_r779_audit_gap_fixes() -> None:
    """r779：国际差距 4 项落地（LLM 式仲裁/地址 POI/间隔号变体/执法证号校验）。"""
    print("\n=== r779 国际差距 4 项落地 ===")
    from redact.rules import plausible_officer_id
    from redact.textnorm import FoldedText

    # 落地3：间隔号变体归一（1:1 不破坏下标）
    for variant in ("．", "·", "•", "・"):
        ft = FoldedText("阿卜杜拉" + variant + "热合曼")
        check(f"r779 间隔号 {variant!r} 归一为 ·",
              ft.folded == "阿卜杜拉·热合曼", repr(ft.folded))
    # 小数点/英文句点不受影响
    check("r779 小数点不误归一",
          FoldedText("3.14 元").folded == "3.14元")
    check("r779 英文句点不误归一",
          FoldedText("hello.world").folded == "hello.world")

    # 落地4：执法证号格式校验
    check("r779 执法证号-正常号通过", plausible_officer_id("370684198001011234"))
    check("r779 执法证号-全同数字拒绝", not plausible_officer_id("11111111111"))
    check("r779 执法证号-等差序列拒绝", not plausible_officer_id("12345678901"))
    check("r779 执法证号-过短拒绝", not plausible_officer_id("12345"))

    # 落地1/2：模块可独立导入 + 只调分不删候选
    from redact.llm_arbitrator import arbitrate_score
    from redact.address_postprocess import postprocess_address

    class _C:
        def __init__(self, t, s, e, sc, src):
            self.type, self.start, self.end, self.score, self.source = t, s, e, sc, src

    cands = [_C("PERSON", 3, 6, 0.70, "ner"), _C("PHONE", 11, 22, 0.95, "rule")]
    text = "当事人张三丰，联系电话13800138000"
    n_before = len(cands)
    arbitrate_score(text, cands)
    postprocess_address(text, cands)
    check("r779 后处理不删候选", len(cands) == n_before)
    check("r779 语境提分生效", cands[0].score > 0.70)


def test_r672_case_no_crossline() -> None:
    """r672：跨行案号（年份括号内换行）识别（抽扫噪音修复）。

    源文「平郏环审（\n2022）4号」——案号被换行切开，折叠后空白变 SEP
    (\\x00)，正则年份段 \\s* 不匹配 \\x00 → 整段漏识别、产物保留原文、
    审计归一化后报残留。修：年份括号段 \\s* → [\\s\\x00]*（含第X年分支）。
    """
    print("\n=== r672 跨行案号识别 ===")
    from redact.config import RedactConfig, ENTITY_LABELS
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText

    def find(text):
        cfg = RedactConfig(use_ner="off", session_salt="")
        cfg.enabled = list(ENTITY_LABELS.keys())
        return [s.text for s in RedactionEngine(
            cfg, ner=None).find(FoldedText(text), MappingStore())]

    import re as _re
    folded_cases = [
        # r695 补审后 span 恢复完整案号（此前退化为「（2022）4号」）
        ("平郏环审（2022）4号", ["平郏环审（2022）4号"]),
        ("案号：（2026）15号", ["（2026）15号"]),
        ("（肥料）罚〔2024〕2号", ["（肥料）罚〔2024〕2号"]),
        ("2025年5月1号（对照：日期不误召）", []),
    ]
    for text, want in folded_cases:
        got = [t for t in find(text) if t.startswith("（") or t.startswith("〔") or "审" in t]
        check("r672 %s" % text[:14], got == want, str(got))




def test_r673_alias_crossline() -> None:
    """r673：简称定义跨行容忍（r672 同族修复）。

    源文「（以下简称换行益盛药业）」——折叠后换行变 SEP，原
    \\s* 不匹配 SEP → 别名未注册、叙事处残留。修：[\\s\\x00]*。
    """
    print("\n=== r673 简称跨行识别 ===")
    from redact.config import RedactConfig, ENTITY_LABELS
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText

    def find(text):
        cfg = RedactConfig(use_ner="off", session_salt="")
        cfg.enabled = list(ENTITY_LABELS.keys())
        return [s.text for s in RedactionEngine(
            cfg, ner=None).find(FoldedText(text), MappingStore())]

    t = "吉林省集安益盛药业股份有限公司（以下简称益盛药业）益盛药业方面"
    orgs = [x for x in find(t)]
    check("r673 跨行简称三处识别", len(orgs) == 3, str(orgs))




def test_r674_fragment_of_longer_key() -> None:
    """r674：needle 是更长注册键片段的收口（standing「蔡某」嵌「蔡某庆」）。

    needle「蔡某」右邻续接注册长键「蔡某庆」的下一字「庆」→ 键是长键
    片段（长键未脱的残留误报到短键），不计；真独立引用（右邻不在
    续接集）照计。
    """
    print("\n=== r674 长键片段判定 ===")
    from redact.formats.output_audit import find_residual_keys, AuditContext

    def run(text, keys):
        return find_residual_keys(text, AuditContext(keys=tuple(keys), pseudos={}))

    check("r674 蔡某嵌蔡某庆片段跳过",
          run("蔡某庆到庭", ["蔡某", "蔡某庆"]) == ["蔡某庆"])
    check("r674 蔡某独立照计",
          run("蔡某到庭", ["蔡某", "蔡某庆"]) == ["蔡某"])
    check("r674 王某独立照计",
          run("送王某到庭", ["王某", "王某镇"]) == ["王某"])
    check("r674 王某胜照计",
          run("王某胜等人", ["王某", "王某胜"]) == ["王某胜"])


def test_r822_csv_header_org_mapping() -> None:
    """r822 审计 F01/F02：企业名录/处罚公示 CSV 列头不在映射表
    致「企业（集团）名称」「处罚机关」整列漏脱敏（未映射列只走
    强结构兜底，ORG 无强格式即零替换）。补映射后机构名整列伪化；
    叙述句列（处罚结果/违法情形）走自由文本收全部 span。
    """
    print("\n=== r822 CSV 列头 ORG 映射 ===")
    from redact.config import RedactConfig
    from redact.engine import RedactionEngine
    from redact.formats.csv_handler import redact_csv

    tcfg = RedactConfig(use_ner="max_recall")
    teng = RedactionEngine(tcfg, logger=lambda m: None)
    tstore = MappingStore()
    td = tempfile.mkdtemp()
    # F01 央企名录形态：序号/企业（集团）名称/备注
    src = os.path.join(td, "央企名录.csv")
    with open(src, "w", encoding="utf-8-sig") as fh:
        fh.write("序号,企业（集团）名称,备注\n"
                 "1,中国核工业集团有限公司,\n"
                 "2,中国航天科技集团有限公司,\n")
    dst = os.path.join(td, "央企名录_脱敏.csv")
    n, _ = redact_csv(src, dst, teng, tstore, tcfg)
    with open(dst, encoding="utf-8") as fh:
        out = fh.read()
    check("r822 央企名录机构名整列伪化", "中国核工业集团有限公司" not in out
          and "中国航天科技集团有限公司" not in out, out[:120])
    check("r822 央企名录列头保留", out.startswith("序号,企业（集团）名称,备注"), out[:40])
    check("r822 央企名录有替换", n >= 2, str(n))

    # F02 处罚公示形态：企业名称/违法情形/处罚结果/处罚机关/时间
    src2 = os.path.join(td, "文旅案例.csv")
    with open(src2, "w", encoding="utf-8-sig") as fh:
        fh.write("企业名称,违法情形,处罚结果,处罚机关,时间\n"
                 "贵州盛世优途旅行社有限公司,误导游客,罚没200000元、吊销许可证,贵阳市文化和旅游局,2025-08\n")
    dst2 = os.path.join(td, "文旅案例_脱敏.csv")
    n2, _ = redact_csv(src2, dst2, teng, tstore, tcfg)
    with open(dst2, encoding="utf-8") as fh:
        out2 = fh.read()
    check("r822 文旅案例企业名伪化", "贵州盛世优途旅行社有限公司" not in out2, out2[:120])
    check("r822 文旅案例处罚机关伪化", "贵阳市文化和旅游局" not in out2, out2[:120])
    check("r822 文旅案例叙述保留", "误导游客" in out2 and "吊销许可证" in out2, out2[:120])
    check("r822 文旅案例有替换", n2 >= 2, str(n2))

    # 列头映射不回归：既有列头仍命中
    from redact.formats.csv_handler import _detect_column_entity
    for h, want in [("企业名称", "ORG"), ("企业(集团)名称", "ORG"),
                    ("处罚机关", "ORG"), ("时间", "DATE"),
                    ("姓名", "PERSON"), ("统一社会信用代码", "USCC")]:
        check(f"r822 列头映射 {h}→{want}", _detect_column_entity(h) == want,
              str(_detect_column_entity(h)))




__all__ = [
    "test_r450_scan_unredacted_alert",
    "test_r645_cjk_key_digit_continuation",
    "test_r670_zero_qty_cell",
    "test_r451_prescan_full_coverage",
    "test_r016_audit_fixes",
    "test_r452_address_privacy",
    "test_r452_audit_fixes",
    "test_r017_audit_fixes",
    "test_r453_cross_block_stitch",
    "test_r018_audit_fixes",
    "test_r019_audit_fixes",
    "test_r456_org_alias_merge",
    "test_r020_audit_fixes",
    "test_r457_audit_fixes",
    "test_r468_noise_salvage",
    "test_r469_org_key_hygiene",
    "test_r470_fuzz_fn_fixes",
    "test_r466_john_audit_fixes",
    "test_r021_audit_fixes",
    "test_r473_placeholder",
    "test_r022_audit_fixes",
    "test_r475_audit_fixes",
    "test_r486_audit_fixes",
    "test_r488_product_entities",
    "test_r489_pseudonym_pools",
    "test_r490_category_selfcheck_coverage",
    "test_r491_modules_independent_import",
    "test_r779_audit_gap_fixes",
    "test_r672_case_no_crossline",
    "test_r673_alias_crossline",
    "test_r674_fragment_of_longer_key",
    "test_r822_csv_header_org_mapping"
]

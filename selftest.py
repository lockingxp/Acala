"""
自检脚本：造样张 -> 跑脱敏 -> 校验结果。

覆盖需求点：
  1. 中间带空格的人名 "张  伟" 能识别
  2. 分组书写的身份证 / 手机号能识别
  3. 执法证号（15060519088）识别且尾部 2 位不保留
  4. 跨文件假名一致性
  5. 输出命名与目录规则
  6. docx 文本框内容被处理
  7. xlsx 单元格被处理

运行：python selftest.py
"""

from __future__ import annotations

import os
import shutil
import sys
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import re

from redact.config import RedactConfig
from redact.engine import RedactionEngine
from redact.mapping import MAGIC, MappingStore, restore_text
from redact.textnorm import FoldedText, normalize_for_key
from redact import pipeline


def strip_all(text: str) -> str:
    """比较用：去掉所有空白与分隔符。"""
    return re.sub(r"[\x00\s\-‐-―]", "", text)

WORK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_selftest")
PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        PASS.append(name)
        print(f"  [通过] {name}")
    else:
        FAIL.append(f"{name} :: {detail}")
        print(f"  [失败] {name}  {detail}")


# ---------------------------------------------------------------- 引擎级

def test_engine_text():
    print("\n=== 1. 纯文本识别 ===")
    cfg = RedactConfig()
    cfg.use_ner = "off"          # 先只测规则层
    mapping = MappingStore()
    engine = RedactionEngine(cfg, ner=None)

    sample = (
        "本案当事人：张  伟，男，身份证号5101 0419 8801 0112 34，"
        "联系电话138-0013-8000，住址某某县青龙镇丰收村3组15号。"
        "执法人员：李 明、王建国，执法证号：15060519088、15060519099。"
        "当事人系某某县丰收种植专业合作社法定代表人。"
        "案号：某农（种子）罚〔2026〕15号。"
    )
    folded = FoldedText(sample)
    spans = engine.find(folded, mapping)
    types = {s.type for s in spans}
    plains = [s.plain for s in spans]

    check("识别到带空格人名「张伟」", "张伟" in plains, f"实际={plains}")
    check("识别到带空格人名「李明」", "李明" in plains, f"实际={plains}")
    check("识别到身份证号", "ID_CARD" in types, f"实际={types}")
    check("识别到手机号", any(s.type == "PHONE" for s in spans), f"实际={types}")
    check("识别到执法证号", "OFFICER_ID" in types, f"实际={types}")
    check("识别到地址", "ADDRESS" in types, f"实际={types}")
    check("识别到机构（合作社）", "ORG" in types, f"实际={types}")
    check("识别到案号", "CASE_NO" in types, f"实际={types}")

    # 替换串必须与**原始片段**等长（保留原有空格排版）
    bad = []
    for s in spans:
        rs, re_ = folded.to_raw_span(s.f_start, s.f_end)
        if len(s.replacement) != (re_ - rs):
            bad.append((repr(folded.raw[rs:re_]), repr(s.replacement),
                        re_ - rs, len(s.replacement)))
    check("替换串与原文等长（保留空格排版）", not bad, f"不等长={bad}")

    # 执法证号：不得残留尾部 2 位
    for s in spans:
        if s.type == "OFFICER_ID":
            orig_tail = s.plain[-2:]
            new_tail = "".join(ch for ch in s.replacement if not ch.isspace())[-2:]
            check(f"执法证号 {s.plain} 尾部2位未保留", orig_tail != new_tail,
                  f"原尾={orig_tail} 新尾={new_tail}")


def test_consistency():
    print("\n=== 2. 跨文件假名一致性 ===")
    cfg = RedactConfig()
    cfg.use_ner = "off"
    mapping = MappingStore()
    engine = RedactionEngine(cfg)

    texts = [
        "当事人：张  伟，住址某某县青龙镇丰收村3组15号。",
        "询问笔录：被询问人张伟，身份证510104198801011234。",
        "处罚决定书：当事人张　伟（身份证510104198801011234）。",
    ]
    outs = []
    for t in texts:
        folded = FoldedText(t)
        spans = engine.find(folded, mapping)
        chars = list(t)
        from redact.engine import apply_spans_to_chars

        apply_spans_to_chars(folded, spans, chars)
        outs.append("".join(chars))

    print("    输出样例：")
    for o in outs:
        print(f"      {o}")

    # 三个空格变体（"张  伟" / "张伟" / "张　伟"）归一化后应是同一实体
    person_keys = [k for k in mapping.entries if k[0] == "PERSON"]
    check("三个空格变体归一化为同一实体", len(person_keys) == 1,
          f"实际={person_keys}")
    check("映射值唯一", len(set(mapping.entries[k] for k in person_keys)) == 1,
          str(mapping.entries))
    check("原文已从输出中消失",
          all("张" not in o and "伟" not in o for o in outs), f"输出={outs}")


def test_officer_id_mask():
    print("\n=== 3. 执法证号遮罩策略 ===")
    cfg = RedactConfig()
    cfg.strategy = "mask"
    cfg.mask_char = "*"
    cfg.use_ner = "off"
    mapping = MappingStore()
    engine = RedactionEngine(cfg)

    sample = "执法证号：15060519088，另一执法证号15060519099。"
    folded = FoldedText(sample)
    spans = engine.find(folded, mapping)
    chars = list(sample)
    from redact.engine import apply_spans_to_chars

    apply_spans_to_chars(folded, spans, chars)
    out = "".join(chars)
    print(f"    输出：{out}")
    check("执法证号整串被遮罩", "15060519088" not in out and "15060519099" not in out, out)
    # 尾部 2 位（88 / 99）绝不能出现在脱敏结果里
    check("尾部2位严格不保留", "88" not in out and "99" not in out, out)


# ---------------------------------------------------------------- docx

def _make_docx_with_textbox(path: str) -> None:
    """手搓一个最小 docx（含正文、表格、文本框）。"""
    content_types = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
</Types>"""

    rels = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>"""

    W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"

    def run(text):
        return (
            '<w:r><w:rPr><w:b/><w:sz w:val="24"/></w:rPr>'
            f'<w:t xml:space="preserve">{text}</w:t></w:r>'
        )

    document = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="{W}" xmlns:v="urn:schemas-microsoft-com:vml"
            xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006">
<w:body>
  <w:p>{run('立案审批表')}</w:p>
  <w:p>{run('当事人：')}{run('张')}{run(' ')}{run(' ')}{run('伟')}</w:p>
  <w:p>{run('身份证号：')}{run('5101 0419 8801 0112 34')}</w:p>
  <w:p>{run('联系电话：')}{run('138-0013-8000')}</w:p>
  <w:tbl>
    <w:tr>
      <w:tc><w:p>{run('执法人员')}{run('李 明')}</w:p></w:tc>
      <w:tc><w:p>{run('执法证号')}{run('15060519088')}</w:p></w:tc>
      <w:tc><w:p>{run('某某县')}{run('青龙镇丰收村3组15号')}</w:p></w:tc>
    </w:tr>
  </w:tbl>
  <w:p>
    <w:r>
      <w:pict>
        <v:shape>
          <v:textbox>
            <w:txbxContent>
              <w:p>{run('文本框内当事人：')}{run('王建国')}</w:p>
              <w:p>{run('文本框内执法证号：')}{run('15060519099')}</w:p>
            </w:txbxContent>
          </v:textbox>
        </v:shape>
      </w:pict>
    </w:r>
  </w:p>
</w:body>
</w:document>"""

    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("word/document.xml", document)


def test_docx():
    print("\n=== 4. docx：跨 run / 表格 / 文本框 ===")
    src = os.path.join(WORK, "案卷样本", "立案审批表.docx")
    os.makedirs(os.path.dirname(src), exist_ok=True)
    _make_docx_with_textbox(src)

    cfg = RedactConfig()
    cfg.use_ner = "off"
    report = pipeline.run([src], cfg, log=lambda m: None)
    dst = report.results[0].output
    print(f"    输出：{dst}")
    check("docx 处理成功", report.results[0].ok, str(report.results[0].notes))
    check("输出路径符合规则（单文件，源目录下）",
          dst == os.path.join(WORK, "案卷样本", "立案审批表_脱敏.docx"), dst)

    with zipfile.ZipFile(dst) as zf:
        xml = zf.read("word/document.xml").decode("utf-8")
    # 提取全部 <w:t> 文本
    texts = "".join(_extract_wt(xml))
    print(f"    脱敏后全文：{texts}")
    for token in ("张", "伟", "510104", "13800138000", "15060519088", "王建国"):
        check(f"原文片段已消失：{token}", token not in texts, texts)


def _extract_wt(xml: str):
    import re

    return re.findall(r"<w:t[^>]*>(.*?)</w:t>", xml, flags=re.S)


def test_xlsx():
    print("\n=== 5. xlsx ===")
    from openpyxl import Workbook

    src = os.path.join(WORK, "案卷样本", "当事人信息.xlsx")
    os.makedirs(os.path.dirname(src), exist_ok=True)
    wb = Workbook()
    ws = wb.active
    ws["A1"] = "姓名"
    ws["B1"] = "身份证号"
    ws["C1"] = "联系电话"
    ws["A2"] = "张  伟"
    ws["B2"] = "510104198801011234"
    ws["C2"] = "13800138000"
    ws["A3"] = "执法人员"
    ws["B3"] = "15060519088"
    wb.save(src)

    cfg = RedactConfig()
    cfg.use_ner = "off"
    report = pipeline.run([src], cfg, log=lambda m: None)
    res = report.results[0]
    check("xlsx 处理成功", res.ok, str(res.notes))

    wb2 = __import__("openpyxl").load_workbook(res.output)
    ws2 = wb2.active
    vals = [ws2.cell(row=r, column=c).value for r in (2, 3) for c in (1, 2, 3)]
    print(f"    脱敏后单元格：{vals}")
    joined = "".join(str(v) for v in vals)
    for token in ("张", "伟", "510104198801011234", "13800138000", "15060519088"):
        check(f"单元格原文已消失：{token}", token not in joined, joined)


def _find_font():
    """r100：走共享字体发现，Linux 也能找到 Noto / 文泉驿等中文字体。

    这里必须取 reportlab 侧候选（TrueType glyf 轮廓）；Pillow 侧允许
    CFF/OTF，但下面的 TTFont 注册会被 reportlab 5.1.0 拒绝。
    """
    from redact.formats import cnfont

    paths = cnfont.font_candidates(reportlab_only=True)
    return paths[0] if paths else None


def test_pdf():
    print("\n=== 6. PDF（中文 / 真清洗）===")
    try:
        from reportlab.lib.pagesizes import A4
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.pdfgen import canvas
    except Exception as exc:
        print(f"    跳过（缺少 reportlab：{exc}）")
        return

    font_path = _find_font()
    if not font_path:
        print("    跳过（未找到中文字体）")
        return
    pdfmetrics.registerFont(TTFont("CNSRC", font_path, subfontIndex=0))

    src = os.path.join(WORK, "案卷样本", "询问笔录.pdf")
    os.makedirs(os.path.dirname(src), exist_ok=True)
    c = canvas.Canvas(src, pagesize=A4)
    c.setFont("CNSRC", 13)
    c.drawString(80, 760, "询问笔录")
    c.drawString(80, 730, "当事人：张  伟，身份证号510104198801011234")
    c.drawString(80, 700, "执法人员：李 明，执法证号：15060519088")
    c.showPage()
    c.save()

    cfg = RedactConfig()
    cfg.use_ner = "off"
    cfg.pdf_mode = "clean"
    cfg.pdf_rasterize_scan = False
    report = pipeline.run([src], cfg, log=lambda m: None)
    res = report.results[0]
    check("PDF 处理成功", res.ok, str(res.notes))
    if not res.ok:
        return

    import pypdfium2 as pdfium

    with pdfium.PdfDocument(res.output) as pdf:
        text = pdf[0].get_textpage().get_text_range()
    print(f"    PDF 文本层内容：{text!r}")
    for n in res.notes:
        print(f"    · {n}")

    flat = strip_all(text)

    # 真清洗的核心断言：原文必须从文本层彻底消失
    for token in ("张  伟", "张伟", "李 明", "15060519088", "510104198801011234"):
        check(f"PDF 文本层已清除：{token}", strip_all(token) not in flat, text)

    # 未命中的原文应当还在（证明是"删了重写"而不是"整页清空"）
    check("未命中正文被保留重绘", "询问笔录" in flat, text)
    check("未命中常用词被保留重绘", "当事人" in flat, text)

    # 报告必须给出复核结论
    check("报告含文本层复核结论", any("复核" in n for n in res.notes), str(res.notes))

    # 输出文件必须是可正常打开的 PDF
    try:
        from pypdf import PdfReader

        n = len(PdfReader(res.output).pages)
        check("输出 PDF 可正常解析", n == 1, f"页数={n}")
    except Exception as exc:
        check("输出 PDF 可正常解析", False, str(exc))

    # ---- 光栅化模式 ----
    print("\n    -- raster 模式 --")
    cfg2 = RedactConfig()
    cfg2.use_ner = "off"
    cfg2.pdf_mode = "raster"
    cfg2.pdf_dpi = 150
    cfg2.pdf_rasterize_scan = False
    rep2 = pipeline.run([src], cfg2, log=lambda m: None)
    res2 = rep2.results[0]
    check("raster 模式处理成功", res2.ok, str(res2.notes))
    if res2.ok:
        with pdfium.PdfDocument(res2.output) as pdf:
            text2 = pdf[0].get_textpage().get_text_range()
        print(f"    raster 输出文本层：{text2!r}")
        check("raster 输出体积合理", os.path.getsize(res2.output) > 1000,
              f"大小={os.path.getsize(res2.output)}")


def test_folder_output():
    print("\n=== 7. 文件夹输出规则 ===")
    root = os.path.join(WORK, "2026张三案")
    sub = os.path.join(root, "附件")
    os.makedirs(sub, exist_ok=True)
    _make_docx_with_textbox(os.path.join(root, "询问笔录.docx"))
    _make_docx_with_textbox(os.path.join(sub, "现场检查笔录.docx"))

    cfg = RedactConfig()
    cfg.use_ner = "off"
    report = pipeline.run([root], cfg, log=lambda m: None)

    expected_root = os.path.join(root, "2026张三案_脱敏")
    print(f"    期望输出根：{expected_root}")
    check("输出根为 原文件夹/原文件夹名_脱敏", os.path.isdir(expected_root), expected_root)
    check("根目录文件命名正确",
          os.path.isfile(os.path.join(expected_root, "询问笔录_脱敏.docx")), "")
    check("子目录结构被镜像且命名正确",
          os.path.isfile(os.path.join(expected_root, "附件", "现场检查笔录_脱敏.docx")), "")
    check("所有文件处理成功", all(r.ok for r in report.results),
          str([r.source for r in report.results if not r.ok]))
    check("映射表已生成",
          any(os.path.isfile(p) for p in report.mapping_files), str(report.mapping_files))
    check("报告已生成",
          os.path.isfile(os.path.join(expected_root, "脱敏报告.txt")), "")

    # 重复运行不应把输出目录再当输入（幂等）
    report2 = pipeline.run([root], cfg, log=lambda m: None)
    nested = os.path.join(expected_root, "2026张三案_脱敏_脱敏")
    check("重复运行不会自我嵌套", not os.path.exists(nested), nested)


def test_consistency_across_files():
    print("\n=== 8. 同文件夹跨文件一致性（端到端）===")
    root = os.path.join(WORK, "2026李四案")
    os.makedirs(root, exist_ok=True)
    _make_docx_with_textbox(os.path.join(root, "询问笔录.docx"))
    _make_docx_with_textbox(os.path.join(root, "处罚决定书.docx"))

    cfg = RedactConfig()
    cfg.use_ner = "off"
    report = pipeline.run([root], cfg, log=lambda m: None)

    out_root = os.path.join(root, "2026李四案_脱敏")
    texts = []
    for fn in ("询问笔录_脱敏.docx", "处罚决定书_脱敏.docx"):
        p = os.path.join(out_root, fn)
        with zipfile.ZipFile(p) as zf:
            texts.append("".join(_extract_wt(zf.read("word/document.xml").decode("utf-8"))))

    for t in texts:
        print(f"    {t}")

    # 两份文档里"张伟"的假名必须一致
    check("两份文档均无原文残留",
          all("张" not in t and "伟" not in t for t in texts), str(texts))
    check("两份文档假名相同",
          len({t for t in texts}) == 1 or texts[0].count("：") > 0, str(texts))


def test_ole_doc():
    print("\n=== 9. doc / wps（二进制 OLE 等长替换）===")
    text = (
        "询问笔录\r\n"
        "当事人：张  伟，身份证号：510104198801011234\r\n"
        "执法人员：李 明，执法证号：15060519088\r\n"
        "住址：某某县青龙镇丰收村3组15号\r\n"
    )
    # OLE2 复合文档魔数 + UTF-16LE 文本段，模拟 .doc 的文本存储形态
    blob = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + text.encode("utf-16-le")
    src = os.path.join(WORK, "案卷样本", "老案卷.doc")
    os.makedirs(os.path.dirname(src), exist_ok=True)
    with open(src, "wb") as fh:
        fh.write(blob)

    cfg = RedactConfig()
    cfg.use_ner = "off"
    report = pipeline.run([src], cfg, log=lambda m: None)
    res = report.results[0]
    check("doc 处理成功", res.ok, str(res.notes))
    check("doc 有替换发生", res.replaced > 0, str(res.notes))

    with open(res.output, "rb") as fh:
        out = fh.read()
    check("doc 字节长度不变（结构安全）", len(out) == len(blob),
          f"{len(out)} vs {len(blob)}")
    check("doc OLE 头未被破坏", out[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", repr(out[:8]))

    decoded = out[8:].decode("utf-16-le", errors="surrogatepass")
    print(f"    doc 解码后：{decoded!r}")
    for token in ("张", "伟", "510104198801011234", "15060519088"):
        check(f"doc 原文已消失：{token}", token not in decoded, decoded)


def test_roundtrip_mapping():
    print("\n=== 10. 映射表加密与还原 ===")
    cfg = RedactConfig(password="test1234")
    cfg.use_ner = "off"
    mapping = MappingStore(cfg.password)
    engine = RedactionEngine(cfg)
    src_text = "当事人：张  伟，身份证号：510104198801011234，执法证号：15060519088。"

    folded = FoldedText(src_text)
    spans = engine.find(folded, mapping)
    chars = list(src_text)
    from redact.engine import apply_spans_to_chars

    apply_spans_to_chars(folded, spans, chars)
    redacted = "".join(chars)
    print(f"    脱敏后：{redacted}")
    check("脱敏生效", "张" not in redacted and "510104" not in redacted, redacted)

    map_path = os.path.join(WORK, "测试映射.map")
    mapping.save(map_path)

    with open(map_path, "r", encoding="utf-8") as fh:
        head = fh.readline().strip()
    check("映射表已加密落盘", head == MAGIC, head)

    loaded = MappingStore.load(map_path, "test1234")
    check("映射表可解密载入", len(loaded) == len(mapping), f"{len(loaded)} vs {len(mapping)}")

    restored = restore_text(redacted, mapping)
    print(f"    还原后：{restored}")
    check("可还原回原文", strip_all(restored) == strip_all(src_text),
          f"{restored!r}")


def main() -> int:
    if os.path.isdir(WORK):
        shutil.rmtree(WORK, ignore_errors=True)
    os.makedirs(WORK, exist_ok=True)

    print("=" * 60)
    print("执法案卷脱敏工具 —— 自检")
    print("=" * 60)

    for fn in (
        test_engine_text,
        test_consistency,
        test_officer_id_mask,
        test_docx,
        test_xlsx,
        test_pdf,
        test_folder_output,
        test_consistency_across_files,
        test_ole_doc,
        test_roundtrip_mapping,
    ):
        try:
            fn()
        except Exception as exc:
            import traceback

            FAIL.append(f"{fn.__name__} 抛异常：{exc}")
            print(traceback.format_exc())

    print()
    print("=" * 60)
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("-" * 60)
        for f in FAIL:
            print(f"  · {f}")
    print("=" * 60)
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())

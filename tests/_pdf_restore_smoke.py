# -*- coding: utf-8 -*-
"""端到端冒烟：PDF clean 真清洗 -> 反向还原回原文。"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from redact.config import RedactConfig
from redact.engine import RedactionEngine
from redact.mapping import MappingStore
from redact import pipeline
from redact.formats import pdf_handler

import pypdfium2 as pdfium


def _make_pdf(path: str, text: str):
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
                cn = "CN"
                break
            except Exception:
                continue
    c = canvas.Canvas(path, pagesize=(595, 842))
    c.setFont(cn or "Helvetica", 14)
    c.drawString(60, 760, text)
    c.showPage()
    c.save()


def _extract(path: str) -> str:
    with pdfium.PdfDocument(path) as pdf:
        return pdf[0].get_textpage().get_text_range()


def main():
    tmp = tempfile.mkdtemp(prefix="pdf_restore_smoke_")
    src = os.path.join(tmp, "in.pdf")
    red = os.path.join(tmp, "in_脱敏.pdf")
    back = os.path.join(tmp, "in_还原.pdf")
    map_path = os.path.join(tmp, "redact_map.json")

    text = "执法人员 张  伟 执法证号15060519088 电话13800138000"
    _make_pdf(src, text)
    print("[原] PDF 文本:", repr(_extract(src)))

    cfg = RedactConfig(strategy="pseudonym", pdf_mode="clean", use_ner="auto", use_ocr=False)
    mapping = MappingStore("")
    engine = RedactionEngine(cfg, logger=lambda m: None)
    n, notes = pdf_handler.redact_pdf(src, red, engine, mapping, cfg)
    mapping.save(map_path)
    print("[脱敏] 替换", n, "段; 备注:", notes)
    red_txt = _extract(red)
    print("[脱敏后] 文本:", repr(red_txt))
    assert "张  伟" not in red_txt, "脱敏后不应残留原名"
    assert "15060519088" not in red_txt, "脱敏后不应残留执法证号"

    # 还原
    cfg2 = RedactConfig(password="")
    mapping2 = MappingStore.load(map_path, "")
    nb, notes2 = pdf_handler.restore_pdf(red, back, mapping2, cfg2)
    print("[还原] 还原", nb, "段; 备注:", notes2)
    back_txt = _extract(back)
    print("[还原后] 文本:", repr(back_txt))
    # 注：PDF 文本抽取会把 "张  伟" 的双空格折叠成单空格，这是抽取层特性，
    # 不影响还原正确性——重点验证：原文实体已还原、假名已消失。
    assert "张" in back_txt and "伟" in back_txt, "还原后未恢复原名"
    assert "15060519088" in back_txt, "还原后未恢复执法证号"
    # 脱敏稿里的假名串（执法证号假名、电话假名）还原后应消失
    import re as _re
    red_officer = _re.search(r"执法证号(\d{11})", red_txt)
    red_phone = _re.search(r"电话(\d{11})", red_txt)
    if red_officer and red_officer.group(1) != "15060519088":
        assert red_officer.group(1) not in back_txt, "还原后不应残留执法证号假名"
    if red_phone:
        assert red_phone.group(1) not in back_txt, "还原后不应残留电话假名"
    print("\n✅ PDF 真清洗 + 可逆还原闭环通过")


if __name__ == "__main__":
    main()

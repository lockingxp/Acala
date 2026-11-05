# -*- coding: utf-8 -*-
"""跨平台测试夹具：生成含中文的 PDF（r100）。

旧夹具只找 Windows 字体，找不到就 ``cn or "Helvetica"``：Linux 上源 PDF
文本层里的中文从一开始就是 ■，识别层看不到姓名，映射表没有中文条目，
最终 ``test_pdf_restore`` 的「还原后姓名复活」假失败。现在统一走
:mod:`redact.formats.cnfont`；确实没有中文字体时显式抛异常（由调用方
``skip`` 并写明原因），绝不静默造出坏样本。
"""
from __future__ import annotations

from redact.formats import cnfont


def make_pdf(path: str, text: str, size: int = 14,
             pagesize=(595, 842)) -> None:
    """写一张含中文的 PDF；无中文字体时抛 CjkFontUnavailableError。"""
    from reportlab.pdfgen import canvas

    name, reasons = cnfont.register_cn_font("CN_FIXTURE")
    if name is None:
        raise cnfont.CjkFontUnavailableError(
            "测试夹具缺少中文字体，无法生成可信样本；请安装 Noto Sans SC / "
            "文泉驿等 TrueType 中文字体。候选失败原因："
            + "；".join(reasons[:2]))
    c = canvas.Canvas(path, pagesize=pagesize)
    c.setFont(name, size)
    c.drawString(60, 760, text)
    c.showPage()
    c.save()


def reportlab_font_path():
    """给 selftest 等仍在用 TTFont 直接注册的历史夹具返回 glyf 字体路径。"""
    paths = cnfont.font_candidates(reportlab_only=True)
    return paths[0] if paths else None

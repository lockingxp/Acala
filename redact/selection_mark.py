# -*- coding: utf-8 -*-
"""r353：版式划词补标（Z-0045）——PDF 版式渲染 + 拖选矩形取词。

背景
----
r195 搜索轮轴8（竞品 Lawbot/元典已验证的需求缺口）：识别器漏掉的关键词，
用户最顺手的补标方式是在文档**版式**上直接划选，而不是凭记忆手敲进词库。
本模块提供 GUI 划词补标对话框的纯逻辑底座：

* 页面渲染（pypdfium2，离线、零联网）；
* 屏幕/页面坐标双向换算（PDF 原点在左下，渲染图像原点在左上，y 轴翻转）；
* 拖选矩形内文本抽取（textpage get_text_bounded，字符级精度）。

零红线
------
* 完全离线：只用 pypdfium2 + 标准库，零联网、零模型调用。
* 零原文落盘：渲染图与抽词结果只存在于 GUI 内存；写盘动作仅限用户显式
  点「加入词库」后的词库文本文件（词本身即原文片段，落盘位置与现有
  强制脱敏词库一致，由用户全权控制）。

边界
----
* 仅支持 PDF（docx/图片等版式渲染不做）；扫描件无文字层时给出明确提示，
  用户可改走「强制脱敏词库」对话框手工录入。
"""
from __future__ import annotations

import os
from typing import Optional, Tuple

# 渲染缩放：2.0 约等于 192dpi，普通 A4 页宽约 1190px，文字清晰可划。
DEFAULT_SCALE = 2.0

# 坐标四元组：(x0, y0, x1, y1)。widget 坐标原点左上；PDF 坐标原点左下。
Rect = Tuple[float, float, float, float]


def widget_rect_to_pdf(rect: Rect, page_w: float, page_h: float,
                       scale: float = DEFAULT_SCALE) -> Rect:
    """把渲染图像（widget）坐标矩形换算为 PDF 坐标矩形。

    Args:
        rect: widget 矩形 (x0, y0, x1, y1)，原点左上，y 向下。
        page_w / page_h: PDF 页面尺寸（点）。
        scale: 渲染缩放倍数（widget_px = pdf_pt * scale）。

    Returns:
        PDF 坐标矩形 (left, bottom, right, top)，已归一化（left<=right、
        bottom<=top）；y 轴翻转（widget_y = (page_h - pdf_y) * scale）。
    """
    x0, y0, x1, y1 = rect
    px0, px1 = (min(x0, x1) / scale, max(x0, x1) / scale)
    # y 翻转后 widget 的 y0（上方）对应更大的 pdf 值。
    py_top = page_h - min(y0, y1) / scale
    py_bot = page_h - max(y0, y1) / scale
    # 夹到页面内，避免拖出边界时取到页外噪声。
    left = max(0.0, px0)
    right = min(page_w, px1)
    bottom = max(0.0, py_bot)
    top = min(page_h, py_top)
    return (left, bottom, right, top)


def extract_text_in_rect(pdf_path: str, page_index: int, rect_pdf: Rect,
                         max_chars: int = 20000) -> Optional[str]:
    """从 PDF 指定页的矩形区域内抽取文本（字符级精度）。

    Args:
        pdf_path: PDF 文件路径。
        page_index: 0 起页码。
        rect_pdf: PDF 坐标矩形 (left, bottom, right, top)。
        max_chars: 安全上限，超长返回截断（拖整页正常远小于此值）。

    Returns:
        抽到的文本（可能含换行）；页面无文字层（扫描件）返回 None；
        打开失败/页码越界返回 None。
    """
    # r356：并入 pdf_handler 的进程级 PDFium 锁。pdfium 全局状态非线程安全，
    # 与后台 pipeline 的 PDF 渲染并发会触发 0xc000001d（进程直接带走）。
    # 本函数短小、无 OCR 交错，整段持锁即可（同 _SafePdfDocument hold=True）。
    from .formats.pdf_handler import _pdfium_section
    try:
        import pypdfium2 as pdfium
    except ImportError:            # 打包环境必在；源码环境缺依赖时明确降级
        return None
    if not pdf_path or not os.path.isfile(pdf_path):
        return None
    left, bottom, right, top = rect_pdf
    try:
        with _pdfium_section():
            doc = pdfium.PdfDocument(pdf_path)
            try:
                if page_index < 0 or page_index >= len(doc):
                    return None
                page = doc[page_index]
                textpage = page.get_textpage()
                # get_text_bounded：矩形内字符按阅读顺序拼接；四边均可选，
                # 传空则取全页。y 轴为 PDF 坐标（原点左下）。
                text = textpage.get_text_bounded(
                    left=left, bottom=bottom, right=right, top=top) or ""
            finally:
                doc.close()
    except Exception:              # pdfium 解析失败（损坏/加密）→ 明确降级
        return None
    text = text.strip()
    if not text:
        return None
    if len(text) > max_chars:
        text = text[:max_chars]
    return text


def render_page_image(pdf_path: str, page_index: int,
                      scale: float = DEFAULT_SCALE):
    """渲染指定页为 PIL Image（RGB），失败返回 None。

    调用方（GUI）负责 PIL → QImage 转换与显示。
    """
    # r356：同 extract_text_in_rect，整段并入进程级 PDFium 锁。
    from .formats.pdf_handler import _pdfium_section
    try:
        import pypdfium2 as pdfium
    except ImportError:
        return None
    if not pdf_path or not os.path.isfile(pdf_path):
        return None
    try:
        with _pdfium_section():
            doc = pdfium.PdfDocument(pdf_path)
            try:
                if page_index < 0 or page_index >= len(doc):
                    return None
                page = doc[page_index]
                # pypdfium2 5.x render 无 mode 参数；默认位图经 to_pil 后统一
                # 转 RGB，保证 GUI 侧 RGB888 → QImage 的字节布局假设成立。
                bitmap = page.render(scale=scale)
                image = bitmap.to_pil().convert("RGB")
            finally:
                doc.close()
        return image
    except Exception:
        return None


def merge_into_wordlist(existing: str, new_words: list) -> Tuple[str, int]:
    """把划词结果并入词库文本（去重、保序、注释行保留在原位）。

    Args:
        existing: 词库文件现有全文（可能为空串）。
        new_words: 划词抽取的候选词列表（原样字符串）。

    Returns:
        (新词库全文, 实际新增词数)。
    """
    from .wordlist import parse_lines, prepare

    old_words = prepare(parse_lines(existing.splitlines()))
    seen = set(old_words)
    added = 0
    for w in new_words:
        cleaned = prepare(parse_lines([w]))
        if not cleaned:
            continue
        w2 = cleaned[0]
        if w2 in seen:
            continue
        seen.add(w2)
        old_words.append(w2)
        added += 1
    body = "\n".join(old_words) + ("\n" if old_words else "")
    # 保留原文件中的注释行（# 开头）在文件头部，便于用户自定义说明。
    comments = [ln for ln in existing.splitlines()
                if ln.strip().startswith("#")]
    if comments:
        body = "\n".join(comments) + "\n" + body
    return body, added

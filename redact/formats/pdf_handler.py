"""
PDF 脱敏：真清洗（clean，默认）/ 光栅化（raster）/ 覆盖层（overlay，兼容）。

clean —— 真清洗（默认）
    ------------------------------------------------------------------
    1. pypdfium2 抽取页面文本 + **字符级坐标**；
    2. 在文本上跑识别，得到命中片段对应的字符框；
    3. **删除原内容流中所有文本绘制指令**（Tj / TJ / ' / "），
       原文连字形索引一起从底层消失，不再是「盖住」而是「没有」；
    4. 用 reportlab 嵌入系统中文字体，把「未命中的原文 + 命中处的假名/遮罩块」
       按原字符坐标逐段重绘回去 —— 版式基本不变，且可检索、可复制。
    收尾自动复核：重新抽取输出文本层，若仍检出原文片段即在报告里点名报警。

raster —— 光栅化（最彻底）
    整页渲染成位图 -> 命中框涂黑 -> 合成回 PDF。
    像素级、不可逆，矢量信息一并固化成图像，体积较大。

overlay —— 覆盖层（兼容保留）
    只叠加不透明白块，不动内容流。视觉已脱敏，但底层文本仍在，
    可被技术手段提取，仅在你必须保留原始矢量文本层时使用。

许可说明：这里刻意用 pypdfium2(BSD-3) + pypdf(BSD-3) + reportlab(BSD)，
避开 PyMuPDF 的 AGPL-3.0 —— 内部自用无碍，但对外分发 exe 会触发源码公开义务。
"""

from __future__ import annotations

import io
import os
import re
import threading
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from typing import Dict, List, Optional, Sequence, Tuple

from ..textnorm import FoldedText
from ._common import ensure_dest_dir, find_spans_in_text as _find_spans_in_text
from . import CancelledByUser
# r124：OCR 文字版统一到共享模块（脱敏行生成 + 写前残留闸门 + 原子写），
# 扫描页与独立图片不再各写一套。
from .ocr_sidecar import (SidecarEmptyError, SidecarLeakError, redacted_line,
                          write_sidecar)

# r78：reportlab 默认 `rl_config.useA85=1`，对每个图像/内容流再套一层
# ASCII85 编码，而其实现是**纯 Python 的 `_py_asciiBase85Encode`**（逐 4 字节
# 切块 + divmod + chr，O(n) Python 循环）。真实扫描页（1279×1412 / 1957×2160）
# 实测单页 0.78~0.89s，占整轮脱敏的显著份额；关闭后只走标准 FlateDecode
# 二进制流（PDF 1.2 起标准过滤器，pypdf / pypdfium2 均可读回），实测 0.22s/页
# （-72%），且 PDF 体积再小 20%（795KB → 637KB），无识别结果差异。
# 用局部 context manager 切换，函数返回即恢复，不污染同进程内其他 reportlab 使用者。
@contextmanager
def _fast_pdf_stream():
    # RCS_A85=1 可临时强制回到旧的 ASCII85 编码（A/B 性能对照用）。
    if os.getenv("RCS_A85") == "1":
        yield
        return
    try:
        from reportlab import rl_config
    except Exception:
        yield
        return
    old = getattr(rl_config, "useA85", None)
    if old is None:
        yield
        return
    rl_config.useA85 = 0
    try:
        yield
    finally:
        rl_config.useA85 = old

_CJK = re.compile(r"[一-龥]")

# 内容流里的文本绘制指令。删掉它们，原文就从 PDF 底层消失了。
_TEXT_SHOW_OPS = (b"Tj", b"TJ", b"'", b'"')

# 水平缩放的夹取范围：防止异常字符框把文字拉成一条线或压成一团
_HSCALE_MIN = 55.0
_HSCALE_MAX = 145.0

# r111：pdfium（FPDF）多线程并发安全。
# 实证（本机 i3-6100/4 核，真实案卷扫描 PDF）：3 个线程各自 PdfDocument 并发
# 处理时必现 native 崩溃——rc=0x80000003 STATUS_BREAKPOINT 或
# 0xc000001d STATUS_ILLEGAL_INSTRUCTION，进程被直接带走（Python 无法捕获，
# try/except 形同虚设，stdout 缓冲随之丢失）；关掉 OCR 并发仍崩，与 ORT 无关。
# pypdfium2 的 PdfDocument 不是线程安全的，必须把 pdfium 调用在进程级
# 串行化。粗粒度方案（锁住整个 with）虽稳，但会把 PDF 批次打回单核串行
# （5 个扫描 PDF 实测 27 分钟），不可接受——OCR 才是耗时主体而它不走
# pdfium。故取**细粒度**：_SafePdfDocument(hold=False) 只锁「构造/关闭」，
# 每段 pdfium 调用用 _pdfium_section() 短锁包住；OCR（rapidocr）、涂黑
# （PIL）、文本层装配（reportlab/pypdf）全部在锁外——单文件内多页 OCR 与
# 文件间 OCR 都能重叠，并发安全与吞吐兼得。analyze/restore/残留自检等
# 纯 pdfium 小函数用 hold=True 整段持锁（无 OCR 交错，简单即可）。
# RLock 允许同线程嵌套（如 section 内调别的 section）。
_PDF_LOCK = threading.RLock()


@contextmanager
def _pdfium_section():
    """进入一段 pdfium 调用（r111）：期间持进程级锁，离开即释放。"""
    _PDF_LOCK.acquire()
    try:
        yield
    finally:
        _PDF_LOCK.release()


class _SafePdfDocument:
    """线程安全的 PdfDocument 上下文包装（r111）。

    与 `with pdfium.PdfDocument(path)` 用法一致。

    - hold=False（默认，redact_pdf 用）：__enter__ 只锁「构造」、__exit__
      只锁「关闭」，期间**不持锁**——调用方需用 _pdfium_section() 包住
      每个 pdfium 操作片段，OCR 等非 pdfium 工作即可与他文件并行。
    - hold=True（analyze/restore 等）：__enter__ 持锁直到 __exit__，
      整段串行（这些函数短小且无 OCR 交错）。
    """

    def __init__(self, path, *args, hold: bool = False, **kwargs):
        self._path = path
        self._args = args
        self._kwargs = kwargs
        self._hold = hold
        self._doc = None

    def __enter__(self):
        import pypdfium2 as pdfium

        _PDF_LOCK.acquire()
        try:
            self._doc = pdfium.PdfDocument(self._path, *self._args, **self._kwargs)
            if not self._hold:
                _PDF_LOCK.release()
            return self._doc
        except BaseException:
            _PDF_LOCK.release()
            raise

    def __exit__(self, exc_type, exc, tb):
        if self._hold:
            try:
                if self._doc is not None:
                    try:
                        self._doc.close()
                    except Exception:
                        pass
            finally:
                _PDF_LOCK.release()
                self._doc = None
            return False
        with _pdfium_section():
            if self._doc is not None:
                try:
                    self._doc.close()
                except Exception:
                    pass
        self._doc = None
        return False


def _has_text(page_text: str) -> bool:
    """判断页面是否为文字型（有足够的可提取文本）。"""
    if not page_text or not page_text.strip():
        return False
    return len(_CJK.findall(page_text)) >= 3 or len(re.findall(r"\d", page_text)) >= 5


def analyze(path: str) -> List[bool]:
    """返回每页是否为文字型。"""
    flags: List[bool] = []
    with _SafePdfDocument(path, hold=True) as pdf:
        for i in range(len(pdf)):
            page = pdf[i]
            tp = page.get_textpage()
            flags.append(_has_text(tp.get_text_range()))
            tp.close()
            page.close()
    return flags


# ---------------------------------------------------------------- 字符坐标


def _all_char_boxes(textpage, text: str) -> List[Optional[Tuple[float, float, float, float]]]:
    """
    一次性取出整页每个字符的框，返回与 text 等长的列表。
    （逐段取会退化成 O(n^2)，整页一次算完更划算。）

    pdfium 的 FPDFText_GetText 每个字符占一个下标，与 FPDFText_GetCharBox
    的字符下标一一对应，所以这里可以直接用文本下标取框。
    """
    boxes: List[Optional[Tuple[float, float, float, float]]] = [None] * len(text)
    for i in range(len(text)):
        try:
            box = textpage.get_charbox(i)
        except Exception:
            continue
        if box and len(box) == 4:
            boxes[i] = (float(box[0]), float(box[1]),
                        float(box[2]), float(box[3]))
    return boxes


# ---------------------------------------------------------------- 文本层重写


def _serialize_operations(ops: Sequence[Tuple[list, bytes]]) -> bytes:
    """把 (操作数, 操作符) 序列还原成内容流字节。"""
    out = bytearray()
    for operands, op in ops:
        for operand in operands:
            try:
                out += bytes(operand)
            except Exception:
                out += b"null"
            out += b" "
        out += op
        out += b"\n"
    return bytes(out)


def _pypdf_major() -> int:
    """pypdf 主版本号（J-0295：7.x 起 reader 页就地修改范式被移除）。

    解析失败按 0 处理（视为旧版，走 6.x 原路径）。
    """
    try:
        import pypdf
        return int(pypdf.__version__.split(".")[0])
    except Exception:
        return 0


def _replace_page_contents(page, content) -> None:
    """
    pypdf 6/7 双兼容的页面 /Contents 替换（J-0295）。

    pypdf 7.0.0 起 replace_contents() 对未 attach 到 writer 的页面
    （reader 页）直接抛 DeprecationError——产品两处调用（脱敏/还原）
    传的都是 reader 页，异常会被 _strip_text_operations 的宽 except
    吞掉，真清洗静默降级为覆盖遮罩（原文文本指令残留，安全回归）。

    pypdf 6.x 对 reader 页该路径的净效果就是「直接赋值 /Contents」
    （旧内容对象置空在 reader 上静默失败、不生效），故：
      * writer 页 → 仍走 replace_contents 规范路径（两版本都支持）；
      * reader 页 / 未 attach 页 → 直接管 /Contents，与 6.x 净效果
        逐字段一致，7.x 兼容；
      * BytesIO 内容（老版本无 operations setter 的回退路径）先包成
        合法流对象再赋值。
    """
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, NameObject

    ref = getattr(page, "indirect_reference", None)
    if ref is not None and isinstance(getattr(ref, "pdf", None), PdfWriter):
        page.replace_contents(content)
        return
    if isinstance(content, io.BytesIO):
        stream = DecodedStreamObject()
        stream.set_data(content.getvalue())
        content = stream
    page[NameObject("/Contents")] = content
    try:
        page._content_stream_images = None  # 与 6.x replace_contents 对齐
    except Exception:
        pass


def _strip_text_operations(page) -> bool:
    """
    删除页面内容流里的所有文本绘制指令。

    这是「真清洗」的关键一步：不是盖住，而是让 Tj/TJ/'/" 这些把原文
    写进页面的指令彻底不存在。其余矢量图形、线条、底图、印章图片都原样保留。

    返回 True 表示确实删掉了文本指令；False 表示没能删（会在报告里如实标注，
    避免"以为洗干净了其实没洗"）。

    已知边界：嵌在 Form XObject 里的文本不会被删（共享资源，改动风险高）。
    这类残留会由收尾的文本层复核报出来。
    """
    try:
        from pypdf.generic import ContentStream

        contents = page.get_contents()
        if contents is None:
            return False
        cs = ContentStream(contents, page.pdf)
        ops = list(cs.operations)
        kept = [pair for pair in ops if pair[1] not in _TEXT_SHOW_OPS]
        if len(kept) == len(ops):
            return False
        try:
            cs.operations = kept
            _replace_page_contents(page, cs)
        except Exception:
            # 老版本 pypdf 没有 operations setter —— 自己序列化回写
            _replace_page_contents(page, io.BytesIO(_serialize_operations(kept)))
        return True
    except Exception:
        return False


def _segment(text: str, cover: Sequence, boxes: Sequence) -> List[Tuple]:
    """
    把整页文本切成绘制段：(目标框, 要画的文字, 覆盖它的 span 或 None)。

    切分规则：
      · 换行处断开；
      · 覆盖关系（哪个 span 命中）变化时断开；
      · **脱敏段内部不按空白断开** —— 否则 "张  伟" 会被切成两半，
        每半各画一次假名，输出就成了 "李 洋李 洋"；
      · 段尾空白剔除，免得把空格的框算进绘制区。

    每段单独按自己的框做水平缩放，版式跟着原坐标走，不会跑偏。
    """
    runs: List[Tuple] = []
    i, n = 0, len(text)
    while i < n:
        if text[i] == "\n":
            i += 1
            continue
        sp = cover[i]
        j = i + 1
        while j < n and text[j] != "\n" and cover[j] is sp:
            j += 1
        # 剔除段尾空白
        k = j
        while k > i and text[k - 1].isspace():
            k -= 1
        seg = text[i:k]
        union = None
        for p in range(i, k):
            b = boxes[p]
            if b is None:
                continue
            union = b if union is None else (
                min(union[0], b[0]), min(union[1], b[1]),
                max(union[2], b[2]), max(union[3], b[3]))
        if union is not None and seg:
            runs.append((union, seg, sp))
        i = j
    return runs


def _register_cn_font() -> Optional[str]:
    """兼容旧入口：委托 :mod:`cnfont` 做跨平台字体发现。

    r100：旧实现只在 ``WINDIR/Fonts`` 找 6 个 Windows 字体，且把注册失败
    全部 ``except Exception: continue`` 吞掉；Linux 上必然返回 None，调用方
    ``or "Helvetica"`` 后把中文编码成 ``■``，文本层永久损坏。现在失败原因
    会被登记成可见提示，绝不静默。
    """
    from . import cnfont

    name, reasons = cnfont.register_cn_font()
    if name is None:
        detail = "；".join(reasons[:2]) or "本机未安装可识别的中文字体"
        cnfont.add_font_warning(
            "⚠ 未找到可用中文字体（" + detail + "）；"
            "请安装 Noto Sans SC / 文泉驿等 TrueType 中文字体后重试。")
    return name


def _draw_run(c, box: Tuple, text: str, font: str,
              color: Tuple[float, float, float] = (0, 0, 0)) -> None:
    """在给定框内画一段文字：字号按框高定，字宽按框宽做水平缩放。"""
    x0, y0, x1, y1 = box
    h = y1 - y0
    w = x1 - x0
    if h <= 0.6 or w <= 0.2 or not text:
        return
    size = max(3.0, h * 0.86)
    try:
        from reportlab.pdfbase import pdfmetrics

        natural = pdfmetrics.stringWidth(text, font, size)
        hscale = (w / natural * 100.0) if natural > 0.1 else 100.0
        hscale = max(_HSCALE_MIN, min(_HSCALE_MAX, hscale))
    except Exception:
        hscale = 100.0
    try:
        c.setFont(font, size)
        c.setHorizScale(hscale)
    except Exception:
        try:
            c.setFont(font, size)
        except Exception:
            return
    c.setFillColorRGB(*color)
    c.drawString(x0, y0 + h * 0.16, text)


def _layer_needs_cjk(runs: Sequence[Tuple], draw_plain: bool) -> bool:
    """本层是否真的要绘制非 ASCII 字符。

    纯 ASCII 页用 Helvetica 完全安全；只有确实要写中文、而本机又没有
    中文字体时才必须显式失败，避免把「没装字体」放大成整份文件不可用。
    """
    for _box, seg, sp in runs:
        if sp is not None and any(ord(ch) > 127 for ch in (sp.replacement or "")):
            return True
        if draw_plain and any(ord(ch) > 127 for ch in (seg or "")):
            return True
    return False


def _make_text_layer(src_page, runs: Sequence[Tuple], cfg,
                     draw_plain: bool, force_pseudonym: bool = False) -> Optional[io.BytesIO]:
    """
    生成一层「脱敏后的页面文本」。

    draw_plain=True  -> 连未命中的原文一起重绘（clean 模式用：原文本已被删除）
    draw_plain=False -> 只覆盖命中处（overlay 模式用：原文还在底下）

    r100：无中文字体且本层含中文时抛 CjkFontUnavailableError。异常冒泡到
    _dispatch 把该文件标为失败，此时 dst 尚未写盘，不会留下「看似成功、
    正文全是 ■」的假脱敏产物。
    """
    try:
        from reportlab.pdfgen import canvas
    except Exception:
        return None

    width = float(src_page.mediabox.width)
    height = float(src_page.mediabox.height)
    if width <= 0 or height <= 0:
        return None

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(width, height))
    from . import cnfont

    font, reasons = cnfont.register_cn_font()
    if font is None:
        if _layer_needs_cjk(runs, draw_plain):
            raise cnfont.CjkFontUnavailableError(
                "本机没有可用中文字体，无法保真重绘中文文本层；若回退 "
                "Helvetica，中文会被 WinAnsi 编码成 ■ 并永久丢失。"
                "请安装 Noto Sans SC / 文泉驿等 TrueType 中文字体后重试。"
                "候选失败原因：" + "；".join(reasons[:2]))
        # 纯 ASCII 层：Helvetica 安全，不属于「静默丢失中文」。
        font = "Helvetica"

    for box, seg, sp in runs:
        if sp is None:
            if draw_plain:
                _draw_run(c, box, seg, font)
            continue

        x0, y0, x1, y1 = box
        pad = max(0.5, (y1 - y0) * 0.05)
        rx0, ry0 = x0 - pad, y0 - pad
        rw, rh = (x1 - x0) + pad * 2, (y1 - y0) + pad * 2

        if (cfg.strategy_for(sp.type) == "mask") and not force_pseudonym:
            c.setFillColorRGB(0, 0, 0)
            c.rect(rx0, ry0, rw, rh, stroke=0, fill=1)
        else:
            c.setFillColorRGB(1, 1, 1)
            c.rect(rx0, ry0, rw, rh, stroke=0, fill=1)
            _draw_run(c, box, sp.replacement, font)

    c.showPage()
    c.save()
    buf.seek(0)
    return buf


# ---------------------------------------------------------------- 光栅化


def _render_page(fpage, scale: float = 2.0):
    """渲染页面为 PIL 图像。"""
    return fpage.render(scale=scale).to_pil().convert("RGB")


def _paint_boxes(img, runs: Sequence[Tuple], cfg, page_h: float, scale: float) -> int:
    """把命中框在渲染图上涂掉。返回命中数。"""
    from PIL import ImageDraw

    draw = ImageDraw.Draw(img)
    hits = 0
    for box, _seg, sp in runs:
        if sp is None:
            continue
        x0, y0, x1, y1 = box
        # PDF 坐标原点在左下，图像原点在左上
        px0 = x0 * scale
        px1 = x1 * scale
        py0 = (page_h - y1) * scale
        py1 = (page_h - y0) * scale
        pad = max(1.0, (py1 - py0) * 0.06)
        fill = (0, 0, 0) if cfg.strategy_for(sp.type) == "mask" else (255, 255, 255)
        draw.rectangle([px0 - pad, py0 - pad, px1 + pad, py1 + pad], fill=fill)
        hits += 1
        if fill == (255, 255, 255):
            # 白底模式下把假名写回，保持可读
            _draw_pil_text(draw, (px0, py0, px1, py1), sp.replacement)
    return hits


def _draw_pil_text(draw, box, text: str) -> None:
    """在位图框内写回假名文字（没有可用字体就静默留白）。"""
    if not text:
        return
    x0, y0, x1, y1 = box
    h = y1 - y0
    w = x1 - x0
    if h <= 2 or w <= 1:
        return
    try:
        from PIL import ImageFont
    except Exception:
        return
    from . import cnfont

    for path in cnfont.pil_font_paths():
        try:
            size = max(6, int(h * 0.82))
            font = ImageFont.truetype(path, size)
            draw.text((x0, y0 + h * 0.08), text, fill=(0, 0, 0), font=font)
            return
        except (OSError, ValueError):
            continue
    # 原文已被像素覆盖（脱敏完整性不受影响），但假名没写回去 → 可见提示。
    cnfont.add_font_warning(
        "⚠ 光栅化页未找到可用中文字体，假名文字未写回；原文已被像素覆盖，"
        "不影响脱敏完整性，但产物可读性下降。")


def _ocr_available() -> bool:
    """OCR 组件是否可用（供并行页循环提前判定）。"""
    try:
        from . import ocr
    except Exception:
        return False
    try:
        return bool(ocr.available())
    except Exception:
        return False


def _ocr_word_boxes(img, log=None) -> List:
    """并行 OCR 封装：纯 OCR、释放 GIL、只读图像返回框。

    不调用 engine.find，不改写映射表，故可安全多线程并发。
    """
    try:
        from . import ocr
    except Exception:
        return []
    if not ocr.available():
        return []
    try:
        return ocr.word_boxes(img, log)
    except Exception as exc:
        # r79：不再完全静默。0 框会被低质量门控标成「需人工复核」而非误判干净，
        # 但排查时必须能看到真实异常（原实现直接吞掉，只能看到 hits=0）。
        if callable(log):
            log("OCR 推理失败（%s: %s），本页按 0 框处理，需人工复核"
                % (type(exc).__name__, exc))
        return []


def _ocr_low_quality(boxes: List) -> bool:
    """r73：页面 OCR 词级框数是否低到「基本没读出来」的程度。

    基线：真实照片页 47-50 框，合成 PII 页 clean 12 框，重度降质
    合成页 4 框。低于 8 框的页面如果无命中，绝对不能视为「干净」——
    用户会误以为扫描件已脱敏，实际 PII 还在图上。
    """
    from . import ocr

    if not ocr.available():
        return False
    return ocr._is_low_quality_box_count(len(boxes))


def _redact_image_with_boxes(img, boxes, engine, mapping, cfg, log=None,
                              out_lines: Optional[List[str]] = None) -> Tuple[int, str]:
    """给定 OCR 结果，在图上涂黑敏感区（串行，调用 engine.find）。返回 (命中数, 备注)。

    r119：out_lines 非空时，把每行 OCR 文本**应用同一批 spans 后**的脱敏文本
    追加进去（供 ocr_sidecar 写文字版）。spans 复用涂黑已算好的结果，不重复
    engine.find；无命中行原样保留（脱敏稿本来就可以含非敏感正文）。
    r124：行生成改走 ocr_sidecar.redacted_line，与独立图片共用同一套口径。
    """
    from PIL import ImageDraw

    draw = ImageDraw.Draw(img)
    hits = 0
    for box, text, _score in boxes:
        if not text or not text.strip():
            continue
        spans = _find_spans_in_text(text, engine, mapping)
        if out_lines is not None:
            # 文字版：同套 spans 应用到该行字符（等长写回，含原文空白模式）
            out_lines.append(redacted_line(
                text, spans,
                pad_equal_length=(cfg.strategy != "placeholder")))
        if not spans:
            continue
        xs = [p[0] for p in box]
        ys = [p[1] for p in box]
        x0, x1 = min(xs), max(xs)
        y0, y1 = min(ys), max(ys)
        w = x1 - x0
        h = y1 - y0
        n_chars = max(1, len(re.sub(r"[\x00\s]", "", text)))
        for sp in spans:
            rs, re_ = FoldedText(text).to_raw_span(sp.f_start, sp.f_end)
            before = len(re.sub(r"[\x00\s]", "", text[:rs]))
            after = len(re.sub(r"[\x00\s]", "", text[:re_]))
            sx0 = x0 + w * before / n_chars
            sx1 = x0 + w * after / n_chars
            pad = max(1, h * 0.04)
            fill = (0, 0, 0) if cfg.strategy_for(sp.type) == "mask" else (255, 255, 255)
            draw.rectangle([sx0 - pad, y0 - pad, sx1 + pad, y1 + pad], fill=fill)
            hits += 1

    # r92 P1：扫描页同样可选计数提示（只提示，不对印章做额外遮挡）。
    note = ""
    if getattr(cfg, "detect_seals", False):
        try:
            from .seal_detect import detect_red_seals_graded

            graded = detect_red_seals_graded(img)
            high = sum(1 for _, g, _ in graded if g == "高")
            mid = sum(1 for _, g, _ in graded if g == "中")
            note = (f"疑似印章区域：{len(graded)} 处（高疑似 {high} / 中疑似 {mid}；"
                    "仅计数提示，未做印章遮挡，请人工核对）")
        except Exception as exc:  # 可选增强失败不阻断脱敏，显式写进备注
            note = f"印章检测跳过：{type(exc).__name__}: {exc}"

    # r95：扫描 PDF 页同样支持人脸疑似区域提示 / 像素级打码。
    face_mode = getattr(cfg, "face_mode", "off")
    if face_mode in ("report", "mask"):
        try:
            from .face_detect import detect_faces, mask_face_regions

            faces = detect_faces(img)
            face_note = (
                f"疑似人脸区域：{len(faces)} 处（仅疑似，须人工逐页复核）")
            if face_mode == "mask" and faces:
                n = mask_face_regions(img, faces)
                face_note += f"；已像素级涂黑 {n} 处（不可逆）"
            note = f"{note}；{face_note}" if note else face_note
        except (ImportError, OSError, RuntimeError, ValueError) as exc:
            err_note = f"人脸检测跳过：{type(exc).__name__}: {exc}"
            note = f"{note}；{err_note}" if note else err_note
    return hits, note


def _redact_image_inplace(img, engine, mapping, cfg, log=None) -> Tuple[int, str]:
    """对 PIL 图像做 OCR + 敏感区涂黑（串行版，供非并行场景调用）。

    实现上 = 取框(_ocr_word_boxes) + 涂黑(_redact_image_with_boxes)。
    """
    try:
        from . import ocr
    except Exception:
        return 0, "OCR 模块不可用"
    if not getattr(cfg, "use_ocr", True):
        return 0, "未启用 OCR"
    if not ocr.available():
        return 0, "OCR 组件不可用"
    try:
        boxes = ocr.word_boxes(img, log)
    except Exception as exc:
        return 0, f"OCR 失败：{exc}"
    return _redact_image_with_boxes(img, boxes, engine, mapping, cfg, log)


def _image_to_pdf_page(img, src_page):
    """把 PIL 图像做成与源页同尺寸的 PDF 页对象。

    r80（100+ 页扫描件性能）：扫描页光栅化后，默认 reportlab 走
    FlateDecode（无损）把整张 ~1664×2339 的 RGB 直接塞进 PDF 对象——
    真实照片级扫描件单页要 2~4MB，100 页在 writer 里累积 ~300MB，
    8GB 机直接 OOM。这里先在内存里分别压成 JPEG(q85) 与 PNG，取**字节更小者**
    嵌入：照片级扫描件用 JPEG（200~400KB/页，writer 累计降到 ~30MB），
    极个别噪声图 PNG 反而更小则用 PNG，避免体积回退。两种编码 reportlab
    均能正确嵌入（DCTDecode / FlateDecode），输出可读可复制。
    """
    try:
        from reportlab.lib.utils import ImageReader
        from reportlab.pdfgen import canvas
        from pypdf import PdfReader

        width = float(src_page.mediabox.width)
        height = float(src_page.mediabox.height)

        candidates: List[bytes] = []
        try:
            jb = io.BytesIO()
            img.save(jb, format="JPEG", quality=85)
            candidates.append(jb.getvalue())
        except Exception:
            pass
        try:
            pb = io.BytesIO()
            img.save(pb, format="PNG")
            candidates.append(pb.getvalue())
        except Exception:
            pass
        if not candidates:
            return None
        best = min(candidates, key=len)

        buf = io.BytesIO()
        # r78：局部关闭纯 Python ASCII85 编码（详见 _fast_pdf_stream 注释）
        with _fast_pdf_stream():
            c = canvas.Canvas(buf, pagesize=(width, height))
            c.drawImage(ImageReader(io.BytesIO(best)), 0, 0, width=width, height=height)
            c.showPage()
            c.save()
        buf.seek(0)
        return PdfReader(buf).pages[0]
    except Exception:
        return None


# ---------------------------------------------------------------- 收尾复核


def _verify_output(path: str, secrets: Sequence[str]) -> List[str]:
    """
    重新抽取输出 PDF 的文本层，检查原文片段是否真的消失了。

    这是clean 模式的保险栓：PDF 里嵌 XObject 等边角情况可能留下残字，
    与其让人误以为干净了，不如把残留点名报出来交给人工复核。

    返回 None 表示无法复核（重抽取失败）——按 r401「不可判定≠通过」
    口径，调用方必须显式告警而非当作无残留（r936：原 except return []
    会把「查不了」当成「查不到」，保险栓 fail-open）。
    """
    if not secrets:
        return []
    try:
        with _SafePdfDocument(path, hold=True) as pdf:
            text = "\n".join(pdf[i].get_textpage().get_text_range()
                             for i in range(len(pdf)))
    except Exception:
        return None

    flat = re.sub(r"[\x00\s]", "", text)
    leaks = []
    for s in secrets:
        if len(s) < 2:
            continue
        if s in flat:
            leaks.append(s)
    return leaks


# ---------------------------------------------------------------- 主入口


def _scan_memory_profile() -> Dict:
    """r73：按物理内存给出扫描层并发/窗口限制与 DPI上限。

    8GB 机器的常驻物理内存有限：PDF 扫描脱敏时，在途扫描页图像 + OCR
    推理会话（ONNX 约 10~20MB）会快速累积。对内存较小的机器盲目用
    `cpu_count()` 并行，换来的是每页 4-9 秒的 OCR 延迟和内存换页抖动。
    """
    import ctypes

    mem = {"total": 0, "avail": 0, "cpu": os.cpu_count() or 1}
    try:
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong),
                        ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong),
                        ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong),
                        ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong),
                        ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        stat = MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(stat)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat))
        mem["total"] = stat.ullTotalPhys / (2**30)
        mem["avail"] = stat.ullAvailPhys / (2**30)
    except Exception:
        pass
    if mem["total"] == 0:
        mem["total"] = 16
    return mem


def _scan_policy(mem: Dict) -> Dict:
    """按物理内存出扫描页处理策略。"""
    total = mem["total"]
    avail = mem["avail"]
    cpu = max(1, mem["cpu"])
    if total <= 8:
        # 8GB 机器：OCR 推理串行 + 有界预取窗口。
        # 内存安全的关键是有界预取窗口（在途扫描页图 ≤ window，见 redact_pdf），
        # 而非降 DPI——200DPI 下 A4 单页 ≈26MB，window=3 即 ≤78MB；
        # 若再降 180DPI 只会白白损失小字 OCR 召回，故 DPI 保持 200。
        # r79：workers=2 时两路 3200x2400 大图推理会与进程前序占用叠加，
        # 完整回归偶发 ORT 分配失败（异常被吞成 0 框 → 该页 hits=0）；
        # 实测 workers=1 连续 3 轮 162/162。8GB 机器峰值内存优先于并行收益。
        workers = 1
        window = min(3, cpu + 1)
        render_scale = 200 / 72.0
    elif total <= 16:
        workers = min(3, cpu)
        window = min(4, cpu + 1)
        render_scale = 200 / 72.0
    else:
        # 大内存机器：可上 240DPI 提升小字 OCR 召回
        workers = min(5, cpu)
        window = min(6, cpu + 1)
        render_scale = 240 / 72.0
    return {"workers": workers, "window": window, "render_scale": render_scale,
            "total": total, "avail": avail}


# r209/r213：页面级危险注释（PII 载体）剥离集合
_LINK_SUBTYPES = {"/Link", "/FileAttachment"}
_TEXT_ANNOT_SUBTYPES = {"/FreeText", "/Text", "/Stamp", "/Comment"}


def _strip_dangerous_annotations(page) -> bool:
    """r209/r213：移除页面上的危险注释，防 PII 经注释字典 / 内嵌文件泄漏。

    r208 搜索轮核实：全量重写（``PdfWriter()`` 重建 + ``add_page`` 页内容）
    天然剥离文档元数据 / 书签大纲 / 根级嵌入文件，但 ``add_page`` 携带原页
    ``/Annots``，页面注释随页保留。r209 仅剥 ``/Subtype /Link``（URI 含 PII）；
    r212 搜索轮实证：``FreeText/Text/Stamp/Comment``（注释文本层）+ ``FileAttachment``
    （内嵌文件）同样经 ``/Annots`` 残留 PII，且 ``residual_scan`` 仅告警不清洗。
    本函数一并剥离上述子类型——``Link``（URI 含 PII）与 ``FileAttachment``（内嵌
    文件含 PII）一律剥；文本型仅在有 ``/Contents`` 时剥离，避免误删无文本图形标记——
    返回是否发生改动。

    防御口径：这些是独立于文本层的 PII 载体，在任意输出模式（clean/raster/overlay）
    剥离均属正确安全默认；还原流程（restore_pdf）不调用本函数，以保留原始文档结构。
    """
    try:
        from pypdf.generic import ArrayObject, NameObject
        annots = page.get("/Annots")
        if annots is None:
            return False
        kept: list = []
        removed = 0
        for a in annots:
            try:
                obj = a.get_object() if hasattr(a, "get_object") else a
                if getattr(obj, "get", None) is None:
                    kept.append(a)
                    continue
                sub = obj.get("/Subtype")
                if sub in _LINK_SUBTYPES:
                    removed += 1
                    continue
                if sub in _TEXT_ANNOT_SUBTYPES:
                    # 文本型注释仅在有可见文本时剥离（无 /Contents 的纯图形标记保留）
                    c = obj.get("/Contents")
                    if c is not None and str(c).strip():
                        removed += 1
                        continue
            except Exception:
                pass
            kept.append(a)
        if removed == 0:
            return False
        if kept:
            page[NameObject("/Annots")] = ArrayObject(kept)
        else:
            del page[NameObject("/Annots")]
        return True
    except Exception:
        return False


def detect_signature_fields(reader) -> int:
    """J-0004：检测 PDF 中是否含数字签名字段（脱敏改写会使签名失效）。

    签名以 AcroForm 字段 ``/FT /Sig`` 或页面注释 ``/Subtype /Widget`` 且
    ``/FT /Sig`` 存在。只读探测，不改文档；返回签名字段个数（0=无签名）。
    检测失败一律返回 0——这是提示性告警，不能阻断脱敏主流程。
    """
    try:
        n = 0
        root = getattr(reader, "trailer", None)
        if root is not None:
            acro = root.get("/Root")
            if acro is not None and hasattr(acro, "get_object"):
                acro = acro.get_object()
            form = acro.get("/AcroForm") if hasattr(acro, "get") else None
            if form is not None and hasattr(form, "get_object"):
                form = form.get_object()
            fields = form.get("/Fields") if hasattr(form, "get") else None
            if fields is not None:
                for f in fields:
                    try:
                        fo = f.get_object() if hasattr(f, "get_object") else f
                        if getattr(fo, "get", None) and fo.get("/FT") == "/Sig":
                            n += 1
                    except Exception:
                        continue
        if n:
            return n
        # 回退：页面 widget 注释的 /FT /Sig
        for page in reader.pages:
            annots = page.get("/Annots")
            if annots is None:
                continue
            for a in annots:
                try:
                    obj = a.get_object() if hasattr(a, "get_object") else a
                    if getattr(obj, "get", None) and obj.get("/FT") == "/Sig":
                        n += 1
                except Exception:
                    continue
        return n
    except Exception:
        return 0


def redact_pdf(src: str, dst: str, engine, mapping, cfg, log=None,
               page_progress=None, cancel=None) -> tuple:
    """
    PDF 脱敏主入口。返回 (替换总数, 备注列表)。

    Args:
        page_progress: 可选逐页进度回调，签名 (done:int, total:int, note:str)。
            每处理完一页调用一次，便于 GUI 展示「第 X/Y 页」与状态；
            CLI 下可映射为日志。r80 新增。
        cancel: 可选取消回调（r111）。返回 True 时，主循环在**当前页边界**
            抛 CancelledByUser——dst 不写盘（无半成品），_dispatch 将该文件
            标记为「已取消」。粒度=页（扫描页 OCR 单页数秒），既非无脑等完，
            也非强杀线程（Windows 上杀线程会泄漏 pdfium/ORT 资源，不可行）。

    扫描页 OCR 并行策略（r66 引入，r69 针对「超长扫描件」加固，r73 针对
    「8GB 机器的物理内存限制」加固）：
      · 仅并行 `word_boxes`（纯 OCR 推理、释放 GIL、只读图像返回框）；
        涂黑/重绘（调用 engine.find、改写映射表）始终**串行**。
      · **有界预取窗口**：按文档顺序逐页推进，扫描页「渲染 + 提交 OCR」最多超前
        `window` 页；涂黑当前页后立即释放该页图像。
        —— 对比 r66 初版的「两阶段（先全部渲染再统一涂黑）」，本模型把**峰值内存**
        从「全部扫描页图像」（100 页扫描件 ≈ 1.2GB）压到「常数级 ≈ 4 张图」，
        同时 find 调用严格保持**文档顺序**（与串行完全一致 → 输出逐字节可复现）。
      · 超长 PDF（如 100 页扫描案卷）另有逐页进度日志，避免长时间无反馈。
      · 8GB 机器物理内存有限，r73 按物理内存背调自动下调并发度/窗口/DPI。
    """
    from pypdf import PdfReader, PdfWriter

    notes: List[str] = []
    from . import cnfont as _cnfont

    _cnfont.drain_font_warnings()  # 丢弃上一批次残留，避免跨批次串味
    # J-0004：签名 PDF 改写后签名必然失效，须显式告知用户重新签章。
    # 只读探测，检测不到不阻断（扫描件无签名字段）。
    try:
        _sig_n = detect_signature_fields(PdfReader(src))
        if _sig_n:
            msg = (f"原件含 {_sig_n} 个数字签名字段；脱敏改写会使签名失效，"
                   "产物须由签发方重新签章后方可正式使用。")
            notes.append(msg)
            if log:
                log(f"  [提示] {msg}")
    except Exception:
        pass
    ensure_dest_dir(dst)
    total = 0

    mode = (getattr(cfg, "pdf_mode", "clean") or "clean").lower()
    if mode not in ("clean", "raster", "overlay"):
        mode = "clean"

    # r73：内存背调
    profile = _scan_policy(_scan_memory_profile())
    # 用户显式指定 DPI（>0）时覆盖自动选择，否则按物理内存选 200/200/240
    dpi = getattr(cfg, "pdf_dpi", None)
    if dpi is not None:
        dpi = max(72, min(600, int(dpi)))
        scale = dpi / 72.0
    else:
        scale = profile["render_scale"]

    # 并行度：profile 背调，CLI/GUI 可显式覆盖
    workers = profile["workers"]
    if getattr(cfg, "pdf_workers", None) is not None:
        workers = max(1, int(cfg.pdf_workers))

    n_clean = 0
    n_raster = 0
    n_overlay = 0
    # r450：扫描页未脱敏页数（未启用扫描件处理或 OCR 不可用 → 原页保留）。
    # 收尾汇总成固定格式 notes，供 pipeline 跨进程回传计数（只传整数）。
    n_scan_unredacted = 0
    secrets: List[str] = []
    # r119/r125：OCR 文字版 sidecar——仅扫描页 OCR 文本（文字页本身有可复制
    # 文本层）。r125 起 ocr_sidecar 只管扫描型 PDF；独立图片由
    # ocr_sidecar_images 单独控制，两者不联动。
    sidecar_on = bool(getattr(cfg, "ocr_sidecar", False))
    sidecar_pages: List[Tuple[int, List[str]]] = []

    reader = PdfReader(src)
    # J-0295：pypdf 7 起 reader 页就地修改（replace_contents/merge_page）
    # 被移除，须在 writer 附着页上操作（clone_from 预附着，代价是多一次
    # 全文档克隆）；6.x 维持原路径，产物字节级零回归。
    _py7 = _pypdf_major() >= 7
    writer = PdfWriter(clone_from=reader) if _py7 else PdfWriter()

    with _SafePdfDocument(src) as pdf:
        n_pages = len(pdf)
        _src_pages = writer.pages if _py7 else reader.pages
        pages_out = [_src_pages[i] for i in range(n_pages)]

        # ---- 预分类：哪些页是文字页（供预取窗口判断；~0.02s/页，成本可忽略）----
        # r417 提速：预分类已 get_text_range() 抽取全文，主循环文字页还要再
        # 取一遍（文字型大 PDF 等于全量抽取两遍）。这里把文本缓存下来供主
        # 循环复用，扫描页缓存空串（其文本无用且省内存）。
        is_text_pages: List[bool] = []
        page_text_cache: List[str] = []
        with _pdfium_section():
            for _i in range(n_pages):
                _fp = pdf[_i]
                _tp = _fp.get_textpage()
                _text = _tp.get_text_range()
                is_text = _has_text(_text)
                is_text_pages.append(is_text)
                page_text_cache.append(_text if is_text else "")
                _tp.close()
                _fp.close()
        scan_indices = [i for i in range(n_pages) if not is_text_pages[i]]

        # r448：PDF 扫描页用独立字段 skip_scan_pages（CLI --process-pdf 只
        # 打开本字段与 skip_pdf，不连带纳入独立图片）；GUI「处理扫描件」
        # 开关同时映射本字段与 skip_images。关闭时扫描页不走 OCR、原样
        # 保留并显式告警。文字页始终处理，不受此开关影响。
        _scans_enabled = not getattr(cfg, "skip_scan_pages", True)
        # OCR 组件可用时再起池；否则扫描页整页原样保留并记备注
        ocr_ok = _scans_enabled and getattr(cfg, "use_ocr", True) and _ocr_available()
        if ocr_ok:
            # 主线程预热 OCR 引擎：_ENGINE 是模块级单例，若并行线程首次调用时
            # 各自重复初始化（竞态）会把并行收益完全抵消（实测串行 23s → 并行仍 ~23s）。
            # 且仅 RapidOCR() 构造还不够——**真正的 ORT 推理会话在首次 predict 才创建
            # （约 10s，单会话、不可并行）**；必须在主线程用一次真实 word_boxes 把它
            # 付清，后续并行任务才能直接复用、推理在多线程间真正重叠（多页 PDF 受益明显）。
            try:
                from . import ocr as _ocr_mod
                _ocr_mod.get_engine(log)
                try:
                    from PIL import Image
                    _ocr_mod.word_boxes(
                        Image.new("RGB", (64, 64), (255, 255, 255)), None)
                except Exception:
                    pass
            except Exception:
                pass
        # r73：内存背调——8GB 机器物理内存有限，不能硬套 cpu_count
        # （workers/window 在上文 profile 中已算好，config 显式覆盖在上方完成）
        ocr_pool = ThreadPoolExecutor(max_workers=workers) if ocr_ok else None

        # ---- 有界预取窗口（r69）：在途扫描页图像 ≤ window，内存有界 ----
        # inflight 按页序存放 (page_index, img, future)；队首永远是「下一个待涂黑的扫描页」。
        window = profile["window"]
        inflight = deque()
        _sp = 0  # scan_indices 中下一个待提交的位置

        def _fill_window() -> None:
            nonlocal _sp
            if ocr_pool is None:
                return
            while len(inflight) < window and _sp < len(scan_indices):
                if cancel is not None and cancel():
                    raise CancelledByUser("用户取消")
                _i = scan_indices[_sp]
                _sp += 1
                with _pdfium_section():
                    _fp = pdf[_i]
                    _img = _render_page(_fp, scale=scale)
                    _fp.close()
                inflight.append((_i, _img, ocr_pool.submit(_ocr_word_boxes, _img, log)))

        try:
            for page_index in range(n_pages):
                if cancel is not None and cancel():
                    raise CancelledByUser("用户取消")
                src_page = (writer if _py7 else reader).pages[page_index]
                with _pdfium_section():
                    fpage = pdf[page_index]
                page_note = "处理中"

                if is_text_pages[page_index]:
                    # ---- 文字页：串行查 span + 装配（调用 engine.find）----
                    # r417：文本在预分类阶段已抽取并缓存，直接复用，避免
                    # 文字型大 PDF 全文抽取两遍。textpage 仍需获取——字符框
                    # boxes（_all_char_boxes）与末尾 close 依赖它。
                    page_text = page_text_cache[page_index]
                    with _pdfium_section():
                        tp = fpage.get_textpage()
                    folded = FoldedText(page_text)
                    spans = _find_spans_in_text(page_text, engine, mapping)
                    cover: List = [None] * len(page_text)
                    for sp in spans:
                        rs, re_ = folded.to_raw_span(sp.f_start, sp.f_end)
                        for i in range(rs, min(re_, len(page_text))):
                            cover[i] = sp
                        secrets.append(sp.plain)
                    total += len(spans)
                    with _pdfium_section():
                        boxes = _all_char_boxes(tp, page_text)
                    runs = _segment(page_text, cover, boxes)

                    if mode == "raster":
                        with _pdfium_section():
                            img = _render_page(fpage, scale=scale)
                            _ph = float(fpage.get_height())
                        _paint_boxes(img, runs, cfg, _ph, scale)
                        pg = _image_to_pdf_page(img, src_page)
                        if pg is not None:
                            if _py7:
                                # 7.x：新页插入原位并移除克隆原页（保持页序）；
                                # 后续注解剥离须作用于 writer 内的克隆
                                writer.insert_page(pg, page_index)
                                writer.remove_page(page_index + 1)
                                pg = writer.pages[page_index]
                            src_page = pg
                            n_raster += 1
                            page_note = "文字页 光栅化脱敏"
                        else:
                            n_overlay += 1
                            page_note = "文字页 光栅化失败，原样保留"
                            notes.append(f"第 {page_index + 1} 页光栅化失败，"
                                         f"已原样保留，需人工确认")
                    elif mode == "overlay":
                        layer = _make_text_layer(src_page, runs, cfg, draw_plain=False)
                        if layer:
                            src_page.merge_page(PdfReader(layer).pages[0])
                        else:
                            # r416：layer 生成失败（reportlab 缺失/畸形页面）时
                            # 原文本未遮盖，必须告警——不能静默当成功。
                            notes.append(
                                f"第 {page_index + 1} 页遮罩层生成失败，"
                                f"原文本未覆盖，需人工确认")
                        n_overlay += 1
                        page_note = "文字页 覆盖层遮罩"
                    else:
                        # 真清洗：先删原文本指令，再重绘脱敏后的文本
                        if _strip_text_operations(src_page):
                            layer = _make_text_layer(src_page, runs, cfg, draw_plain=True)
                            if layer:
                                src_page.merge_page(PdfReader(layer).pages[0])
                            else:
                                # r416：原文已删但新文本未画上——页面内容缺失，
                                # fail-closed 告警（不冒充成功）。
                                notes.append(
                                    f"第 {page_index + 1} 页重绘层生成失败，"
                                    f"该页内容缺失，需人工确认")
                            n_clean += 1
                            page_note = "文字页 真清洗（删原文本并重绘）"
                        else:
                            layer = _make_text_layer(src_page, runs, cfg, draw_plain=False)
                            if layer:
                                src_page.merge_page(PdfReader(layer).pages[0])
                            n_overlay += 1
                            page_note = "文字页 退回覆盖层（原文本仍在）"
                            notes.append(
                                f"第 {page_index + 1} 页无法删除原文本绘制指令，"
                                f"已退回覆盖层遮罩——该页底层文本仍在，需人工确认")
                    pages_out[page_index] = src_page
                    with _pdfium_section():
                        tp.close()
                else:
                    # ---- 扫描页：预取窗口保证 OCR 已在并行；本轮涂黑后立即释放图像 ----
                    if ocr_pool is None:
                        page_note = "扫描页 跳过（未启用扫描件处理或 OCR 不可用）"
                        n_scan_unredacted += 1
                        notes.append(
                            f"⚠ 第 {page_index + 1} 页：未启用扫描件处理或"
                            f" OCR 未启用/不可用，原扫描页含未脱敏敏感信息"
                            f"已保留，禁止外发，需人工确认")
                    else:
                        _fill_window()
                        if inflight:
                            _idx, img, _fut = inflight.popleft()
                            boxes = _fut.result()
                        else:  # 防御性兜底（正常不会走到）
                            with _pdfium_section():
                                img = _render_page(fpage, scale=scale)
                            boxes = _ocr_word_boxes(img, log)
                        # r119：ocr_sidecar——收集本页 OCR 文本（脱敏后）
                        page_lines: List[str] = [] if sidecar_on else None  # type: ignore[assignment]
                        n, note = _redact_image_with_boxes(
                            img, boxes, engine, mapping, cfg, log,
                            out_lines=page_lines)
                        if page_lines:
                            sidecar_pages.append((page_index + 1, page_lines))
                        total += n
                        # r73：低质量 OCR 门控——页面框数极少但无命中，说明图
                        # 可能被 OCR 漏读（糊扫/反白/暗底），不可当作干净页。
                        if n == 0 and _ocr_low_quality(boxes):
                            note = ("⚠ 低质量 OCR 页面，未发现检查到敏感信息，"
                                    "可能漏读，需人工复核")
                        if log:
                            log(f"PDF 第 {page_index + 1}/{n_pages} 页"
                                f"（扫描件）已涂黑 {n} 处")
                        if n:
                            pg = _image_to_pdf_page(img, src_page)
                            if pg is None:
                                # r417：光栅化失败绝不保留含 PII 像素的原页。
                                # 构造同尺寸全黑图再转一次——纯色 JPEG/PNG 编码
                                # 极小、几乎不会二次失败（reportlab 已在此路径
                                # 可用）。黑图无明文，符合 fail-closed。
                                try:
                                    from PIL import Image as _PILImage
                                    black = _PILImage.new(
                                        "RGB", img.size, (0, 0, 0))
                                    pg = _image_to_pdf_page(black, src_page)
                                except Exception:
                                    pg = None
                            if pg is not None:
                                if _py7:
                                    # 7.x：新页插入原位并移除克隆原页；
                                    # 后续注解剥离须作用于 writer 内的克隆
                                    writer.insert_page(pg, page_index)
                                    writer.remove_page(page_index + 1)
                                    pg = writer.pages[page_index]
                                pages_out[page_index] = pg
                                n_raster += 1
                                if note:
                                    notes.append(f"第 {page_index + 1} 页：{note}")
                            else:
                                # 连黑图都转不出（reportlab 彻底不可用等），
                                # 只能保留原页——必须最高级别告警，明确告知
                                # 该页含未脱敏原文、禁止外发。
                                notes.append(
                                    f"⚠ 第 {page_index + 1} 页光栅化彻底失败，"
                                    f"原扫描页含未脱敏敏感信息已保留，"
                                    f"禁止外发，需人工处理")
                        else:
                            # r73：0 命中且低质量 -> 留 ⚠ 备注，别让低质量扫描件静默漏脱
                            if note:
                                notes.append(f"第 {page_index + 1} 页：{note}")
                            else:
                                notes.append(f"第 {page_index + 1} 页无可提取文本"
                                             f"，未启用扫描件处理，需人工确认")
                        page_note = f"扫描件 第 {page_index + 1} 页 涂黑 {n} 处"
                        del img  # 立即释放该页图像（内存有界的关键）

                # r80：逐页进度回调——每处理完一页（无论文字/扫描）调用一次，
                # 便于 GUI 展示「第 X/Y 页」与状态，CLI 映射为日志行。
                # 用 try 包裹，回调异常绝不影响主流程。
                if page_progress and callable(page_progress):
                    try:
                        page_progress(page_index + 1, n_pages, page_note)
                    except Exception:
                        pass

                with _pdfium_section():
                    fpage.close()
        finally:
            if ocr_pool is not None:
                ocr_pool.shutdown(wait=True)

        for pg in pages_out:
            if pg is not None:
                _strip_dangerous_annotations(pg)  # r209/r213：剥离危险注释防 PII 泄漏
                if not _py7:
                    writer.add_page(pg)  # 7.x 页已随 clone_from 附着，勿重复

    with open(dst, "wb") as fh:
        writer.write(fh)

    # ---- 收尾复核：原文是否真的没了 ----
    if mode == "clean" and secrets:
        leaks = _verify_output(dst, secrets)
        if leaks is None:
            # r936：抽取失败=不可判定≠通过（r401 口径），fail-closed 告警
            notes.append(
                "⚠ 复核无法执行：输出 PDF 重新抽取失败，无法确认原文是否"
                "清除，本文件需人工复核。")
        elif leaks:
            uniq = sorted(set(leaks))
            shown = "、".join(uniq[:10])
            more = "" if len(uniq) <= 10 else f" 等 {len(uniq)} 处"
            notes.append(
                f"⚠ 复核未通过：输出文本层仍检出 {len(uniq)} 处原文片段（{shown}{more}）。"
                f"常见于文字嵌在表单域/XObject 中，本页需人工复核，"
                f"或改用 --pdf-mode raster 强制光栅化。")
        else:
            notes.append("已复核：输出文本层中未检出原文片段。")

    if n_clean:
        notes.append(
            f"{n_clean} 页已删除原始文本绘制指令并重绘脱敏文本（真清洗，"
            f"矢量图形与版式保留）。")
    if n_raster:
        notes.append(f"{n_raster} 页为像素级光栅化脱敏（不可逆）。")
    if n_overlay:
        notes.append(f"{n_overlay} 页仅做覆盖层遮罩，底层文本仍在，需人工确认。")
    # r450：未脱敏扫描页汇总（供 pipeline 计数并跨进程回传给批次报告）
    if n_scan_unredacted:
        notes.append(
            f"⚠ 扫描页未脱敏 {n_scan_unredacted} 页"
            f"（原页含未脱敏敏感信息已保留，禁止外发，需人工处理）")

    # r119/r124：OCR 文字版 sidecar（扫描页）。共享模块负责写前残留闸门
    # 与原子写；任何拒绝/失败都只写报告备注，绝不阻断主链路、绝不静默。
    if sidecar_on and sidecar_pages:
        try:
            sc_path, sc_check = write_sidecar(
                dst, sidecar_pages, mapping, paged=True)
            n_pages_txt = len(sidecar_pages)
            extra = (f"；低置信疑似 {sc_check.suspect_hits} 处（仅计数）"
                     if sc_check.suspect_hits else "")
            notes.append(
                f"已输出 OCR 文字版（{sc_path}，{n_pages_txt} 个扫描页，"
                f"文本已脱敏{extra}）。注：文字页本身含可复制文本层，未重复导出。")
        except SidecarLeakError as exc:
            # fail-closed：宁可不给可检索文本，也不另存一份含原文的明文
            notes.append(f"OCR 文字版已阻止输出（{exc}）")
        except SidecarEmptyError as exc:
            notes.append(f"OCR 文字版未产出（{exc}）")
        except OSError as exc:
            notes.append(f"OCR 文字版输出失败：{type(exc).__name__}: {exc}")

    notes.extend(_cnfont.drain_font_warnings())
    return total, notes


# ---------------------------------------------------------------- 可逆还原
#
# 设计要点（与 redact_pdf 镜像）：
#   * 脱敏稿（clean + 假名替换模式）的文本层里只有「假名/遮罩」，**没有原文**，
#     因此对外分发是安全的「真清洗」；
#   * 只有持有映射表（redact_map.json + 口令）的人能在本机把假名还原回原文；
#   * 等长遮罩(mask) 模式原文已被涂黑删除，无法还原——这是预期的安全行为；
#   * 光栅化(raster) 页为像素图，同样不可还原。
# 还原做法：定位假名串 -> 删该页文本绘制指令 -> 按原坐标把原文重绘回去。


class _RestoreSpan:
    """还原用的伪 span：把要画的文字携带在 replacement 上，强制走白底重绘分支。"""

    __slots__ = ("replacement", "type", "plain")

    def __init__(self, text: str):
        self.replacement = text
        self.type = "PERSON"
        self.plain = text


def _find_restore_spans(page_text: str, reverse) -> List[Tuple[int, int, str]]:
    """
    在页文本里定位「假名替换串」，返回 [(start, end, 原文)]。
    reverse: [(pseudonym, etype, normalized_original)]
    用宽松空白模式匹配假名（兼容脱敏时保留的空格），
    再用原空白模式重建原文（"李  洋" -> "张  伟"）。
    """
    from ..rules import build_loose_pattern
    from ..textnorm import rebuild_with_blank_pattern

    found = []
    for value, _etype, normalized_original in reverse:
        if not value:
            continue
        pat = build_loose_pattern(value)
        for m in pat.finditer(page_text):
            matched = m.group(0)
            original = rebuild_with_blank_pattern(matched, normalized_original)
            found.append((m.start(), m.end(), original))
    if not found:
        return []
    # 长串优先；重叠处只保留最先命中的，避免重复还原
    found.sort(key=lambda x: -(x[1] - x[0]))
    keep: List[Tuple[int, int, str]] = []
    occupied = [False] * len(page_text)
    for s, e, orig in found:
        if any(occupied[i] for i in range(s, e)):
            continue
        keep.append((s, e, orig))
        for i in range(s, e):
            occupied[i] = True
    keep.sort(key=lambda x: x[0])
    return keep


def restore_pdf(src: str, dst: str, mapping, cfg=None, log=None) -> Tuple[int, List[str]]:
    """
    PDF 可逆还原（镜像 redact_pdf 的 clean 路径）。

    仅对 **假名替换(pseudonym)** 模式有效；**等长遮罩(mask)** 模式原文已被
    涂黑删除、不可恢复。返回 (还原段数, 备注列表)。
    """
    from pypdf import PdfReader, PdfWriter

    notes: List[str] = []
    from . import cnfont as _cnfont

    _cnfont.drain_font_warnings()
    ensure_dest_dir(dst)

    # 反向表：假名 -> (实体类型, 归一化原文)
    reverse = [(v, k[0], k[1]) for k, v in mapping.entries.items() if v]
    reverse.sort(key=lambda x: -len(x[0]))

    reader = PdfReader(src)
    # J-0295：同 redact_pdf——7.x 用 clone_from 预附着页，6.x 原路径
    _py7 = _pypdf_major() >= 7
    writer = PdfWriter(clone_from=reader) if _py7 else PdfWriter()
    total = 0
    n_restored = 0

    with _SafePdfDocument(src, hold=True) as pdf:
        for page_index in range(len(pdf)):
            src_page = (writer if _py7 else reader).pages[page_index]
            fpage = pdf[page_index]
            tp = fpage.get_textpage()
            page_text = tp.get_text_range()
            spans = _find_restore_spans(page_text, reverse)

            if not spans:
                if not _py7:
                    writer.add_page(src_page)  # 7.x 页已随 clone_from 附着
                fpage.close()
                tp.close()
                continue

            # 覆盖数组：被还原段填一个携带原文的伪 span，其余为 None
            cover = [None] * len(page_text)
            occupied = [False] * len(page_text)
            for (s, e, orig) in spans:
                if any(occupied[i] for i in range(s, e)):
                    continue
                span_obj = _RestoreSpan(orig)
                for i in range(s, e):
                    occupied[i] = True
                    cover[i] = span_obj

            boxes = _all_char_boxes(tp, page_text)
            runs = _segment(page_text, cover, boxes)
            fpage.close()
            tp.close()

            if _strip_text_operations(src_page):
                layer = _make_text_layer(
                    src_page, runs, cfg or _default_cfg(),
                    draw_plain=True, force_pseudonym=True)
                if layer:
                    src_page.merge_page(PdfReader(layer).pages[0])
                n_restored += 1
                total += len(spans)
            else:
                notes.append(
                    f"第 {page_index + 1} 页无法删除文本绘制指令，已跳过还原"
                    f"（可能不是本工具生成的 PDF，或页面结构特殊）")

            if not _py7:
                writer.add_page(src_page)  # 7.x 页已随 clone_from 附着

    with open(dst, "wb") as fh:
        writer.write(fh)

    if n_restored:
        notes.append(
            f"{n_restored} 页已还原（仅假名替换模式可还原；"
            f"遮罩/光栅化模式原文已删除不可恢复）。")
    else:
        notes.append(
            "未在文本层找到可还原的假名（可能为遮罩/光栅化页，或他工具生成的 PDF）。")
    notes.extend(_cnfont.drain_font_warnings())
    return total, notes


def _default_cfg():
    """还原时若未传入 cfg，给一个最小默认配置（仅供 _make_text_layer 取字号）。"""
    from ..config import RedactConfig

    return RedactConfig()

"""
图片脱敏：OCR -> 词级定位 -> 命中即涂黑（像素级，不可逆）。

用于扫描件、现场照片、截图（含聊天记录/资金流水截图）。
依赖 Pillow + 可选 OCR 组件；没有 OCR 时不会瞎改图，只在报告里标注需人工处理。

r170：把核心逻辑抽成 ``_redact_image_obj``（内存内 PIL Image -> 脱敏后 PIL Image），
供独立图片文件、docx 内嵌图片、ole 内嵌图片复用；``redact_image`` 退化为
「文件 -> 调用核心 -> 落盘 + OCR 文字版」的薄封装。
"""

from __future__ import annotations

import io
import re
from ._common import ensure_dest_dir
from typing import Callable, List, Optional, Tuple

from ..config import RedactConfig
from ..textnorm import FoldedText

# r277：保存前必须显式剥掉的元数据通道。
# PIL 的 save 不会主动写 exif，所以「图片产物无 EXIF 残留」在当前版本是
# 偶然安全——它不是 API 保证，PIL 行为变化或将来改用 copy 式保存就会静默
# 回归。而 JPEG 的 APP2 / PNG 的 iCCP 段是**确实会**从 im.info 里取
# icc_profile 写入的，XMP、Photoshop 资源块、PNG 注释通道同理。故统一在此
# 显式清空，把「依赖默认行为」改成「主动剥离」。
_STRIP_META_KEYS = (
    "exif", "icc_profile", "xmp", "XML:com.adobe.xmp",
    "photoshop", "comment", "iptc", "adobe",
)


def _strip_metadata(im) -> None:
    """保存前就地清空图像对象上的全部已知元数据通道。

    只动 ``im.info`` 这一个字典：GIF 的 loop/duration、TIFF 的压缩参数等
    保存参数都由调用方显式传入，不依赖 info，故清空不影响格式正确性。
    """
    info = getattr(im, "info", None)
    if isinstance(info, dict):
        for key in _STRIP_META_KEYS:
            info.pop(key, None)



def _find_spans(text: str, engine, mapping) -> List:
    folded = FoldedText(text)
    return engine.find(folded, mapping)


def fail_closed_image_bytes(original: bytes, fmt_hint: str,
                            log: Optional[Callable[[str], None]] = None,
                            *, name: str = "") -> bytes:
    """r357：内嵌图片脱敏失败时的 fail-closed 兜底——返回同格式纯黑图字节。

    为什么不能原样写回：docx/pptx/xlsx/odf/ofd 的嵌入图片若脱敏抛异常被吞，
    原始图片字节会直接进产物，等于把含原文的照片原封不动交给接收方，破
    「零明文落盘」红线。这里统一产出无信息的黑图：包结构、部件名、图片格式
    全部保持不变（不破坏文档引用与版式），但像素内容全黑，绝无原文残留。

    策略：优先按原图尺寸建黑图，尽量维持页面观感；任何一步失败都退到 1x1
    黑图（仍比原图安全）。调用方拿到的永远是黑图或抛异常，绝不可能是原图。

    Args:
        original: 原始图片字节（仅用于尽力推断尺寸，不写回）。
        fmt_hint: PIL 格式名，如 PNG / JPEG / GIF。
        log: 可选日志回调（记录兜底动作，便于人工复核）。
        name: 部件名，仅用于日志。

    Returns:
        同格式的纯黑图字节。

    Raises:
        OSError: 连 1x1 黑图都无法生成（极端环境），调用方应让整文件隔离。
    """
    from PIL import Image as _Image

    fmt = (fmt_hint or "PNG").upper()
    if fmt == "JPG":
        fmt = "JPEG"
    # 先尝试保留原尺寸：重开原图只为读 size，不复用任何像素数据。
    size = (1, 1)
    try:
        with _Image.open(io.BytesIO(original)) as probe:
            size = probe.size or (1, 1)
    except Exception:
        pass
    # JPEG 不支持 RGBA/P；统一用 RGB 或 L，兼容所有常见嵌入格式。
    mode = "L" if fmt in ("JPEG", "JPG") else "RGB"
    black = _Image.new(mode, size, 0)
    _strip_metadata(black)
    try:
        buf = io.BytesIO()
        save_kwargs = {"quality": 95} if fmt == "JPEG" else {}
        black.save(buf, format=fmt, **save_kwargs)
        out = buf.getvalue()
    except Exception:
        # 原格式保存失败（如 GIF 尺寸/模式限制）→ 退 PNG 黑图，仍无明文。
        buf = io.BytesIO()
        black.convert("RGB").save(buf, format="PNG")
        out = buf.getvalue()
    if log:
        log(f"图片脱敏失败已兜底涂黑：{name or 'embedded'}（脱敏异常，产物为纯黑图，需人工复核）")
    return out


def _ocr_low_quality(boxes: List) -> bool:
    """r73：图片 OCR 词级框数是否低到「基本没读出来」的程度。"""
    from . import ocr

    if not ocr.available():
        return False
    return ocr._is_low_quality_box_count(len(boxes))


def _redact_image_obj(
    img,
    engine,
    mapping,
    cfg: RedactConfig,
    log: Optional[Callable[[str], None]] = None,
    *,
    sidecar: bool = False,
    embedded: bool = False,
    fail_closed_on_no_ocr: bool = False,
) -> Tuple[Optional[object], int, List[str], Optional[List[str]]]:
    """内存中脱敏一张图片，返回 (img_or_None, hits, notes, sidecar_lines)。

    - ``img_or_None`` 为 None 表示无需改动（调用方保留原字节，避免无谓重编码）。
    - ``sidecar_lines`` 仅在 ``sidecar=True`` 时收集脱敏后的行文本，供独立图片
      的 OCR 文字版使用；embedded 场景恒为 None。
    - ``embedded=True``（docx/ole 内嵌图片）时，抑制「未启用/未安装 OCR」这类
      只对独立图片有意义的提示，仅保留错误/低质量类备注——避免同一文档里
      几十张图重复刷屏，文档级文本脱敏已统一说明 OCR 可用性。
    - ``fail_closed_on_no_ocr=True``（r446，文档内嵌图片）：OCR 关闭/不可用/
      失败时**强制在日志与 notes 中告警**，杜绝静默放行。r441 用户口径
      「skip_images 只管独立图片文件，文档内嵌图片默认全部脱敏」——默认
      配置 use_ocr=True 时确实全脱敏；用户主动关 OCR 是明确的效率选择，
      此时内嵌图片原样保留但必须显式告警（不可静默 fail-open），由用户
      自行担责。独立图片路径与多页 TIFF/GIF 保持默认 False。
    """
    from PIL import ImageDraw

    notes: List[str] = []
    sidecar_lines: Optional[List[str]] = [] if sidecar else None
    changed = False

    def _no_ocr(reason: str):
        """OCR 不可用时的统一返回：文档内嵌图片必须显式告警，杜绝静默放行。"""
        if fail_closed_on_no_ocr:
            warning = (f"⚠ 内嵌图片未脱敏：{reason}；图片原样写入产物，"
                       "如含证件/人脸信息禁止外发，请开启 OCR 重跑")
            notes.append(warning)
            if log:
                log(warning)
        elif not embedded:
            notes.append(reason)
        return (img if changed else None), (1 if changed else 0), notes, sidecar_lines

    # r92 P1：可选「疑似印章区域」计数。只写备注，不改动图像、不做人脸检测。
    if getattr(cfg, "detect_seals", False):
        try:
            from .seal_detect import detect_red_seals_graded

            graded = detect_red_seals_graded(img)
            high = sum(1 for _, g, _ in graded if g == "高")
            mid = sum(1 for _, g, _ in graded if g == "中")
            notes.append(
                f"疑似印章区域：{len(graded)} 处（高疑似 {high} / 中疑似 {mid}；"
                "仅计数提示，未做印章遮挡，请人工核对）")
        except Exception as exc:  # 可选增强失败不阻断脱敏，显式写进备注
            notes.append(f"印章检测跳过：{type(exc).__name__}: {exc}")

    # r95：可选人脸疑似区域处理。
    face_mode = getattr(cfg, "face_mode", "off")
    if face_mode in ("report", "mask"):
        try:
            from .face_detect import detect_faces, mask_face_regions

            faces = detect_faces(img)
            notes.append(
                f"疑似人脸区域：{len(faces)} 处（仅疑似，须人工逐页复核）")
            if face_mode == "mask" and faces:
                mask_face_regions(img, faces)
                changed = True
                notes.append(
                    f"疑似人脸区域已像素级涂黑 {len(faces)} 处（不可逆，可能覆盖相邻正文）")
        except (ImportError, OSError, RuntimeError, ValueError) as exc:
            notes.append(f"人脸检测跳过：{type(exc).__name__}: {exc}")

    if not cfg.use_ocr:
        return _no_ocr("未启用 OCR")

    try:
        from . import ocr
    except Exception as exc:
        return _no_ocr(f"OCR 模块不可用：{exc}")

    if not ocr.available():
        return _no_ocr("未安装 OCR 组件（rapidocr-onnxruntime）")

    try:
        boxes = ocr.word_boxes(img, log)
    except Exception as exc:
        return _no_ocr(f"OCR 失败：{exc}")

    if sidecar_lines is not None:
        # 与扫描型 PDF 共用 ocr_sidecar.py：逐词框的 spans 是涂黑已算过的，
        # 这里只复用，不重复 engine.find / OCR。
        # 注意：函数内 import 只绑定在本函数局部作用域，外层 redact_image
        # 的 write_sidecar / SidecarLeakError 需各自导入（见下方 r171 修复）。
        from .ocr_sidecar import redacted_line

    draw = ImageDraw.Draw(img)
    hits = 0
    for box, raw_text, _score in boxes:
        if not raw_text or not raw_text.strip():
            continue
        # r57：OCR 字符级容错（易混字母↔数字，仅紧邻数字时替换）。
        text = ocr.normalize_ocr_text(raw_text)
        spans = _find_spans(text, engine, mapping)
        if sidecar_lines is not None:
            sidecar_lines.append(redacted_line(text, spans))
        if not spans:
            continue
        xs = [p[0] for p in box]
        ys = [p[1] for p in box]
        x0, x1 = min(xs), max(xs)
        y0, y1 = min(ys), max(ys)
        w = max(1.0, x1 - x0)
        h = max(1.0, y1 - y0)
        n_chars = max(1, len(re.sub(r"[\x00\s]", "", text)))
        for sp in spans:
            rs, re_ = FoldedText(text).to_raw_span(sp.f_start, sp.f_end)
            before = len(re.sub(r"[\x00\s]", "", text[:rs]))
            after = len(re.sub(r"[\x00\s]", "", text[:re_]))
            sx0 = x0 + w * before / n_chars
            sx1 = x0 + w * after / n_chars
            pad = h * 0.05
            draw.rectangle([sx0 - pad, y0 - pad, sx1 + pad, y1 + pad], fill=(0, 0, 0))
            hits += 1

    if hits > 0:
        changed = True

    if hits == 0:
        if _ocr_low_quality(boxes):
            notes.append(
                "⚠ 低质量 OCR 页面，未发现敏感信息，可能漏读，需人工复核")
        elif not embedded:
            notes.append("OCR 未发现敏感信息，图片原样复制，建议人工复核")
    else:
        notes.append("图片命中区域已做像素级涂黑，不可还原")

    return (img if changed else None), hits, notes, sidecar_lines


def _redact_multipage(img, dst: str, engine, mapping, cfg: RedactConfig,
                      log, n_frames: int, fmt: str) -> tuple:
    """#358/#176：多页 TIFF / 动画 GIF 逐帧脱敏后合成多页输出，确保每一页 PII 都不漏网。

    旧实现走单页路径，``Image.open`` 只会物化首页，后续页完全零脱敏。这里
    显式 ``seek`` 每一帧、独立 OCR 涂黑、再 ``save_all`` 按原顺序合成多页
    输出（保留页数，不丢页）。各帧先统一转 RGB，规避 P/L/1/PA 等异模式混入。

    TIFF 走 ``tiff_deflate`` 无损压缩；GIF 保留 ``loop=0``（无限循环）与逐帧
    ``duration``，逐帧涂黑后由 Pillow 自动量化回 256 色（可能丢失透明/轻微色差，
    但 PII 已被像素级涂黑，隐私不受影响）。

    返回 (命中总数, 备注列表)。
    """
    from PIL import Image

    notes: List[str] = []
    frames = []
    durations = []
    total_hits = 0
    for idx in range(n_frames):
        img.seek(idx)
        dur = img.info.get("duration")
        durations.append(dur if dur is not None else 100)
        frame = img.copy()  # 物化当前帧（脱离惰性 opener，可独立转换/绘制）
        if frame.mode not in ("RGB", "L"):
            frame = frame.convert("RGB")
        obj, fhits, fnotes, _ = _redact_image_obj(
            frame, engine, mapping, cfg, log, sidecar=False, embedded=True)
        if obj is not None:
            frame = obj
        frames.append(frame)
        total_hits += fhits
        notes.extend(fnotes)

    if total_hits == 0:
        notes.append("OCR 未发现敏感信息，多页图片原样复制，建议人工复核")
    else:
        notes.append(
            f"多页图片已逐帧做像素级涂黑（共 {total_hits} 处，{n_frames} 页），不可还原")

    # 至少 2 帧（n_frames>1 才进此分支），frames[1:] 非空。
    # r277：合帧对象承载的是第一帧的 info，保存前统一剥离元数据通道。
    _strip_metadata(frames[0])
    if fmt == "GIF":
        frames[0].save(
            dst, save_all=True, append_images=frames[1:],
            format="GIF", loop=0, duration=durations, disposal=2)
    else:
        frames[0].save(
            dst, save_all=True, append_images=frames[1:],
            format="TIFF", compression="tiff_deflate")
    return total_hits, notes


def redact_image(src: str, dst: str, engine, mapping, cfg: RedactConfig,
                 log: Callable[[str], None] | None = None) -> tuple:
    """返回 (命中数, 备注列表)。独立图片文件入口（含 OCR 文字版逻辑）。"""
    from PIL import Image

    notes: List[str] = []
    ensure_dest_dir(dst)

    img = Image.open(src)
    fmt = (img.format or "").upper()

    # #358：多页 TIFF 逐帧脱敏（必须在 ``convert`` 之前判断，否则 ``seek``
    # 会因帧绑定在惰性 opener 上而失效）。单页/非 TIFF 走下方既有单页路径。
    n_frames = getattr(img, "n_frames", 1) or 1
    if n_frames > 1 and fmt in ("TIFF", "GIF"):
        return _redact_multipage(img, dst, engine, mapping, cfg, log, n_frames, fmt)

    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")

    # r125：独立图片的 OCR 文字版由**独立开关**控制（案卷图片多为证据材料，
    # 默认不需要转文字）。默认关时连共享模块都不导入，热路径零开销。
    sidecar_on = bool(getattr(cfg, "ocr_sidecar_images", False))
    obj, hits, core_notes, sidecar_lines = _redact_image_obj(
        img, engine, mapping, cfg, log, sidecar=sidecar_on)
    notes.extend(core_notes)

    out = obj if obj is not None else img
    # r277：剥元数据必须在 save 之前——PIL 在 JPEG/PNG 保存时会从 im.info
    # 里取 icc_profile 写入 APP2/iCCP 段，XMP 与注释通道同理；不显式清空
    # 就等于把原件元数据原样带进脱敏产物。
    _strip_metadata(out)
    if fmt in ("JPEG", "JPG"):
        out.save(dst, quality=95)
    else:
        out.save(dst)

    # r124/r125：文字版是主产物之外的附赠件，写在主产物落盘之后。共享模块
    # 负责写前残留闸门（fail-closed）与原子写；拒绝/失败只写备注，不阻断脱敏。
    if sidecar_lines:
        # r171 修复：函数内 import 是局部绑定，_redact_image_obj 里导入的
        # 名字对外层不可见。之前此处直接引用 write_sidecar / SidecarLeakError
        # 会在运行时抛 NameError，导致所有「图片 OCR 文字版」用例失败。
        # 保持默认关时零导入（热路径零开销），只在真正启用时导入。
        from .ocr_sidecar import (SidecarEmptyError, SidecarLeakError,
                                  write_sidecar)
        try:
            sc_path, sc_check = write_sidecar(
                dst, [(None, sidecar_lines)], mapping, paged=False)
            extra = (f"；低置信疑似 {sc_check.suspect_hits} 处（仅计数）"
                     if sc_check.suspect_hits else "")
            notes.append(
                f"已输出 OCR 文字版（{sc_path}，{len(sidecar_lines)} 行，"
                f"文本已脱敏{extra}）")
        except SidecarLeakError as exc:
            notes.append(f"OCR 文字版已阻止输出（{exc}）")
        except SidecarEmptyError as exc:
            notes.append(f"OCR 文字版未产出（{exc}）")
        except OSError as exc:
            notes.append(f"OCR 文字版输出失败：{type(exc).__name__}: {exc}")
    return hits, notes

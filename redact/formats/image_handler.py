"""
图片脱敏：OCR -> 词级定位 -> 命中即涂黑（像素级，不可逆）。

用于扫描件、现场照片、截图（含聊天记录/资金流水截图）。
依赖 Pillow + 可选 OCR 组件；没有 OCR 时不会瞎改图，只在报告里标注需人工处理。
"""

from __future__ import annotations

import os
import re
from typing import Callable, List, Tuple

from ..config import RedactConfig
from ..textnorm import FoldedText


def _find_spans(text: str, engine, mapping) -> List:
    folded = FoldedText(text)
    return engine.find(folded, mapping)


def _ocr_low_quality(boxes: List) -> bool:
    """r73：图片 OCR 词级框数是否低到「基本没读出来」的程度。"""
    from . import ocr

    if not ocr.available():
        return False
    return ocr._is_low_quality_box_count(len(boxes))


def redact_image(src: str, dst: str, engine, mapping, cfg: RedactConfig,
                 log: Callable[[str], None] | None = None) -> tuple:
    """返回 (命中数, 备注列表)。"""
    from PIL import Image, ImageDraw

    notes: List[str] = []
    os.makedirs(os.path.dirname(os.path.abspath(dst)) or ".", exist_ok=True)

    img = Image.open(src)
    fmt = (img.format or "").upper()
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")

    # r92 P1：可选「疑似印章区域」计数。只写备注，不改动图像、不做人脸检测。
    # 放在所有 OCR 早退分支之前，保证即便未启用 OCR 也能给出提示。
    if getattr(cfg, "detect_seals", False):
        try:
            from .seal_detect import detect_red_seals

            n = len(detect_red_seals(img))
            notes.append(f"疑似印章区域：{n} 处（仅计数提示，未做印章遮挡）")
        except Exception as exc:  # 可选增强失败不阻断脱敏，显式写进备注
            notes.append(f"印章检测跳过：{type(exc).__name__}: {exc}")

    # r95：可选人脸疑似区域处理。与印章一样放在所有 OCR 早退分支之前，
    # 保证未启用 OCR、或图片原样复制的路径也能给出肖像提示 / 打码。
    face_mode = getattr(cfg, "face_mode", "off")
    if face_mode in ("report", "mask"):
        try:
            from .face_detect import detect_faces, mask_face_regions

            faces = detect_faces(img)
            notes.append(
                f"疑似人脸区域：{len(faces)} 处（仅疑似，须人工逐页复核）")
            if face_mode == "mask" and faces:
                n = mask_face_regions(img, faces)
                notes.append(
                    f"疑似人脸区域已像素级涂黑 {n} 处（不可逆，可能覆盖相邻正文）")
        except (ImportError, OSError, RuntimeError, ValueError) as exc:
            # 不静默：模型缺失/损坏/推理失败必须显式出现在报告里，
            # 否则用户会把「没提示」误读成「没有人脸」。
            notes.append(f"人脸检测跳过：{type(exc).__name__}: {exc}")

    if not cfg.use_ocr:
        notes.append("未启用 OCR，图片原样复制，需人工处理")
        img.save(dst)
        return 0, notes

    try:
        from . import ocr
    except Exception as exc:
        notes.append(f"OCR 模块不可用：{exc}")
        img.save(dst)
        return 0, notes

    if not ocr.available():
        notes.append("未安装 OCR 组件（rapidocr-onnxruntime），图片原样复制，需人工处理")
        img.save(dst)
        return 0, notes

    try:
        boxes = ocr.word_boxes(img, log)
    except Exception as exc:
        notes.append(f"OCR 失败：{exc}")
        img.save(dst)
        return 0, notes

    # r125：独立图片的 OCR 文字版由**独立开关**控制（案卷图片多为证据材料，
    # 默认不需要转文字）。默认关时连共享模块都不导入，热路径零开销；
    # 扫描型 PDF 的 ocr_sidecar 开关在这里完全不生效。
    sidecar_on = bool(getattr(cfg, "ocr_sidecar_images", False))
    sidecar_lines: List[str] | None = [] if sidecar_on else None
    if sidecar_on:
        # 与扫描型 PDF 共用 ocr_sidecar.py：逐词框的 spans 是涂黑已算过的，
        # 这里只复用，不重复 engine.find / OCR。
        from .ocr_sidecar import (SidecarEmptyError, SidecarLeakError,
                                  redacted_line, write_sidecar)
    draw = ImageDraw.Draw(img)
    hits = 0
    for box, raw_text, _score in boxes:
        if not raw_text or not raw_text.strip():
            continue
        # r57：OCR 字符级容错（易混字母↔数字，仅紧邻数字时替换）。
        # 归一化文本长度/空白 1:1 不变，与下方像素定位用同一份 text，
        # 故涂黑区域与不改完全一致，仅「能否识别成 PII」不同。
        text = ocr.normalize_ocr_text(raw_text)
        spans = _find_spans(text, engine, mapping)
        if sidecar_lines is not None:
            # 文字版只写脱敏后的行；无命中行原样保留（非敏感正文可留）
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

    if hits == 0:
        if _ocr_low_quality(boxes):
            notes.append(
                "⚠ 低质量 OCR 页面，未发现敏感信息，可能漏读，需人工复核")
        else:
            notes.append("OCR 未发现敏感信息，图片原样复制，建议人工复核")
    else:
        notes.append("图片命中区域已做像素级涂黑，不可还原")

    if fmt in ("JPEG", "JPG"):
        img.save(dst, quality=95)
    else:
        img.save(dst)

    # r124/r125：文字版是主产物之外的附赠件，写在主产物落盘之后。共享模块
    # 负责写前残留闸门（fail-closed）与原子写；拒绝/失败只写备注，不阻断脱敏。
    if sidecar_lines:
        try:
            sc_path, sc_check = write_sidecar(
                dst, [(None, sidecar_lines)], mapping, paged=False)
            extra = (f"；低置信疑似 {sc_check.suspect_hits} 处（仅计数）"
                     if sc_check.suspect_hits else "")
            notes.append(
                f"已输出 OCR 文字版（{sc_path}，{len(sidecar_lines)} 行，"
                f"文本已脱敏{extra}）")
        except SidecarLeakError as exc:
            # 纯文本比位图更易被全文检索；有高置信原文残留就宁可不产出
            notes.append(f"OCR 文字版已阻止输出（{exc}）")
        except SidecarEmptyError as exc:
            notes.append(f"OCR 文字版未产出（{exc}）")
        except OSError as exc:
            notes.append(f"OCR 文字版输出失败：{type(exc).__name__}: {exc}")
    return hits, notes

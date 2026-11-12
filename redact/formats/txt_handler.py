"""
纯文本 / Markdown / CSV 脱敏。直接整段跑识别，保留原有换行与空白排版。
"""

from __future__ import annotations

import os
from typing import Callable

from ..config import RedactConfig
from ..engine import apply_spans_to_chars
from ..textnorm import FoldedText


def redact_text_in_memory(raw: str, engine, mapping) -> "tuple[str, int]":
    """纯内存纯文本脱敏（零落盘、保版式）。

    供文件脱敏与剪贴板 / 网页端复用。返回 ``(脱敏后文本, 替换处数)``；命中实体
    按原空白模式替换，换行 / 缩进 / 空格原样保留，其余内容不动。
    """
    folded = FoldedText(raw)
    spans = engine.find(folded, mapping)
    if not spans:
        return raw, 0
    chars = list(raw)
    count = apply_spans_to_chars(folded, spans, chars)
    return "".join(chars), count


def redact_text(src: str, dst: str, engine, mapping, cfg: RedactConfig,
                log: Callable[[str], None] | None = None) -> tuple:
    """返回 (替换数, 备注列表)。"""
    notes: list[str] = []
    os.makedirs(os.path.dirname(os.path.abspath(dst)) or ".", exist_ok=True)

    raw = _read(src)
    result, count = redact_text_in_memory(raw, engine, mapping)
    _write(dst, result)
    return count, notes


def _read(path: str) -> str:
    for enc in ("utf-8-sig", "utf-8", "gbk", "cp1252"):
        try:
            with open(path, "r", encoding=enc) as fh:
                return fh.read()
        except Exception:
            continue
    with open(path, "rb") as fh:
        return fh.read().decode("utf-8", errors="replace")


def _write(path: str, text: str) -> None:
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)

"""
纯文本 / Markdown / CSV 脱敏。直接整段跑识别，保留原有换行与空白排版。
"""

from __future__ import annotations

import os
from typing import Callable

from ..config import RedactConfig
from ..engine import apply_spans_to_chars
from ..textnorm import FoldedText


def redact_text(src: str, dst: str, engine, mapping, cfg: RedactConfig,
                log: Callable[[str], None] | None = None) -> tuple:
    """返回 (替换数, 备注列表)。"""
    notes: list[str] = []
    os.makedirs(os.path.dirname(os.path.abspath(dst)) or ".", exist_ok=True)

    raw = _read(src)
    folded = FoldedText(raw)
    spans = engine.find(folded, mapping)
    if not spans:
        _write(dst, raw)
        return 0, notes

    chars = list(raw)
    count = apply_spans_to_chars(folded, spans, chars)
    _write(dst, "".join(chars))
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

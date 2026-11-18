"""
纯文本 / Markdown / CSV 脱敏。直接整段跑识别，保留原有换行与空白排版。
"""

from __future__ import annotations

from typing import Callable
from ._common import ensure_dest_dir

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
    ensure_dest_dir(dst)

    # r362：magic-byte 守卫——loose_detection 开启时，扩展名是 .txt 但文件头
    # 实为 OLE2/ZIP/PDF 的二进制残件不再被 errors=replace 转成乱码写出，
    # 改为抛错交由上层记为 skipped（默认关闭，既有产物不变）。
    if getattr(cfg, "loose_detection", False):
        try:
            with open(src, "rb") as fh:
                head = fh.read(8)
            if (head[:4] == b"\xd0\xcf\x11\xe0" or head[:2] == b"PK"
                    or head[:4] == b"%PDF"):
                raise ValueError("文本文件实为二进制容器，拒绝转成乱码产物")
        except OSError:
            pass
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

"""
纯文本 / Markdown / CSV 脱敏。直接整段跑识别，保留原有换行与空白排版。
"""

from __future__ import annotations

import re
from typing import Callable
from ._common import ensure_dest_dir

from ..config import RedactConfig
from ..engine import apply_spans_to_chars
from ..textnorm import FoldedText

# r017 审计 F001（P0）：CSV 姓名列表头同义词
_CSV_NAME_HEADERS = {"姓名", "名字", "人员姓名", "当事人姓名", "姓名/名称", "姓名或名称"}
_CSV_NAME_CELL_RE = re.compile(r"[一-龥·]{2,8}")


def _prime_csv_name_column(src: str, engine, mapping) -> int:
    """r017 审计 F001（P0）：CSV 姓名列预注册为人名映射键。

    人名库类 CSV 的姓名列真名大量落在规则白名单外（3 字放行条款要求
    中字∈名尾表，「兰承谈」类两端都不在表内即拒），NER 亦漏召回——
    首次出现不建键则映射召回永不生效，整列明文残留（实测 119/596 行、
    33/189 行）。表头「姓名」是显式字段语义：把列值预注册进映射表，
    主遍 _add_known_person_spans 按字面补召（长名优先、重叠跳过）。

    安全方向：多脱（把误入姓名列的机构短名一并伪化）优于漏脱；
    仅 2~8 个汉字（含 ·）的单元格入键，数字/字母单元格跳过。
    """
    try:
        raw = _read(src)
    except Exception:
        return 0
    lines = raw.splitlines()
    if len(lines) < 2:
        return 0
    sep = None
    idxs: list[int] = []
    for s in (",", "\t", ";"):
        cells = [c.strip().strip('﻿').strip('"') for c in lines[0].split(s)]
        hit = [i for i, c in enumerate(cells) if c in _CSV_NAME_HEADERS]
        if hit:
            sep = s
            idxs = hit
            break
    if sep is None:
        return 0
    n = 0
    for line in lines[1:]:
        if not line.strip():
            continue
        cells = line.split(sep)
        for i in idxs:
            if i >= len(cells):
                continue
            cell = cells[i].strip().strip('"').strip()
            if _CSV_NAME_CELL_RE.fullmatch(cell):
                try:
                    # 包内私有 API：与主遍候选共用同一注册/假名口径
                    engine._resolve_value("PERSON", cell, mapping)
                    n += 1
                except Exception:
                    pass
    return n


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
    count = apply_spans_to_chars(
        folded, spans, chars,
        pad_equal_length=(getattr(engine.cfg, "strategy", "") != "placeholder"))
    return "".join(chars), count


def redact_text(src: str, dst: str, engine, mapping, cfg: RedactConfig,
                log: Callable[[str], None] | None = None) -> tuple:
    """返回 (替换数, 备注列表)。"""
    notes: list[str] = []
    ensure_dest_dir(dst)

    # r364：magic-byte 守卫固化（零副作用）——扩展名是 .txt 但文件头实为
    # OLE2/ZIP/PDF 的二进制残件不再被 errors=replace 转成乱码写出，改为
    # 抛错交由上层记为 skipped。
    try:
        with open(src, "rb") as fh:
            head = fh.read(8)
        if (head[:4] == b"\xd0\xcf\x11\xe0" or head[:2] == b"PK"
                or head[:4] == b"%PDF"):
            raise ValueError("文本文件实为二进制容器，拒绝转成乱码产物")
    except OSError:
        pass
    raw = _read(src)
    # r017 审计 F001（P0）：CSV 姓名列先注册映射键，主遍字面补召
    if src.lower().endswith(".csv"):
        _prime_csv_name_column(src, engine, mapping)
    result, count = redact_text_in_memory(raw, engine, mapping)
    _write(dst, result)
    return count, notes


def _read(path: str) -> str:
    # r466 修复：UTF-16 BOM 优先探测——原编码链（utf-8-sig/utf-8/gbk/
    # cp1252）对 UTF-16 文件（Windows 记事本「Unicode」存档常见）会在
    # gbk 处「成功」解码出 NUL 夹字乱码。UTF-16 BOM（FF FE / FE FF）
    # 先行显式解码，BOM 交给 utf-16 编解码器自行剥离。
    try:
        with open(path, "rb") as fh:
            head = fh.read(2)
        if head in (b"\xff\xfe", b"\xfe\xff"):
            with open(path, "r", encoding="utf-16") as fh:
                return fh.read()
    except OSError:
        pass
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

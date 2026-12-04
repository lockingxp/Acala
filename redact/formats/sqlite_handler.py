# -*- coding: utf-8 -*-
"""SQLite 数据库脱敏（r148 结构化数据扩展）。

遍历所有表，按列头语义识别实体类型，逐单元格脱敏。
读源库 → 脱敏 → 写新库——不修改原库。
"""
from __future__ import annotations

import sqlite3
from typing import Callable

from ..config import RedactConfig
from ..engine import RedactionEngine
from ..mapping import MappingStore
from ._common import ensure_dest_dir
from .csv_handler import _detect_column_entity, _redact_cell


def redact_sqlite(
    src: str,
    dst: str,
    engine: RedactionEngine,
    mapping: MappingStore,
    cfg: RedactConfig,
    log: Callable[[str], None] | None = None,
) -> tuple[int, list[str]]:
    """SQLite 数据库脱敏。返回 (替换处数, 备注列表)。"""
    notes: list[str] = []
    ensure_dest_dir(dst)

    if dst == src:
        raise ValueError("SQLite 脱敏不允许原地覆盖——脱敏产物须与原库分开保管")

    # 读源库
    conn_src = sqlite3.connect(src)
    conn_src.row_factory = sqlite3.Row
    cur_src = conn_src.cursor()

    cur_src.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    )
    tables = [row[0] for row in cur_src.fetchall()]

    # 收集脱敏后的行（表名 → 列名 → 行列表）
    table_data: dict[str, tuple[list[str], list[tuple]]] = {}
    total = 0

    for table in tables:
        cur_src.execute(f"PRAGMA table_info('{table}')")
        cols = cur_src.fetchall()
        col_names = [c[1] for c in cols]
        col_entities = [_detect_column_entity(c) for c in col_names]

        cur_src.execute(f"SELECT * FROM '{table}'")
        rows = cur_src.fetchall()
        new_rows: list[tuple] = []
        for row in rows:
            new_row = list(row)
            for i, val in enumerate(new_row):
                if i >= len(col_entities):
                    break
                entity = col_entities[i]
                if entity is None or val is None:
                    continue
                cell_text = str(val)
                new_text, count = _redact_cell(cell_text, engine, mapping, entity, cfg)
                if count:
                    new_row[i] = new_text
                    total += count
            new_rows.append(tuple(new_row))
        table_data[table] = (col_names, new_rows)

    conn_src.close()

    # 写目标库
    conn_dst = sqlite3.connect(dst)
    cur_dst = conn_dst.cursor()
    for table, (col_names, rows) in table_data.items():
        col_list = ", ".join(col_names)
        placeholders = ", ".join(["?"] * len(col_names))
        cur_dst.execute(
            f"CREATE TABLE IF NOT EXISTS '{table}' ({col_list})"
        )
        cur_dst.execute(f"DELETE FROM '{table}'")
        for row in rows:
            cur_dst.execute(
                f"INSERT INTO '{table}' ({col_list}) VALUES ({placeholders})",
                row,
            )
    conn_dst.commit()
    conn_dst.close()

    if log:
        log("SQLite 脱敏：%d 张表，%d 处替换" % (len(tables), total))
    return total, notes

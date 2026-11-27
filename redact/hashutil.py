"""文件哈希公共工具（r479：抽取自 stats / report_json / ledger / retention）。

四份实现曾逐字相同（流式读 64KiB 分块、路径无效或读失败返回空串），
统一到此模块，调用方以 ``from .hashutil import sha256_file as _sha256``
别名导入，零调用点改动。
"""

from __future__ import annotations

import hashlib
import os


def sha256_file(path: str) -> str:
    """流式计算文件 SHA-256；路径无效或读失败返回空串（不抛异常、不含原文）。"""
    if not path or not os.path.isfile(path):
        return ""
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                digest.update(chunk)
    except OSError:
        return ""
    return digest.hexdigest()

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""子代理辅助：从脱敏产物抽取可读文本（docx/pdf/xlsx/txt 统一接口）。

子代理审计二进制产物时用本脚本转文本，再对比源案卷。复用产品已有的
output_audit.extract_output_text（零新增依赖），保证抽取口径与产品自检一致。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def extract(path: Path) -> str:
    """按文件类型抽取文本。

    Args:
        path: 产物路径

    Returns:
        抽取的文本（失败返回空串）

    Raises:
        ImportError: 产品模块不可用时
    """
    from redact.formats.output_audit import extract_output_text
    from redact.pipeline import classify

    kind = classify(str(path))
    try:
        return extract_output_text(str(path), kind)
    except Exception:
        # 非标准格式：纯文本兜底
        try:
            return path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""


def main() -> int:
    """CLI：打印文件文本到 stdout（不落盘，遵守零明文落盘）。"""
    ap = argparse.ArgumentParser(description="抽取脱敏产物文本（仅 stdout）")
    ap.add_argument("file", help="产物文件路径")
    args = ap.parse_args()
    text = extract(Path(args.file))
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

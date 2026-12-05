# -*- coding: utf-8 -*-
"""PII Bench ZH 噪声格式回归测试（r782 引入）。

来源：PII Bench ZH chat 子集（HuggingFace asgdaudahu/pii-bench-zh），
压力测试噪声格式：空格手机号、emoji 穿插、中英混杂、无正式标记。

目标：确保规则层对噪声格式不漏脱（不要求精确率，只要求召回）。
"""
from __future__ import annotations

from _harness import check  # noqa: F401


def test_pii_bench_noise() -> None:
    """PII Bench ZH 噪声格式回归（空格手机号/emoji/中英混杂）。"""
    print("\n=== PII Bench ZH 噪声格式回归 ===")
    from redact.config import RedactConfig, ENTITY_LABELS
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText

    def find_spans(text: str) -> list:
        cfg = RedactConfig(use_ner="off", session_salt="")
        cfg.enabled = list(ENTITY_LABELS.keys())
        return [s.text for s in RedactionEngine(cfg, ner=None).find(FoldedText(text), MappingStore())]

    # 1. 空格分隔手机号
    spans = find_spans("联系电话 138 1234 5678")
    check("PII-Bench 空格手机号-脱敏",
          any("138" in s for s in spans), f"spans={spans}")

    # 2. 横杠分隔手机号
    spans = find_spans("手机 138-1234-5678")
    check("PII-Bench 横杠手机号-脱敏",
          any("138" in s for s in spans), f"spans={spans}")

    # 3. Emoji 穿插
    spans = find_spans("张三📱13800138000")
    check("PII-Bench emoji穿插-手机号脱敏",
          any("138" in s for s in spans), f"spans={spans}")

    # 4. 中英混杂 + 手机号
    spans = find_spans("pls contact 张三 phone:13812345678")
    check("PII-Bench 中英混杂-人名脱敏",
          any("张三" in s for s in spans), f"spans={spans}")
    check("PII-Bench 中英混杂-手机号脱敏",
          any("138" in s for s in spans), f"spans={spans}")

    # 5. 无正式标记（口语化）
    spans = find_spans("我的电话是13800138000")
    check("PII-Bench 口语化-手机号脱敏",
          any("138" in s for s in spans), f"spans={spans}")

    # 6. 空格分隔身份证
    spans = find_spans("身份证 3706 8401 0112 3456")
    check("PII-Bench 空格身份证-脱敏",
          any("3706" in s for s in spans), f"spans={spans}")

    # 7. 邮箱含 emoji
    spans = find_spans("邮箱 zhang🐱san@example.com")
    check("PII-Bench emoji邮箱-脱敏",
          any("@" in s for s in spans), f"spans={spans}")

    # 8. 地址含空格
    spans = find_spans("住址 山东省 烟台市 芝罘区 中山路123号")
    check("PII-Bench 空格地址-脱敏",
          len(spans) > 0, f"spans={spans}")


# 让本模块可被 run.py 导入
__all__ = ["test_pii_bench_noise"]

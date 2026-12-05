# -*- coding: utf-8 -*-
"""公开人物白名单回归测试（r782 引入）。

seatbelt 标注共识：仅标 private person，public figures 明确排除。
zh-pii-tagger 自述「Public-figure handling was not measured separately」。
防止 NER 把名人/机构名误脱（过度脱敏）。
"""
from __future__ import annotations

from _harness import check  # noqa: F401


def test_public_figures_whitelist() -> None:
    """公开人物白名单——NER 命中的公众人物不脱敏。"""
    print("\n=== 公开人物白名单回归 ===")
    from redact.config import RedactConfig, ENTITY_LABELS
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText
    from redact.public_figures import is_public_figure

    # 1. 白名单判定
    check("白名单-习近平", is_public_figure("习近平"))
    check("白名单-马云", is_public_figure("马云"))
    check("白名单-鲁迅", is_public_figure("鲁迅"))
    check("非白名单-张三", not is_public_figure("张三"))
    check("非白名单-李四", not is_public_figure("李四"))

    # 2. Engine 集成：公开人物不脱敏（use_ner=jieba）
    def find(text: str) -> list:
        cfg = RedactConfig(use_ner="jieba", session_salt="")
        cfg.enabled = list(ENTITY_LABELS.keys())
        return [s.text for s in RedactionEngine(cfg, ner=None).find(FoldedText(text), MappingStore())]

    # 公开人物出现在文中不应被脱敏
    spans = find("习近平在会议上发表讲话")
    check("Engine-习近平不脱敏", "习近平" not in spans, f"spans={spans}")

    spans = find("马云创立了阿里巴巴集团")
    check("Engine-马云不脱敏", "马云" not in spans, f"spans={spans}")

    # 普通人仍脱敏
    spans = find("当事人张三丰到庭受审")
    check("Engine-张三丰脱敏", any("张三" in s for s in spans), f"spans={spans}")

    spans = find("李四联系电话13800138000")
    check("Engine-李四脱敏", any("李四" in s for s in spans), f"spans={spans}")


__all__ = ["test_public_figures_whitelist"]

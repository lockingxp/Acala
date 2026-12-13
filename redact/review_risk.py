"""复核台风险评分与自动批准（J-0258 落地，Philter Workspace / PIIQ 对标）。

功能建设（用户 2026-12-11 指示关注还原/审计/复核标签页）：
  * span 风险分 = 类型敏感度 × 长度因子，决策加权（restore/custom 需人工确认）
  * 按风险降序排序：高风险待决条目优先展示（PIIQ 漏检词按置信度排序同型）
  * 自动批准低风险 keep 条目，复核人聚焦高风险待决（Philter Workspace 同型）

零明文：评分只用类型/长度/决策元数据；original 仅在 ReviewPair 内部承载，
本模块不打印、不落盘任何原文。GUI 接线（排序/自动批准按钮）归 ZJL/GUI 轮，
业务逻辑就绪后 GUI 只需调用 sort_by_risk / auto_approve。
"""
from __future__ import annotations

from typing import List, Tuple

from .review import ReviewDecision, ReviewPair

# 类型敏感度（0-1）：直接标识符最高，日期/金额较低。
# 与 redact.rules 的实体类型对齐；未登记类型取默认 0.5。
TYPE_SENSITIVITY = {
    "ID_CARD": 1.0,
    "BANK_CARD": 0.95,
    "PASSPORT": 0.95,
    "PERSON": 0.95,
    "OFFICER_NAME": 0.95,
    "JUDICIAL_NAME": 0.95,
    "PHONE": 0.9,
    "USCC": 0.9,
    "EMAIL": 0.85,
    "ADDRESS": 0.85,
    "CASE_NO": 0.8,
    "PLATE": 0.8,
    "LICENSE_NO": 0.7,
    "ORG": 0.7,
    "DOC_NO": 0.65,
    "AMOUNT": 0.6,
    "DATE": 0.5,
}
_DEFAULT_SENSITIVITY = 0.5

# 自动批准阈值：风险低于此值的 keep 条目可自动批准（复核人聚焦高风险）。
# 0.35 约等于「低敏感类型（DATE/AMOUNT）且长度短」的条目；直接标识符
# （ID_CARD/PERSON 等）即使最短也 ≥0.475，不会被自动批准。
AUTO_APPROVE_THRESHOLD = 0.35

# 置信度三区路由（J-0290，业界 HITL triage 对标：auto-pass/auto-reject/
# 人工三区）。风险分与置信度反向：< AUTO_PASS_ZONE 为高置信自动通过区；
# 介于两者之间为抽查区（可自动批准但建议抽样复核，业界「每周抽小样本
# 防漂移」同型）；≥ AUTO_APPROVE_THRESHOLD 为人工区。直接标识符与
# restore/custom 决策（加权 1.2）永不进自动通过区。
AUTO_PASS_ZONE = 0.3


def risk_zone(pair: ReviewPair) -> str:
    """三区路由：返回 "auto_pass" / "spot_check" / "manual"。

    纯分类不改变任何决策；GUI 据此渲染区带与计数，自动批准仍走
    auto_approve（0.35 阈值语义不变）。
    """
    r = span_risk(pair)
    if r <= AUTO_PASS_ZONE:
        return "auto_pass"
    if r <= AUTO_APPROVE_THRESHOLD:
        return "spot_check"
    return "manual"


def span_risk(pair: ReviewPair) -> float:
    """单条映射的风险分（0-1，越高越需要人工关注）。

    类型敏感度 × (0.5 + 0.5 × 长度因子)；restore/custom 决策加权 1.2
    （授权回填与修改假名都是人工主动改动，需二次确认）。
    长度因子 = min(len(original)/20, 1)：长键（长机构名/长地址）比单字
    更难被相邻词误伤，也更值得人工看一眼。
    """
    sens = TYPE_SENSITIVITY.get(pair.type, _DEFAULT_SENSITIVITY)
    length_factor = min(len(pair.original) / 20.0, 1.0)
    decision_factor = 1.2 if pair.decision != ReviewDecision.KEEP else 1.0
    return min(sens * (0.5 + 0.5 * length_factor) * decision_factor, 1.0)


def sort_by_risk(pairs: List[ReviewPair]) -> List[ReviewPair]:
    """按风险降序排序（高风险待决条目优先展示）。

    稳定排序：同分保持原序，保证同批复核顺序可复现。
    """
    return sorted(pairs, key=span_risk, reverse=True)


def auto_approve(
    pairs: List[ReviewPair],
    threshold: float = AUTO_APPROVE_THRESHOLD,
) -> Tuple[List[ReviewPair], List[ReviewPair]]:
    """自动批准低风险 keep 条目，返回 (approved, pending)。

    只有 decision==KEEP 且风险 < threshold 的条目自动批准；
    restore/custom 决策与高风险条目一律留待人工。返回的两个列表
    按原序保持（不重排），调用方可按索引回写决策。
    """
    approved = [
        p for p in pairs
        if p.decision == ReviewDecision.KEEP and span_risk(p) < threshold
    ]
    approved_ids = {id(p) for p in approved}
    pending = [p for p in pairs if id(p) not in approved_ids]
    return approved, pending

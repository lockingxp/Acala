"""r779 落地1：LLM 式混合仲裁层（仿 RECAP 架构，完全离线）。

调研结论（2025 RECAP, arXiv 2510.07551）：regex 确定化 + 上下文感知仲裁
比微调 NER 高 82%、比零样本 LLM 高 17%。但 LLM 直接检测 precision 仅
0.526（EDM 2024，过度脱敏），且 API LLM 需见原文违反 C1 完全离线铁律。

本模块取 RECAP 的「上下文感知仲裁」思想，用**本地规则化语义评分**实现，
零外部模型/零联网：

  · 类型-语境一致度：候选所属类型的语境词是否出现在邻域
  · 跨候选冲突：同区间不同类型时，语境支持哪一类
  · 长度合理性：中文人名 2-6 字、机构 4-24 字、地址 6-40 字

只提分/降分，不改候选集合 → 不破坏 arbitrate 去重结果（与 r58 同口径）。
"""
from __future__ import annotations

from typing import Dict, List, Sequence, Tuple

# 类型-语境词（比 engine._CONTEXT_LABELS 更宽，含"反向"语境）
_CONTEXT_SUPPORT: Dict[str, Tuple[str, ...]] = {
    "PERSON": ("先生", "女士", "同志", "本人", "等人", "姓名", "当事人", "负责人"),
    "ORG": ("公司", "合作社", "工厂", "银行", "医院", "学校", "局", "所", "中心", "队"),
    # r779：不收「市/区/县」等行政单字——法院名/机构名内也含这些字，
    # 会误抬 ADDRESS 压过 ORG（r020 法院名回归）。只用强标签词。
    "ADDRESS": ("住址", "位于", "地址", "住所地", "户籍地", "现住", "送达地址"),
    "ID_CARD": ("身份证", "身份證", "证件号", "证号"),
    "PHONE": ("电话", "手机", "联系", "号码"),
    "BANK_CARD": ("银行卡", "卡号", "账号"),
    "DATE": ("年", "月", "日", "日期", "时间"),
    "AMOUNT": ("元", "万元", "金额", "罚款", "人民币"),
}

# 长度合理区间（folded 空间字符数）
_LENGTH_RANGE: Dict[str, Tuple[int, int]] = {
    "PERSON": (2, 6),
    "ORG": (4, 24),
    "ADDRESS": (4, 40),  # r779：POI 短地址（李四光超市=5字）合法，下限 6 会误降
    "ID_CARD": (15, 18),
    "PHONE": (7, 18),
    "BANK_CARD": (13, 23),
    "PLATE": (7, 10),
}

_WINDOW = 16
_DELTA = 0.12


def arbitrate_score(text: str, cands: Sequence["object"]) -> List["object"]:
    """对候选做 LLM 式上下文一致性评分（原地改 score，返回原列表）。

    三路信号：
      1. 类型-语境一致：邻域命中支持词 → +0.12
      2. 长度离谱：超出合理区间 → -0.12
      3. 跨候选冲突：同区间不同类型且仅一类有语境支持 → 支持类 +0.12

    只动分数不动集合，arbitrate 去重的相对次序仅在「分差 <0.12」时改变，
    与 r58 context_enhance 同口径（legit 抬出复核桶）。
    """
    for c in cands:
        etype = getattr(c, "type", "")
        s, e = getattr(c, "start", 0), getattr(c, "end", 0)
        span = text[s:e]
        win = text[max(0, s - _WINDOW):min(len(text), e + _WINDOW)]

        # 信号1：类型-语境一致
        words = _CONTEXT_SUPPORT.get(etype, ())
        if words and any(w in win for w in words):
            c.score = min(1.0, c.score + _DELTA)

        # 信号2：长度合理性
        rng = _LENGTH_RANGE.get(etype)
        if rng and not (rng[0] <= len(span) <= rng[1]):
            c.score = max(0.30, c.score - _DELTA)

    # 信号3：跨候选冲突——同区间不同类型，语境支持者胜。
    # 性能：原 O(n²) 双重循环在大文本（数千候选）上爆炸（fast 10min 超时）。
    # 改为按 (start, end) 分组 O(n)，只在同区间组内两两比较（同区间组通常 ≤3）。
    by_span: Dict[Tuple[int, int], List[object]] = {}
    for c in cands:
        by_span.setdefault((getattr(c, "start", 0), getattr(c, "end", 0)), []).append(c)
    for group in by_span.values():
        if len(group) < 2:
            continue
        for i, a in enumerate(group):
            for b in group[i + 1:]:
                wa = any(w in text[max(0, a.start - _WINDOW):min(len(text), a.end + _WINDOW)]
                         for w in _CONTEXT_SUPPORT.get(a.type, ()))
                wb = any(w in text[max(0, b.start - _WINDOW):min(len(text), b.end + _WINDOW)]
                         for w in _CONTEXT_SUPPORT.get(b.type, ()))
                if wa and not wb:
                    a.score = min(1.0, a.score + _DELTA)
                elif wb and not wa:
                    b.score = min(1.0, b.score + _DELTA)

    return list(cands)

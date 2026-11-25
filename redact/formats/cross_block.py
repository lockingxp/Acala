"""
r453：跨块/跨段实体腰斩缝合（cross-block entity stitching）。

问题：OOXML 的 collect_blocks / 混合内容的 _collect 按「块」（w:p、a:p、
text:p 等）分组后逐块识别。实体若被硬换行拆在相邻两块（前块尾 + 后块首），
两块各自 find() 都看不到完整实体，必然皆漏（r016 审计 P2 遗留）。

解法（参考 HuggingFace pii_redacter 的 _redact_across_paragraph_breaks）：
相邻块配对拼接重扫 -> 只留严格跨界 span（s < boundary < e）-> 替换落到
两侧各自的坐标区间。本项目在**折叠层**构建窗口（FoldedText 幂等），
省去 raw->folded 反向映射。

安全：
  * 交界两侧必须都是 CJK 且非常用功能字 —— 实体中段不会是「的/了/是/在」；
    中文段落以句读结尾，此预筛天然跳过绝大多数段落对。
  * 只认严格跨界 span，块内完整实体仍走原来的块内 find()。
  * 缝合片段与块内候选重叠时缝合胜（跨块补全是更完整的实体）。
  * 等长硬断言在调用方（redact_blocks / _apply_block）保持。
"""

from __future__ import annotations

from typing import List, Sequence, Tuple

from ..engine import Span
from ..textnorm import FoldedText, _is_cjk

# 交界处不允许的功能字（实体内部中段不会用这些字收尾/起首）
_FUNC_CHARS = frozenset("的了是在和与及或为对被把从向到有过也很都还可将该某")


def stitch_spans(folded_a: FoldedText, folded_b: FoldedText,
                 engine, mapping, window: int = 16
                 ) -> Tuple[List[Span], List[Span]]:
    """返回 (块a坐标的左半 spans, 块b坐标的右半 spans)。

    folded_a / folded_b 是相邻两块各自的折叠视图。坐标换算：
      win = FoldedText(tail + head)，boundary = len(tail)；
      win [0, boundary) 对应 folded_a.folded 的 [len(a)-len(tail), len(a))；
      win [boundary, ...) 对应 folded_b.folded 的 [0, ...)。
    """
    ta = folded_a.folded
    tb = folded_b.folded
    if not ta or not tb:
        return [], []
    tail = ta[-window:]
    head = tb[:window]
    if not tail or not head:
        return [], []
    # 交界两侧必须 CJK 且非功能字（含 SEP \x00 时 _is_cjk 为假，天然跳过）
    if not (_is_cjk(tail[-1]) and _is_cjk(head[0])):
        return [], []
    if tail[-1] in _FUNC_CHARS or head[0] in _FUNC_CHARS:
        return [], []
    win = FoldedText(tail + head)
    # 再折叠幂等：长度必须不变，否则坐标不可靠，保守跳过
    if len(win.folded) != len(tail) + len(head):
        return [], []
    spans = engine.find(win, mapping) or []
    boundary = len(tail)
    left_off = len(ta) - len(tail)
    left: List[Span] = []
    right: List[Span] = []
    for sp in spans:
        if not (sp.f_start < boundary < sp.f_end):
            continue
        k = boundary - sp.f_start
        if k <= 0 or k >= len(sp.text):
            continue
        left.append(Span(f_start=left_off + sp.f_start,
                         f_end=left_off + boundary,
                         type=sp.type, text=sp.text[:k],
                         replacement=sp.replacement[:k],
                         source=(sp.source or "rule") + "+stitch",
                         score=sp.score))
        right.append(Span(f_start=0, f_end=sp.f_end - boundary,
                          type=sp.type, text=sp.text[k:],
                          replacement=sp.replacement[k:],
                          source=(sp.source or "rule") + "+stitch",
                          score=sp.score))
    return left, right


def merge_stitch(spans: Sequence[Span], stitch: Sequence[Span]) -> List[Span]:
    """缝合片段优先：与缝合重叠的块内候选丢弃，其余原样保留。"""
    if not stitch:
        return list(spans)
    out = list(stitch)
    for s in spans:
        if any(not (s.f_end <= t.f_start or s.f_start >= t.f_end)
               for t in stitch):
            continue
        out.append(s)
    return out

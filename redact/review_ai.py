"""
AI 辅助复核建议（r149 路线 C）。

设计口径（与 r93 / 复核台信封一致）：
  * 纯增量、默认关。仅在用户显式勾选「AI 辅助建议」并点击「生成 AI 建议」时，
    对每条 ReviewPair 生成一条**纯文本建议**；AI 绝不自动套用任何决策。
  * 完全离线：仅用本地规则 + 可选 jieba 分词（MIT，已内置）；绝不联网、绝不调用云端 LLM。
  * 不引入在线依赖；jieba 懒加载，缺失时自动降级为纯规则模式并提示。
  * 建议只做「标记 / 提示 / 推荐决策」，最终决策权在人（复核台 combo）。
  * 任何异常（含 jieba 加载失败）都 fail-soft：返回 None 或降级建议，
    绝不把非预期异常抛到主链路。

与 B 路线（无密钥 AI 反推）的边界：本模块**只读** ReviewPair 的
(type, original, pseudonym)，不持有、不推断、不重建原文；recommended 字段
只是给人的提示，采纳与否由用户点击「采纳选中行建议」决定。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional

from .config import NAME_ENTITY_TYPES
from .review import ReviewDecision, ReviewPair

# 实体类型键（与 config.ENTITY_LABELS 的键一致，纯字符串常量，避免依赖未导出的别名）。
OFFICER_NAME = "OFFICER_NAME"
CASE_NO = "CASE_NO"
PERSON = "PERSON"

# 建议级别
LEVEL_INFO = "info"
LEVEL_WARN = "warn"
LEVEL_RISK = "risk"

_TAG_TEXT = {"info": "提示", "warn": "注意", "risk": "风险"}


class ReviewAiDisabled(Exception):
    """AI 辅助建议未启用（需显式勾选）。"""


@dataclass
class ReviewSuggestion:
    """一条 AI 辅助复核建议（只读，不修改任何状态）。"""

    level: str                     # LEVEL_INFO / LEVEL_WARN / LEVEL_RISK
    title: str                     # 短标签
    detail: str                    # 说明
    recommended: Optional[str] = None  # ReviewDecision.* 或 None

    def render(self) -> str:
        """用于表格 / 报告的单行展示。"""
        tag = _TAG_TEXT.get(self.level, "提示")
        rec = ""
        if self.recommended == ReviewDecision.RESTORE:
            rec = " 建议：授权回填(恢复原文)"
        elif self.recommended == ReviewDecision.KEEP:
            rec = " 建议：保留默认脱敏"
        elif self.recommended == ReviewDecision.CUSTOM:
            rec = " 建议：改假名"
        return f"[{tag}] {self.title}{rec}\n{self.detail}"


# 极小本地词表（机构 / 地名片段），仅用于分词路径的二次提示。
_PLACE_ORG_HINTS = (
    "省", "市", "县", "区", "镇", "乡", "村", "路", "街", "号", "公司", "集团",
    "法院", "检察院", "公安", "局", "所", "院", "银行", "支行", "街道", "社区",
)

# jieba 分词懒加载缓存（全局只初始化一次）。r332 起取代 thulac。
_seg_words = None


def _get_segmenter():
    """懒加载 jieba；仅第一次调用时初始化，失败返回 None（降级纯规则）。"""
    global _seg_words
    if _seg_words is not None:
        return _seg_words
    try:
        import jieba
        try:
            jieba.setLogLevel(60)
        except Exception:
            pass
        _seg_words = jieba
    except Exception:
        _seg_words = None
    return _seg_words


def _segment(text: str) -> List[str]:
    seg = _get_segmenter()
    if seg is None:
        return []
    try:
        # jieba.cut 返回词字符串；thulac 旧版返回的 (词,词性) 元组已随 r332 移除。
        return [w for w in seg.cut(text) if isinstance(w, str) and w]
    except Exception:
        return []


def suggest(pair: ReviewPair, *, enabled: bool = False,
            use_segment: bool = False, use_thulac: bool = False) -> Optional[ReviewSuggestion]:
    """对单条 ReviewPair 生成 AI 辅助建议；默认关，未启用抛 ReviewAiDisabled。

    Args:
        pair: 复核条目（只读，绝不修改）。
        enabled: 是否启用（对应 GUI 勾选框）；False 直接拒绝。
        use_segment: 是否启用 jieba 分词二次提示（默认关，纯规则已覆盖多数场景）。
        use_thulac: 旧参数名兼容别名（r332 起等同 use_segment）。

    Returns:
        建议对象，或 None（无特别提示）。绝不抛非预期异常到主链路。
    """
    if not enabled:
        raise ReviewAiDisabled("AI 辅助建议未启用（需显式勾选）")

    t = pair.type
    orig = pair.original or ""

    # 1) 审判人员姓名：据最高法裁判公开规则通常应保留（不隐名）。
    if t == OFFICER_NAME:
        return ReviewSuggestion(
            LEVEL_INFO, "审判人员姓名",
            "据最高法裁判公开规则，审判人员姓名通常应保留；"
            "如本案确需脱敏，请保持默认或改「自定义」。",
            recommended=ReviewDecision.RESTORE)

    # 2) 案号：默认已脱敏，通常保持。
    if t == CASE_NO:
        return ReviewSuggestion(
            LEVEL_INFO, "案号",
            "案号默认已脱敏处理；如需在内部核对时还原，可选「授权回填」。",
            recommended=ReviewDecision.KEEP)

    # 3) 姓名类：长度与混杂检测。
    if t in NAME_ENTITY_TYPES:
        # 数字混杂 -> 疑似姓名 + 编号粘连。
        if any(ch.isdigit() for ch in orig):
            return ReviewSuggestion(
                LEVEL_WARN, "疑似编号混杂",
                "原文含数字，疑似姓名与编号/证件片段粘连，建议人工拆分后再决定。",
                recommended=None)
        if len(orig) <= 2:
            return ReviewSuggestion(
                LEVEL_WARN, "短姓名易误判",
                "归一化后仅 %d 字，识别器可能误判；建议人工确认是否真为姓名。"
                % len(orig),
                recommended=None)
        if len(orig) > 24:
            return ReviewSuggestion(
                LEVEL_WARN, "原文过长",
                "归一化后 %d 字，疑似多实体粘连，建议人工拆分复核。" % len(orig),
                recommended=None)

    # 4) jieba 分词二次提示：人名中出现地名 / 机构片段。
    if (use_segment or use_thulac) and t in NAME_ENTITY_TYPES:
        toks = _segment(orig)
        if toks:
            hits = [w for w in toks if any(h in w for h in _PLACE_ORG_HINTS)]
            if hits:
                return ReviewSuggestion(
                    LEVEL_WARN, "疑似非纯净姓名",
                    "分词发现疑似地名/机构片段：%s；可能不是纯净姓名，建议人工确认。"
                    % "、".join(hits[:5]),
                    recommended=None)

    # 默认：无特别提示。
    return None


def suggest_all(pairs: List[ReviewPair], *, use_segment: bool = False, use_thulac: bool = False
                ) -> Dict[int, ReviewSuggestion]:
    """批量生成建议（enabled 恒为 True），返回 {行号: 建议}。

    逐条 fail-soft：单条异常不影响其余；返回实际有建议的行（无提示的行不出现）。
    """
    out: Dict[int, ReviewSuggestion] = {}
    for i, p in enumerate(pairs):
        try:
            s = suggest(p, enabled=True, use_segment=use_segment, use_thulac=use_thulac)
        except Exception:
            continue
        if s is not None:
            out[i] = s
    return out

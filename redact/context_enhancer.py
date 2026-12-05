"""r150 P1：上下文消歧增强器（仿 Presidio ContextAwareEnhancer）。

在 _boost_by_context（仅提分）基础上增加降分能力：
  · 提分：候选左侧窗口命中类型专属标签词 → score += 0.25（上限 1.0）
  · 降分：候选区间被另一类型强标签词覆盖 → score -= 0.20（下限 0.30）
  · 消歧：「苹果公司」NER 标 ORG 但左侧有「水果」→ 降分；
    「张三丰」NER 标 PERSON 但左侧有「《」书名号 → 降分

校验和三态（validate_result 语义）：
  True  → 校验通过，提分至 1.0（强类型确认）
  False → 校验失败，丢弃候选（误报杀手）
  None  → 无法判断，保留原分（交给仲裁）
"""
from __future__ import annotations

from typing import Dict, List, Tuple

# 降分语境词——出现这些词时，对应类型的候选应降分
_AMBIGUITY_DOWNGRADE: Dict[str, Tuple[str, ...]] = {
    # PERSON 降分：左侧有书名号/引号 → 可能是书名/文章名
    "PERSON": ("《", "「", "『", "“", "『", "〉", "》", "」", "』"),
    # ORG 降分：左侧有动词/量词 → 可能是普通名词
    "ORG": ("种植", "生产", "加工", "销售", "食用", "含有", "富含"),
    # ADDRESS 降分：左侧有数字+量词 → 可能是数量而非地址
    "ADDRESS": ("平方米", "立方米", "公斤", "吨", "升", "米", "厘米"),
}

# 提分标签词（复用 engine._CONTEXT_LABELS，此处独立定义避免循环导入）
_BOOST_LABELS: Dict[str, Tuple[str, ...]] = {
    "ID_CARD": ("身份证", "证件号", "证号", "身份證"),
    "OFFICER_ID": ("执法证号", "执法证件号", "警号", "工作证号"),
    "PHONE": ("电话", "手机", "联系电话", "手机号码", "手机号", "号码"),
    "PERSON": ("姓名", "当事人", "嫌疑人", "被处罚人", "被执行人", "法定代表人",
               "负责人", "联系人", "户主", "买受人"),
    "OFFICER_NAME": ("执法人员", "办案人", "调查人", "询问人", "记录人", "检查人"),
    "ADDRESS": ("地址", "住址", "住所地", "住所", "户籍地", "居住地", "现住"),
    "USCC": ("统一社会信用代码", "信用代码", "税号", "纳税人识别号"),
    "BANK_CARD": ("银行卡", "卡号", "账号", "银行账号"),
    "ACCOUNT": ("账号", "账户", "银行账号", "开户"),
    "EMAIL": ("邮箱", "电子邮件", "邮件"),
    "PLATE": ("车牌", "号牌"),
    "PASSPORT": ("护照", "通行证"),
    "CASE_NO": ("案号", "案号：", "案号:"),
    "DOC_NO": ("文书号", "编号", "证据编号", "登记号"),
}

_WINDOW = 12  # 候选边界向两侧延展的字符数
_BOOST_DELTA = 0.25
_DOWNGRADE_DELTA = 0.20
_MIN_SCORE = 0.30


class ContextEnhancer:
    """上下文消歧增强器：提分 + 降分 + 校验和三态。

    与 engine._boost_by_context 的关系：
      · 本类是独立模块，可单独测试；
      · engine 侧调用本类替代原有 _boost_by_context（向后兼容）；
      · 原有 _boost_by_context 仅提分，本类增加降分能力。
    """

    name = "context_enhancer"

    def __init__(self):
        pass

    def enhance(
        self,
        text: str,
        candidates: List["object"],
        checksum_validator=None,
    ) -> List["object"]:
        """对候选列表做上下文增强（提分+降分+校验和三态）。

        Args:
            text: folded 文本
            candidates: Candidate 列表（原地修改 score）
            checksum_validator: 可选校验和函数 (text, entity_type) -> True/False/None

        Returns:
            增强后的候选列表（过滤掉校验失败 False 的候选）
        """
        out: List["object"] = []
        for c in candidates:
            score = self._apply_context(text, c)
            # 校验和三态——仅对 NER 来源候选做校验和（规则层已做校验）
            if checksum_validator is not None and getattr(c, "source", "") == "ner":
                cs_result = checksum_validator(text[c.start:c.end], c.type)
                if cs_result is False:
                    continue  # 校验失败 → 丢弃
                if cs_result is True:
                    score = 1.0  # 校验通过 → 提分至满分
                # None → 保留原分
            c.score = score
            out.append(c)
        return out

    def _apply_context(self, text: str, c: "object") -> float:
        """上下文提分 + 降分。"""
        score = c.score

        # 提分：左侧窗口命中类型专属标签词
        labels = _BOOST_LABELS.get(c.type)
        if labels:
            win = text[max(0, c.start - _WINDOW):c.start]
            if any(lab in win for lab in labels):
                score = min(1.0, score + _BOOST_DELTA)

        # 降分：候选区间内/紧邻区命中降分语境词
        downgrade_words = _AMBIGUITY_DOWNGRADE.get(c.type)
        if downgrade_words:
            win = text[max(0, c.start - _WINDOW):min(len(text), c.end + _WINDOW)]
            if any(w in win for w in downgrade_words):
                score = max(_MIN_SCORE, score - _DOWNGRADE_DELTA)

        return score

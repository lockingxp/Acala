"""r150 P2：反馈数据收集管道。

从审计结果收集误标样本（漏检/误报），生成 LoRA 微调训练数据。
仿 Presidio 无内置反馈机制——本模块自建反馈闭环。

⚠ r933（外部审计）隐私警告：本模块输出含**原文片段明文**（text 字段与
实体位置），落盘在 feedback_data/*.jsonl。该目录已入 .gitignore，但
仍须当作敏感数据对待：严禁提交、严禁放入网盘同步目录；训练完成后
按映射表同级别（可重识别核心资产）保管或销毁。本模块未接入任何默认
链路，仅开发期显式调用。

数据格式（JSON Lines）：
  {"text": "原文", "labels": [{"start": 0, "end": 3, "type": "PERSON"}], "source": "audit_r150"}

来源：
  · review 桶（低置信命中）→ 人工复核后确认/驳回 → 正例/误报
  · suspect 桶（校验失败疑似）→ 人工确认后补录 → 正例
  · detected 桶中 score < 0.8 → 低置信正例
  · 漏检：人工补录的 manual_keys → 补充负例/正例
"""
from __future__ import annotations

import json
import os
from typing import List, Optional

# 训练数据输出目录
_FEEDBACK_DIR = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "feedback_data"
)


class FeedbackCollector:
    """从引擎审计结果收集训练样本。

    用法：
        collector = FeedbackCollector()
        collector.collect(engine, text, mapping)
        samples = collector.dump("audit_r150")
    """

    name = "feedback_collector"

    def __init__(self, output_dir: Optional[str] = None):
        self._output_dir = output_dir or _FEEDBACK_DIR
        self._samples: List[dict] = []
        self._round = 0

    def collect(
        self,
        text: str,
        engine: "object",
        mapping: "object",
        round_num: int = 0,
    ) -> None:
        """从引擎 detected/review/suspect 三桶收集样本。

        Args:
            text: 原文（folded 空间）
            engine: RedactionEngine 实例（有 detected/review/suspect）
            mapping: MappingStore 实例（有 manual_keys）
            round_num: 审计轮次
        """
        self._round = round_num

        # 1. review 桶——低置信命中（人工复核后确认=正例/驳回=误报）
        for etype, items in engine.review.items():
            for plain, value, score, source in items:
                if score >= 0.5:
                    # 低置信但高于 0.5 → 正例
                    self._add_sample(text, etype, plain, "review_positive")
                else:
                    # 极低置信 → 误报候选
                    self._add_sample(text, etype, plain, "review_negative")

        # 2. suspect 桶——校验失败疑似（人工确认后补录=正例）
        for etype, items in engine.suspect.items():
            for plain, score in items:
                self._add_sample(text, etype, plain, "suspect_review")

        # 3. detected 桶中低置信——软识别正例
        for etype, items in engine.detected.items():
            for plain, value, source, score in items:
                if source == "ner" and score < 0.8:
                    self._add_sample(text, etype, plain, "ner_low_conf")

        # 4. manual_keys——人工补录的漏检（负例→正例转换）
        manual_keys = getattr(mapping, "manual_keys", None)
        if manual_keys:
            for key in manual_keys:
                # key 可能是人名/机构/地址等
                self._add_sample(text, "MANUAL", key, "manual_catch")

    def _add_sample(self, text: str, etype: str, plain: str, source: str) -> None:
        """添加一条训练样本。"""
        # 查找实体在原文中的位置
        start = text.find(plain)
        if start < 0:
            return
        self._samples.append({
            "text": text,
            "labels": [{"start": start, "end": start + len(plain), "type": etype}],
            "source": source,
            "round": self._round,
        })

    def dump(self, tag: str = "audit") -> str:
        """导出训练数据 JSON Lines 文件。"""
        os.makedirs(self._output_dir, exist_ok=True)
        fname = f"feedback_{tag}_r{self._round}.jsonl"
        fpath = os.path.join(self._output_dir, fname)
        with open(fpath, "w", encoding="utf-8") as f:
            for s in self._samples:
                f.write(json.dumps(s, ensure_ascii=False) + "\n")
        return fpath

    @property
    def sample_count(self) -> int:
        return len(self._samples)

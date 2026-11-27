# -*- coding: utf-8 -*-
"""可识别性自检：准标识符组合唯一性扫描（J-0033）。

为什么需要
----------
国标 GB/T（TC260 匿名化实践指南）要求匿名化须同时满足「不可单独挑出、
不可链接、不可推断」三条件；国卫规划发 2026-6 号文要求医疗机构每季度做
可识别性测试。产品的 mosaic_risk 已覆盖「不可链接」，pseudonym_guard 覆盖
复原规则性，本模块补上「不可单独挑出」——即 k-匿名意义下的 **k=1 检测**：
若某组准标识符组合在材料集合里只出现一次，持有者即可凭该组合把该记录
单独挑出来，存在再识别风险。

纯只读：扫描一组脱敏产物文本，不改写任何文件、不联网、零新依赖。
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional, Sequence

# 准标识符模式（与 mosaic_risk 同口径，保守只认形态明确的）
_PATTERNS = {
    "日期": re.compile(r"(?:19|20)\d{2}[年./-]\d{1,2}[月./-]\d{1,2}日?"),
    "地区": re.compile(r"[\u4e00-\u9fff]{2,8}(?:省|市|区|县|镇|街道)"),
    "性别": re.compile(r"(?:男|女)(?:性)?(?=[\s，,、]|$)"),
}

# r390：地区匹配常吃掉前缀动词（"住北京市朝阳区"），剥掉常见前缀
_VERB_PREFIXES = ("住", "在", "于", "至", "到", "去", "来", "居")


def _clean(value: str) -> str:
    v = value.strip()
    for p in _VERB_PREFIXES:
        if v.startswith(p) and len(v) > len(p) + 1:
            v = v[len(p):]
            break
    return v.strip()


@dataclass
class IdentifiabilityReport:
    """可识别性自检结论。"""

    files: int = 0
    records: int = 0
    unique_combos: list[tuple[str, str]] = field(default_factory=list)
    risk: str = "低"
    suggestions: list[str] = field(default_factory=list)

    @property
    def level(self) -> int:
        return {"低": 0, "中": 1, "高": 2}.get(self.risk, 0)

    def render(self) -> str:
        lines = ["=" * 56, "可识别性自检：准标识符唯一性（J-0033）", "=" * 56]
        lines.append(f"扫描材料 {self.files} 份，抽得准标识符组合 {self.records} 组")
        if self.unique_combos:
            lines.append(f"可单独挑出的组合（k=1）：{len(self.unique_combos)} 组")
            for combo, where in self.unique_combos[:12]:
                lines.append(f"  · {combo} —— 仅见于 {where}")
            if len(self.unique_combos) > 12:
                lines.append(f"  · ……另有 {len(self.unique_combos) - 12} 组")
        else:
            lines.append("可单独挑出的组合（k=1）：无")
        lines.append(f"可识别性风险：{self.risk}")
        for s in self.suggestions:
            lines.append(f"  · {s}")
        lines.append("说明：本报告为只读启发式扫描，不替代人工可识别性评估；"
                     "k=1 组合越多，集合越接近国标「不可单独挑出」红线。")
        return "\n".join(lines)


def assess_texts(texts: Iterable[tuple[str, str]]) -> IdentifiabilityReport:
    """扫描一组产物文本，统计准标识符组合的唯一性（k=1 检测）。

    r390 修复：准标识符组合只在**同一段（句号/分号/换行分隔的自然段）内
    共现**时生成——k-匿名的准标识符多元组以"同一记录/同一人"为单位，
    旧的全文笛卡尔积会把多当事人卷宗里"原告的地区"与"被告的日期"凑成
    虚假组合，产生假 k=1、系统性高估再识别风险。段内共现是"同一记录"
    的保守代理：同段共现的属性才可能属于同一人，跨段不凑对。

    Args:
        texts: (文件名, 文本) 对的可迭代对象。

    Returns:
        IdentifiabilityReport：k=1 组合清单 + 风险分级。
    """
    rep = IdentifiabilityReport()
    combos: dict[str, list[str]] = defaultdict(list)
    for name, text in texts:
        rep.files += 1
        # r390：按句号/分号/换行切段，逐段提取准标识符
        segments = re.split(r"[。；;！!？?\n]", text or "")
        seg_findings: list[dict[str, list[str]]] = []
        for seg in segments:
            found: dict[str, list[str]] = {}
            for label, pat in _PATTERNS.items():
                hits = [_clean(v) for v in (m.group(0) for m in pat.finditer(seg))]
                hits = [h for h in hits if h]
                if hits:
                    found[label] = sorted(set(hits))
            if len(found) >= 2:
                seg_findings.append(found)
        # 只在段内同时出现 >=2 类准标识符时才构成可挑出组合（单类不极化）
        for found in seg_findings:
            labels = sorted(found)
            for a in found[labels[0]]:
                for b in found[labels[1]]:
                    key = f"{labels[0]}={a} + {labels[1]}={b}"
                    combos[key].append(str(name))
                    rep.records += 1
            # 第三类参与时补充一组三要素组合
            if len(labels) >= 3:
                for a in found[labels[0]]:
                    for b in found[labels[1]]:
                        for c in found[labels[2]]:
                            key = f"{labels[0]}={a} + {labels[1]}={b} + {labels[2]}={c}"
                            combos[key].append(str(name))
                            rep.records += 1

    for key, where in combos.items():
        if len(where) == 1:
            rep.unique_combos.append((key, where[0]))

    total = len(combos)
    uniq = len(rep.unique_combos)
    if uniq >= 5 or (total and uniq / total >= 0.6):
        rep.risk = "高"
        rep.suggestions.append("集合内多数准标识符组合唯一，接近国标「不可单独挑出」红线，"
                               "建议泛化日期/地区或扩大集合规模后重测。")
    elif uniq >= 1:
        rep.risk = "中"
        rep.suggestions.append("存在可单独挑出的准标识符组合，"
                               "建议结合访问范围评估是否需泛化处理。")
    else:
        rep.suggestions.append("未发现准标识符唯一组合；"
                               "本结论仅基于文本形态扫描，不替代人工评估。")
    return rep


def assess_files(paths: Sequence[str], encoding: str = "utf-8") -> IdentifiabilityReport:
    """从文件路径读文本并自检（只读；读取失败的文件跳过）。"""
    import os
    pairs: list[tuple[str, str]] = []
    for p in paths:
        try:
            with open(p, encoding=encoding, errors="replace") as fh:
                pairs.append((os.path.basename(p), fh.read()))
        except Exception:  # noqa: BLE001
            continue
    return assess_texts(pairs)


def build_parser() -> Any:
    """CLI 参数解析。"""
    import argparse
    p = argparse.ArgumentParser(description="可识别性自检：准标识符唯一性（只读）")
    p.add_argument("files", nargs="*", help="脱敏产物文本文件（可多个）")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    """命令行入口：0=低风险，1=中风险，2=高风险。"""
    args = build_parser().parse_args(argv)
    rep = assess_files(args.files)
    print(rep.render())
    return rep.level


if __name__ == "__main__":
    raise SystemExit(main())

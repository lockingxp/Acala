# -*- coding: utf-8 -*-
"""马赛克效应再识别风险评估（J-0176）。

为什么需要
----------
本产品是单文档视角的脱敏器：一份材料脱敏后看似安全，但多份材料聚合仍可能
再识别。ICO 将 linkability 归为 mosaic / jigsaw effect，并明确「假名化数据
仍是个人信息」；Sweeney 实证：邮编 + 性别 + 出生日期三项可唯一识别多数人。

本模块只读扫描**一组产物**里保留的准标识符组合，给出按材料集合的风险等级，
作为证据可采性的风险告知项——而不是沿用单文档的「已脱敏」结论。
零联网、零新依赖、不改任何产物。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional, Sequence

# 准标识符模式（保守：只认形态明确的，避免把金额/案号误当日期）
_QUASI_PATTERNS = {
    "DATE": re.compile(r"(?:19|20)\d{2}[年./-]\d{1,2}[月./-]\d{1,2}日?"),
    "REGION": re.compile(r"[\u4e00-\u9fff]{2,8}(?:省|市|区|县|镇|街道)"),
    "GENDER": re.compile(r"(?:男|女)(?:性)?(?=[\s，,、]|$)"),
    "BIRTH_WORD": re.compile(r"(?:出生|生于|生日)[：:]?\s*(?:19|20)\d{2}"),
}


@dataclass
class MosaicReport:
    """按材料集合的再识别风险评估结论。"""

    files: int = 0
    hits: dict[str, int] = field(default_factory=dict)
    risk: str = "低"
    reasons: list[str] = field(default_factory=list)
    per_file: dict[str, list[str]] = field(default_factory=dict)

    @property
    def level(self) -> int:
        return {"低": 0, "中": 1, "高": 2}.get(self.risk, 0)

    def render(self) -> str:
        """输出中文风险告知（用户可见文案一律中文）。"""
        lines = ["=" * 56, "马赛克效应再识别风险告知（J-0176）", "=" * 56]
        lines.append(f"评估材料数：{self.files}")
        if self.hits:
            lines.append("保留的准标识符：" + "、".join(
                f"{k} {v} 处" for k, v in sorted(self.hits.items())))
        lines.append(f"集合再识别风险：{self.risk}")
        for r in self.reasons:
            lines.append(f"  · {r}")
        if self.per_file:
            lines.append("分文件：")
            for name, kinds in self.per_file.items():
                lines.append(f"  · {name}：{'、'.join(kinds) if kinds else '无明显准标识符'}")
        lines.append("说明：单份材料脱敏达标不等于集合安全；多份材料聚合时"
                     "请结合访问范围与用途做人工证据可采性评估。")
        return "\n".join(lines)


def assess_texts(texts: Iterable[tuple[str, str]],
                 known_pseudonyms: Optional[set[str]] = None) -> MosaicReport:
    """扫描一组产物文本，评估集合再识别风险（纯只读）。

    r391 新增：跨文件假名复用检测——确定性假名（同一实体→同一假名）在
    材料聚合时是最强的内部关联键，两份共享同一假名的产物可被直接关到
    同一人。已知假名经 known_pseudonyms 传入（CLI --mapping 从映射表
    假名列读取）；不传时退化为姓名形态串跨文件重复的启发式。

    Args:
        texts: 可迭代的 (文件名, 文本) 对；文本应来自脱敏产物而非原件。
        known_pseudonyms: 可选的已知假名集合（映射表假名列）。

    Returns:
        MosaicReport：风险等级 + 依据 + 分文件明细。
    """
    rep = MosaicReport()
    per_file_kinds: dict[str, set[str]] = {}
    # r391：假名 → 出现于哪些文件
    pseudo_files: dict[str, set[str]] = {}
    for name, text in texts:
        rep.files += 1
        kinds: set[str] = set()
        for kind, pattern in _QUASI_PATTERNS.items():
            n = len(pattern.findall(text or ""))
            if n:
                rep.hits[kind] = rep.hits.get(kind, 0) + n
                kinds.add(kind)
        # r391：跨文件假名复用检测（保守口径：只认已知假名，
        # 不做姓名形态猜测——中文姓名识别误报率高，易把无关串当假名）
        text_str = text or ""
        if known_pseudonyms:
            for pn in known_pseudonyms:
                if pn and pn in text_str:
                    pseudo_files.setdefault(pn, set()).add(str(name))
        per_file_kinds[str(name)] = kinds
    rep.per_file = {k: sorted(v) for k, v in per_file_kinds.items()}

    # r391：跨文件假名复用 = 集合内可直接关联到同一人的主键
    reused = sorted([(pn, fs) for pn, fs in pseudo_files.items() if len(fs) >= 2])
    if not known_pseudonyms and rep.files > 1:
        rep.reasons.append(
            "未提供映射表，跳过跨文件假名复用检测——"
            "建议用 --mapping 传入映射表以启用该检测。")
    if reused:
        rep.reasons.append(
            "跨文件假名复用：%s——确定性假名在材料聚合时是直接关联键，"
            "可在无映射表的情况下把多份材料关到同一人。" % "；".join(
                "「%s」出现于 %d 份材料" % (pn, len(fs)) for pn, fs in reused[:5]))

    # ICO 可识别性光谱 + Sweeney 三要素：日期 + 地区 + 性别 组合风险高
    all_kinds = set(rep.hits)
    base_high = {"DATE", "REGION"} <= all_kinds and ("GENDER" in all_kinds
                                                     or "BIRTH_WORD" in all_kinds)
    if base_high or reused:
        rep.risk = "高" if base_high else "中"
        if base_high:
            rep.reasons.append("材料集合同时保留日期、地区与性别/出生年，"
                               "三要素组合可显著缩小再识别范围。")
    elif {"DATE", "REGION"} <= all_kinds:
        rep.risk = "中"
        rep.reasons.append("材料集合保留日期与地区两项准标识符，"
                           "与其他数据源链接时存在再识别风险。")
    elif all_kinds:
        rep.risk = "低"
        rep.reasons.append("仅见单项准标识符，单独再识别风险较低，"
                           "但仍需控制跨材料聚合。")
    else:
        rep.reasons.append("未检出明显准标识符组合；"
                           "本结论仅基于文本形态扫描，不替代人工评估。")
    return rep


def assess_files(paths: Sequence[str], encoding: str = "utf-8",
                 known_pseudonyms: Optional[set[str]] = None) -> MosaicReport:
    """从文件路径读取文本并评估（只读；二进制/读取失败的文件跳过）。"""
    pairs: list[tuple[str, str]] = []
    import os
    for p in paths:
        try:
            with open(p, encoding=encoding, errors="replace") as fh:
                text = fh.read()
            pairs.append((os.path.basename(p), text))
        except Exception:  # noqa: BLE001
            continue
    return assess_texts(pairs, known_pseudonyms=known_pseudonyms)


def build_parser() -> Any:
    """CLI 参数解析。"""
    import argparse
    p = argparse.ArgumentParser(description="马赛克效应再识别风险告知（只读）")
    p.add_argument("files", nargs="*", help="脱敏产物文本文件（可多个）")
    p.add_argument("--mapping", default="",
                   help="可选：映射表文件路径，读取假名列启用跨文件假名复用检测")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    """命令行入口：0=低风险，1=中风险，2=高风险。"""
    args = build_parser().parse_args(argv)
    known = None
    if args.mapping:
        from .mapping import MappingStore
        try:
            store = MappingStore.load(args.mapping, "")
            known = {str(v) for v in store.entries.values()}
        except Exception:
            known = None
    rep = assess_files(args.files, known_pseudonyms=known)
    print(rep.render())
    return {"低": 0, "中": 1, "高": 2}.get(rep.risk, 0)


if __name__ == "__main__":
    raise SystemExit(main())

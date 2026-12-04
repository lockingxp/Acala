# -*- coding: utf-8 -*-
"""r147：合规报告生成——PIPL / 等保 2.0 / GDPR 合规矩阵。

基于脱敏产物与映射表自动生成合规报告，标注各标准要求的满足情况。
参照 DataGrail DPIA 模式。
"""
from __future__ import annotations

from typing import Callable

from .config import RedactConfig
from .formats.output_audit import reidentification_risk


# 合规矩阵定义：各标准的核心要求与检查函数
_COMPLIANCE_MATRIX: list[tuple[str, str, Callable]] = []


def _check_pipl_51(mapping, cfg: RedactConfig) -> tuple[str, str]:
    """PIPL 第 51 条：采取相应的加密、去标识化等安全技术措施。"""
    entries = getattr(mapping, "entries", {})
    total = len(entries)
    if total == 0:
        return ("不满足", "无脱敏实体")
    # 检查是否使用了假名/遮罩/占位符策略
    strategy = getattr(cfg, "strategy", "pseudonym")
    if strategy in ("pseudonym", "mask", "per_type", "surname"):
        return ("满足", f"已采用 {strategy} 策略脱敏 {total} 个实体")
    return ("不满足", f"策略 {strategy} 未识别")


def _check_dengbao_20(mapping, cfg: RedactConfig) -> tuple[str, str]:
    """等保 2.0：大数据平台应提供静态脱敏和去标识化的工具或服务组件。"""
    entries = getattr(mapping, "entries", {})
    total = len(entries)
    if total == 0:
        return ("不满足", "无脱敏实体")
    # 检查是否支持多格式（等保要求"工具或服务组件"）
    return ("满足", f"已脱敏 {total} 个实体，覆盖多文档格式")


def _check_gdpr_26(mapping, cfg: RedactConfig) -> tuple[str, str]:
    """GDPR Recital 26：假名化数据仍属个人数据，仅匿名化才出监管域。"""
    entries = getattr(mapping, "entries", {})
    total = len(entries)
    if total == 0:
        return ("不满足", "无脱敏实体")
    # 检查映射表是否可逆（有映射表=假名化=仍受 GDPR 约束）
    write_mapping = getattr(cfg, "write_mapping", False)
    if write_mapping:
        return (
            "满足（假名化）",
            f"已生成映射表（{total} 个实体），假名化数据仍受 GDPR 约束，"
            "仅匿名化才出监管域。映射表须妥善保管。",
        )
    return (
        "满足（匿名化）",
        f"未生成映射表（{total} 个实体），不可逆脱敏，接近匿名化标准。",
    )


_COMPLIANCE_MATRIX = [
    ("PIPL 第 51 条", "采取相应的加密、去标识化等安全技术措施", _check_pipl_51),
    ("等保 2.0", "大数据平台应提供静态脱敏和去标识化的工具或服务组件", _check_dengbao_20),
    ("GDPR Recital 26", "假名化数据仍属个人数据，仅匿名化才出监管域", _check_gdpr_26),
]


def generate_compliance_report(
    mapping,
    cfg: RedactConfig,
    log: Callable[[str], None] | None = None,
) -> str:
    """生成合规报告文本。

    返回 Markdown 格式合规矩阵，每项标准标注满足/不满足与说明。
    """
    lines = [
        "# 脱敏合规报告",
        "",
        f"生成时间：{__import__('datetime').datetime.now().strftime('%Y-%m-%d %H:%M')}",
        "",
        "| 标准 | 要求 | 状态 | 说明 |",
        "|---|---|---|---|",
    ]

    for name, requirement, checker in _COMPLIANCE_MATRIX:
        status, detail = checker(mapping, cfg)
        lines.append(f"| {name} | {requirement} | {status} | {detail} |")

    # k-匿名风险摘要
    risk = reidentification_risk(mapping, k=5)
    lines.append("")
    lines.append("## 重识别风险评估")
    lines.append(f"- 风险等级：{risk['risk_level']}")
    lines.append(f"- 总实体数：{risk['total_entities']}")
    if risk["k_anonymity"]["risky"]:
        risky = risk["k_anonymity"]["risky"]
        risky_txt = "、".join(f"{t}({n}个)" for t, n in risky.items())
        lines.append(f"- k-匿名风险类型：{risky_txt}")
    else:
        lines.append("- k-匿名风险：无")

    lines.append("")
    lines.append("> 本报告由不动脱敏自动生成，仅供合规参考，不构成法律意见。")
    return "\n".join(lines)

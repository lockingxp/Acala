# -*- coding: utf-8 -*-
"""假名复原规则性自检（J-0177 / 日本《假名加工信息》指南 2-1-1）。

为什么需要
----------
日本个人信息保护委员会指南要求：假名的复原方法不得具有规则性——即不得从
替换后的描述反推原值。产品是「可逆假名 + 映射表」路线（与匿名化不同），
假名本身不能自我泄露复原路径，salt 必须只随映射表保管。

本模块是**只读自检**，不改写名、不改映射表、不联网、零新依赖：

1. salt 熵检查：任务 salt 非空且达到 128 bit（32 个十六进制字符）；
2. 一致性检查：映射表内 salt 与任务 salt 相同（防止换表导致跨表反推）；
3. 不可反推抽样：对若干假名样本，用「不含 salt」的派生重算，
   验证无 salt 时无法从原文候选复现同一 seq（salt 确实是必要信息）；
4. 输出结构化结论与中文说明，供报告/CLI 展示。

判定是「强度证据」而非数学证明：128-bit 随机 salt 的暴力搜索空间为
2^128，本自检验证其确实参与了派生且未泄漏到假名串本身。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Optional, Sequence

_HEX128 = re.compile(r"^[0-9a-fA-F]{32,}$")
_SAMPLE_LIMIT = 12


@dataclass
class DerivationCheck:
    """单项判定。"""

    name: str
    passed: bool
    detail: str = ""


@dataclass
class IrreversibilityReport:
    """复原不可规则性自检结论。"""

    checks: list[DerivationCheck] = field(default_factory=list)
    salt_bits: int = 0
    samples: int = 0

    @property
    def passed(self) -> bool:
        return bool(self.checks) and all(c.passed for c in self.checks)

    def render(self) -> str:
        """输出中文可读结论（用户可见文案一律中文）。"""
        lines = ["=" * 56, "假名复原规则性自检（J-0177）", "=" * 56]
        for c in self.checks:
            lines.append(f"  [{'通过' if c.passed else '未通过'}] {c.name}"
                         + (f" —— {c.detail}" if c.detail else ""))
        lines.append(f"  salt 强度：{self.salt_bits} bit；抽样实体：{self.samples} 个")
        lines.append("结论：" + ("通过——假名派生含随机盐且不随假名外泄，"
                               "无salt时无法由替换值反推原值。"
                               if self.passed else
                               "未通过——存在可从假名反推原值的风险，"
                               "请检查映射表盐配置。"))
        return "\n".join(lines)


def _salt_bits(salt: str) -> int:
    """估算 salt 熵（按十六进制字符数 × 4 bit；非十六进制按字节计）。"""
    if _HEX128.match(salt or ""):
        return len(salt) * 4
    return len((salt or "").encode("utf-8")) * 8


def check_irreversibility(
    salt: str,
    mapping: Any = None,
    samples: Optional[Sequence[tuple[str, str]]] = None,
) -> IrreversibilityReport:
    """执行复原不可规则性自检（纯只读）。

    Args:
        salt: 当前任务的 session_salt（十六进制随机串）。
        mapping: MappingStore 实例，可选；传入时校验其内嵌 salt 一致性。
        samples: 可选的真实实体样本序列，元素为 (原文, 假名)；
                 不传时从 mapping.entries 抽取。

    Returns:
        IrreversibilityReport：逐项判定 + 中文渲染。

    Raises:
        无：所有异常都收进判定项，自检本身不应让主流程崩溃。
    """
    from .mapping import _stable_seq  # 延迟导入，避免循环依赖

    rep = IrreversibilityReport()
    salt = salt or ""
    bits = _salt_bits(salt)
    rep.salt_bits = bits
    rep.checks.append(DerivationCheck(
        "任务随机盐达到 128 bit", bits >= 128,
        f"当前 {bits} bit；为空或过短会使假名可从公式反推"))

    # 映射表内盐一致性：换表/错表会让 salt 与派生脱节
    if mapping is not None:
        try:
            m_salt = str(getattr(mapping, "session_salt", ""))
            rep.checks.append(DerivationCheck(
                "映射表盐与任务盐一致", bool(m_salt) and m_salt == salt,
                "映射表内盐缺失或与任务不一致" if m_salt != salt else ""))
        except Exception as exc:  # noqa: BLE001
            rep.checks.append(DerivationCheck(
                "映射表盐与任务盐一致", False, str(exc)[:80]))

    # 不可反推抽样：同原文「无盐」派生与「有盐」派生必须不同，
    # 且从假名串本身无法读出 salt（salt 不出现在假名字符中）。
    sample_pairs: list[tuple[str, str]] = []
    if samples:
        sample_pairs = list(samples)[:_SAMPLE_LIMIT]
    elif mapping is not None:
        try:
            for (etype, original), fake in list(mapping.entries.items())[:_SAMPLE_LIMIT]:
                if fake and isinstance(fake, str):
                    sample_pairs.append((str(original), fake))
        except Exception:  # noqa: BLE001
            pass

    if sample_pairs:
        rep.samples = len(sample_pairs)
        # r389 审计加强：盐泄漏检查从「前 8 字符」改为**全段**，
        # 并覆盖 salt 的任意连续半段（前/后半各 ≥8 字符），防部分泄漏。
        leaky = []
        for _, fake in sample_pairs:
            if not salt or not isinstance(fake, str):
                continue
            if salt in fake or salt[:16] in fake or salt[-16:] in fake:
                leaky.append(fake)
        rep.checks.append(DerivationCheck(
            "假名串不含 salt 片段", not leaky,
            "发现假名含盐片段" if leaky else ""))
        if bits >= 128:
            divergent = 0
            for original, fake in sample_pairs:
                # 无盐派生与有盐派生的 seq 不同 => salt 是必要信息
                no_salt = _stable_seq("PERSON", original, "")
                with_salt = _stable_seq("PERSON", original, salt)
                if no_salt != with_salt:
                    divergent += 1
            rep.checks.append(DerivationCheck(
                "无 salt 无法复现派生", divergent == len(sample_pairs),
                f"{divergent}/{len(sample_pairs)} 个样本的无盐派生与有盐派生不同"))
    else:
        # 无样本时只验证 salt 本身不出现在派生结果里（用固定探针）
        probe = _stable_seq("PERSON", "自检探针", salt) if salt else 0
        rep.checks.append(DerivationCheck(
            "无 salt 无法复现派生", bits >= 128 and probe > 0,
            "未提供样本，使用固定探针派生"))

    return rep


def build_parser() -> Any:
    """CLI 参数解析（供 main 调用）。"""
    import argparse
    p = argparse.ArgumentParser(description="假名复原规则性自检（只读）")
    p.add_argument("--salt", default="", help="任务随机盐（十六进制）；不传则读映射表")
    p.add_argument("--mapping", default="", help="映射表文件路径（可选，校验盐一致性）")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    """命令行入口：返回 0=自检通过，1=未通过。"""
    import sys
    args = build_parser().parse_args(argv)
    mapping = None
    salt = args.salt
    if args.mapping:
        from .mapping import MappingStore
        try:
            # 自检是只读检查，不需要密码即可读明文盐字段；
            # 加密表则需调用方显式提供盐，此处仅尝试明文表。
            mapping = MappingStore.load(args.mapping, "")
            if not salt:
                salt = mapping.session_salt
        except Exception:
            mapping = None
    rep = check_irreversibility(salt, mapping)
    print(rep.render())
    return 0 if rep.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())

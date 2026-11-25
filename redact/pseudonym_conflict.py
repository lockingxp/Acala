# -*- coding: utf-8 -*-
"""假名冲突与别名未合并检测（J-0175）。

为什么需要
----------
产品是可逆假名 + 映射表路线。引擎的 `_used` 只能在单次运行的生成器实例内
避免撞车；但以下两类风险是单实例视角看不到的：

1. **反向冲突**：不同原文映射到同一假名——两份不同材料里的两个人被合成一人，
   脱敏后文档的事实关系被篡改（证据可采性风险）；
2. **别名未合并**：同一实体的不同表述（"张伟" / "张伟律师" / "老张"）被当成
   不同实体、拿到不同假名——同一人被拆成多人，同样破坏事实保真。

本模块只读映射表，输出冲突清单供人工消歧，不自动改映射（自动合并可能引入
新的事实错误，须人工判断）。零联网、零新依赖。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional, Sequence

from .textnorm import normalize_for_key


@dataclass
class ConflictItem:
    """一条冲突。"""

    kind: str          # reverse / alias
    pseudonym: str     # 反向冲突时的共享假名
    originals: list[str] = field(default_factory=list)


@dataclass
class ConflictReport:
    """假名冲突检测结论。"""

    reverse: list[ConflictItem] = field(default_factory=list)
    aliases: list[ConflictItem] = field(default_factory=list)
    entries_checked: int = 0

    @property
    def has_conflict(self) -> bool:
        return bool(self.reverse or self.aliases)

    def render(self) -> str:
        """输出中文清单（用户可见文案一律中文）。"""
        lines = ["=" * 56, "假名冲突与别名检测（J-0175）", "=" * 56]
        lines.append(f"检查映射条目：{self.entries_checked} 条")
        if self.reverse:
            lines.append(f"反向冲突（不同原文共用同一假名）：{len(self.reverse)} 组")
            for c in self.reverse:
                lines.append(f"  假名「{c.pseudonym}」← " + "、".join(
                    f"「{o}」" for o in c.originals))
        else:
            lines.append("反向冲突：无")
        if self.aliases:
            lines.append(f"疑似别名未合并（包含关系的不同表述对应多假名，需人工确认）："
                         f"{len(self.aliases)} 条")
            for c in self.aliases:
                lines.append(f"  表述「{'、'.join(c.originals)}」→ 假名 {c.pseudonym}")
        else:
            lines.append("疑似别名未合并：无")
        lines.append("结论：" + ("发现冲突，请在复核面板人工消歧后重新脱敏。"
                               if self.has_conflict else
                               "未发现冲突，映射表假名一一对应。"))
        return "\n".join(lines)


def detect_conflicts(mapping: Any) -> ConflictReport:
    """检测映射表中的反向冲突与别名未合并（纯只读）。

    Args:
        mapping: MappingStore 实例（或其 entries/order 结构兼容对象）。

    Returns:
        ConflictReport：分组后的冲突清单。

    Raises:
        无：异常结构返回空报告，不让检测拖垮调用方。
    """
    rep = ConflictReport()
    try:
        entries: dict = dict(getattr(mapping, "entries", {}))
    except Exception:  # noqa: BLE001
        return rep
    rep.entries_checked = len(entries)

    # 反向：假名 -> 归一化原文集合（空白/标点变体归为同一实体，不算不同人）
    by_fake: dict[str, set[str]] = {}
    for (etype, key), fake in entries.items():
        if not isinstance(fake, str) or not fake:
            continue
        by_fake.setdefault(fake, set()).add(normalize_for_key(str(key)))
    for fake, keys in by_fake.items():
        if len(keys) > 1:
            rep.reverse.append(ConflictItem(
                kind="reverse", pseudonym=fake, originals=sorted(keys)))

    # 别名：同类型下「一个原文是另一个的前缀/包含关系」但假名不同——
    # 典型如「张伟」与「张伟律师」「老张」（后者含前者）。空白/标点变体
    # 由 normalize_for_key 归为同键，不算别名；这里只报真正不同的表述。
    by_type: dict[str, list[tuple[str, str]]] = {}
    for (etype, key), fake in entries.items():
        if not isinstance(fake, str) or not fake:
            continue
        norm = normalize_for_key(str(key))
        by_type.setdefault(str(etype), []).append((norm, fake))
    seen: set[tuple[str, str]] = set()
    for etype, pairs in by_type.items():
        for i, (ka, fa) in enumerate(pairs):
            for kb, fb in pairs[i + 1:]:
                if ka == kb or fa == fb:
                    continue
                # 包含关系（长度差 >= 1，短的是长的前缀或子串）
                shorter, longer = (ka, kb) if len(ka) <= len(kb) else (kb, ka)
                if len(shorter) >= 2 and shorter in longer:
                    # r456：尾部简称归并特征——短原文是长原文的**后缀**、
                    # 且短假名是长假名的**尾段**：这是 mapping 层有意的
                    # 同源切片（全称/简称同假名源），不是「疑似别名未
                    # 合并」，跳过不报。注意 fa/fb 与 ka/kb 的对应方向：
                    # shorter/longer 按长度重排过，假名须取对应那个。
                    sf, lf = (fa, fb) if shorter == ka else (fb, fa)
                    if longer.endswith(shorter) and lf.endswith(sf):
                        continue
                    sig = tuple(sorted((shorter, longer)))
                    if sig not in seen:
                        seen.add(sig)
                        rep.aliases.append(ConflictItem(
                            kind="alias",
                            pseudonym=f"「{fa}」与「{fb}」",
                            originals=[shorter, longer]))
    return rep


def build_parser() -> Any:
    """CLI 参数解析。"""
    import argparse
    p = argparse.ArgumentParser(description="假名冲突与别名检测（只读）")
    p.add_argument("mapping", help="映射表文件路径")
    p.add_argument("--password", default="", help="映射表口令（若加密）")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    """命令行入口：0=无冲突，1=发现冲突，2=读取失败。"""
    import sys
    from .mapping import MappingStore
    args = build_parser().parse_args(argv)
    try:
        m = MappingStore.load(args.mapping, args.password)
    except Exception as exc:  # noqa: BLE001
        print(f"[失败] 映射表读取失败：{exc}")
        return 2
    rep = detect_conflicts(m)
    print(rep.render())
    return 1 if rep.has_conflict else 0


if __name__ == "__main__":
    raise SystemExit(main())

"""
formats 包内共享小工具（r176 抽公共，消除各 handler 间重复的样板）。

集中两件被多个 handler 反复手写的「小事」：
  * ensure_dest_dir：目标文件落盘前确保父目录存在（幂等）；
  * local_name：取带命名空间标签的本地名（去掉 "ns}" 前缀）。

不放 LengthMismatchError：该异常定义在 ooxml_text（已被 ooxml_text / ofd_handler /
xml_text 与测试引用），为免动已发布核心、控制爆破半径，暂时原地保留，仅作后续
清理候选。
"""

from __future__ import annotations

import os


def ensure_dest_dir(dst: str) -> None:
    """确保 dst 的父目录存在（dst 为目录时即自身）。幂等，已存在不报错。"""
    parent = os.path.dirname(os.path.abspath(dst))
    if parent:
        os.makedirs(parent, exist_ok=True)


def local_name(tag) -> str:
    """取元素本地名；注释 / 处理指令（tag 为函数对象）返回空串。"""
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1]


class LengthMismatchError(ValueError):
    """替换串与原文不等长。

    版式依赖「字符数不变」：OOXML 的 run 切分、OFD 的 TextCode 逐字定位、
    DeltaX 字间距数组、混合内容 XML 的节点切回都不会重算。旧实现把变长替换
    直接写进 chars，随后按原长度切回各节点 —— 不报错，但字符会落进错误节点或
    尾部丢失，静默产出坏文件。宁可明确失败，也不能把这种文件当成脱敏成功。

    原定义于 ooxml_text，为统一到中性模块、切断「混合内容核心」对「OOXML 核心」
    的单向依赖，迁入此处；ooxml_text 仍 re-export 以兼容既有引用与测试。
    """

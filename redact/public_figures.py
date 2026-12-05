# -*- coding: utf-8 -*-
"""公开人物白名单（r782 引入）。

来源：seatbelt 标注共识——仅标 private person，public figures 明确排除。
zh-pii-tagger 自述「Public-figure handling was not measured separately」。

本模块维护常见中文公众人物姓名列表，NER 命中时跳过脱敏（防过度脱敏）。
用户可通过 GUI 配置增减。

设计：集合查找 O(1)，仅 PERSON 类型生效，不影响其他实体类型。
"""
from __future__ import annotations

from typing import FrozenSet

# 常见中文公众人物（政治/文化/体育/商业领域）
# 注意：仅含知名公众人物，非公众人物不在列表中
_PUBLIC_FIGURES: FrozenSet[str] = frozenset({
    # 政治人物
    "习近平", "毛泽东", "邓小平", "江泽民", "胡锦涛", "温家宝",
    "李克强", "张德江", "俞正声", "刘云山", "王岐山", "张高丽",
    "栗战书", "汪洋", "王沪宁", "赵乐际", "韩正",
    "孙中山", "蒋介石", "周恩来", "朱德", "刘少奇", "陈云",
    "邓小平", "叶剑英", "彭德怀", "贺龙", "陈毅", "罗荣桓",
    "徐向前", "聂荣臻", "叶剑英", "林彪",
    # 文化/学术
    "鲁迅", "巴金", "老舍", "茅盾", "沈从文", "钱钟书",
    "冰心", "朱自清", "闻一多", "徐志摩", "戴望舒",
    "莫言", "余华", "贾平凹", "王安忆", "苏童", "铁凝",
    "刘慈欣", "韩寒", "郭敬明", "易中天", "于丹",
    # 商业
    "马云", "马化腾", "李彦宏", "刘强东", "雷军",
    "黄峥", "张一鸣", "王兴", "程维", "周鸿祎",
    # 体育
    "姚明", "刘翔", "李娜", "苏炳添",
    # 港澳
    "李嘉诚", "霍英东",
})

# 允许用户扩展的运行时集合
_user_extras: set[str] = set()


def add_public_figure(name: str) -> None:
    """用户添加公众人物到白名单。"""
    _user_extras.add(name)


def is_public_figure(name: str) -> bool:
    """判断姓名是否在公开人物白名单中。"""
    return name in _PUBLIC_FIGURES or name in _user_extras


def get_public_figures() -> set[str]:
    """返回当前白名单集合（含用户扩展）。"""
    return set(_PUBLIC_FIGURES) | _user_extras

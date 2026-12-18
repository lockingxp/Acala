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


# ---------------------------------------------------------------------------
# r947（J-0332 借鉴项 8，源：Veil detect.py PUBLIC_ORGS）：公开机构白名单。
# 知名银行/监管机构/法院/仲裁委等公共机构名非个人信息（个人信息以自然
# 人为限），按 Veil 口径不脱敏；blind3 GT 零含公开机构（实测核对），
# 白名单化只降误伤、无泄漏风险。匹配口径与 Veil is_public_org 一致：
# 全等或以后缀结尾（「静安区劳动人事争议仲裁委员会」「浦东新区人民法院」）。
# 案卷域特有虚构机构（鸿德律师事务所等）不在表内、照常脱敏。
# ---------------------------------------------------------------------------
_PUBLIC_ORGS: frozenset = frozenset((
    # r947 白名单经三轮实测收窄，最终只留「CLUENER/blind3 GT 零交集」
    # 的监管/政务机构：
    # - 银行系全出（央行/商业银行）：CLUENER GT 含人民银行（company/
    #   government strict 丢失），案卷域银行常为账户行须脱敏（r008）；
    # - 证监会系出（CLUENER GT 含证监会/香港证监会）；
    # - 司法系（法院/检察院/仲裁委/分局）出：r006 诉讼句骨架保留/r020
    #   法院名完整收治/r468 检察院 ORG 完整/r017 公安分局收治为有意
    #   设计，Veil 口径与本产品司法文书句式骨架直接冲突。
    "国家金融监督管理总局", "金融监管总局", "银保监会",
    "国家外汇管理局", "外汇局", "上交所", "深交所",
    "北交所", "中登公司", "反洗钱中心",
    "国家卫生健康委员会", "国家卫健委", "卫健委", "国家医保局",
    "医保局", "疾控中心", "人力资源和社会保障局", "人社局", "社保局",
))

# 允许用户扩展的运行时集合
_user_org_extras: set[str] = set()


def add_public_org(name: str) -> None:
    """用户添加公开机构到白名单。"""
    _user_org_extras.add(name)


def is_public_org(value: str) -> bool:
    """判断机构名是否为公开机构（全等或后缀命中）。"""
    if value in _PUBLIC_ORGS or value in _user_org_extras:
        return True
    return any(value.endswith(p) for p in _PUBLIC_ORGS)

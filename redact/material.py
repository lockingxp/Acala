# -*- coding: utf-8 -*-
"""r121：材料类型自动路由（纯本地、零新依赖、默认关闭）。

竞品（裁判文书 / 诉讼 / 合同 / 信披）按文书类型各配识别策略；本工具此前
只有一套全局实体开关。本模块提供「按文件名判定材料类型 → 额外启用该类
高频的可选实体」的文件级路由。

设计约束（隐私优先、可与并行架构共存）：
  1. **只增不减**：profile 只能额外启用可选实体，绝不抑制任何默认启用类型——
     抑制会降低脱敏覆盖、造成漏脱，属隐私风险。故开启路由只会更严格。
  2. **默认零行为**：cfg.material_routing 默认 False，engine/pipeline 各加一次
     布尔短路，默认链路产物逐字节不变。
  3. **文件级隔离用 contextvars**：文件级并行共享同一个 engine 实例，不能用
     实例属性存「当前文件类型」（会串味）。ContextVar 在线程池的每个任务
     线程内独立，_process_one 中 set/reset 成对，天然隔离。
  4. **候选缓存键带 profile**：engine.candidates 的 LRU 以文本为键，若不同
     profile 下同一段文本命中不同候选，必须分桶，否则串味。
  5. 判定是确定性纯函数（有序关键词表，具体词优先于泛词），不读文件正文、
     不联网、不加载模型；正文标题兜底仅作为可选参数保留给调用方。
"""
from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
from typing import Dict, Optional, Sequence, Tuple

from .config import ENTITY_LABELS, OPTIONAL_ENTITIES

# 当前文件正在处理的材料类型 key；None = 未开启路由或通用类型。
MATERIAL_CTX: ContextVar[Optional[str]] = ContextVar("material_profile", default=None)


@dataclass(frozen=True)
class MaterialProfile:
    """一类材料的识别策略（当前只有「额外启用实体」一个维度）。"""

    key: str
    label: str
    extra_enabled: Tuple[str, ...]
    reason: str


# 有序表：越具体的词越靠前，避免「调查终结报告」被泛词「报告」提前抢走、
# 「调查笔录」被「调查」类词误判。同一条规则内也按具体→一般排列。
_RULES: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("judgment", ("判决书", "裁定书", "调解书", "裁判文书", "判决", "裁定")),
    ("lab", ("检验报告", "检测报告", "鉴定报告", "监测报告",
             "检验", "检测", "鉴定", "监测")),
    ("contract", ("合同", "协议", "契约")),
    ("report", ("调查终结报告", "结案报告", "调查报告",
                "调查终结", "结案", "报告")),
    ("decision", ("行政处罚决定书", "处罚决定书", "决定书",
                  "处罚决定", "决定")),
    ("record", ("询问笔录", "调查笔录", "讯问笔录", "陈述笔录",
                "现场笔录", "检查笔录", "笔录", "询问", "陈述")),
)

PROFILES: Dict[str, MaterialProfile] = {
    "general": MaterialProfile(
        "general", "通用材料", (), "未识别出具体类型，沿用全局实体开关"),
    "record": MaterialProfile(
        "record", "询问/调查笔录", ("DATE",),
        "出生日期与询问时间在笔录中高频，且与身份证生日段关联（r119 生日链）"),
    "decision": MaterialProfile(
        "decision", "处罚决定书", ("DATE", "AMOUNT"),
        "决定日期与罚款金额是决定书的核心案情要素"),
    "report": MaterialProfile(
        "report", "调查/结案报告", ("DATE", "AMOUNT"),
        "报告含调查起止日期与涉案金额"),
    "contract": MaterialProfile(
        "contract", "合同/协议", ("AMOUNT", "ACCOUNT", "PROPERTY_CERT"),
        "合同价款、收款账号与权属证书编号属高频敏感项"),
    "lab": MaterialProfile(
        "lab", "检验/检测/鉴定报告", ("DATE", "COORD"),
        "采样日期与采样点经纬度是检测报告的 identifiable 要素"),
    "judgment": MaterialProfile(
        "judgment", "裁判文书", ("DATE", "AMOUNT"),
        "裁判日期与涉案金额在判决/裁定书中高频"),
}

# 模块级自检：防止策略表手滑写出未定义实体或误启用默认已开类型。
_OPTIONAL = frozenset(OPTIONAL_ENTITIES)
for _p in PROFILES.values():
    for _e in _p.extra_enabled:
        if _e not in ENTITY_LABELS:
            raise ValueError(f"材料策略含未定义实体类型：{_e}")
        if _e not in _OPTIONAL:
            raise ValueError(f"材料策略只能额外启用可选实体：{_e}")
    if _p.key not in PROFILES:
        raise ValueError(f"材料策略 key 不一致：{_p.key}")
del _p, _e, _OPTIONAL


def detect_material(filename: str, text_sample: str = "") -> str:
    """按文件名（去扩展名）判定材料类型；文件名无命中时可用正文标题兜底。

    返回 PROFILES 的 key，未命中一律 "general"。判定为纯子串匹配、有序优先，
    不含正则回溯、不读磁盘、不依赖语言模型。
    """
    stem = filename.rsplit(".", 1)[0] if "." in filename else filename
    stem = "".join(stem.split())  # 去掉空格/全角空格/换行，兼容 "询问 笔录5"
    head = "".join(text_sample[:240].split())
    # 两轮扫描：文件名整体优先于正文。若把 stem 与 head 混在同一次
    # 关键词循环里，正文里的泛词（如「合同」）会越过文件名里的具体词
    # （如「询问笔录」）抢先命中——实测踩过，故显式分轮。
    for source in (stem, head):
        if not source:
            continue
        for key, words in _RULES:
            for w in words:
                if w in source:
                    return key
    return "general"


def effective_enabled(base: Sequence[str], profile_key: Optional[str]) -> Tuple[str, ...]:
    """在全局开关基础上叠加该材料类型的额外实体（只增不减，保持原顺序）。"""
    if not profile_key or profile_key not in PROFILES:
        return tuple(base)
    extra = PROFILES[profile_key].extra_enabled
    if not extra:
        return tuple(base)
    known = set(base)
    merged = list(base)
    for etype in extra:
        if etype not in known:
            merged.append(etype)
            known.add(etype)
    return tuple(merged)


def profile_label(profile_key: Optional[str]) -> str:
    """返回中文标签（未知 key 回退通用），用于报告备注。"""
    if profile_key not in PROFILES:
        return PROFILES["general"].label
    return PROFILES[profile_key].label


def note_for(profile_key: Optional[str]) -> str:
    """生成写进 FileResult.notes 的一行说明（不含原文、不含敏感信息）。"""
    p = PROFILES.get(profile_key or "general", PROFILES["general"])
    if not p.extra_enabled:
        return f"材料类型路由：{p.label}，沿用全局实体开关（{p.reason}）"
    names = "、".join(ENTITY_LABELS.get(e, e) for e in p.extra_enabled)
    return f"材料类型路由：{p.label}，额外启用 {names}（{p.reason}）"

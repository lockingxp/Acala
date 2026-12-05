"""r779 落地2：中文地址 POI 后处理（行政区划词典 + 重名道路消歧）。

调研结论：中文地址五级「省市区镇村」结构，通用 NER 地址 F1 <85%，
需行政区划词典 + POI 后处理；「中山路」全国 23 城重名需上下文消歧。

本模块对 ADDRESS 候选做后处理（不新增识别，只精修已有候选）：
  1. 行政区划层级校验：候选内是否含合法行政令牌，缺失则降分
  2. 重名道路消歧：候选含「中山路/人民路」等重名路名时，邻域若有城市令牌
     则保留，否则降分（避免把孤立路名当完整地址）
  3. 机构尾部剥离：地址尾部若含公司/合作社等机构后缀，提示仲裁让位机构

完全离线、零依赖、只读文本——符合 C1/C5 铁律。
"""
from __future__ import annotations

from typing import List, Sequence, Tuple

# 行政区划令牌（五级）
_ADMIN_TOKENS: Tuple[str, ...] = (
    "省", "自治区", "特别行政区", "自治州", "盟", "市", "区", "县", "旗",
    "镇", "乡", "苏木", "街道", "办事处", "村", "社区", "屯", "寨",
)

# 全国重名高频路名（需城市上下文消歧）
_AMBIGUOUS_ROADS: Tuple[str, ...] = (
    "中山路", "人民路", "解放路", "建设路", "和平路", "新华路", "胜利路",
    "解放街", "中山街", "人民街", "文化路", "东风路", "红旗路",
)

# 机构后缀（地址尾部出现则提示让位 ORG）
_ORG_TAILS: Tuple[str, ...] = (
    "公司", "合作社", "工厂", "银行", "医院", "学校", "事务所", "中心",
)

_WINDOW = 20
_DELTA = 0.10


def postprocess_address(text: str, cands: Sequence["object"]) -> List["object"]:
    """对 ADDRESS 候选做 POI 后处理（原地改 score，返回原列表）。"""
    for c in cands:
        if getattr(c, "type", "") != "ADDRESS":
            continue
        s, e = getattr(c, "start", 0), getattr(c, "end", 0)
        span = text[s:e]
        win = text[max(0, s - _WINDOW):min(len(text), e + _WINDOW)]

        # 1. 行政区划层级校验
        has_admin = any(tok in span for tok in _ADMIN_TOKENS)
        # POI 名型地址（超市/商店/中心等）本就无行政令牌，不降分——
        # 否则 r466「李四光超市」ADDRESS 被压过 ORG（回归）。
        is_poi_name = any(span.rstrip().endswith(t) for t in
                          ("超市", "商店", "商店", "商场", "市场", "便利店", "门市部"))
        if not has_admin and not is_poi_name:
            # 纯路名无行政锚 → 降分（「张三去中山路」不是完整地址）
            c.score = max(0.30, c.score - _DELTA)

        # 2. 重名道路消歧
        ambiguous = [r for r in _AMBIGUOUS_ROADS if r in span]
        if ambiguous:
            # 邻域有城市令牌（市/县/区 + 2 字以上）才算消歧成功
            has_city_ctx = any(
                tok in win and len(win.split(tok, 1)[0]) >= 2
                for tok in ("市", "县", "区")
            )
            if not has_city_ctx:
                c.score = max(0.30, c.score - _DELTA)

        # 3. 机构尾部（地址吞了机构 → 降分让位 ORG）
        if any(span.rstrip().endswith(t) for t in _ORG_TAILS):
            c.score = max(0.30, c.score - _DELTA)

    return list(cands)

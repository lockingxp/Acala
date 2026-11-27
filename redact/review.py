"""
交互式人工复核工作台（r102）+ 人工补录漏项（r104）。

设计口径（用户拍板）：
  * 复核台依赖落盘映射表，仅当 write_mapping=True（用户选择生成映射表）时可用；
    默认 write_mapping=False 时映射表不落盘、复核台无源数据 -> 不可用，
    以此与 r93「默认不可还原」完全兼容。
  * 复核动作：保留（keep） / 授权回填（restore，恢复为原文） /
    修改假名（custom，使用自定义替换值）。
  * 实现：把每条决策改写为「映射值」（授权回填=值设为原文本身；改假名=设自定义值），
    再从**源文件**重跑管线——引擎 find() 经 get_or_create 拿到改写后的值作替换串。
    全程不触碰引擎白名单（避免子串误伤，如「张伟」误伤「张伟明」）；
    长度不一致由 rebuild_with_blank_pattern 安全对齐/补「＊」，不崩。
  * r104 人工补录：复核人指出识别器漏掉的实体（类型 + 源文件中真实存在的文本，
    可选自定义替换值）。补录键记入映射表的 manual_keys，引擎重跑时对漏检的
    出现位置主动检索补缺（填缝隙语义，详见 engine._add_manual_spans）。
    与 r93 口径无冲突：补录只在复核重跑（write_mapping=True）链路生效。
  * 含敏感信息的复核记录 / 产物须显式标注「不得随脱敏稿外发」。
"""

from __future__ import annotations

from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from .pipeline import BatchReport

import copy
import json
import os
from dataclasses import dataclass
from typing import Callable, List, Optional

from .config import MAPPING_FILENAME, OUT_DIR_SUFFIX
from .mapping import MappingStore
from .textnorm import normalize_for_key


class ReviewDecision:
    """人工复核决策常量。"""
    KEEP = "keep"          # 保留默认假名
    RESTORE = "restore"    # 授权回填：恢复为原文
    CUSTOM = "custom"      # 修改假名：使用自定义替换值


@dataclass
class ReviewPair:
    """一条「原文 -> 假名」映射及其人工决策。

    original 为归一化原文（与 .map 落盘一致，已吃掉空格/全角）；
    展示层如需带空白的原文，由前端用源文件上下文呈现，这里只承载决策。
    """

    type: str
    original: str
    pseudonym: str
    decision: str = ReviewDecision.KEEP
    custom_pseudonym: str = ""

    @property
    def reviewed_value(self) -> str:
        """该条经决策后的最终替换值。"""
        if self.decision == ReviewDecision.RESTORE:
            return self.original
        if self.decision == ReviewDecision.CUSTOM:
            return self.custom_pseudonym
        return self.pseudonym

    def is_valid(self) -> bool:
        if self.decision == ReviewDecision.CUSTOM:
            return bool(self.custom_pseudonym)
        return self.decision in (ReviewDecision.KEEP, ReviewDecision.RESTORE)


@dataclass
class ManualEntry:
    """人工补录条目（r104）：复核人指出识别器漏掉的实体。

    original 为源文件中真实存在的文本（允许含空白/连字符，归一化后入映射键，
    与 MappingStore 语义一致：「张 伟」与「张伟」同键）；
    pseudonym 留空时由引擎在重跑命中时按类型自然生成（与普通实体同路径，
    跨文件一致），填了则作为自定义替换值（语义同 CUSTOM）。
    """

    type: str
    original: str
    pseudonym: str = ""

    def normalized_original(self) -> str:
        return normalize_for_key(self.original)

    def is_valid(self) -> bool:
        return bool(self.type) and bool(self.normalized_original())


def load_review_pairs(map_path: str, password: str = "") -> List[ReviewPair]:
    """载入 .map，返回可人工复核的条目（保持落盘顺序）。"""
    store = MappingStore.load(map_path, password)
    pairs: List[ReviewPair] = []
    for key in store.order:
        etype, original = key
        pairs.append(ReviewPair(type=etype, original=original,
                                pseudonym=store.entries[key]))
    return pairs


def build_patched_store(store: MappingStore,
                        pairs: List[ReviewPair],
                        manual_entries: Optional[List[ManualEntry]] = None
                        ) -> MappingStore:
    """按决策改写映射值，返回新 MappingStore（不修改入参）。

    仅对 RESTORE / CUSTOM 改写；KEEP 保持原值。键仍是 (type, 归一化原文)、
    顺序不变，故重跑时同原文仍命中同一键、拿到改写后的值——格式无关、无子串风险。

    r104：同时并入人工补录条目——只登记 manual_keys 与（若有）自定义值；
    自定义值用与 r102 CUSTOM 相同的写法（覆盖 entries[key]，新键入序）。
    无自定义值的补录不预生成假名：引擎重跑命中时经 get_or_create 自然创建，
    与普通实体完全同路径（跨文件一致、无 seq 猜测、无值撞车风险）。
    """
    patched = copy.deepcopy(store)
    for p in pairs:
        if p.decision == ReviewDecision.KEEP:
            continue
        key = (p.type, normalize_for_key(p.original))
        if key not in patched.entries:
            # 决策对应的条目不在映射表中（正常流程不会产生：复核台条目即来源此表）。
            # 跳过，避免向复核稿映射表注入永远不会命中的「幽灵映射」。
            continue
        if p.decision == ReviewDecision.RESTORE:
            patched.entries[key] = p.original
        elif p.decision == ReviewDecision.CUSTOM:
            patched.entries[key] = p.custom_pseudonym
    for m in manual_entries or []:
        if not m.is_valid():
            continue
        key = (m.type, m.normalized_original())
        if m.pseudonym:
            if key not in patched.entries:
                patched.order.append(key)
            patched.entries[key] = m.pseudonym
        # 标记为人工补录：引擎重跑时对识别器漏掉的出现主动检索补缺
        patched.manual_keys.add(key)
    return patched


def find_mapping_for_output(output_root: str) -> Optional[str]:
    """给定脱敏输出根，返回其中映射表路径；不存在则返回 None。

    用于复核台可用性判定：默认 write_mapping=False 时无 .map -> 返回 None ->
    复核台禁用，与 r93「默认不可还原」完全兼容。
    """
    path = os.path.join(output_root, MAPPING_FILENAME)
    return path if os.path.isfile(path) else None


def derive_source_root(output_root: str) -> str:
    """由脱敏输出根反推源根（仅对文件夹批处理有效）。

    文件夹输出根形如 ``<父>/<案>_脱敏``，去掉 ``_脱敏`` 即得 ``<父>/<案>``。
    单文件批处理的 .map 落在源同级目录，无法据此定位源文件，须显式传 source_root。
    """
    output_root = output_root.rstrip(os.sep)
    parent = os.path.dirname(output_root) or "."
    name = os.path.basename(output_root)
    if name.endswith(OUT_DIR_SUFFIX):
        name = name[: -len(OUT_DIR_SUFFIX)]
    return os.path.join(parent, name)


def apply_review(map_path: str,
                 source_root: str,
                 decisions: List[ReviewPair],
                 cfg,
                 log: Optional[Callable[[str], None]] = None,
                 out_root_override: Optional[str] = None,
                 manual_entries: Optional[List[ManualEntry]] = None) -> "BatchReport":
    """按人工决策导出复核稿（从源重跑，仅决策条目使用改写后的值）。

    Args:
        map_path: 原始脱敏输出的映射表（用于载入全部条目与密码上下文）。
        source_root: 原始待脱敏源（文件夹或单文件）。复核稿从源重跑得到，
            未改动的条目与正常脱敏完全一致，被改动的条目使用改写后的值。
        decisions: 每条条目的人工决策（可只含被改动的条目；未列出按 KEEP）。
        cfg: 脱敏配置；默认强制 write_mapping=True，使复核稿自带改写后的映射表
            （与「已生成映射表才可用复核台」口径一致）。
        out_root_override: 复核稿输出根；缺省为 ``<输出根>_复核``。
        manual_entries: r104 人工补录漏项（类型 + 源文件中真实存在的文本，
            可选自定义替换值）。重跑时引擎对漏检的出现主动补缺。
    """
    from .config import ENTITY_LABELS

    store = MappingStore.load(map_path, getattr(cfg, "password", ""))
    for p in decisions:
        if p.decision == ReviewDecision.CUSTOM and not p.custom_pseudonym:
            raise ValueError(
                f"条目（{p.type} / {p.original}）选择了「修改假名」但未填写自定义值")
    for m in manual_entries or []:
        if not m.is_valid():
            raise ValueError("补录条目的实体类型与原文不能为空")
        if m.type not in ENTITY_LABELS:
            raise ValueError(f"补录条目的类型「{m.type}」不在支持的实体类型内")

    patched = build_patched_store(store, decisions, manual_entries)

    output_root = os.path.dirname(os.path.abspath(map_path))
    if out_root_override is None:
        out_root_override = output_root + "_复核"

    # 复核稿自带改写后的映射表，与「已生成映射表才可用复核台」口径一致；
    # 不改用户其余策略（策略/跳过开关等）以免复核稿偏离源脱敏设置。
    run_cfg = copy.deepcopy(cfg)
    run_cfg.write_mapping = True
    run_cfg.password = getattr(cfg, "password", "")

    from . import pipeline
    return pipeline.run(
        [source_root], run_cfg,
        log=log,
        mapping_override=patched,
        out_root_override=out_root_override,
    )


def export_review_record(pairs: List[ReviewPair], path: str,
                         source_root: str = "", output_root: str = "",
                         manual_entries: Optional[List[ManualEntry]] = None) -> str:
    """导出复核记录 JSON（含敏感信息，须本机加密保管、不得随脱敏稿外发）。"""
    payload = {
        "notice": ("本文件含真实敏感信息与人工决策，等同于映射表，须本机加密保管，"
                   "不得随脱敏稿一并外发。"),
        "source_root": source_root,
        "output_root": output_root,
        "reviewed_value_disclaimer": ("reviewed_value 为授权回填/改假名后的最终替换值；"
                                      "RESTORE 表示恢复原文，CUSTOM 表示使用自定义值。"),
        "manual_disclaimer": ("manual_entries 为人工补录的漏项（r104）："
                              "识别器漏掉、由复核人显式补入的实体；"
                              "pseudonym 为空表示重跑命中时按类型自动生成。"),
        "pairs": [
            {
                "type": p.type,
                "original": p.original,
                "default_pseudonym": p.pseudonym,
                "decision": p.decision,
                "custom_pseudonym": p.custom_pseudonym,
                "reviewed_value": p.reviewed_value,
            }
            for p in pairs
        ],
        # r104：补录明细留痕（未命中的补录不会进复核稿映射表，只在此留记录）
        "manual_entries": [
            {
                "type": m.type,
                "original": m.original,
                "pseudonym": m.pseudonym,
            }
            for m in (manual_entries or [])
        ],
    }
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    return path

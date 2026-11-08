"""复核台增强（r131）：批量同代号 / 撤销栈 / 复核进度保存恢复。

设计口径（用户在 r131 拍板选 3）：
  * **C 批量同代号**：复核台多选条目统一指定一个假名/代号，纯内存改写
    ``ReviewPair`` 列表，不改映射表结构、不触碰 engine.find()。
  * **撤销栈**：纯内存快照，有上限，不落盘、不引入任何会话状态文件。
    与 r94 收口报告指出的「GUI 架构冲突」无关——本轮不建会话持久化。
  * **D 复核进度**：**零原文落盘**。进度文件只存
    ① 映射表文件的 SHA256 指纹（防跨案卷串味）
    ② 每条 ``(类型, 归一化原文)`` 的 SHA256 摘要
    ③ 决策标记（keep / restore / custom）与用户填写的自定义假名
    ④ 人工补录条目的**数量**（补录含原文，绝不写入）
    恢复时按摘要匹配当前映射表条目，只还原决策与自定义值。
  * **显式开关**：``enabled`` 参数默认 False，GUI/网页端必须用户显式勾选
    才传入 True；默认关时调用方连本模块都不导入（同 r125 图片侧短路）。
  * **不进 RedactConfig**：本模块只在复核台（write_mapping=True 才可用）
    链路被显式调用，默认脱敏链路逐字不变，第 49 节开关组合矩阵零影响。

异常：
  * ``ReviewProgressError``：格式损坏 / 指纹不符 / 字段非法 / 默认关时调用，
    调用方写报告备注或提示用户，绝不静默、绝不阻断主链路。
  * ``OSError``：写盘失败，由调用方捕获后写备注（不在此吞异常）。
"""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from typing import Iterable, List, Optional, Sequence, Tuple

from .review import ReviewDecision, ReviewPair
from .textnorm import normalize_for_key

FORMAT = "redact-review-progress"
SCHEMA_VERSION = 1
MAX_HISTORY = 64
# 进度文件禁止出现的字段：一旦发现即拒绝加载（fail-closed），
# 防止旧版/被篡改的文件把原文带进来。
FORBIDDEN_KEYS = frozenset({
    "original", "pseudonym", "default_pseudonym", "manual_entries",
    "source_root", "output_root", "text", "raw",
})
VALID_DECISIONS = frozenset({
    ReviewDecision.KEEP, ReviewDecision.RESTORE, ReviewDecision.CUSTOM,
})


class ReviewProgressError(ValueError):
    """复核进度文件格式/指纹/开关校验失败。"""


class ReviewProgressDisabled(ReviewProgressError):
    """未显式开启进度保存时调用（默认关硬保障）。"""


# ---------------------------------------------------------------- C 批量同代号


def apply_batch_pseudonym(pairs: Sequence[ReviewPair],
                          indices: Iterable[int],
                          alias: str) -> List[ReviewPair]:
    """把选中行统一设为「修改假名 + 同一代号」，返回新列表（不改入参）。

    Args:
        pairs: 当前复核条目。
        indices: 选中的 0 基行号；越界/负数被忽略，重复值去重。
        alias: 用户指定的统一代号（非空、无换行/控制字符）。

    Raises:
        ValueError: 代号为空、含控制字符，或没有任何有效选中行。
    """
    value = (alias or "").strip()
    if not value:
        raise ValueError("批量代号不能为空")
    if any(ord(ch) < 32 for ch in value):
        raise ValueError("批量代号不能包含换行或控制字符")
    valid = sorted({int(i) for i in indices if 0 <= int(i) < len(pairs)})
    if not valid:
        raise ValueError("请先选择要批量设置的条目")
    out = list(pairs)
    for i in valid:
        p = pairs[i]
        out[i] = ReviewPair(
            type=p.type, original=p.original, pseudonym=p.pseudonym,
            decision=ReviewDecision.CUSTOM, custom_pseudonym=value,
        )
    return out


# ---------------------------------------------------------------- 撤销栈


@dataclass(frozen=True)
class DecisionSnapshot:
    """一条决策的可序列化快照（不含原文）。"""

    decision: str
    custom_pseudonym: str


class ReviewHistory:
    """复核决策撤销栈：纯内存、有界、不落盘。

    ``push`` 记录**新状态**；``undo`` 返回上一状态，``redo`` 返回下一状态。
    在 undo 之后 push 会截断 redo 分支（标准编辑器语义）。
    栈长度超过 ``limit`` 时丢弃最老状态，防止长生命周期无界增长。
    """

    def __init__(self, limit: int = MAX_HISTORY) -> None:
        if limit < 2:
            raise ValueError("撤销栈容量至少为 2")
        self._limit = limit
        self._states: List[Tuple[DecisionSnapshot, ...]] = []
        self._cursor = -1

    @staticmethod
    def snapshot(pairs: Sequence[ReviewPair]) -> Tuple[DecisionSnapshot, ...]:
        return tuple(
            DecisionSnapshot(p.decision, p.custom_pseudonym) for p in pairs
        )

    def push(self, state: Tuple[DecisionSnapshot, ...]) -> None:
        if self._cursor < len(self._states) - 1:
            del self._states[self._cursor + 1:]
        self._states.append(state)
        self._cursor = len(self._states) - 1
        if len(self._states) > self._limit:
            overflow = len(self._states) - self._limit
            del self._states[:overflow]
            self._cursor -= overflow

    def undo(self) -> Optional[Tuple[DecisionSnapshot, ...]]:
        if self._cursor <= 0:
            return None
        self._cursor -= 1
        return self._states[self._cursor]

    def redo(self) -> Optional[Tuple[DecisionSnapshot, ...]]:
        if self._cursor >= len(self._states) - 1:
            return None
        self._cursor += 1
        return self._states[self._cursor]

    def apply(self, pairs: Sequence[ReviewPair],
              state: Tuple[DecisionSnapshot, ...]) -> List[ReviewPair]:
        """把快照套回条目，返回新列表；长度不符时逐条安全截断（不崩）。"""
        out: List[ReviewPair] = []
        for i, p in enumerate(pairs):
            if i >= len(state):
                break
            s = state[i]
            out.append(ReviewPair(
                type=p.type, original=p.original, pseudonym=p.pseudonym,
                decision=s.decision,
                custom_pseudonym=(s.custom_pseudonym
                                  if s.decision == ReviewDecision.CUSTOM else ""),
            ))
        out.extend(pairs[len(out):])
        return out

    @property
    def can_undo(self) -> bool:
        return self._cursor > 0

    @property
    def can_redo(self) -> bool:
        return self._cursor < len(self._states) - 1

    def clear(self) -> None:
        self._states.clear()
        self._cursor = -1


# ---------------------------------------------------------------- D 复核进度


def _key_digest(pair: ReviewPair) -> str:
    """条目身份摘要：类型 + 归一化原文的 SHA256（不可逆，不含原文）。"""
    raw = f"{pair.type}\x00{normalize_for_key(pair.original)}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _map_fingerprint(map_bytes: bytes) -> str:
    return hashlib.sha256(map_bytes).hexdigest()


def build_progress_bytes(map_bytes: bytes,
                         pairs: Sequence[ReviewPair],
                         manual_count: int = 0,
                         *, enabled: bool = False) -> bytes:
    """构造进度文件字节（零原文）。默认关时抛 ``ReviewProgressDisabled``。

    网页端用本函数生成字节后由浏览器下载，服务端不落盘；
    桌面端用 ``save_review_progress`` 直接原子写盘。
    """
    if not enabled:
        raise ReviewProgressDisabled("复核进度保存未启用（需显式勾选）")
    if not isinstance(map_bytes, (bytes, bytearray)) or not map_bytes:
        raise ReviewProgressError("映射表内容为空")
    payload = {
        "format": FORMAT,
        "schema_version": SCHEMA_VERSION,
        "notice": ("本文件仅保存复核决策，不含任何原文或默认假名；"
                   "须与生成它的映射表配套使用，请本机保管、不得随脱敏稿外发。"),
        "map_fingerprint": _map_fingerprint(bytes(map_bytes)),
        "pair_count": len(pairs),
        "manual_count": int(manual_count),
        "manual_notice": ("人工补录条目含原文，未写入本文件；"
                          "恢复进度后需重新录入补录项。"),
        "entries": [
            {
                "h": _key_digest(p),
                "d": p.decision,
                "v": (p.custom_pseudonym
                      if p.decision == ReviewDecision.CUSTOM else ""),
            }
            for p in pairs
        ],
    }
    return (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def parse_progress_bytes(progress_bytes: bytes,
                         map_bytes: bytes,
                         pairs: Sequence[ReviewPair],
                         *, enabled: bool = False
                         ) -> Tuple[List[ReviewPair], int]:
    """解析并还原决策，返回 ``(新条目列表, 未匹配数)``。

    fail-closed 校验：默认关、非法 JSON、格式/版本不符、指纹不符、
    条目结构非法、出现任何原文类字段、决策值非法、CUSTOM 无值 —— 一律抛
    ``ReviewProgressError``，绝不猜测或静默套用。
    """
    if not enabled:
        raise ReviewProgressDisabled("复核进度恢复未启用（需显式勾选）")
    try:
        payload = json.loads(progress_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ReviewProgressError(f"进度文件不是合法 JSON：{exc}") from exc
    if not isinstance(payload, dict):
        raise ReviewProgressError("进度文件顶层必须是对象")
    if payload.get("format") != FORMAT:
        raise ReviewProgressError("进度文件格式标识不符")
    if payload.get("schema_version") != SCHEMA_VERSION:
        raise ReviewProgressError("进度文件版本不支持")
    leaked = FORBIDDEN_KEYS.intersection(payload)
    if leaked:
        raise ReviewProgressError(f"进度文件含禁止字段：{sorted(leaked)}")

    fingerprint = payload.get("map_fingerprint")
    if not isinstance(fingerprint, str) or len(fingerprint) != 64:
        raise ReviewProgressError("进度文件指纹非法")
    if fingerprint != _map_fingerprint(bytes(map_bytes)):
        raise ReviewProgressError("映射表与进度文件不匹配（可能换了案卷），已拒绝恢复")

    entries = payload.get("entries")
    count = payload.get("pair_count")
    if not isinstance(entries, list) or not isinstance(count, int):
        raise ReviewProgressError("进度文件条目结构非法")
    if len(entries) != count or count != len(pairs):
        raise ReviewProgressError(
            f"条目数不一致（进度 {count} / 当前 {len(pairs)}），已拒绝恢复")

    lookup = {}
    for item in entries:
        if not isinstance(item, dict) or FORBIDDEN_KEYS.intersection(item):
            raise ReviewProgressError("进度条目含禁止字段或结构非法")
        h, decision, value = item.get("h"), item.get("d"), item.get("v", "")
        if not isinstance(h, str) or len(h) != 64:
            raise ReviewProgressError("进度条目摘要非法")
        if decision not in VALID_DECISIONS:
            raise ReviewProgressError(f"进度条目决策非法：{decision!r}")
        if not isinstance(value, str):
            raise ReviewProgressError("进度条目自定义值类型非法")
        if decision == ReviewDecision.CUSTOM and not value.strip():
            raise ReviewProgressError("进度条目为「修改假名」但自定义值为空")
        lookup[h] = (decision, value if decision == ReviewDecision.CUSTOM else "")

    out: List[ReviewPair] = []
    unmatched = 0
    for p in pairs:
        hit = lookup.get(_key_digest(p))
        if hit is None:
            unmatched += 1
            out.append(ReviewPair(
                type=p.type, original=p.original, pseudonym=p.pseudonym))
            continue
        decision, value = hit
        out.append(ReviewPair(
            type=p.type, original=p.original, pseudonym=p.pseudonym,
            decision=decision, custom_pseudonym=value))
    return out, unmatched


def save_review_progress(path: str,
                         map_bytes: bytes,
                         pairs: Sequence[ReviewPair],
                         manual_count: int = 0,
                         *, enabled: bool = False) -> str:
    """桌面端原子写盘，返回路径。失败不吞异常（OSError 由调用方处理）。"""
    data = build_progress_bytes(map_bytes, pairs, manual_count, enabled=enabled)
    target = os.path.abspath(path)
    directory = os.path.dirname(target) or "."
    tmp = os.path.join(directory, f".review_progress_{os.getpid()}.tmp")
    try:
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    finally:
        if os.path.isfile(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                # 唯一静默边界：临时文件清理失败不影响已写入的成品，
                # 与 r93 的 _append_log_file 同口径。
                pass
    return target


def restore_review_progress(path: str,
                            map_bytes: bytes,
                            pairs: Sequence[ReviewPair],
                            *, enabled: bool = False
                            ) -> Tuple[List[ReviewPair], int]:
    """桌面端读盘恢复，语义同 ``parse_progress_bytes``。"""
    if not enabled:
        raise ReviewProgressDisabled("复核进度恢复未启用（需显式勾选）")
    with open(path, "rb") as fh:
        data = fh.read()
    return parse_progress_bytes(data, map_bytes, pairs, enabled=True)


def progress_path_for(map_path: str) -> str:
    """默认进度文件路径：与映射表同目录、同 basename 的 ``.review.json``。"""
    base = os.path.splitext(os.path.basename(map_path))[0]
    return os.path.join(os.path.dirname(os.path.abspath(map_path)),
                        f"{base}_复核进度.review.json")

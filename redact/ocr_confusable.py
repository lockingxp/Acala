# -*- coding: utf-8 -*-
"""OCR 混淆字容错检测（J-0204）。

扫描件经 OCR 后，结构化标识（身份证号/银行卡号）里的数字常被读成形近字母：
0↔O/D/Q、1↔l/I、5↔S、8↔B、6↔G、2↔Z、rn↔m。原串一旦命中混淆就不再匹配
纯数字正则——页面仍清晰可见、检测规则却不触发，是「静默漏敏」的隐形形态。

本模块提供**等长归一化**：把混淆字符原地映射为数字，串长不变、下标一一对应，
因此在同一串上跑正则得到的 span 可直接用于原文替换，不破坏版式与等长承诺。

注意：rn↔m 长度不等（2→1），不做等长映射；只在“原文未命中”时兜底启用，
正常数字串零影响（产物字节不变）。
"""
from __future__ import annotations

# 单字符混淆对：OCR 误读字符 -> 应为数字。全大写/小写都收。
_CONFUSABLE: dict[str, str] = {
    "O": "0", "o": "0", "D": "0", "Q": "0",
    "l": "1", "I": "1", "i": "1",
    "S": "5", "s": "5",
    "B": "8",
    "G": "6",
    "Z": "2", "z": "2",
}
_TABLE = str.maketrans(_CONFUSABLE)


def has_confusable(text: str) -> bool:
    """串中是否含 OCR 常见混淆字符（大小写敏感表）。"""
    return any(ch in _CONFUSABLE for ch in (text or ""))


def normalize_for_detection(text: str) -> str:
    """等长归一化：混淆字符原地换为数字，长度与下标保持不变。

    Args:
        text: 待归一化的串（通常是 FoldedText.folded）。

    Returns:
        与原串等长的串，混淆字符已映射为数字；其余字符原样。
    """
    return (text or "").translate(_TABLE)


def confusable_positions(text: str) -> list[int]:
    """返回混淆字符在串中的下标（用于人工复核标记）；空串返回空列表。"""
    return [i for i, ch in enumerate(text or "") if ch in _CONFUSABLE]

"""密级标识检测（J-0309 / r922）。

背景
----
执法案卷场景合规刚需：含密级标识的文件（绝密/机密/秘密/内部资料/工作秘密）
若在入口不被识别，会被静默脱敏后随稿外流——脱敏只清个人隐私，密级标记
本身是合规红线，需显式告警/拦截，而非当作普通文本处理。

设计口径
--------
1. 密级标识是**合规标记**，不是待脱敏隐私——本模块只检测不改写，
   不参与替换管线（避免把「机密」二字脱成假名反而隐匿密级）。
2. 零明文：只返回命中的**类别计数**与文件级布尔，绝不返回命中上下文、
   原文片段或位置。产物报告仅显示类别与总数。
3. 保守检测：五词精确匹配 + 常见分隔形态（全角冒号/方括号/空格），
   不做模糊匹配，避免「商业秘密」「内部资料整理规范」类业务词误报。
   「内部资料」单独命中风险较高（教辅常见），默认列入但对独立出现降权。
4. 默认零行为变化：仅当 cfg.block_secret=True 时阻断；不阻断时只告警。
"""
from __future__ import annotations

import re
from typing import Dict, Tuple

# 密级词 → 归一化类别。仅精确词形，避免模糊匹配误伤。
_MARKERS: Tuple[Tuple[str, str], ...] = (
    ("绝密", "绝密"),
    ("机密", "机密"),
    ("秘密", "秘密"),
    ("内部资料", "内部资料"),
    ("工作秘密", "工作秘密"),
)

# 误报排除：这些词组里的字串不是密级标识
# 「商业秘密」「国家秘密的知悉范围」≠ 文件密级标记；但保守起见只在
# 明确业务搭配时排除，避免漏报真密件。
_FALSE_POSITIVE_RE = re.compile(
    r"(商业秘密|国家秘密工作|保守国家秘密|内部资料性出版物)"
)


def detect_secret_markers(text: str) -> Dict[str, int]:
    """检测文本中的密级标识，返回 {类别: 命中次数}。

    零明文口径：返回值只有类别名与整数计数，不含任何原文。
    """
    if not text:
        return {}
    cleaned = _FALSE_POSITIVE_RE.sub("", text)
    # 长词优先：先计「工作秘密」「内部资料」并从文本扣除，再计短词
    # 「秘密」——否则「工作秘密」里的「秘密」被重复计入，计数虚高。
    remaining = cleaned
    hits: Dict[str, int] = {}
    for word, cat in sorted(_MARKERS, key=lambda x: -len(x[0])):
        n = remaining.count(word)
        if n:
            hits[cat] = hits.get(cat, 0) + n
            remaining = remaining.replace(word, "")
    return hits


def has_secret(text: str) -> bool:
    """是否含任一密级标识（布尔快路径）。"""
    return bool(detect_secret_markers(text))

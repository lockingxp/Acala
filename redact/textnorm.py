"""
文本折叠（whitespace folding）—— 本工具识别能力的核心。

解决问题：
    "张  伟"  / "张 伟" / "张　伟"（全角空格）/ "张\t伟" 都要能识别成人名；
    "5101 0419 8801 0112 34"（分组书写的身份证）也要能识别。

做法：
    把原文中的**连续空白折叠成单个哨兵字符 SEP**，得到 folded 串，
    同时保留 folded 下标 -> 原始下标的映射表。
    所有正则都跑在 folded 上，正则中在字符之间允许 `\x00?`（0 或 1 个 SEP）。
    命中后把 folded 区间映射回原始区间，再按「原有空白模式」重建替换串。

这样做的好处：
    * 一处实现，全局生效（人名/身份证/证号/地址/机构 全部自动容错空格）
    * 不会因为去掉空格而把 "张三 和 李四" 误连成 "张三和李四"
    * 替换时保留原有的空格排版，长度不变 -> 版式不跳、doc 二进制安全
    * 再配合「跨 run 拼接」（docx 里一个词被拆进多个 run）一并解决
"""

from __future__ import annotations

import re
from typing import List, Tuple

# 哨兵：代表一段被折叠的空白。选 \x00 是因为它不可能出现在正常文档里。
SEP = "\x00"

# 需要折叠的空白字符（含全角空格、不间断空格、零宽空格、制表、换行）
_BLANK_SET = frozenset(
    " \t\r\n\v\f"  # ASCII 空白
    "             "  # 各种宽度的空格
    "  　"  # 窄不换行空格、中等空格、全角空格
    "﻿​‌‍"  # BOM、零宽
)


def is_blank(ch: str) -> bool:
    """判断是否为需要折叠的空白字符（O(1) 集合成员判定，见下方扩展）。"""
    return ch in _BLANK_SET


def _is_cjk(ch: str) -> bool:
    """是否中日韩汉字（用于判断空白是否处在两个汉字之间）。"""
    if not ch:
        return False
    code = ord(ch)
    return (
        0x4E00 <= code <= 0x9FFF      # CJK 统一汉字
        or 0x3400 <= code <= 0x4DBF   # 扩展 A
        or 0xF900 <= code <= 0xFAFF   # 兼容汉字
        or 0x3005 <= code <= 0x3007   # 々 〆 〇
    )


# r826 相邻 PII 粘连守卫：判断 token 自身是否已是「完整 PII 形态」。
# 两侧都满足时其间的空白保留 SEP，避免「021-69136448 021-69136448」
# 被折成「021-69136448021-69136448」致两条规则同时失配（漏脱 + 假名不稳）。
# 刻意只认「含连字符的数字串」或「>=11 位纯数字」：身份证分组书写各段
# （5101/0419/8801）位数短不满足，分组折叠行为完全不变。
_ADJACENT_PII_RE = re.compile(r"[\d\-]{7,}")
_PII_DIGITS_RE = re.compile(r"\d")


def _is_pii_like_token(seg: str) -> bool:
    """token 是否像独立完整 PII（固话/手机/日期/卡号形态）。"""
    if not _ADJACENT_PII_RE.fullmatch(seg):
        return False
    return "-" in seg or len(_PII_DIGITS_RE.findall(seg)) >= 11


def _halfwidth(ch: str) -> str:
    """全角数字/字母归一为半角（1:1 映射，不破坏下标对应关系）。"""
    code = ord(ch)
    if 0xFF10 <= code <= 0xFF19:  # ０-９
        return chr(code - 0xFEE0)
    if 0xFF21 <= code <= 0xFF3A:  # Ａ-Ｚ
        return chr(code - 0xFEE0)
    if 0xFF41 <= code <= 0xFF5A:  # ａ-ｚ
        return chr(code - 0xFEE0)
    return ch


# 全角数字/字母 -> 半角（C 层 translate 表，1:1 不破坏下标对应关系）
_HALFWIDTH_TABLE = {c: c - 0xFEE0
                    for c in list(range(0xFF10, 0xFF1A))
                    + list(range(0xFF21, 0xFF3B))
                    + list(range(0xFF41, 0xFF5B))}

# r113：NFKC 兼容数字字形（1:1 子集）-> ASCII 数字。
# 威胁面：用 ①③⑧ / ₁₃₈ / ⑴⑶⑸ 这类「长得像数字但 \d 不认」的字形绕过
# 脱敏（混淆绕过 attack）。它们 NFKC 归一化后恰好是 1 位 ASCII 数字，
# 属严格 1:1 映射，故可安全并入全局折叠表——折叠后所有既有数字正则
# 自动获益，且这些字形在正常中文文书里只作为列表序号出现（①②③ 折成
# 123，长度不足任何强类型规则的下限，不会产生误命中）。
# 注意只取 1:1 的 9 个：U+2469 ⑩ -> "10" 是两位，U+2488 ⒈ -> "1." 带点，
# 均非 1:1，不纳入（避免破坏下标对应与位数语义）。
_HALFWIDTH_TABLE.update(
    {c: c - 0x2080 + 0x30 for c in range(0x2080, 0x208A)}   # 下标 ₀-₉ -> 0-9
    | {c: c - 0x2460 + 0x31 for c in range(0x2460, 0x2469)}  # 带圈 ①-⑨ -> 1-9
    | {c: c - 0x2474 + 0x31 for c in range(0x2474, 0x247D)}  # 括号 ⑴-⑼ -> 1-9
)

# r779 落地3：少数民族姓名间隔号变体归一（1:1，不破坏下标映射）。
# 12 部委规范要求维族「名·父名」兼容 `·`/`.`/`．`/`•`/`・`/无分隔三种变体。
# 全角 `．` 已被上表折成 `.`，这里把「汉字之间的点类字符」统一成 NAME_DOT `·`，
# 使下游 8 处 NAME_DOT 使用点（NER/规则/假名/写回）无需改动即获兼容。
# 只映射夹在两汉字之间的单个字符（严格 1:1），不碰小数点/英文句点/IP 地址。
_NAME_DOT_VARIANTS = frozenset("．•・∙‧")
# 只归一「少数民族姓名式」间隔号：左侧≥2汉字 + 点 + 右侧≥2汉字，
# 且总长 4~8 字（阿卜杜拉·热合曼）。单字点（绿.藤.生.物 跳词设计）、
# 小数点（3.14）、英文句点（hello.world）一律不动。
_NAME_DOT_VARIANT_RE = re.compile(
    r"(?<=[\u4e00-\u9fff]{2})[\.．•・∙‧](?=[\u4e00-\u9fff]{2})"
)

# r113：中文数字（小写）-> 阿拉伯数字，1:1 映射。
# 与上面 NFKC 字形不同，中文数字**不做全局折叠**——"张一" 这类含数字
# 字的人名会被破坏成 "张1" 导致人名规则漏报。中文数字只在「强类型长
# 数字规则」（电话）的字符类与校验/归一路径上按需转换。
CN_DIGITS = "〇一二三四五六七八九"  # 顺序对应 0-9（"两" 太常见故不收）
CN_DIGIT_TABLE = {ord(c): str(i) for i, c in enumerate(CN_DIGITS)}


def cn_digits_to_arabic(text: str) -> str:
    """把串中的中文数字（〇-九）逐字换成阿拉伯数字（1:1，长度不变）。

    用于强类型校验（身份证/Luhn）与映射 key 归一：同一手机号的
    "一三八〇〇…" 与 "13800…" 归一到同一条映射。
    """
    return text.translate(CN_DIGIT_TABLE)


# --- 空白字符集一次性扩展为「完整 Unicode 空白」（性能优化）---
# 把 `ch.isspace()` 这个昂贵的 Python 方法调用，换成 O(1) 的 frozenset 成员判定。
# 引擎热路径对每个字符都会判定「是否空白」，全文档累计调用达数十万次，
# 集合判定比方法调用快约一个数量级。这里以原始 _BLANK_SET 为基底，
# 在模块加载时补全所有 Unicode 空白码点（BMP 全扫描 + 已知更高平面空白）。
def _augment_blank_set(base) -> "frozenset[str]":
    ws = set(base)
    for c in range(0x10000):  # BMP 全扫描（仅导入时发生一次）
        ch = chr(c)
        if ch.isspace():
            ws.add(ch)
    for c in (0x2028, 0x2029, 0x0085, 0x00A0, 0x1680, 0x2000, 0x2001, 0x2002,
             0x2003, 0x2004, 0x2005, 0x2006, 0x2007, 0x2008, 0x2009, 0x200A,
             0x202F, 0x205F, 0x3000, 0x180E, 0x200B):
        ws.add(chr(c))
    # r305 / Z-0038：不可见字符插入实体内部会导致规则与模型都看不见实体
    # （Presidio FullWidthAndInvisibleCharsNormalizer 的同款处理）。
    # U+200B 零宽空格与 U+FEFF BOM 已在上面/字面集合里，这里补余下三类：
    #   U+00AD 软连字符、U+2060~2064 不可见运算符（word joiner / 不可见乘号等）。
    # 按空白折叠后，号码/身份证里的这些字符会被删除，断点表天然正确。
    # U+200C ZWNJ 与 U+200D ZWJ 保持原历史行为（已在字面集合里），中文案卷
    # 基本不出现，不为此改动既有语义。
    ws.add("\u00ad")
    for c in range(0x2060, 0x2065):
        ws.add(chr(c))
    return frozenset(ws)


_BLANK_SET = _augment_blank_set(_BLANK_SET)

# 分词/空白定位正则（由 _BLANK_SET 动态构建，保证与 is_blank 语义**严格一致**）。
# 不能用 \s：如 U+200B 零宽空格 isspace()=False，但业务上必须按空白折叠。
_ALL_BLANK_SRC = "".join(re.escape(c) for c in sorted(_BLANK_SET))
_BLANK_RUN_SRC = "".join(re.escape(c) for c in sorted(_BLANK_SET) if c not in "\r\n")
_TOKEN_RE = re.compile(
    r"\r\n?|\n"                                   # 1) 换行：硬边界
    r"|[" + _BLANK_RUN_SRC + r"]+"                # 2) 非换行空白段
    r"|[^" + _ALL_BLANK_SRC + r"]+"               # 3) 非空白段
)
# 单个空白字符定位（rebuild_with_blank_pattern 用）
_BLANK_CHAR_RE = re.compile("[" + _ALL_BLANK_SRC + "]")


class FoldedText:
    """原文的折叠视图 + 下标映射。

    性能说明（2026-11-02 性能优化轮）：原实现逐字符 Python 循环构造
    folded 与下标映射表，一篇 2580 字文档要跑 8 万余次 is_blank 调用，
    占整体耗时约 8%。现改为「按空白段切分 + 断点式索引」：
      * 非空白段整段用 C 层字符串操作处理（translate 折叠全角）；
      * 下标映射改为「断点表 + 二分」，不再逐字符 append；
    行为与原实现完全一致（由 tests/perf_diff.py 的差分校验保证）。
    """

    __slots__ = ("raw", "folded", "_bp")

    # 分词正则用模块级 _TOKEN_RE（由 _BLANK_SET 动态构建，与 is_blank 语义一致）
    _TOKEN_RE = _TOKEN_RE

    def __init__(self, raw: str):
        self.raw = raw
        out: List[str] = []
        # 断点表：(该段在 folded 中的起始下标, 该段在 raw 中的起始下标)
        bp: List[Tuple[int, int]] = []
        flen = 0
        prev_cjk = False                 # 上一个非空白段末字符是否汉字
        prev_has_at = False              # r825：上一个非空白段是否含 @（邮箱粘连守卫）
        prev_pii_like = False            # r826：上一个非空白段是否像完整 PII（相邻实体粘连守卫）
        pending_blank_start = -1         # 待决策空白段的 raw 起点（-1 无）
        token_re = self._TOKEN_RE
        for m in token_re.finditer(raw):
            s = m.group(0)
            if s[0] in "\r\n":
                # 换行是硬边界，原样保留，避免跨行的两个人名被误连
                pending_blank_start = -1
                bp.append((flen, m.start()))
                out.append(s)
                flen += len(s)
                prev_cjk = False
                prev_has_at = False
                prev_pii_like = False
                continue
            if s[0] in _BLANK_SET:
                # 空白段（不含换行）：是否折叠成 SEP 取决于**两侧字符**，
                # 故决策推迟到下一个非空白段出现时再做（行尾/文末空白直接丢弃）
                pending_blank_start = m.start()
                continue
            # 非空白段：整段处理（全角->半角用 C 层 translate）
            if pending_blank_start >= 0:
                # 只有「两个汉字之间」的空白才折叠成 SEP（"张  伟"）
                # 数字/字母之间的空白一律删除（"5101 0419 8801 0112 34"）
                # r825 邮箱粘连守卫：两侧 token 都含 @ 时**保留 SEP**——
                # 否则「ir@dencare.com.cn ir@dencare.com.cn」折叠成
                # 「...@...cnir@...」被 RE_EMAIL 吞成一个长串，第二个邮箱
                # 只剩用户名被替、域名明文残留（审计 P1 实证）。
                # 条件极窄（两侧同时含 @），不影响身份证分组/英文单词等场景。
                seg_next = s.translate(_HALFWIDTH_TABLE)
                if (prev_cjk and _is_cjk(seg_next[0])) or \
                        (prev_has_at and "@" in seg_next) or \
                        (prev_pii_like and _is_pii_like_token(seg_next)):
                    bp.append((flen, pending_blank_start))
                    out.append(SEP)
                    flen += 1
                pending_blank_start = -1
            else:
                seg_next = s.translate(_HALFWIDTH_TABLE)
            seg = seg_next
            bp.append((flen, m.start()))
            out.append(seg)
            flen += len(seg)
            prev_cjk = _is_cjk(seg[-1])
            prev_has_at = "@" in seg
            prev_pii_like = _is_pii_like_token(seg)
        folded = "".join(out)
        # r779 落地3：汉字间点类变体 -> NAME_DOT（1:1 替换，下标映射不变）
        if any(ch in folded for ch in _NAME_DOT_VARIANTS) or "." in folded:
            folded = _NAME_DOT_VARIANT_RE.sub("\u00b7", folded)
        self.folded = folded
        self._bp = bp

    def _to_raw(self, pos: int) -> int:
        """folded 下标 -> raw 下标（断点二分）。"""
        bp = self._bp
        if not bp:
            return pos
        lo, hi = 0, len(bp) - 1
        best = 0
        while lo <= hi:
            mid = (lo + hi) // 2
            if bp[mid][0] <= pos:
                best = mid
                lo = mid + 1
            else:
                hi = mid - 1
        fpos, rpos = bp[best]
        return rpos + (pos - fpos)

    def to_raw_span(self, start: int, end: int) -> tuple[int, int]:
        """把 folded 上的 [start, end) 映射回原始文本的 [start, end)。

        行为与旧实现一致（有效区间内完全相同）；越界输入由旧实现的
        IndexError 改为安全钳位（健壮性提升，不影响正常路径）。
        """
        n = len(self.folded)
        if n == 0:
            return (0, 0)
        if end <= start:
            p = max(0, min(start, n - 1))
            r = self._to_raw(p)
            return (r, r)
        start = max(0, min(start, n - 1))
        end = max(start + 1, min(end, n))
        return (self._to_raw(start), self._to_raw(end - 1) + 1)

    def from_raw_span(self, start: int, end: int) -> tuple[int, int]:
        """r732：把原始文本的 [start, end) 映射回 folded 的 [start, end)。

        to_raw_span 的逆（bp 表单调同向：fpos/rpos 同序递增，二分即可）。
        用于 raw 文本通道（英文人名等折叠会丢词界的形态）产出的 span
        换算回 folded 坐标。raw 空白段被折叠/删除——映射对跨空白段
        的 raw span 按段钳制（保守，宁可少映射不可多映射）。
        """
        bp = self._bp
        if not bp:
            return (max(0, min(start, len(self.folded))),
                    max(0, min(end, len(self.folded))))
        import bisect
        rpos = [b[1] for b in bp]
        # 覆盖 raw [start, end) 的首/末段
        i0 = bisect.bisect_right(rpos, start) - 1
        i1 = bisect.bisect_right(rpos, max(start, end - 1)) - 1
        i0 = max(0, min(i0, len(bp) - 1))
        i1 = max(0, min(i1, len(bp) - 1))
        f0 = bp[i0][0] + max(0, start - bp[i0][1])
        f1 = bp[i1][0] + max(0, end - bp[i1][1])
        f1 = max(f1, f0 + 1 if end > start else f0)
        return (max(0, f0), min(f1, len(self.folded)))

    def __len__(self) -> int:
        return len(self.folded)


def rebuild_with_blank_pattern(original: str, replacement: str, pad: str = "＊") -> str:
    """
    按 original 的「空白模式」重建 replacement，保证长度与 original 完全一致。

    例：original="张  伟"  replacement="李强"  -> "李  强"
    例：original="5101 0419"  replacement="110101199001011234"[:8] -> "1101 0119"
    例：replacement 不够长时用 pad 补齐，过长时截断。

    性能：每个待脱敏区间都会调用一次（一篇文档数千次）。无空白时走
    O(1) 快路径；有空白时用正则定位空白段 + 切片重建，替代逐字符
    is_blank 判定（C 层完成绝大部分工作）。
    """
    n = len(original)
    m = _BLANK_CHAR_RE.search(original)
    if m is None:
        # 快路径：没有空白 -> replacement 对齐/截断即可
        rl = len(replacement)
        if rl >= n:
            return replacement[:n]
        return replacement + pad * (n - rl)
    out: list[str] = []
    last = 0
    ri = 0
    rl = len(replacement)
    for mm in _BLANK_CHAR_RE.finditer(original):
        s = mm.start()
        need = s - last                       # 该空白段前的非空白字符数
        take = replacement[ri:ri + need]
        if len(take) < need:
            take = take + pad * (need - len(take))
        out.append(take)
        ri += need
        out.append(original[s:mm.end()])      # 空白原样保留
        last = mm.end()
    need = n - last
    take = replacement[ri:ri + need]
    if len(take) < need:
        take = take + pad * (need - len(take))
    out.append(take)
    return "".join(out)


# 书写时常见的分隔符：折叠后的空白、半角连字符、各种破折号、全角连字符。
# r305 / Z-0038：\s 不匹配零宽/不可见字符，而 U+00AD 与 U+2060~2064 会被
# 插入实体内部造成漏检，故显式并入。U+200B/BOM 虽已被 \s 之外的空白集合
# 覆盖，但 strip_separators 走独立正则，这里用 _BLANK_SET 动态构建以保持一致。
_INVISIBLE_SRC = "".join(
    re.escape(c) for c in sorted(_BLANK_SET)
    if not c.isspace() and c not in "\r\n"
)
_SEPARATOR_RE = re.compile(r"[\x00\s\-‐-―－" + _INVISIBLE_SRC + r"]")


def rebuild_with_separator_pattern(original: str, replacement: str,
                                   pad: str = "＊") -> str:
    """按 original 的「分隔符模式」重建 replacement（r008）。

    rebuild_with_blank_pattern 只认空白；「0535-5608128」类实体内部的
    连字符是**非空白**字符，等长伪值写回时被 ＊ 补位成「52917245817＊」
    （r007 审计 P2：电话/案号伪值尾部混入掩码符）。

    本函数在空白守卫之上把连字符类分隔符也原样保留：伪值数字逐位填入
    非分隔符位置，分隔符取原文——「0535-5608128」→「5291-7245817」。
    映射键仍是去分隔符的归一形态（同一号码跨写法同假值），仅在写回时
    还原原文书写骨架。replacement 与非分隔符位数恒等长（假名按去分隔符
    的 plain 等长生成），pad 仅作防御性兜底。
    """
    out: list[str] = []
    ri = 0
    rl = len(replacement)
    for ch in original:
        if _SEPARATOR_RE.fullmatch(ch):
            out.append(ch)
            continue
        if ri < rl:
            out.append(replacement[ri])
        else:
            out.append(pad)
        ri += 1
    return "".join(out)


def strip_blanks(text: str) -> str:
    """去掉所有空白字符（用于实体归一化与映射表 key）。"""
    return "".join(ch for ch in text if not is_blank(ch))


def strip_separators(text: str) -> str:
    """
    去掉空白与分隔符，得到「纯实体文本」。

    "张  伟" -> "张伟"
    "138-0013-8000" -> "13800138000"
    "5101 0419 8801 0112 34" -> "510104198801011234"

    这样同一实体的不同写法才会归一到同一条映射，
    假名也能按真实位数生成（不会把 "-" 也算成一位）。
    """
    return _SEPARATOR_RE.sub("", text)


# r117：千分位逗号归一——仅「数字,三位数字」模式。
# 金额的两种写法（12,345.67 / 12345.67）指同一实体，映射键需要归一，
# 否则跨文件/跨写法会生成两个假名，报告与复核台口径分裂。
# 只处理 \d,\d{3} 模式：中文逗号与「你好,世界」这类文本不受影响。
# r531：边界断言 \b -> (?!\d)——Python \w 含中文，「12,345元」的「元」
# 是词字符导致 \b 不成立、千分位归一失效（与「12345元」分裂成两个键、
# 同源不同假）。(?!\d) 语义才是「三位数字组完整」：3456 仍不匹配、
# 345元/345.67/345, 均匹配。
_THOUSANDS_COMMA_RE = re.compile(r"(?<=\d),(?=\d{3}(?!\d))")


def normalize_for_key(text: str) -> str:
    """映射表用的归一化：去空白/分隔符 + 全角转半角 + 大写。

    性能：全角转半角走 C 层 translate 表（_HALFWIDTH_TABLE 与 _halfwidth
    的映射完全一致），替代逐字符 Python 函数调用——每个映射条目都会
    调用本函数，一篇文档累计数千次。

    r117：另做千分位逗号归一（12,345.67 -> 12345.67），让金额两种写法
    归同一映射键。电话/身份证/人名等现有实体文本不含逗号，零影响。
    """
    s = strip_separators(text).translate(_HALFWIDTH_TABLE)
    if "," in s:
        s = _THOUSANDS_COMMA_RE.sub("", s)
    return s.upper()


def reapply_thousands(original: str, value: str) -> str:
    """r117：按原文的千分位逗号模式重建金额假名的数字分段。

    场景：金额两种写法（12,345.67 / 12345.67）归一映射键后，假名只在
    **首次命中的书写形态**上生成。若首次带逗号而当前原文不带（或反之），
    机械字符对齐会写出「34,567.8 9」这类错位串。本函数把原文与假名都
    折成「纯数字串 + 各自的非数字字符」，数字部分等长时**按原文的逗号
    位置**重新分段假名，使两种写法各自显示自洽、且互不为同一字符串。

    非金额或数字结构不等长时原样返回 value。
    """
    if not original or not value:
        return value
    o_digits = "".join(c for c in original if c.isdigit() or c == ".")
    v_digits = "".join(c for c in value if c.isdigit() or c == ".")
    if not o_digits or not v_digits or len(o_digits) != len(v_digits):
        return value   # 数字结构不一致（位数/小数点不同），不强行重排
    # 原文里数字字符后是否跟逗号（千分位模式）
    pattern = []
    for i, ch in enumerate(original):
        if ch.isdigit() or ch == ".":
            nxt_ch = original[i + 1] if i + 1 < len(original) else ""
            pattern.append(nxt_ch == ",")
    if not any(pattern):
        return value   # 原文无千分位
    # 把 value 数字字符按 pattern 插入逗号，非数字字符按原位保留
    out: list = []
    di = 0
    for ch in value:
        if ch.isdigit() or ch == ".":
            out.append(v_digits[di] if di < len(v_digits) else ch)
            if di < len(pattern) and pattern[di]:
                out.append(",")
            di += 1
        else:
            out.append(ch)
    return "".join(out)


"""
文本折叠（whitespace folding）—— 本工具识别能力的核心。

解决问题：
    "张  伟"  / "张 伟" / "张　伟"（全角空格）/ "张\t伟" 都要能识别成人名；
    "5101 0419 8801 0112 34"（分组书写的身份证）也要能识别。

做法：
    把原文中的**连续空白折叠成单个哨兵字符 SEP**，得到 folded 串，
    同时保留 folded 下标 -> 原始下标的映射表。
    所有正则都跑在 folded 上，正则中在字符之间允许 `\x00?`（0 或 1 个 SEP）。
    命中后把 folded 区间映射回原始区间，再按「原有空白模式」重建替换串。

这样做的好处：
    * 一处实现，全局生效（人名/身份证/证号/地址/机构 全部自动容错空格）
    * 不会因为去掉空格而把 "张三 和 李四" 误连成 "张三和李四"
    * 替换时保留原有的空格排版，长度不变 -> 版式不跳、doc 二进制安全
    * 再配合「跨 run 拼接」（docx 里一个词被拆进多个 run）一并解决
"""

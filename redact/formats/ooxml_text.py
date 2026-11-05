"""
OOXML（docx / xlsx）的 XML 文本节点级替换。

解决两个真实痛点：
  1) 跨 run 拼接 —— docx 里 "张三" 常被拆成 <w:t>张</w:t><w:t>三</w:t>，
     逐个 run 匹配必然漏。这里按「块」（段落 / 文本框 / 单元格 / 公式）拼接后整体识别，
     再按原有字符长度切回各个 run，格式（加粗、字体、颜色）原样保留。
  2) 空白折叠 —— "张  伟"、"5101 0419 8801 0112 34" 一样识别。

替换串与原文「等长」，所以版式不会跳，表格不会散。
"""

from __future__ import annotations

from typing import Iterable, List, Sequence

from lxml import etree

from ..engine import apply_spans_to_chars
from ..textnorm import FoldedText


class LengthMismatchError(ValueError):
    """替换串与原文不等长。

    docx / xlsx / OFD 的版式依赖「字符数不变」：OFD 的 TextCode 逐字定位、
    DeltaX 字间距数组都不会重算。旧实现把变长替换直接写进 chars，随后按
    原长度切回各节点 —— 不报错，但字符会落进错误节点或尾部丢失，静默产出
    坏文件。宁可明确失败，也不能把这种文件当成脱敏成功。
    """


def nearest_ancestor(el, tags: Sequence[str]):
    """向上找最近的、tag 在 tags 里的祖先。"""
    anc = el.getparent()
    while anc is not None:
        if anc.tag in tags:
            return anc
        anc = anc.getparent()
    return None


def collect_blocks(root, text_tags: Sequence[str], block_tags: Sequence[str]) -> List[List]:
    """
    把文本元素按「块」分组。

    block_tags 里靠前的元素被视为外层块，靠后的被视为其内部的嵌套块。
    例（docx）：block_tags = [w:p]  -> 每个段落（含其内部的文本框段落）为一块；
               若写 [w:tbl, w:p]，外层表格的段落归表格，表格内段落各自成块。
    这里按「给每个文本元素找最近的块祖先」来分组，天然处理嵌套。
    """
    blocks: List[List] = []
    if block_tags:
        for tag in block_tags:
            for blk in root.iter(tag):
                els = []
                for e in blk.iter():
                    if e.tag in text_tags and nearest_ancestor(e, block_tags) is blk:
                        els.append(e)
                if els:
                    blocks.append(els)

    covered = set()
    for b in blocks:
        for e in b:
            covered.add(id(e))

    orphan = [e for e in root.iter() if e.tag in text_tags and id(e) not in covered]
    if orphan:
        blocks.append(orphan)
    return blocks


def redact_blocks(blocks: Iterable[Sequence], engine, mapping) -> int:
    """
    对每块：拼接 -> 折叠 -> 识别 -> 等长替换 -> 切回各节点。
    返回替换总数。
    """
    total = 0
    for els in blocks:
        els = list(els)
        pairs = [(e, e.text or "") for e in els]
        joined = "".join(t for _, t in pairs)
        if not joined.strip():
            continue

        folded = FoldedText(joined)
        spans = engine.find(folded, mapping)
        if not spans:
            continue

        chars = list(joined)
        original_len = len(chars)
        n = apply_spans_to_chars(folded, spans, chars)
        if not n:
            continue

        # r95：等长硬断言。apply_spans_to_chars 的 rebuild_with_blank_pattern
        # 兜底不保证等长，一旦 chars 变长/变短，下面的按原长度切回就会错位。
        if len(chars) != original_len:
            raise LengthMismatchError(
                f"替换串长度变化（{original_len} -> {len(chars)}）："
                "等长是版式与 OFD DeltaX 坐标不变的前提，拒绝写入")

        pos = 0
        for e, orig in pairs:
            ln = len(orig)
            new_text = "".join(chars[pos: pos + ln])
            if len(new_text) != ln:
                raise LengthMismatchError(
                    f"文本节点写回长度变化（{ln} -> {len(new_text)}）")
            e.text = new_text
            pos += ln
        if pos != original_len:
            raise LengthMismatchError(
                f"切回总长度不符（{original_len} -> {pos}）")
        total += n
    return total


def process_xml(data: bytes, text_tags: Sequence[str], block_tags: Sequence[str],
                engine, mapping) -> tuple:
    """解析 XML -> 处理 -> 序列化。返回 (new_bytes, replaced_count)。"""
    try:
        parser = etree.XMLParser(remove_blank_text=False, remove_comments=False)
        root = etree.fromstring(data, parser)
    except etree.XMLSyntaxError:
        # docx/xlsx 的部件解析失败：保留原部件由调用方决定是否重试。
        # OFD 走 _process_ofd_xml 的严格路径，不经过这里。
        return data, 0

    blocks = collect_blocks(root, text_tags, block_tags)
    if not blocks:
        return data, 0

    count = redact_blocks(blocks, engine, mapping)
    if not count:
        return data, 0

    new_data = etree.tostring(
        root, xml_declaration=True, encoding="UTF-8", standalone=True
    )
    return new_data, count

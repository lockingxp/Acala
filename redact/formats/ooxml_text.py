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


# LengthMismatchError 定义已迁至 redact/formats/_common，此处 re-export 保持兼容
from ._common import LengthMismatchError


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
        blocks.append(_OrphanBlock(orphan))
    return blocks


class _OrphanBlock(list):
    """collect_blocks 的 orphan 兜底桶：聚合全文档零散文本节点，
    在文档顺序上没有相邻语义，不参与 r453 跨块缝合。"""


def redact_blocks(blocks: Iterable[Sequence], engine, mapping) -> int:
    """
    对每块：拼接 -> 折叠 -> 识别 -> 等长替换 -> 切回各节点。
    r453：主遍前先做相邻块跨块缝合（窗口拼接重扫、只取严格跨界 span）。
    返回替换总数。
    """
    from .cross_block import merge_stitch, stitch_spans

    # r466 修复：list(b) 会把 _OrphanBlock 降级成普通 list，下方
    # isinstance(blocks[i], _OrphanBlock) 恒为 False——orphan 桶「不参与
    # 跨块缝合」的守卫完全失效，零散文本节点会与最后一个正常块拼窗口
    # 出假实体（r453 自己的防御被自己的复制语句拆掉）。保留子类类型。
    blocks = [b if isinstance(b, _OrphanBlock) else list(b) for b in blocks]
    # 预扫描：每块的 pairs / joined / folded（缝合与主遍共用同一 FoldedText）
    prepared = []
    for els in blocks:
        pairs = [(e, e.text or "") for e in els]
        joined = "".join(t for _, t in pairs)
        folded = FoldedText(joined) if joined.strip() else None
        prepared.append((els, pairs, joined, folded))

    # 相邻块缝合：orphan 桶不参与（无文档相邻语义）
    stitch: List[List] = [[] for _ in prepared]
    for i in range(len(prepared) - 1):
        fa, fb = prepared[i][3], prepared[i + 1][3]
        if fa is None or fb is None:
            continue
        if isinstance(blocks[i], _OrphanBlock) or isinstance(blocks[i + 1], _OrphanBlock):
            continue
        left, right = stitch_spans(fa, fb, engine, mapping)
        if left:
            stitch[i].extend(left)
        if right:
            stitch[i + 1].extend(right)

    total = 0
    for idx, (els, pairs, joined, folded) in enumerate(prepared):
        if folded is None:
            continue
        spans = engine.find(folded, mapping)
        spans = merge_stitch(spans or [], stitch[idx])
        if not spans:
            continue

        chars = list(joined)
        original_len = len(chars)
        _eng_cfg = getattr(engine, "cfg", None)
        n = apply_spans_to_chars(
            folded, spans, chars,
            pad_equal_length=(getattr(_eng_cfg, "strategy", "") != "placeholder"))
        if not n:
            continue

        # r95：等长硬断言。apply_spans_to_chars 的 rebuild_with_blank_pattern
        # 兜底不保证等长，一旦 chars 变长/变短，下面的按原长度切回就会错位。
        # r473：占位符模式不严格等长（用户拍板）——整块替换后文本写回
        # **首个文本节点**、其余清空（块内局部格式如局部粗体退化为块首
        # 格式；正文块大多同格式，占位符场景可接受）。其余策略维持断言。
        if len(chars) != original_len:
            _eng_cfg = getattr(engine, "cfg", None)
            if getattr(_eng_cfg, "strategy", "") != "placeholder":
                raise LengthMismatchError(
                    f"替换串长度变化（{original_len} -> {len(chars)}）："
                    "等长是版式与 OFD DeltaX 坐标不变的前提，拒绝写入")
            first_el = pairs[0][0]
            first_el.text = "".join(chars)
            for e, _orig in pairs[1:]:
                e.text = ""
            total += n
            continue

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
    """解析 XML -> 处理 -> 序列化。返回 (new_bytes, replaced_count)。

    r416：解析失败不再静默返回原文（原 fail-open 会把含明文 PII 的部件
    原样写进产物、报告仍显示成功——击穿「无残留明文」承诺）。改抛
    XMLSyntaxError，由调用方 fail-closed 把该文件标失败/隔离。

    r938（J-0325）：remove_comments=True——XML 注释（<!-- -->）不参与
    渲染但会原样保留在产物里，注释内明文违反「产物零明文」口径；删除
    无版式影响。实测（make_docx 夹具）：w:t 的 e.tail 非空白 0/2、注释
    0、含中文属性 0——tail/属性盲区在本格式实际为零存在，不扩处理面
    （tail 归零会改写空白语义，回归面大于收益）；wp:docPr descr（图片
    alt）未覆盖，量化为零后维持现状，真实图片案卷出现时再评估。
    """
    parser = etree.XMLParser(remove_blank_text=False, remove_comments=True)
    root = etree.fromstring(data, parser)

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

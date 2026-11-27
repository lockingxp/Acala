"""
通用「混合内容」XML / HTML 文本节点级等长替换核心（r176 格式扩展基建）。

适用对象（与 OOXML 不同）：ODF、SVG、HTML、通用 XML 的可见文本**跨元素边界**，
且元素之间用各自 ``.tail`` 衔接，例如：

    <text:p>Hello <text:span>World</text:span> foo</text:p>

可见文本是 "Hello World foo"，分别落在 ``<text:p>.text``、``<text:span>.text``、
``<text:span>.tail`` 三处。OOXML 的 ``collect_blocks`` 只抓 ``.text`` 会漏掉 tail
衔接，故这里写更通用的「段遍历核心」。

核心思路：
  * 按文档顺序收集每个元素 ``(持有者, 字段∈{text,tail}, 文本)`` 段；
  * 每个段归属到「最近的块元素」（block_tags 命中者；无则归属文档根这一整块）；
  * 同块内段按文档顺序拼接成连续串 -> FoldedText -> engine.find -> 等长替换 ->
    按各段原始长度切回写回（文字数不变，版式不跳）；
  * skip_tags（如 script/style）整棵子树排除，但其尾部 tail 仍归父流（正常文本）。

等长硬断言复用 ``LengthMismatchError``（定义于 ooxml_text，本模块直接引用）：版式依赖字符数不变，绝不静默
写入坏文件。
"""

from __future__ import annotations

from typing import Dict, List, Sequence, Tuple

from lxml import etree

from ..engine import apply_spans_to_chars
from ..textnorm import FoldedText
from ._common import LengthMismatchError, local_name


def _collect(el, owner, block_tags: Sequence[str], skip_tags: Sequence[str],
             out: List[Tuple[object, object, str, str]]) -> None:
    """递归收集文档顺序段，并按最近块元素分组（owner）。

    owner：本元素文本应归属的块（由父调用传入；根调用传 root 自身）。
    """
    if not isinstance(el.tag, str):
        return  # 注释 / 处理指令：无可见文本，尾部由调用方处理
    local = local_name(el.tag)
    if local in skip_tags:
        # 整棵子树文本排除（如 <script>/<style>），但其 tail 仍属父流（下方循环处理）
        return
    myowner = el if local in block_tags else owner
    if el.text:
        out.append((myowner, el, "text", el.text))
    for child in el:
        _collect(child, myowner, block_tags, skip_tags, out)
        if isinstance(child.tag, str) and child.tail:
            # child.tail 是 el 内容流的一部分，归属 el 的块
            out.append((myowner, child, "tail", child.tail))


def _apply_block(segs: Sequence[Tuple[object, object, str, str]],
                 engine, mapping, extra_spans: Sequence = ()) -> int:
    """对一块（同 owner 的若干段）拼接 -> 识别 -> 等长写回。返回替换数。

    r453：extra_spans 为相邻块缝合得到的跨块 span（折叠坐标），与块内
    候选合并后一并写回；等长断言不变。
    """
    if not segs:
        return 0
    joined = "".join(t for _, _, _, t in segs)
    if not joined.strip():
        return 0

    folded = FoldedText(joined)
    spans = engine.find(folded, mapping) or []
    if extra_spans:
        from .cross_block import merge_stitch
        spans = merge_stitch(spans, extra_spans)
    if not spans:
        return 0

    chars = list(joined)
    original_len = len(chars)
    n = apply_spans_to_chars(
        folded, spans, chars,
        pad_equal_length=(getattr(engine.cfg, "strategy", "") != "placeholder"))
    if not n:
        return 0

    # r95 同源：等长硬断言
    # r473：占位符模式不严格等长（用户拍板）——整块替换后文本写回
    # 首个文本段（按其 field 落 text/tail）、其余段清空；其余策略维持断言。
    if len(chars) != original_len:
        _eng_cfg = getattr(engine, "cfg", None)
        if getattr(_eng_cfg, "strategy", "") != "placeholder":
            raise LengthMismatchError(
                f"替换串长度变化（{original_len} -> {len(chars)}）："
                "等长是版式不变的前提，拒绝写入")
        first_owner, first_el, first_field, _orig0 = segs[0]
        new_full = "".join(chars)
        if first_field == "text":
            first_el.text = new_full
        else:
            first_el.tail = new_full
        for _owner, seg_el, field, _orig in segs[1:]:
            if field == "text":
                seg_el.text = ""
            else:
                seg_el.tail = ""
        return n

    pos = 0
    for seg_el, field, orig in ((s[1], s[2], s[3]) for s in segs):
        ln = len(orig)
        new_text = "".join(chars[pos: pos + ln])
        if len(new_text) != ln:
            raise LengthMismatchError(
                f"文本段写回长度变化（{ln} -> {len(new_text)}）")
        if field == "text":
            seg_el.text = new_text
        else:
            seg_el.tail = new_text
        pos += ln
    if pos != original_len:
        raise LengthMismatchError(
            f"切回总长度不符（{original_len} -> {pos}）")
    return n


def redact_mixed(root, engine, mapping,
                 block_tags: Sequence[str] = (),
                 skip_tags: Sequence[str] = ()) -> int:
    """对一棵已解析的 lxml 树做混合内容脱敏，返回替换总数。

    block_tags：命中即成为独立「块」（块边界，块内跨元素文本拼接后识别）；
                为空则整棵树作为一块。
    skip_tags：整棵子树文本排除（但不排除其 tail）。
    """
    out: List[Tuple[object, object, str, str]] = []
    _collect(root, root, block_tags, skip_tags, out)
    # 按 owner 分组
    groups: Dict[object, List[Tuple[object, object, str, str]]] = {}
    for owner, seg_el, field, text in out:
        groups.setdefault(owner, []).append((owner, seg_el, field, text))
    # r453：相邻块（owner 分组按文档插入顺序）跨块缝合
    from .cross_block import stitch_spans
    stitch: Dict[object, list] = {owner: [] for owner in groups}
    owners = list(groups.keys())
    for i in range(len(owners) - 1):
        a, b = owners[i], owners[i + 1]
        ja = "".join(t for _, _, _, t in groups[a])
        jb = "".join(t for _, _, _, t in groups[b])
        if not ja.strip() or not jb.strip():
            continue
        left, right = stitch_spans(FoldedText(ja), FoldedText(jb), engine, mapping)
        if left:
            stitch[a].extend(left)
        if right:
            stitch[b].extend(right)

    total = 0
    for owner, gsegs in groups.items():
        total += _apply_block(gsegs, engine, mapping, stitch[owner])
    return total


def iter_mixed_blocks(root, block_tags: Sequence[str] = (),
                      skip_tags: Sequence[str] = ()) -> List[str]:
    """只读：按 redact_mixed 同款分组返回每块的拼接文本（r450 预扫描用）。

    与 _apply_block 的 joined 完全一致（同序同拼接），保证两遍处理的主遍
    find() 候选缓存按文本命中；不写盘、不改树。
    """
    out: List[Tuple[object, object, str, str]] = []
    _collect(root, root, block_tags, skip_tags, out)
    groups: Dict[object, List[str]] = {}
    for owner, _seg_el, _field, text in out:
        groups.setdefault(owner, []).append(text)
    return ["".join(texts) for texts in groups.values()]


def redact_mixed_bytes(data: bytes, engine, mapping, *,
                       block_tags: Sequence[str] = (),
                       skip_tags: Sequence[str] = (),
                       html: bool = False,
                       strip_active_content: bool = False) -> Tuple[bytes, int]:
    """解析字节 -> 脱敏 -> 序列化。返回 (new_bytes, replaced_count)。

    失败（解析错误）返回 (data, 0)。strip_active_content 开启时额外剥离危险
    属性（见 _strip_dangerous_attrs）——该动作与文本 PII 命中无关，即使无文本
    替换、仅有外链/事件属性也会被剥离并重新序列化。
    """
    try:
        if html:
            # 必须显式指定编码：否则 HTMLParser 在无 <meta charset> 时会把 UTF-8
            # 字节按 latin1 误解码（中文被双重编码），可见文本与 <script> 都会损坏。
            parser = etree.HTMLParser(encoding="utf-8")
            root = etree.fromstring(data, parser)
        else:
            parser = etree.XMLParser(remove_blank_text=False, remove_comments=False)
            root = etree.fromstring(data, parser)
    except etree.XMLSyntaxError:
        return data, 0
    except ValueError:
        # HTMLParser 对空 / 畸形输入也可能抛 ValueError
        return data, 0

    count = redact_mixed(root, engine, mapping, block_tags, skip_tags)
    stripped = 0
    if strip_active_content:
        stripped = _strip_dangerous_attrs(root)
    if not count and not stripped:
        return data, 0

    if html:
        new_data = etree.tostring(
            root, method="html", encoding="utf-8", xml_declaration=False)
    else:
        new_data = etree.tostring(
            root, xml_declaration=True, encoding="UTF-8", standalone=True)
    return new_data, count


# --- 安全硬化（r176）：剥离危险属性，默认关 ---

_ON_PREFIX = "on"
_DANGEROUS_SCHEMES = ("javascript:", "vbscript:", "data:text/html")
_RESOURCE_ATTRS = ("src", "href")  # href 同时覆盖 xlink:href（local_name 归一为 href）
_RESOURCE_TAGS = {
    "img", "image", "iframe", "frame", "embed", "object",
    "source", "link", "script", "audio", "video",
}


def _strip_dangerous_attrs(root) -> int:
    """剥离三类危险属性，返回剥离数量：

    1) ``on*`` 事件处理器（onclick/onload/onerror…）—— 任意标签；
    2) ``javascript:`` / ``vbscript:`` / ``data:text/html`` 伪协议值 —— 任意标签；
    3) 资源型标签（img/image/iframe/…）的 HTTP(S)/FTP/相对协议(//)外链资源
       属性（src/href/xlink:href）。

    ``<a href="http://…">`` 是正常导航链接，不在资源标签集，**不**剥离；
    但其 ``javascript:`` 伪协议会被第 2 条剥离。
    """
    removed = 0
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        local = local_name(el.tag)
        for name in list(el.attrib.keys()):
            aname = local_name(name)
            # 1) on* 事件处理器
            if aname.startswith(_ON_PREFIX):
                del el.attrib[name]
                removed += 1
                continue
            val = el.attrib[name]
            low = val.strip().lower()
            # 2) 伪协议
            if any(low.startswith(s) for s in _DANGEROUS_SCHEMES):
                del el.attrib[name]
                removed += 1
                continue
            # 3) 资源标签的外链资源属性
            if aname in _RESOURCE_ATTRS and local in _RESOURCE_TAGS:
                if low.startswith(("http:", "https:", "ftp:", "//")):
                    del el.attrib[name]
                    removed += 1
    return removed

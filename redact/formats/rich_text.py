"""
剪贴板富格式（HTML / RTF）脱敏：只改文本节点 / 文本跑，保留标签与排版结构。

设计要点（严守项目铁律：零落盘、不生成映射表、保版式）：
- 操作系统剪贴板是多格式并存载体（Windows 复制 Word/PDF 同时携带
  text/html / application/rtf / text/plain）。本模块让剪贴板脱敏「读富格式 → 只脱敏
  文本节点 → 写回富格式」，从而保留表格、加粗等版式，而非只走纯文本通道。
- HTML：用标准库 html.parser 切成「文本段 / 标记段」序列，全文拼接后交给引擎脱敏，
  再用 owner 数组把结果按原文本段切回；标签 / 属性 / 结构零改动（跨节点实体
  被拆进 <b>/<span> 时也能整体识别）。CF_HTML 头部（StartFragment/EndFragment
  字节偏移会过期）在入口剥离，只保留正文 HTML，回贴 Word 不踩坑。
- RTF（桌面兜底）：RTF 是控制字 + 文本流，只脱敏文本跑、保留 \\b / \\cell / \\par 等
  结构；\\u 转义解码为真实字符参与脱敏，结果用 \\uNNNN? 重新编码（合法 RTF）。
- 纯标准库（html.parser + re），不引入新依赖。

供 gui / webgui 的剪贴板入口复用；每段均返回 (富格式结果, 纯文本结果, 替换处数)，
纯文本结果用于剪贴板 text/plain 通道与前端展示。
"""

from __future__ import annotations

import html as _html
import re
from html.parser import HTMLParser
from typing import List, Sequence, Tuple

from ..textnorm import FoldedText


# ---------------------------------------------------------- 通用：跨段脱敏
def _apply_spans(full_text: str, text_segs: List[str], engine, mapping) -> "Tuple[List[str], int]":
    """把全文拼接后交给引擎脱敏，再把结果按原文本段切回（支持跨段实体）。"""
    folded = FoldedText(full_text)
    spans = engine.find(folded, mapping)
    chars = list(full_text)
    owner: List[int] = []
    for idx, seg in enumerate(text_segs):
        owner.extend([idx] * len(seg))
    count = 0
    for span in sorted(spans, key=lambda s: s.f_start, reverse=True):
        rs, re_ = folded.to_raw_span(span.f_start, span.f_end)
        if rs >= re_ or re_ > len(chars):
            continue
        new = span.replacement
        chars[rs:re_] = list(new)
        owner[rs:re_] = [owner[rs]] * len(new)
        count += 1
    redacted = [""] * len(text_segs)
    for ch, o in zip(chars, owner):
        redacted[o] += ch
    return redacted, count


# ---------------------------------------------------------- HTML
def _strip_cf_html_header(src: str) -> str:
    """剥离 Windows CF_HTML 头部（StartFragment/EndFragment 字节偏移会过期），只留正文。"""
    m = re.search(r"<!--StartFragment-->(.*?)<!--EndFragment-->", src, re.S)
    return m.group(1) if m else src


class _HtmlSegParser(HTMLParser):
    """把 HTML 切成 (is_text, content) 序列，文本段合并、标记各自独立。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.segs: List[Tuple[bool, str]] = []
        self._text: List[str] = []

    def _emit_text(self) -> None:
        if self._text:
            self.segs.append((True, "".join(self._text)))
            self._text = []

    def handle_data(self, data: str) -> None:
        self._text.append(data)

    def handle_entityref(self, name: str) -> None:
        self._text.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        self._text.append(f"&#{name};")

    def _markup(self, m: str) -> None:
        self._emit_text()
        self.segs.append((False, m))

    def handle_starttag(self, tag, attrs) -> None:
        self._markup(_render_tag(tag, attrs, False))

    def handle_startendtag(self, tag, attrs) -> None:
        self._markup(_render_tag(tag, attrs, True))

    def handle_endtag(self, tag) -> None:
        self._markup(f"</{tag}>")

    def handle_comment(self, data: str) -> None:
        self._markup(f"<!--{data}-->")

    def handle_decl(self, decl: str) -> None:
        self._markup(f"<!{decl}>")

    def handle_pi(self, data: str) -> None:
        self._markup(f"<?{data}?>")

    def close(self) -> None:
        self._emit_text()
        super().close()


def _render_tag(tag: str, attrs, self_closing: bool) -> str:
    parts = [tag]
    for k, v in attrs:
        parts.append(k if v is None else f'{k}="{_html.escape(v, quote=True)}"')
    s = " ".join(parts)
    return f"<{s}/>" if self_closing else f"<{s}>"


def redact_rich_html(src: str, engine, mapping) -> "Tuple[str, str, int]":
    """HTML 富格式脱敏：标签结构保留，返回 (html_out, plain_out, count)。"""
    src = _strip_cf_html_header(src)
    parser = _HtmlSegParser()
    parser.feed(src)
    parser.close()
    segs = parser.segs
    text_segs = [c for t, c in segs if t]
    full = "".join(text_segs)
    redacted_text, count = _apply_spans(full, text_segs, engine, mapping)
    out_parts: List[str] = []
    ti = 0
    for t, c in segs:
        if t:
            out_parts.append(redacted_text[ti])
            ti += 1
        else:
            out_parts.append(c)
    return "".join(out_parts), "".join(redacted_text), count


# ---------------------------------------------------------- RTF
def _tokenize_rtf(src: str) -> "Tuple[List[Tuple[bool, str]], int]":
    """把 RTF 切成 (is_text, content) 序列；文本段已解码为真实 Unicode。

    仅把 \\u 转义与 \\'xx 字节、以及 \\{\\} \\\\ 转义字面值当作文本；其余控制字 / 分组
    括号均为标记。返回 (segs, ansicpg)。
    """
    segs: List[Tuple[bool, str]] = []
    m = re.search(r"\\ansicpg(\d+)", src)
    ansicpg = int(m.group(1)) if m else 1252
    cp_name = f"cp{ansicpg}" if ansicpg != 1252 else "cp1252"
    i, n = 0, len(src)
    buf: List[str] = []

    def flush() -> None:
        if buf:
            segs.append((True, "".join(buf)))
            buf.clear()

    while i < n:
        c = src[i]
        if c == "{" or c == "}":
            flush()
            segs.append((False, c))
            i += 1
            continue
        if c == "\\":
            nxt = src[i + 1] if i + 1 < n else ""
            if nxt == "u":  # \uNNNN[ ] 单字符 + 跳过 ANSI 回退字符
                j = i + 2
                neg = False
                if j < n and src[j] == "-":
                    neg = True
                    j += 1
                while j < n and src[j].isdigit():
                    j += 1
                num = int(src[i + 2:j] or "0")
                codepoint = (65536 - num) if neg else num
                if j < n and src[j] == " ":
                    j += 1
                if j < n:  # 跳过 ANSI 回退字符
                    j += 1
                try:
                    buf.append(chr(codepoint))
                except Exception:
                    buf.append("?")
                i = j
                continue
            if nxt.isalpha():  # 控制字
                j = i + 1
                while j < n and src[j].isalpha():
                    j += 1
                if j < n and (src[j] == "-" or src[j].isdigit()):
                    k = j
                    if src[k] == "-":
                        k += 1
                    while k < n and src[k].isdigit():
                        k += 1
                    if k < n and src[k] == " ":
                        k += 1
                    flush()
                    segs.append((False, src[i:k]))
                    i = k
                    continue
                k = j
                if k < n and src[k] == " ":
                    k += 1
                flush()
                segs.append((False, src[i:k]))
                i = k
                continue
            if nxt == "'":  # \'xx 十六进制字节
                try:
                    b = int(src[i + 2:i + 4], 16)
                    buf.append(bytes([b]).decode(cp_name, errors="replace"))
                except Exception:
                    buf.append("?")
                i += 4
                continue
            # 控制符号：\{ \} \\ 为字面文本；其余（\; \: \* \~ \- \_ 等）为标记
            if nxt in "{}":
                buf.append(nxt)
                i += 2
                continue
            if nxt == "\\":
                buf.append("\\")
                i += 2
                continue
            flush()
            segs.append((False, "\\" + nxt))
            i += 2
            continue
        buf.append(c)
        i += 1
    flush()
    return segs, ansicpg


def _rtf_escape_text(s: str) -> str:
    """把脱敏后的文本重新编码为 RTF 文本（Unicode 用 \\uNNNN?，合法 RTF）。"""
    out: List[str] = []
    for ch in s:
        o = ord(ch)
        if ch in "\\{}":
            out.append("\\" + ch)
        elif 32 <= o < 127:
            out.append(ch)
        else:
            v = o if o <= 32767 else o - 65536
            out.append(f"\\u{v}?")
    return "".join(out)


def redact_rich_rtf(src: str, engine, mapping) -> "Tuple[str, str, int]":
    """RTF 富格式脱敏：只改文本跑，保留 \\b / \\cell / \\par 等结构。
    返回 (rtf_out, plain_out, count)。
    """
    segs, _ = _tokenize_rtf(src)
    text_segs = [c for t, c in segs if t]
    full = "".join(text_segs)
    redacted_text, count = _apply_spans(full, text_segs, engine, mapping)
    out_parts: List[str] = []
    ti = 0
    for t, c in segs:
        if t:
            out_parts.append(_rtf_escape_text(redacted_text[ti]))
            ti += 1
        else:
            out_parts.append(c)
    return "".join(out_parts), "".join(redacted_text), count

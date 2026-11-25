"""
EML 邮件脱敏（RFC 822 / 2822，MIME per RFC 2045+）（r176 格式扩展）。

用标准库 email 解析，保留完整 MIME 结构与附件（不做任何破坏）：
  * 邮件头（From / To / Cc / ... / Subject）：对显示名跑引擎识别脱敏，并额外把其中
    电子邮件地址的「本地名」掩去（保留域名，如 z***@example.com）—— 邮件地址本身是
    强 PII 且引擎通常不识别，故单独处理；
  * 正文 text/plain：整段跑引擎（保空白排版）；
  * 正文 text/html：复用 html_handler 的混合内容脱敏（保标签）；
  * 其余（附件 / 二进制 / 其他 content-type）：原样保留，绝不改动其负载。

零新增依赖（email / lxml / 既有引擎）。
"""

from __future__ import annotations

import re
from email import message_from_binary_file
from email.message import Message
from typing import Callable, List, Tuple

from ..config import RedactConfig
from . import html_handler
from ._common import ensure_dest_dir
from .txt_handler import redact_text_in_memory

# 需要脱敏显示名 / 邮件地址的邮件头
_EML_HEADER_TAGS = {
    "from", "to", "cc", "bcc", "reply-to", "sender",
    "return-path", "subject", "comments", "keywords",
}

_EMAIL_RE = re.compile(
    r"([A-Za-z0-9._%+\-]+)@([A-Za-z0-9.\-]+\.[A-Za-z]{2,})")


def _mask_emails(text: str) -> str:
    """把邮件地址本地名掩去，保留域名（zhangsan@example.com -> z****@example.com）。"""
    def repl(m: "re.Match") -> str:
        local = m.group(1)
        if len(local) <= 1:
            masked = "*"
        elif len(local) <= 3:
            masked = local[0] + "*" * (len(local) - 1)
        else:
            masked = local[0] + "*" * (len(local) - 2) + local[-1]
        return f"{masked}@{m.group(2)}"
    return _EMAIL_RE.sub(repl, text)


def _redact_header_value(value: str, engine, mapping) -> Tuple[str, int]:
    """对邮件头值：先跑引擎（掩显示名 / 电话 / 证件等），再掩邮件地址本地名。

    返回 (新值, 命中计数)。
    """
    if not value:
        return value, 0
    # r451：裸 8 位中文头（非 RFC2047 编码）时 email 解析器返回 Header 对象，
    # 直接进 FoldedText 会在 finditer 处 TypeError、整文件判失败；转 str 修复。
    if not isinstance(value, str):
        value = str(value)
    # 复用既有纯文本脱敏核心（与 txt_handler / xlsx 同源），避免重复 FoldedText+find+apply
    engine_redacted, count = redact_text_in_memory(value, engine, mapping)
    masked = _mask_emails(engine_redacted)
    if masked != engine_redacted:
        # 邮件地址本地名被掩：至少计 1 次
        count += 1
    return masked, count


def redact_eml(src: str, dst: str, engine, mapping, cfg: RedactConfig,
               log: Callable[[str], None] | None = None) -> int:
    """返回替换总数（文本层 + 邮件头合计）。"""
    ensure_dest_dir(dst)

    with open(src, "rb") as fh:
        msg: Message = message_from_binary_file(fh)

    total = 0
    total += _redact_headers(msg, engine, mapping)
    total += _redact_payload(msg, engine, mapping, cfg, log)

    with open(dst, "wb") as fh:
        fh.write(msg.as_bytes())
    return total


def _redact_headers(msg: Message, engine, mapping) -> int:
    count = 0
    for name in list(msg.keys()):
        if name.lower() not in _EML_HEADER_TAGS:
            continue
        val = msg.get(name, "")
        new_val, n = _redact_header_value(val, engine, mapping)
        if new_val != val:
            count += max(n, 1)
            try:
                msg.replace_header(name, new_val)
            except KeyError:
                msg[name] = new_val
    return count


def _redact_payload(msg: Message, engine, mapping, cfg, log) -> int:
    count = 0
    if msg.is_multipart():
        for part in msg.get_payload():
            count += _redact_payload(part, engine, mapping, cfg, log)
        return count

    ctype = msg.get_content_type()
    charset = msg.get_content_charset() or "utf-8"
    raw = msg.get_payload(decode=True) or b""
    try:
        text = raw.decode(charset, errors="replace")
    except LookupError:
        text = raw.decode("utf-8", errors="replace")

    if ctype == "text/plain":
        # 复用既有纯文本脱敏核心
        new_text, n = redact_text_in_memory(text, engine, mapping)
        if n:
            msg.set_payload(new_text, charset)
            count += n
    elif ctype == "text/html":
        new_bytes, n = html_handler.redact_html_bytes(
            text.encode("utf-8"), engine, mapping, cfg, log)
        if n:
            msg.set_payload(new_bytes.decode("utf-8", errors="replace"), charset)
            count += n
    # 其他类型（附件 / 二进制）：原样保留
    return count

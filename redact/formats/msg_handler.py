"""MSG（Outlook 邮件，OLE/CFB 容器）脱敏（r355，Z-0048 格式扩展）。

r176 已落地 EML（RFC822+MIME）；本模块补齐 Outlook 私有二进制 .msg：

思路 = **读侧解析 + 重建标准 MIME + 复用 eml 管道**（零新增依赖）：
  1. cfb_reader 纯 Python 只读解析 OLE/CFB，枚举目录树取属性流
     （MS-OXMSG：``__substg1.0_<tag><type>`` 流名即属性标签，无需完整
     named-property 映射即可取常用字段）；
  2. 抽取 Subject / 发件人 / 收件人（To/Cc/Bcc）/ 提交时间 / 正文
     （PtypString 宽字符或 ANSI）/ HTML 正文 / 附件（含二进制负载）；
  3. 按标准 RFC822+MIME 重建 email.Message，附件原样 base64 内嵌
     （与 eml_handler「附件绝不改动负载」同一设计约定）；
  4. 复用 eml_handler 的头部/正文脱敏核心，产物写为 **RFC822 .eml**
     （扩展名映射 .msg -> .eml，见 config.OUTPUT_EXT_MAP；.msg 是
     Outlook 私有格式，重建为标准格式反而提升互操作性与可审计性，
     差异已在 WHATSNEW 与 README 说明）。

解析失败抛 OSError → pipeline 按「不支持的文件类型」隔离，不中断批次。
"""

from __future__ import annotations

import mimetypes
import struct
from datetime import datetime, timezone
from email.message import Message
from email.utils import format_datetime
from typing import Callable, List, Optional, Tuple

from ..config import RedactConfig
from .cfb_reader import OleFile
from .eml_handler import _redact_headers, _redact_payload
from ._common import ensure_dest_dir

# MS-OXMSG 常用属性（tag 高 16 位；流名 = __substg1.0_ + 4位tag + 4位类型）
_P_SUBJECT = 0x0037      # PidTagSubject
_P_BODY = 0x1000         # PidTagBody
_P_BODY_HTML = 0x1009    # PidTagBodyHtml
_P_HTML2 = 0x1013        # PidTagHtml
_P_SENDER_NAME = 0x0C1A  # PidTagSenderName
_P_SENDER_ADDR = 0x0C1F  # PidTagSenderEmailAddress
_P_SEND_ADDR2 = 0x403F   # PidTagSenderSmtpAddress（较新客户端）
_P_SENT_TIME = 0x0039    # PidTagClientSubmitTime
_P_RCP_TYPE = 0x0C15     # PidTagRecipientType（1=To 2=Cc 3=Bcc）
_P_RCP_NAME = 0x3001     # PidTagDisplayName
_P_RCP_SMTP = 0x39FE     # PidTagSmtpAddress
_P_RCP_ADDR = 0x3003     # PidTagEmailAddress
_P_ATTACH_DATA = 0x3701  # PidTagAttachDataBinary
_P_ATTACH_LONG = 0x3707  # PidTagAttachLongFilename
_P_ATTACH_SHORT = 0x3704  # PidTagAttachFilename
_P_ATTACH_NAME = 0x3001  # PidTagDisplayName（附件缺省名）

_TYPE_WIDE = "001F"      # PtypString（UTF-16LE）
_TYPE_ANSI = "001E"      # PtypString8
_TYPE_BIN = "0102"       # PtypBinary
_TYPE_TIME = "0040"      # PtypTime
_TYPE_INT = "0003"       # PtypInteger32

_SUBSTG = "__substg1.0_"


def _read_prop(ole: OleFile, storage: str, tag: int, types: Tuple[str, ...]
               ) -> Optional[bytes]:
    """读 storage 下指定 tag 的属性流（按类型优先序），缺失返回 None。

    storage 为空串表示顶层属性（路径不带前导斜杠——cfb_reader 按名字段
    精确匹配，前导斜杠会静默读空）。
    """
    for t in types:
        name = f"{_SUBSTG}{tag:04X}{t}"
        path = f"{storage}/{name}" if storage else name
        try:
            return ole.read(path)
        except (KeyError, OSError):
            continue
    return None


def _prop_str(ole: OleFile, storage: str, tag: int) -> str:
    """读字符串属性：宽字符（001F）优先，ANSI（001E）兜底。"""
    raw = _read_prop(ole, storage, tag, (_TYPE_WIDE,))
    if raw is not None:
        return raw.decode("utf-16-le", errors="replace").rstrip("\x00")
    raw = _read_prop(ole, storage, tag, (_TYPE_ANSI,))
    if raw is None:
        return ""
    for enc in ("utf-8", "gb18030", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _prop_time(ole: OleFile, storage: str, tag: int) -> Optional[datetime]:
    """读 FILETIME（1601-01-01 起 100ns）属性。"""
    raw = _read_prop(ole, storage, tag, (_TYPE_TIME,))
    if raw is None or len(raw) < 8:
        return None
    v = struct.unpack_from("<Q", raw)[0]
    if v == 0:
        return None
    try:
        epoch = datetime(1601, 1, 1, tzinfo=timezone.utc)
        return epoch.fromtimestamp(  # type: ignore[attr-defined]
            epoch.timestamp() + v / 10_000_000, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def _prop_int(ole: OleFile, storage: str, tag: int) -> int:
    raw = _read_prop(ole, storage, tag, (_TYPE_INT,))
    if raw is None or len(raw) < 4:
        return 0
    return struct.unpack_from("<i", raw)[0]


def _hdr_escape(s: str) -> str:
    """头值去 CR/LF（防头注入；显示名来自不可信邮件数据）。"""
    return s.replace("\r", " ").replace("\n", " ").strip()


def _build_mime(ole: OleFile, log: Callable[[str], None]) -> Message:
    """从 MSG 属性流重建标准 MIME Message（未脱敏原样，脱敏交 eml 管道）。"""
    msg = Message()
    msg["MIME-Version"] = "1.0"

    subject = _prop_str(ole, "", _P_SUBJECT)
    if subject:
        msg["Subject"] = _hdr_escape(subject)

    sender_name = _prop_str(ole, "", _P_SENDER_NAME)
    sender_addr = _prop_str(ole, "", _P_SENDER_ADDR) or \
        _prop_str(ole, "", _P_SEND_ADDR2)
    if sender_name or sender_addr:
        msg["From"] = f"{_hdr_escape(sender_name)} <{sender_addr}>" \
            if sender_name and sender_addr else \
            _hdr_escape(sender_name or sender_addr)

    sent = _prop_time(ole, "", _P_SENT_TIME)
    if sent is not None:
        try:
            msg["Date"] = format_datetime(sent)
        except (ValueError, OSError):
            pass

    # 收件人：__recip_version1.0_#XXXXXXXX（storage，不是流），按名字序保证稳定
    recip_paths = sorted(
        p for p in ole.iter_storage_paths()
        if p.startswith("__recip_version1.0_") and "/" not in p)
    buckets = {"to": [], "cc": [], "bcc": []}
    for rp in recip_paths:
        rtype = _prop_int(ole, rp, _P_RCP_TYPE)
        name = _prop_str(ole, rp, _P_RCP_NAME)
        addr = _prop_str(ole, rp, _P_RCP_SMTP) or \
            _prop_str(ole, rp, _P_RCP_ADDR)
        entry = f"{_hdr_escape(name)} <{addr}>" if name and addr else \
            _hdr_escape(name or addr)
        if entry:
            buckets.get({1: "to", 2: "cc", 3: "bcc"}.get(rtype, "to"),
                        "to").append(entry)
    if buckets["to"]:
        msg["To"] = ", ".join(buckets["to"])
    if buckets["cc"]:
        msg["Cc"] = ", ".join(buckets["cc"])
    if buckets["bcc"]:
        msg["Bcc"] = ", ".join(buckets["bcc"])

    # 正文：文本 + HTML（multipart/alternative 时 eml 管道按 part 走）
    body = _prop_str(ole, "", _P_BODY)
    html_raw = _read_prop(ole, "", _P_BODY_HTML, (_TYPE_BIN,)) or \
        _read_prop(ole, "", _P_HTML2, (_TYPE_BIN,))
    html = html_raw.decode("utf-8", errors="replace") if html_raw else ""
    parts: List[Message] = []
    if body:
        p = Message()
        p.set_type("text/plain")
        p.set_param("charset", "utf-8")
        p.set_payload(body, "utf-8")
        parts.append(p)
    if html:
        p = Message()
        p.set_type("text/html")
        p.set_param("charset", "utf-8")
        p.set_payload(html, "utf-8")
        parts.append(p)

    # 附件：__attach_version1.0_#XXXXXXXX 的 3701 二进制原样内嵌
    attach_paths = sorted(
        p for p in ole.iter_storage_paths()
        if p.startswith("__attach_version1.0_") and "/" not in p)
    for ap in attach_paths:
        data = _read_prop(ole, ap, _P_ATTACH_DATA, (_TYPE_BIN,))
        if data is None:
            # 嵌套 .msg 等非常规附件：无独立二进制流，跳过并留痕
            log(f"[MSG] 附件无二进制负载，跳过内嵌：{ap}")
            continue
        fname = _prop_str(ole, ap, _P_ATTACH_LONG) or \
            _prop_str(ole, ap, _P_ATTACH_SHORT) or \
            _prop_str(ole, ap, _P_ATTACH_NAME) or "attachment.bin"
        fname = _hdr_escape(fname) or "attachment.bin"
        a = Message()
        mime, _ = mimetypes.guess_type(fname)
        a.set_type(mime or "application/octet-stream")
        a.set_param("name", fname)
        a.add_header("Content-Disposition", "attachment", filename=fname)
        a.add_header("Content-Transfer-Encoding", "base64")
        a.set_payload(data)   # as_bytes 阶段按 base64 编码
        parts.append(a)

    if not parts:
        # 无任何可抽取内容：给一个空文本 part，保证产物仍是合法 RFC822
        p = Message()
        p.set_type("text/plain")
        p.set_param("charset", "utf-8")
        p.set_payload("", "utf-8")
        parts.append(p)

    if len(parts) == 1:
        msg.set_payload(parts[0].get_payload())
        for k, v in parts[0].items():
            if k.lower() != "mime-version":
                msg[k] = v
        ctype = parts[0].get_content_type()
        msg.set_type(ctype)
        for k in ("charset", "name"):
            v = parts[0].get_param(k)
            if v:
                msg.set_param(k, v)
        if parts[0].get("Content-Transfer-Encoding"):
            msg["Content-Transfer-Encoding"] = \
                parts[0]["Content-Transfer-Encoding"]
        if parts[0].get("Content-Disposition"):
            msg["Content-Disposition"] = parts[0]["Content-Disposition"]
    else:
        msg.set_type("multipart/mixed")
        # boundary 必须跨运行稳定（digest 断言/比对），取附件路径的 md5。
        import hashlib as _h
        seed = _h.md5("|".join(attach_paths).encode("utf-8")).hexdigest()[:12]
        msg.set_payload(parts)   # 标准库：multipart 时 payload 为 part 列表
        msg.set_boundary(f"=_msgpart_{seed}")
    return msg


def redact_msg(src: str, dst: str, engine, mapping, cfg: RedactConfig,
               log: Optional[Callable[[str], None]] = None) -> int:
    """MSG -> 重建 MIME -> 复用 eml 脱敏核心 -> 写 RFC822 产物（dst 为 .eml）。

    返回替换总数（文本层 + 邮件头合计）。
    """
    if log is None:
        def log(_s: str) -> None:
            pass
    ensure_dest_dir(dst)
    ole = OleFile(src)
    msg = _build_mime(ole, log)
    total = _redact_headers(msg, engine, mapping)
    total += _redact_payload(msg, engine, mapping, cfg, log)
    with open(dst, "wb") as fh:
        fh.write(msg.as_bytes())
    return total

# -*- coding: utf-8 -*-
"""J-0017：脱敏产物隐形溯源水印（零宽字符，纯文本、完全离线）。

用途：交付脱敏文本时按接收者嵌入不可见标识，泄漏后提取比对台账定位来源。
与 GB/T 45909-2025 数字水印国标方向一致（隐形标识 + 唯一编号 + 时间），但
本实现是**纯文本零宽字符**方案，不引图像/频域水印依赖，符合 C5 铁律。

设计要点：
  * 水印 = 接收者 ID + 批次时间，编码为比特串（UTF-8 字节 → 8bit），
    用零宽字符承载：U+200B(ZWSP)=1、U+200C(ZWNJ)=0；
  * 前后加同步标记（固定的 16bit 魔数），提取时可靠定位，避免误判普通文本；
  * 插在文本**最末尾**（不影响正文阅读与等长假名实体本身）；
  * 默认不启用——这是显式工具，不进主脱敏链路，产物字节零影响；
  * 抗复制粘贴：零宽字符在纯文本复制中保留；OCR 重打字会丢失（已知边界）。

红线：零联网、零新增依赖、不写原文到水印（水印只含接收者 ID 与时间）。

CLI：
    不动脱敏_CLI.exe watermark embed -i <文本> --recipient <接收者> -o <输出>
    不动脱敏_CLI.exe watermark extract -i <带水印文本>
    不动脱敏_CLI.exe watermark strip -i <带水印文本> -o <输出>
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime
from typing import Optional, Sequence, Tuple

# 同步魔数（16bit），低位在前；提取时靠它定位水印起点，避免把正文零宽字符误判为水印
_SYNC = "1111000011110000"
_ZW_ONE = "\u200b"   # ZERO WIDTH SPACE   → bit 1
_ZW_ZERO = "\u200c"  # ZERO WIDTH NON-JOINER → bit 0


def _bits_to_zw(bits: str) -> str:
    return "".join(_ZW_ONE if b == "1" else _ZW_ZERO for b in bits)


def _zw_to_bits(zw: str) -> str:
    out = []
    for ch in zw:
        if ch == _ZW_ONE:
            out.append("1")
        elif ch == _ZW_ZERO:
            out.append("0")
    return "".join(out)


def _str_to_bits(text: str) -> str:
    return "".join(format(b, "08b") for b in text.encode("utf-8"))


def _bits_to_str(bits: str) -> str:
    out = bytearray()
    for i in range(0, len(bits) - 7, 8):
        out.append(int(bits[i:i + 8], 2))
    return out.decode("utf-8", errors="replace")


def _crc8(data: str) -> int:
    """CRC-8（多项式 0x07）校验字节，防随机零宽串误判为水印。"""
    crc = 0
    for b in data.encode("utf-8"):
        crc ^= b
        for _ in range(8):
            crc = ((crc << 1) ^ 0x07) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc


# 句子边界：中文句号/叹号/问号/分号 + 英文句号问号叹号 + 换行。
# 在每个边界后重复一份水印——即使只复制中间段落也能提取（r385 搜索轮发现）。
_SENT_END = set("。！？；!?;\n")


def _marker(recipient: str, ts: str) -> str:
    """生成一份带 CRC 的水印标记（同步魔数 + payload + CRC8）。"""
    payload = "WM2:" + recipient + "|" + ts
    bits = _SYNC + _str_to_bits(payload) + format(_crc8(payload), "08b")
    return _bits_to_zw(bits)


def _parse_payload(payload: str) -> Optional[Tuple[str, str]]:
    """解析并校验 payload；返回 (recipient, ts) 或 None。"""
    if not payload.startswith("WM2:"):
        return None
    body = payload[4:]
    if "|" not in body:
        return None
    recipient, ts = body.split("|", 1)
    return (recipient, ts) if recipient and ts else None


def _decode_at(bits: str, start: int) -> Optional[Tuple[Tuple[str, str], int]]:
    """从 bits 的 start 处尝试解一个完整标记；返回 ((recipient,ts), 结束位) 或 None。"""
    if start + len(_SYNC) > len(bits) or bits[start:start + len(_SYNC)] != _SYNC:
        return None
    p = start + len(_SYNC)
    # 逐字节解到尾部；payload 是 UTF-8，长度不定，靠 CRC 与结构校验定位。
    # 策略：从最短可能（"WM2:a|b"）到最长，找到第一个 CRC 自洽的切分点。
    for end in range(p + 8 * 3, min(len(bits) - 8, p + 8 * 512) + 1, 8):
        payload = _bits_to_str(bits[p:end])
        if not payload.startswith("WM2:"):
            continue
        crc_bits = bits[end:end + 8]
        if len(crc_bits) < 8:
            break
        if int(crc_bits, 2) != _crc8(payload):
            continue
        got = _parse_payload(payload)
        if got is not None:
            return got, end + 8
    return None


def embed(text: str, recipient: str, at: Optional[str] = None) -> str:
    """按句重复嵌入隐形溯源水印（正文逐字符不变）。

    Args:
        text: 脱敏后的正文（不含水印）。
        recipient: 接收者标识（如律所名/人员工号/批次号）。
        at: 可选时间戳字符串；不传则用当前时间（ISO 秒级）。

    Returns:
        每个句子边界后插一份标记的新文本；无标点时在末尾插一份。
    """
    ts = at or datetime.now().astimezone().isoformat(timespec="seconds")
    marker = _marker(recipient, ts)
    out = []
    inserted = False
    for ch in text:
        out.append(ch)
        if ch in _SENT_END:
            out.append(marker)
            inserted = True
    if not inserted:
        out.append(marker)
    return "".join(out)


def extract(text: str) -> Optional[Tuple[str, str]]:
    """滑动窗口提取水印，多数投票决定结果；无有效水印返回 None。

    全文扫描零宽字符段（不限末尾），CRC 校验过滤杂散零宽字符，
    对重复标记的解做 Counter 投票——抗截断、复制中段、字符合并错位。
    """
    # 把全文零宽字符段收集为 (bit串, 在原文中的位置)，逐段滑动解码
    runs: list[tuple[int, str]] = []
    i = 0
    while i < len(text):
        if text[i] in (_ZW_ONE, _ZW_ZERO):
            j = i
            parts = []
            while j < len(text) and text[j] in (_ZW_ONE, _ZW_ZERO):
                parts.append("1" if text[j] == _ZW_ONE else "0")
                j += 1
            runs.append((i, "".join(parts)))
            i = j
        else:
            i += 1

    from collections import Counter
    votes: Counter[Tuple[str, str]] = Counter()
    for _, bits in runs:
        start = 0
        while start < len(bits):
            got = _decode_at(bits, start)
            if got is None:
                start += 1
                continue
            payload, end = got
            votes[payload] += 1
            start = end  # 跳过已解码区间，避免同一标记重复计数
    if votes:
        return votes.most_common(1)[0][0]

    # 兼容旧版 WM1（末尾单份无 CRC）：仅当新版零候选时降级
    tail = []
    for ch in reversed(text):
        if ch in (_ZW_ONE, _ZW_ZERO):
            tail.append(ch)
        else:
            break
    if len(tail) < len(_SYNC) + 8:
        return None
    bits = "".join(reversed(["1" if c == _ZW_ONE else "0" for c in tail]))
    if not bits.startswith(_SYNC):
        return None
    payload = _bits_to_str(bits[len(_SYNC):])
    if payload.startswith("WM1:"):
        return _parse_payload("WM2:" + payload[4:])  # 复用解析
    return None


def strip(text: str) -> str:
    """移除全文所有零宽水印标记，返回干净正文。"""
    return "".join(ch for ch in text if ch not in (_ZW_ONE, _ZW_ZERO))


# ---------------------------------------------------------------- CLI

def _read(path: str) -> str:
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def _write(path: str, text: str) -> None:
    import os
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="watermark", description="脱敏产物隐形溯源水印（J-0017，纯文本零宽字符）")
    sub = parser.add_subparsers(dest="action", required=True)
    for name, help_text in (("embed", "嵌入水印"), ("extract", "提取水印"),
                            ("strip", "移除水印")):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("-i", "--input", required=True, help="输入文本文件路径")
        if name in ("embed", "strip"):
            p.add_argument("-o", "--output", required=True, help="输出文本文件路径")
        if name == "embed":
            p.add_argument("--recipient", required=True, help="接收者标识")
            p.add_argument("--at", default="", help="可选时间戳（ISO），默认当前时间")

    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        text = _read(args.input)
        if args.action == "embed":
            out = embed(text, args.recipient, args.at or None)
            _write(args.output, out)
            print("已嵌入隐形水印：接收者 %s（正文逐字符未改）" % args.recipient)
        elif args.action == "extract":
            got = extract(text)
            if got is None:
                print("未检出有效溯源水印")
                return 1
            print("检出水印：接收者 %s ｜ 时间 %s" % (got[0], got[1]))
        else:
            _write(args.output, strip(text))
            print("已移除末尾零宽水印段")
    except (ValueError, OSError, UnicodeError) as exc:
        print("错误：%s" % exc)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())

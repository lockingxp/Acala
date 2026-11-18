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


def embed(text: str, recipient: str, at: Optional[str] = None) -> str:
    """在文本末尾嵌入隐形溯源水印。

    Args:
        text: 脱敏后的正文（不含水印）。
        recipient: 接收者标识（如律所名/人员工号/批次号）。
        at: 可选时间戳字符串；不传则用当前时间（ISO 秒级）。

    Returns:
        末尾附零宽水印的新文本（正文逐字符不变）。
    """
    ts = at or datetime.now().astimezone().isoformat(timespec="seconds")
    payload = "WM1:" + recipient + "|" + ts
    bits = _SYNC + _str_to_bits(payload)
    return text + _bits_to_zw(bits)


def extract(text: str) -> Optional[Tuple[str, str]]:
    """从文本提取水印，返回 (接收者标识, 时间戳)；无有效水印返回 None。

    只扫描文本末尾的零宽字符段（嵌入位置固定），靠同步魔数校验。
    """
    tail = []
    for ch in reversed(text):
        if ch in (_ZW_ONE, _ZW_ZERO):
            tail.append(ch)
        else:
            break
    if len(tail) < len(_SYNC) + 8:
        return None
    zw = "".join(reversed(tail))
    bits = _zw_to_bits(zw)
    if not bits.startswith(_SYNC):
        return None
    payload = _bits_to_str(bits[len(_SYNC):])
    if not payload.startswith("WM1:"):
        return None
    body = payload[4:]
    if "|" not in body:
        return None
    recipient, ts = body.split("|", 1)
    return recipient, ts


def strip(text: str) -> str:
    """移除文本末尾的零宽水印段（如有），返回干净正文。"""
    end = len(text)
    while end > 0 and text[end - 1] in (_ZW_ONE, _ZW_ZERO):
        end -= 1
    return text[:end]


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

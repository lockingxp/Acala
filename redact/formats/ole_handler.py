"""
doc / wps（OLE2 复合文档，Word 97-2003 二进制格式）脱敏。

不装 LibreOffice 的前提下，二进制 .doc 只有一条可靠路：
把 WordDocument 流按 **UTF-16LE** 解码成字符串，在字符串上做识别，
再用**等长**字符串替换后编码回去。

为什么必须等长：
    .doc 是带偏移表的二进制结构，UTF-16LE 下「1 个字符 = 2 字节」，
    等长替换 = 字节数不变 = 所有偏移、长度字段依然正确 = 文件不会坏。
    所以本处理器强制走等长假名（PseudonymGenerator 本来就保证等长）。

限制（会在报告里如实写出，不藏着）：
    * 若某个 .doc 用 8-bit 压缩存英文、或文本被"快速保存"打散到旧流里，
      可能有残留。输出文件须按实测清单第 4 项解压/搜索校验。
    * 想要 100% 干净，用 --use-com 让本机已装的 WPS/Word 把它转成 docx 再处理。
"""

from __future__ import annotations

import os
import re
import shutil
from typing import Callable

from ..config import RedactConfig
from ..engine import apply_spans_to_chars
from ..textnorm import FoldedText

OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
ZIP_MAGIC = b"PK\x03\x04"

# 判断"这一片是不是像人话"：中文 + 常见可打印字符的占比
_TEXTY = re.compile(r"[一-龥　-〿＀-￯0-9A-Za-z，。、；：？！“”‘’（）【】《》\s\-—·．.,;:?!()\[\]/@]")


def is_ole(path: str) -> bool:
    try:
        with open(path, "rb") as fh:
            return fh.read(8) == OLE_MAGIC
    except Exception:
        return False


def _texty_ratio(text: str, pos: int, end: int, window: int = 24) -> float:
    """命中位置前后的「文本度」，用于排除二进制噪声误命中。"""
    s = max(0, pos - window)
    e = min(len(text), end + window)
    sample = text[s:e]
    if not sample:
        return 0.0
    return len(_TEXTY.findall(sample)) / len(sample)


def redact_ole(src: str, dst: str, engine, mapping, cfg: RedactConfig,
               log: Callable[[str], None] | None = None) -> tuple:
    """
    二进制 .doc 脱敏。返回 (替换数, 备注列表)。
    """
    notes: list[str] = []
    os.makedirs(os.path.dirname(os.path.abspath(dst)) or ".", exist_ok=True)

    with open(src, "rb") as fh:
        raw = fh.read()

    # UTF-16LE 按 2 字节对齐。Word 的文本段有可能落在奇数偏移上，
    # 此时整体解码会让每个字高低位互换、全是乱码。两种对齐都试一遍，
    # 取第一个能真正命中实体的视图。
    padded = raw if len(raw) % 2 == 0 else raw + b"\x00"
    result = None

    for offset in (0, 1):
        body = padded[offset:]
        if not body:
            continue
        try:
            text = body.decode("utf-16-le", errors="surrogatepass")
        except Exception as exc:
            notes.append(f"对齐 {offset} 解码失败：{exc}")
            continue

        folded = FoldedText(text)
        spans = engine.find(folded, mapping)

        kept = []
        dropped = 0
        for sp in spans:
            rs, re_ = folded.to_raw_span(sp.f_start, sp.f_end)
            # 只接受落在「像人话」区段的命中，避免把随机二进制当成实体改掉。
            # 阈值取得偏低是刻意的：漏脱敏的代价（信息外泄）远大于多脱一笔。
            # 而且所有替换都是等长的，即便误判也不会破坏文件结构。
            if _texty_ratio(text, rs, re_) >= 0.50:
                kept.append(sp)
            else:
                dropped += 1

        if dropped:
            notes.append(f"对齐 {offset}：跳过 {dropped} 处疑似二进制噪声的命中")

        if not kept:
            continue

        chars = list(text)
        count = apply_spans_to_chars(folded, kept, chars)
        try:
            new_body = "".join(chars).encode("utf-16-le", errors="surrogatepass")
        except Exception as exc:
            notes.append(f"对齐 {offset} 编码失败：{exc}")
            continue

        if len(new_body) != len(body):
            notes.append(f"对齐 {offset} 长度校验未通过，已跳过")
            continue

        new_data = bytearray(padded)
        new_data[offset: offset + len(new_body)] = new_body
        result = (bytes(new_data)[: len(raw)], count)
        break

    if result is None:
        shutil.copyfile(src, dst)
        notes.append("未在二进制流中定位到可替换的敏感信息，已原样复制，需人工确认")
        return 0, notes

    new_raw, count = result
    with open(dst, "wb") as fh:
        fh.write(new_raw)

    notes.append("二进制等长替换完成，务必按实测清单做解压/全文检索校验")
    return count, notes


def try_com_convert(src: str, dst_docx: str, log=None) -> bool:
    """
    用本机已装的 WPS / Word（COM）把 .doc 转成 .docx。
    这不是"装额外软件"，只是调用现成的 Office。
    失败返回 False，由调用方回退到字节码替换。
    """
    if os.name != "nt":
        return False
    try:
        import win32com.client  # type: ignore
    except Exception:
        if log:
            log("未装 pywin32，跳过 COM 转换")
        return False

    src_abs = os.path.abspath(src)
    dst_abs = os.path.abspath(dst_docx)
    for prog_id in ("KWPS.Application", "Word.Application"):
        app = None
        try:
            app = win32com.client.Dispatch(prog_id)
            app.Visible = False
            app.DisplayAlerts = 0
            doc = app.Documents.Open(src_abs, ReadOnly=True)
            doc.SaveAs2(dst_abs, FileFormat=16)   # 16 = docx
            doc.Close(False)
            if log:
                log(f"COM 转换成功：{prog_id}")
            return True
        except Exception as exc:
            if log:
                log(f"COM 转换失败（{prog_id}）：{exc}")
            continue
        finally:
            try:
                if app is not None:
                    app.Quit()
            except Exception:
                pass
    return False


def try_com_convert_back(src_docx: str, dst_doc: str, log=None) -> bool:
    """把 docx 转回 .doc（仅在 --use-com 且需要保持原格式时调用）。"""
    if os.name != "nt":
        return False
    try:
        import win32com.client  # type: ignore
    except Exception:
        return False

    for prog_id in ("KWPS.Application", "Word.Application"):
        app = None
        try:
            app = win32com.client.Dispatch(prog_id)
            app.Visible = False
            app.DisplayAlerts = 0
            doc = app.Documents.Open(os.path.abspath(src_docx), ReadOnly=True)
            doc.SaveAs2(os.path.abspath(dst_doc), FileFormat=0)   # 0 = .doc
            doc.Close(False)
            return True
        except Exception as exc:
            if log:
                log(f"转回 .doc 失败（{prog_id}）：{exc}")
            continue
        finally:
            try:
                if app is not None:
                    app.Quit()
            except Exception:
                pass
    return False

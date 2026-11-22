"""
RTF 富文本脱敏（r175 #359）。

RTF 是「控制字 + 文本跑」的流式标记格式，纯标准库即可解析；本项目
``rich_text.redact_rich_rtf`` 已实现完整的 RTF 脱敏器（只脱文本跑、保留
\\b / \\cell / \\par 等结构与分组，\\u 转义解码参与脱敏后重新 \\uNNNN? 编码），
本模块只做「读文件 → 调脱敏器 → 落盘」的薄封装。

编码策略：RTF 规范规定非 ASCII 一律走 ``\\'xx`` 字节转义或 ``\\uNNNN`` 转义，
正文本身是 7 位 ASCII；故读/写均以 latin1（字节 1:1 映射）处理最稳妥，
多字节原文由脱敏器内部的 ``\\'xx`` / ``\\u`` 逻辑负责，不会在外层被误码。
"""

from __future__ import annotations

from typing import Callable, List, Tuple
from ._common import ensure_dest_dir

from ..config import RedactConfig
from . import rich_text


def redact_rtf(src: str, dst: str, engine, mapping, cfg: RedactConfig,
               log: Callable[[str], None] | None = None) -> Tuple[int, List[str]]:
    """返回 (替换数, 备注列表)。RTF 文件入口。"""
    notes: List[str] = []
    ensure_dest_dir(dst)

    try:
        with open(src, "r", encoding="latin1") as fh:
            raw = fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        # r448：读失败抛异常让 _dispatch 标 res.ok=False——旧实现返回
        # (0, notes) 会让报告显示「成功」但产物缺失，误导用户。
        raise RuntimeError(f"RTF 读取失败：{type(exc).__name__}: {exc}") from exc

    out_rtf, _plain, count = rich_text.redact_rich_rtf(raw, engine, mapping)

    try:
        with open(dst, "w", encoding="latin1", newline="") as fh:
            fh.write(out_rtf)
    except OSError as exc:
        raise RuntimeError(f"RTF 写出失败：{type(exc).__name__}: {exc}") from exc

    if count > 0:
        notes.append("RTF 文本层已脱敏（控制字/分组结构保留）")
    else:
        notes.append("RTF 未发现敏感信息，原样复制，建议人工复核")
    return count, notes

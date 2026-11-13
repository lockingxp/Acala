"""
SVG 与通用 XML 脱敏（r176 格式扩展）。

两者皆为纯 XML（无 ZIP 容器）：
  * SVG：可见文本在 ``<text>`` / ``<tspan>`` / ``<textPath>``，跨 tspan 用 ``.tail``
    衔接 -> 复用 xml_text.redact_mixed，块边界取 ``<text>`` / ``<title>`` / ``<desc>``
    等；``<script>`` 整棵子树排除（SVG 可内嵌脚本）。
  * 通用 XML：无语义块概念，整棵树作为一块（block_tags 为空）按文档顺序拼接识别；
    适合数据导出 / 配置文件里的 PII 文本节点。

零新增依赖（lxml 既有）。
"""

from __future__ import annotations

from typing import Callable

from ..config import RedactConfig
from ._common import ensure_dest_dir
from .xml_text import redact_mixed_bytes

SVG_BLOCK_TAGS = {
    "text", "title", "desc", "textPath", "tref", "flowPara", "flowDiv", "a",
}
SVG_SKIP_TAGS = {"script", "style"}


def redact_svg(src: str, dst: str, engine, mapping, cfg: RedactConfig,
               log: Callable[[str], None] | None = None) -> int:
    """返回替换总数。"""
    ensure_dest_dir(dst)
    with open(src, "rb") as fh:
        raw = fh.read()
    new_data, count = redact_mixed_bytes(
        raw, engine, mapping,
        block_tags=SVG_BLOCK_TAGS, skip_tags=SVG_SKIP_TAGS, html=False,
        strip_active_content=getattr(cfg, "strip_active_content", False))
    with open(dst, "wb") as fh:
        fh.write(new_data)
    return count


def redact_xml(src: str, dst: str, engine, mapping, cfg: RedactConfig,
               log: Callable[[str], None] | None = None) -> int:
    """通用 XML：整棵树作为一块。返回替换总数。"""
    ensure_dest_dir(dst)
    with open(src, "rb") as fh:
        raw = fh.read()
    new_data, count = redact_mixed_bytes(
        raw, engine, mapping, block_tags=(), skip_tags=(), html=False,
        strip_active_content=getattr(cfg, "strip_active_content", False))
    with open(dst, "wb") as fh:
        fh.write(new_data)
    return count

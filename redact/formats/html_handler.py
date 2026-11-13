"""
HTML / HTM 脱敏（r176 格式扩展）。

可见文本跨 ``<span>`` / ``<a>`` / ``<div>`` 边界并用 ``.tail`` 衔接 ->
复用 xml_text.redact_mixed。``<script>`` / ``<style>`` 整棵子树排除（不脱 JS/CSS，
避免破坏结构与误伤）；其尾部 tail 仍属正常文本流，照常脱敏。

内嵌图片（``<img src=...>``）在独立 .html 中通常是外部 / 相对路径或 data: URI：
  * data: URI 位图可直接 OCR 涂黑；
  * 外部 / 相对路径图片不在单文件范围内，按「无法就地处理」跳过。
为控制范围与风险，本版本对 ``<img>`` 不做像素脱敏（HTML 多为网页 / 导出，文本层
已覆盖绝大多数 PII）。

clean_metadata 时清空 ``<meta name="author">`` / ``generator`` 的 content。
"""

from __future__ import annotations

from typing import Callable, Tuple

from ..config import RedactConfig
from ._common import ensure_dest_dir, local_name
from .xml_text import redact_mixed_bytes

HTML_BLOCK_TAGS = {
    "p", "div", "li", "td", "th", "h1", "h2", "h3", "h4", "h5", "h6",
    "blockquote", "pre", "caption", "dd", "dt", "figcaption", "title",
}
HTML_SKIP_TAGS = {"script", "style"}

# clean_metadata 时清空的 <meta> name
_HTML_META_ATTRS = {"author", "generator"}


def redact_html_bytes(data: bytes, engine, mapping, cfg: RedactConfig,
                      log: Callable[[str], None] | None = None) -> Tuple[bytes, int]:
    """字节级 HTML 脱敏（供文件与 EML text/html 部件复用）。返回 (new_bytes, count)。"""
    new_data, count = redact_mixed_bytes(
        data, engine, mapping,
        block_tags=HTML_BLOCK_TAGS, skip_tags=HTML_SKIP_TAGS, html=True,
        strip_active_content=getattr(cfg, "strip_active_content", False))
    if getattr(cfg, "clean_metadata", False):
        new_data, meta_count = _clean_meta(new_data)
        count += meta_count
    return new_data, count


def redact_html(src: str, dst: str, engine, mapping, cfg: RedactConfig,
                log: Callable[[str], None] | None = None) -> int:
    """返回替换总数。"""
    ensure_dest_dir(dst)
    with open(src, "rb") as fh:
        raw = fh.read()
    new_data, count = redact_html_bytes(raw, engine, mapping, cfg, log)
    with open(dst, "wb") as fh:
        fh.write(new_data)
    return count


def _clean_meta(data: bytes) -> Tuple[bytes, int]:
    """清空 <meta name="author"> / generator 的 content。"""
    from lxml import etree as _etree

    try:
        root = _etree.fromstring(data, _etree.HTMLParser(encoding="utf-8"))
    except Exception:
        return data, 0

    changed = 0
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        local = local_name(el.tag)
        if local == "meta":
            name = (el.get("name") or "").lower()
            if name in _HTML_META_ATTRS and el.get("content"):
                el.set("content", "")
                changed += 1
    if not changed:
        return data, 0
    return _etree.tostring(root, method="html", encoding="utf-8",
                           xml_declaration=False), changed

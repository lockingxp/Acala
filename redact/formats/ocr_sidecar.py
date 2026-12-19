"""r124：OCR 文字版（sidecar）统一实现 —— 扫描型 PDF 与独立图片共用。

为什么独立成模块
----------------
r119 只在 ``pdf_handler`` 里实现了「扫描页脱敏后另存一份可检索文本」，
而案卷里真正的扫描主体是独立图片（jpg/png，实测占扫描件绝大多数）。
把同一套逻辑复制到 ``image_handler`` 必然漂移，故抽成单一信源。

四条硬口径（缺一条即视为不合格）
--------------------------------
1. **只写脱敏后文本**：每行文本必须应用涂黑时算出的同一批 spans；
   绝不写原始 OCR 文本——那等于把敏感信息另存一份明文。
2. **零额外识别成本**：spans 由调用方传入，本模块不重复 ``engine.find``。
3. **写盘前残留闸门（fail-closed）**：文字版是纯文本，比位图更容易被全文
   检索/复制，泄漏后果更重。复用 r97/r98 产物自检的归一化键与高置信口径，
   发现高置信原文残留就**拒绝产出**，只报数量不报原文片段。
4. **原子写**：同目录临时文件 + ``os.replace``，失败绝不留半成品。

零联网、零新增第三方依赖。r125 起两条链路由**两个独立开关**控制：
``ocr_sidecar``（扫描型 PDF）与 ``ocr_sidecar_images``（独立图片），
互不联动、各自默认关；关时对应链路全短路，默认产物逐字节不变。
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

from ..atomic import atomic_write
from ..engine import apply_spans_to_chars
from ..textnorm import FoldedText, normalize_for_key
# 口径单一来源：与 r97 产物残留自检共用同一套索引与高置信阈值，
# 不在这里另写一份归一化/分级的规则，避免两处结论互相矛盾。
from .output_audit import (_HIGH_CONFIDENCE_KEY_LEN,
                            _all_positions_covered, _pseudo_cover_map,
                            build_audit_context)

OCR_SUFFIX = "_OCR.txt"
PageLines = Tuple[Optional[int], Sequence[str]]


class SidecarLeakError(RuntimeError):
    """写盘前发现高置信原文残留——按 fail-closed 拒绝产出文字版。"""


class SidecarEmptyError(RuntimeError):
    """没有任何 OCR 可读行——不产出空的文字版文件。"""


@dataclass(frozen=True)
class SidecarCheck:
    """写盘前残留闸门结论（只记数量，绝不携带原文片段）。"""

    high_hits: int
    suspect_hits: int
    note: str

    @property
    def blocked(self) -> bool:
        return self.high_hits > 0


def redacted_line(text: str, spans, pad_equal_length: bool = True) -> str:
    """把一行 OCR 文本按同一批 spans 写回替换串，返回**脱敏后**的行。

    ``apply_spans_to_chars`` 等长写入，字符数不变；无命中的行原样保留
    （脱敏稿本来就可以含非敏感正文）。
    """
    chars = list(text)
    if spans:
        apply_spans_to_chars(FoldedText(text), spans, chars,
                             pad_equal_length=pad_equal_length)
    return "".join(chars)


def sidecar_path(dst: str) -> str:
    """产物旁的文字版路径：``xxx_脱敏.pdf/jpg`` -> ``xxx_脱敏_OCR.txt``。"""
    return os.path.splitext(dst)[0] + OCR_SUFFIX


def check_leak(lines: Sequence[str], mapping) -> SidecarCheck:
    """写盘前只读自检：已登记的归一化原文键是否仍出现在文字版里。

    与 r98 一致：长键（证件号/电话/统一社会信用代码）一旦复现就是高置信；
    短键且该键的假名也同在，多半是结构词或归一化拼接，只计低置信疑似。
    ``surname`` 策略不写映射表时无可比对键，明确记为「无键」而非假装通过。
    """
    ctx = build_audit_context(mapping)
    if not ctx.keys:
        return SidecarCheck(0, 0, "无可比对原文键（该策略不写映射表）")

    folded = normalize_for_key("\n".join(lines))
    hits = [key for key in ctx.keys if key in folded]
    if not hits:
        return SidecarCheck(0, 0, "写盘前自检未发现原文残留")

    # r969（J-0350）：伪名在场不等于覆盖——短键降级须「全部出现位置
    # 都被伪名覆盖」，部分明文泄漏（同键多出现场景）不再被遮蔽。
    # 覆盖判定与产物残留自检同源（_fully_covered 逐字符联合覆盖）；
    # cover map 每文件只构建一次（惰性，全键复用）。
    cover = None
    high = []
    for key in hits:
        if len(key) >= _HIGH_CONFIDENCE_KEY_LEN:
            high.append(key)
            continue
        if cover is None:
            cover = _pseudo_cover_map(folded, ctx)
        if not _all_positions_covered(folded, ctx, key, cover):
            high.append(key)
    suspect = len(hits) - len(high)
    if suspect:
        note = (f"写盘前自检：高置信 {len(high)} 处、"
                f"低置信疑似 {suspect} 处（仅计数）")
    else:
        note = f"写盘前自检：高置信 {len(high)} 处（仅计数）"
    return SidecarCheck(len(high), suspect, note)


def _atomic_write(path: str, body: str) -> None:
    """同目录临时文件写完后原子替换，避免写一半留下半成品。

    r133 起复用 ``redact.atomic.atomic_write`` 统一信源；保留
    ``.ocr_sidecar_`` 前缀与「不做 fsync」的既有语义，使 r119 起
    OCR 文字版产物逐字节不变（含 Windows CRLF）。
    """
    atomic_write(path, body, prefix=".ocr_sidecar_", fsync=False)


def write_sidecar(dst: str, pages: Sequence[PageLines], mapping, *,
                  paged: bool) -> Tuple[str, SidecarCheck]:
    """生成并写出 OCR 文字版，返回 ``(路径, 闸门结论)``。

    ``paged=True``  供扫描型 PDF：每页带 ``— 第 N 页 —`` 标记（与 r119
                    输出格式逐字一致，不破坏既有产物基线）。
    ``paged=False`` 供独立图片：直接写行文本，单图无页码概念。

    抛 ``SidecarLeakError``（拒绝产出）/ ``SidecarEmptyError``（无内容）/
    ``OSError``（写盘失败）；调用方必须把三者显式写进报告备注，绝不静默。
    """
    all_lines: List[str] = [
        line for _page_no, lines in pages for line in lines if line
    ]
    if not all_lines:
        raise SidecarEmptyError("未识别到可读 OCR 文本")

    result = check_leak(all_lines, mapping)
    if result.blocked:
        raise SidecarLeakError(result.note)

    chunks: List[str] = []
    for page_no, lines in pages:
        if paged:
            chunks.append(f"— 第 {page_no} 页 —\n")
        chunks.append("\n".join(lines))
        chunks.append("\n\n" if paged else "\n")

    path = sidecar_path(dst)
    _atomic_write(path, "".join(chunks))
    return path, result

"""还原校验（J-0282，用户 2026-12-11 指示还原/审计/复核追平脱敏完成度）。

脱敏侧已有 audit_verify（残留审计）+ audit_gate（文档级门禁）；还原侧
此前只有粗糙计数（文本格式 `0 if new == raw else 1`），无残留检测、
无覆盖统计——还原稿是否真的还原干净无从判定。本模块补齐还原侧闭环：

  * opportunities：假名在脱敏稿中的出现次数（还原机会）
  * leftover：还原稿中仍残留的假名字面（必须为 0；还原不完整 = 失败）
  * restored = opportunities - leftover（还原发生数），coverage 还原率
  * 类型分布仅计数，不含原文
  * 与 r473 空白容忍口径一致：复用 restore_text 同款宽松模式
    （字符间允许空白），「假名被空白拆开」的变形同样计入，避免漏检

零明文：结果只含计数/类型/路径哈希；本模块不打印、不落盘任何原文或
假名。docx/xlsx/pdf 的还原产物文本抽取成本高，内联校验先覆盖文本格式
（txt/md/csv）；通用接口 verify_restore 供 GUI/CLI 对任意还原文本复核。
"""
from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field
from typing import Dict

from .mapping import MappingStore, _loose_pattern_cached

SUMMARY_ALLOWED_KEYS = frozenset({
    "tool", "matched", "opportunities", "restored", "leftover",
    "coverage", "passed", "types_opportunities", "types_leftover",
    "source_sha256",
})


def _path_fingerprint(path: str) -> str:
    """路径哈希指纹（零明文：摘要中不以明文出现本地路径）。"""
    if not path:
        return ""
    return hashlib.sha256(
        os.path.normpath(path).encode("utf-8")).hexdigest()[:16]


@dataclass
class RestoreVerifyResult:
    """单份还原稿的校验结论。"""

    matched: bool = False
    opportunities: int = 0
    leftover: int = 0
    types_opportunities: Dict[str, int] = field(default_factory=dict)
    types_leftover: Dict[str, int] = field(default_factory=dict)

    @property
    def restored(self) -> int:
        """还原发生数（机会 - 残留，下限 0：重叠匹配下不倒退）。"""
        return max(self.opportunities - self.leftover, 0)

    @property
    def coverage(self) -> float:
        """还原率（0-1；无机会时返回 -1 表示不适用）。"""
        if self.opportunities <= 0:
            return -1.0
        return self.restored / self.opportunities

    @property
    def passed(self) -> bool:
        """J-0282：还原稿中不得残留任何假名字面。"""
        return self.leftover == 0


def verify_restore(pseudo_text: str, restored_text: str,
                   mapping: MappingStore) -> RestoreVerifyResult:
    """对还原前后文本做假名残留与覆盖校验。

    遍历映射表（与 restore_text 同款排序与宽松模式），分别在脱敏稿与
    还原稿中计数假名出现：脱敏稿中的出现=还原机会；还原稿中的出现=
    残留（还原不完整）。重叠假名（短假名是长假名子串）在两侧一致
    重复计数，指标用于比较而非绝对精确。
    """
    res = RestoreVerifyResult()
    for (_etype, _key), value in mapping.sorted_pairs():
        if not value:
            continue
        pattern = _loose_pattern_cached(value)
        opp = sum(1 for _ in pattern.finditer(pseudo_text))
        left = sum(1 for _ in pattern.finditer(restored_text))
        if opp:
            res.matched = True
            res.opportunities += opp
            res.types_opportunities[_etype] = (
                res.types_opportunities.get(_etype, 0) + opp)
        if left:
            res.leftover += left
            res.types_leftover[_etype] = (
                res.types_leftover.get(_etype, 0) + left)
    return res


def verify_result_summary(result: RestoreVerifyResult,
                          source_path: str = "") -> dict:
    """零明文摘要：只含计数、类型分布与路径哈希指纹。"""
    return {
        "tool": "restore_verify",
        "matched": result.matched,
        "opportunities": result.opportunities,
        "restored": result.restored,
        "leftover": result.leftover,
        "coverage": round(result.coverage, 4),
        "passed": result.passed,
        "types_opportunities": dict(sorted(
            result.types_opportunities.items())),
        "types_leftover": dict(sorted(result.types_leftover.items())),
        "source_sha256": _path_fingerprint(source_path),
    }


def note_for(result: RestoreVerifyResult) -> str:
    """BatchReport.notes 用的一行结论（零明文：只有计数）。"""
    base = ("还原校验：机会 %d，还原 %d，残留 %d"
            % (result.opportunities, result.restored, result.leftover))
    if not result.matched:
        base += "（脱敏稿未发现映射表假名，请确认映射表与稿件匹配）"
    elif not result.passed:
        base += " ⚠ 还原不完整：仍有假名未还原，须人工核对"
    return base


# ---------------------------------------------------------------- 文件级校验

def _extract_xlsx_text(path: str) -> str:
    """xlsx 包内 XML 文本（sharedStrings/sheet 的 <t>，与 _restore_xlsx 同口径）。"""
    import zipfile

    from lxml import etree

    parts: list[str] = []
    with zipfile.ZipFile(path) as z:
        for name in z.namelist():
            low = name.lower()
            if not (low.endswith(".xml") and ("sharedstrings" in low or "sheet" in low)):
                continue
            try:
                root = etree.fromstring(z.read(name))
            except Exception:
                continue
            for el in root.iter():
                if el.tag.endswith("}t") and el.text:
                    parts.append(el.text)
    return "\n".join(parts)


def _extract_for_verify(path: str, kind: str) -> str:
    """按还原产物形态抽取文本（kind: auto/docx/xlsx/text）。"""
    if kind == "xlsx":
        return _extract_xlsx_text(path)
    if kind == "docx":
        from .audit import _extract_docx_text
        return _extract_docx_text(path)
    ext = os.path.splitext(path)[1].lower()
    if ext == ".xlsx":
        return _extract_xlsx_text(path)
    from .audit import extract_text
    return extract_text(path)


def verify_restore_file(src: str, dst: str, mapping: MappingStore,
                        kind: str = "auto") -> RestoreVerifyResult:
    """文件级还原校验：分别抽取脱敏稿与还原稿文本后 verify_restore。

    :param kind: 抽取器强制口径——docx/wps 还原产物是 docx 包（按 docx 抽），
        xlsx 按 <t> 抽，auto 按扩展名（txt/md/csv/pdf/doc 走 audit.extract_text）。
    覆盖 run_restore 文本钩子之外的 docx/xlsx：docx 侧可捕获 r473 等长守卫
    跳块导致的真实残留（占位符模式整块跳过 → 假名留在产物 → leftover>0）。
    """
    return verify_restore(_extract_for_verify(src, kind),
                          _extract_for_verify(dst, kind), mapping)

"""文档级泄漏门禁（J-0273，LeakageBench 对标）。

J790 轴 10：LeakageBench（arXiv:2609.02207）证明文档图像脱敏「定位 F1
提升但关键页泄漏率仍高」——按键统计的整体通过率会稀释单文档灾难：
100 份文档 99 份全过、1 份带 1 条真泄漏，按命中数看是万分之一，
按文档看是百分之一。本模块把产物自检从「按键统计」扩为「文档级判定」：

  * 任一真泄漏 / 重扫描遗漏 / 不可判定 → 该文档不合格
    （宁可误报不可放过，与 r401「不可判定 ≠ 通过」同源）
  * PDF 产物发布前须逐份完成渲染页复核确认（文本抽取通过 ≠ 渲染层
    无残留：红章/图片/OCG 旁路面，J-0266/J-0271 已证旁路面存在）
  * release_ready = 全部文档 pass 且全部 PDF 渲染复核已确认

零明文：判定只用计数/扩展名/路径元数据；summary() 只输出计数与
路径哈希指纹，不含任何原文、上下文或 needle。GUI 接线（审计页门禁
面板/渲染复核确认按钮）归 ZJL/GUI 轮，业务逻辑就绪后 GUI 只需调用
document_verdicts / ReleaseGate。
"""
from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from typing import Dict, List

from .audit import AuditReport


def _path_fingerprint(path: str) -> str:
    """路径哈希指纹（零明文：摘要中不以明文出现本地路径）。"""
    return hashlib.sha256(
        os.path.normpath(path).encode("utf-8")).hexdigest()[:16]


def _pdf_pages(path: str) -> int:
    """PDF 页数（信息性字段；读取失败返回 -1，不影响判定）。"""
    try:
        from pypdf import PdfReader
        return len(PdfReader(path).pages)
    except Exception:
        return -1


@dataclass
class DocumentVerdict:
    """单份文档的门禁判定。"""

    file: str
    file_ext: str
    leaks: int = 0
    whitelist: int = 0
    re_scan: int = 0
    unverifiable: bool = False
    pages: int = -1
    render_review_required: bool = False

    @property
    def passed(self) -> bool:
        """J-0273：任一残留/不可判定 → 整文档不合格。"""
        return (not self.unverifiable
                and self.leaks == 0 and self.re_scan == 0)


def document_verdicts(report: AuditReport) -> List[DocumentVerdict]:
    """从 AuditReport 汇总每份文档的判定（文档级泄漏门禁数据源）。

    leaks/whitelist 按文件聚合自 report.leaks / report.white_listed；
    re_scan 按文件取自 report.files[fp]["re_scan"]（audit.py 已改为
    逐文件计数）；unverifiable 取自 report.unverifiable。PDF 产物标记
    渲染页复核义务。输出按路径排序，同输入同输出（确定性口径）。
    """
    files = set(report.files.keys())
    for h in report.leaks:
        files.add(h.file)
    for h in report.white_listed:
        files.add(h.file)
    files.update(report.unverifiable)

    verdicts: List[DocumentVerdict] = []
    for fp in sorted(files):
        ext = os.path.splitext(fp)[1].lower()
        is_pdf = ext == ".pdf"
        info = report.files.get(fp) or {}
        verdicts.append(DocumentVerdict(
            file=fp,
            file_ext=ext,
            leaks=sum(1 for h in report.leaks if h.file == fp),
            whitelist=sum(1 for h in report.white_listed if h.file == fp),
            re_scan=int(info.get("re_scan", 0) or 0),
            unverifiable=fp in report.unverifiable,
            pages=_pdf_pages(fp) if is_pdf else -1,
            render_review_required=is_pdf,
        ))
    return verdicts


class ReleaseGate:
    """发布前门禁：全部文档 pass 且全部 PDF 渲染页复核已确认。"""

    def __init__(self, verdicts: List[DocumentVerdict]):
        self.verdicts = list(verdicts)
        self._render_done: Dict[str, bool] = {}

    @property
    def failed(self) -> List[DocumentVerdict]:
        return [v for v in self.verdicts if not v.passed]

    @property
    def render_pending(self) -> List[DocumentVerdict]:
        return [v for v in self.verdicts
                if v.render_review_required and not self._render_done.get(v.file)]

    @property
    def release_ready(self) -> bool:
        return not self.failed and not self.render_pending

    def acknowledge_render(self, file_path: str) -> bool:
        """渲染页复核确认（仅对 PDF 义务文档生效）。"""
        for v in self.verdicts:
            if v.file == file_path and v.render_review_required:
                self._render_done[file_path] = True
                return True
        return False

    def summary(self) -> dict:
        """零明文摘要：只含计数、扩展名与路径哈希指纹。"""
        return {
            "tool": "audit_gate",
            "docs_total": len(self.verdicts),
            "docs_pass": len(self.verdicts) - len(self.failed),
            "docs_fail": len(self.failed),
            "leaks_total": sum(v.leaks for v in self.verdicts),
            "re_scan_total": sum(v.re_scan for v in self.verdicts),
            "unverifiable_total": sum(
                1 for v in self.verdicts if v.unverifiable),
            "pdf_total": sum(
                1 for v in self.verdicts if v.render_review_required),
            "pdf_render_pending": len(self.render_pending),
            "release_ready": self.release_ready,
            "failed_profiles": [
                {
                    "file_sha256": _path_fingerprint(v.file),
                    "file_ext": v.file_ext,
                    "leaks": v.leaks,
                    "re_scan": v.re_scan,
                    "unverifiable": v.unverifiable,
                }
                for v in self.failed
            ],
        }

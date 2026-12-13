"""审计证明文件导出（J-0285，Redactic/IBM Redaction Agent 对标）。

J823 轴 8：商业复核台（Redactic）每份导出带 SHA-256 指纹证书与分类
计数、IBM Redaction Agent 有工作区摘要。本项目 verify_result_summary
（J-0258 侧）与 audit_gate.summary（J-0273 侧）已有零明文摘要，缺可
导出的证明文件形态。本模块把三段摘要合成一份可交付的 JSON 证明：

  * audit 段：审计口径计数（文件数/键数/泄漏/白名单/重扫描/不可判定）
  * documents 段：逐文件判定 + 内容 SHA256 指纹（复用 integrity.sha256_file）
  * gate 段：文档级门禁结论（未生成时明确标注 generated=false）
  * 零明文：路径只出哈希指纹（与 audit_gate._path_fingerprint 同口径），
    needle/context 绝不进证明；文件指纹可用「生成完整性清单」(r151) 复算核对。
"""
from __future__ import annotations

import hashlib
import json
from typing import Dict, List, Optional

from .audit import AuditReport
from .audit_gate import ReleaseGate, _path_fingerprint, document_verdicts
from .integrity import sha256_file

PROOF_VERSION = 1

_NOTICE = (
    "零明文证明：本文件只含哈希指纹与计数，不含原文、命中词或路径明文。"
    "文件内容指纹为产物 SHA256 前 16 位，可用审计页「生成完整性清单」复算核对；"
    "路径指纹为规范化路径 SHA256 前 16 位。"
)


def _content_fingerprint(path: str) -> str:
    """产物内容指纹（不存在/不可读返回空串，不抛异常）。"""
    try:
        return sha256_file(path)[:16]
    except Exception:
        return ""


def build_proof(report: AuditReport,
                gate: Optional[ReleaseGate] = None,
                created: str = "") -> dict:
    """构建审计证明文件内容（纯数据，不落盘）。

    report：audit_verify 的结论；gate：ReleaseGate（可选，未生成门禁时
    gate 段标注 generated=false，发布结论为 null——不可判定 ≠ 通过）。
    """
    verdicts = document_verdicts(report)
    documents: List[Dict[str, object]] = []
    for v in verdicts:
        documents.append({
            "path_sha256": _path_fingerprint(v.file),
            "content_sha256": _content_fingerprint(v.file),
            "file_ext": v.file_ext,
            "leaks": v.leaks,
            "whitelist": v.whitelist,
            "re_scan": v.re_scan,
            "unverifiable": v.unverifiable,
            "pages": v.pages,
            "render_review_required": v.render_review_required,
            "verdict": "pass" if v.passed else "fail",
        })

    if gate is not None:
        gate_section: Dict[str, object] = {
            "generated": True,
            "summary": gate.summary(),
        }
        release_ready: Optional[bool] = gate.release_ready
    else:
        gate_section = {
            "generated": False,
            "reason": "未生成门禁判定（请先在审计页点「生成门禁判定」）",
        }
        release_ready = None

    return {
        "tool": "audit_proof",
        "version": PROOF_VERSION,
        "created": created,
        "notice": _NOTICE,
        "audit": {
            "created": report.created,
            "files_checked": report.files_checked,
            "mapping_keys_checked": report.mapping_keys_checked,
            "leaks_total": len(report.leaks),
            "whitelist_total": len(report.white_listed),
            "re_scan_total": report.re_scan_hits,
            "unverifiable_total": len(report.unverifiable),
            "audit_passed": report.passed,
            "root_fingerprints": sorted(
                _path_fingerprint(r) for r in report.roots),
        },
        "documents": documents,
        "gate": gate_section,
        "release_ready": release_ready,
    }


def proof_digest(proof: dict) -> str:
    """证明文件自指纹（canonical JSON 的 SHA256 前 16 位）。

    证明自身内容变化（哪怕一个计数）都会改变自指纹——防篡改锚点。
    """
    canonical = json.dumps(proof, ensure_ascii=False,
                           sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def write_proof(proof: dict, path: str) -> str:
    """写证明 JSON 文件（UTF-8、LF），返回实际路径。"""
    payload = dict(proof)
    payload["proof_sha256"] = proof_digest(proof)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    return path


# ---------------------------------------------------------------- 报告对比

def diff_reports(prev: AuditReport, curr: AuditReport) -> dict:
    """两次审计报告结构化对比（J-0291，OpenMed AuditDiff 对标）。

    支撑 GB/T 46903-2025 整改台账闭环：整改前后报告对比 = 整改有效性
    证据。输出纯计数与路径指纹（零明文：needle 绝不出现，泄漏条目级
    对比只出 resolved/new/persist 计数）。
    """
    def _hits(report: AuditReport) -> dict:
        out: Dict[tuple, int] = {}
        for h in report.leaks:
            key = (_path_fingerprint(h.file), h.needle)
            out[key] = out.get(key, 0) + 1
        return out

    prev_hits = _hits(prev)
    curr_hits = _hits(curr)
    resolved = sum(1 for k in prev_hits if k not in curr_hits)
    new = sum(1 for k in curr_hits if k not in prev_hits)
    persist = sum(1 for k in curr_hits if k in prev_hits)

    def _counts(r: AuditReport) -> Dict[str, object]:
        return {
            "files_checked": r.files_checked,
            "leaks_total": len(r.leaks),
            "whitelist_total": len(r.white_listed),
            "re_scan_total": r.re_scan_hits,
            "unverifiable_total": len(r.unverifiable),
            "passed": r.passed,
        }

    pc, cc = _counts(prev), _counts(curr)
    changed = [k for k in pc if pc[k] != cc[k]]
    return {
        "tool": "audit_diff",
        "prev_counts": pc,
        "curr_counts": cc,
        "changed_fields": changed,
        "leaks_resolved": resolved,
        "leaks_new": new,
        "leaks_persist": persist,
        "improved": (resolved > 0 or new == 0)
                    and cc["leaks_total"] <= pc["leaks_total"],
    }

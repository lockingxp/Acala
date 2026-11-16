"""r163：机器可读报告（纯附加输出，默认关，结构性零侵入）。

r160 三十轴调研 D3：竞品（Philter / Apryse / Presidio / legal-anonymizer）
把 API-first、批处理编排与可审计输出作为标配，而本工具报告是 txt/Markdown、
机器不可读。本模块把 BatchReport 转成稳定 schema 的 JSON，供脚本、办案系统
或 CI 消费。

红线（与 r93「默认不写原文」一脉相承）：
  * **只含计数、状态、固定标识与文件哈希**，绝不写实体原文、假名、映射表、
    低置信命中明细、疑似明细或备注正文；
  * 文件名沿用 txt 报告口径原样保留（basename），privacy_note 明示若文件名
    本身含敏感信息应先改名；
  * 默认不产生该文件——只有显式传入 --json-report <路径> 才写；
  * 不进 pipeline.run、不新增 RedactConfig 字段、不碰 GUI / 网页布局；
  * 原子写（同目录临时文件 + os.replace），失败不留半成品。

CLI：
    不动脱敏_CLI.exe redact -i <输入> --json-report D:/out/report.json
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from typing import Any, Optional

SCHEMA = "acala.report.v1"
PRIVACY_NOTE = (
    "本文件只含计数、状态、固定标识与文件哈希；不含实体原文、假名、映射表、"
    "低置信命中明细或备注正文。文件名按源 basename 原样保留，若文件名本身含"
    "敏感信息请先行改名。"
)


def _sha256(path: str) -> str:
    if not path or not os.path.isfile(path):
        return ""
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
    except OSError:
        return ""
    return h.hexdigest()


def _counts(d: Optional[dict]) -> dict:
    """把 {类型: [条目...]} 压成 {类型: 计数}，绝不回带条目内容。"""
    return {str(k): len(v) for k, v in sorted((d or {}).items())}


def to_machine_dict(grp, version: str = "") -> dict:
    """BatchReport → 稳定 schema 的纯计数 dict。"""
    results = list(getattr(grp, "results", []) or [])
    ok = sum(1 for r in results if r.ok and not r.skipped)
    skipped = sum(1 for r in results if r.skipped)
    failed = len(results) - ok - skipped
    files = []
    for i, r in enumerate(results, 1):
        structural = str(getattr(r, "audit_structural", "") or "")
        audit_status = str(getattr(r, "audit_status", "") or "")
        files.append({
            "index": i,
            "source_name": os.path.basename(str(getattr(r, "source", "") or "")),
            "ok": bool(r.ok),
            "skipped": bool(r.skipped),
            "replaced": int(getattr(r, "replaced", 0) or 0),
            "audit_status": audit_status,
            "audit_hits": int(getattr(r, "audit_hits", 0) or 0),
            "structural_summary": structural,
            "needs_review": ("warn" in structural or audit_status in
                             ("residual", "error")),
            "output_sha256": _sha256(str(getattr(r, "output", "") or "")),
        })
    payload: dict[str, Any] = {
        "schema": SCHEMA,
        "tool": "不动脱敏",
        "version": version,
        "privacy_note": PRIVACY_NOTE,
        "strategy": str(getattr(grp, "strategy", "") or ""),
        "write_mapping": bool(getattr(grp, "write_mapping", False)),
        "counts": {"total": len(results), "ok": ok, "failed": failed,
                   "skipped": skipped},
        "detected_by_type": _counts(getattr(grp, "detected", None)),
        "review_by_type": _counts(getattr(grp, "review", None)),
        "suspect_by_type": _counts(getattr(grp, "suspect", None)),
        "audit": {
            "pass": int(getattr(grp, "audit_pass", 0) or 0),
            "residual": int(getattr(grp, "audit_residual", 0) or 0),
            "suspect": int(getattr(grp, "audit_suspect", 0) or 0),
            "skipped": int(getattr(grp, "audit_skipped", 0) or 0),
            "errors": int(getattr(grp, "audit_errors", 0) or 0),
            "no_text_layer": int(getattr(grp, "audit_no_text", 0) or 0),
            "structural_warn": int(getattr(grp, "audit_structural_warn", 0) or 0),
            "structural_err": int(getattr(grp, "audit_structural_err", 0) or 0),
        },
        "ner_tier": str((getattr(grp, "ner_info", {}) or {}).get("tier", "") or ""),
        "blacklist_words": int(getattr(grp, "blacklist_words", 0) or 0),
        "degraded_ocr": int(getattr(grp, "degraded_ocr", 0) or 0),
        "degraded_ner": int(getattr(grp, "degraded_ner", 0) or 0),
        "watermark_dropped": int(getattr(grp, "watermark_dropped", 0) or 0),
        "files": files,
    }
    # r284 / Z-0028：NER 标签映射失效的两个计数**只在真正降级时**才出现。
    # 这样正常路径的 JSON 逐字节不变（默认链路 e2e digest 不受影响），
    # 而一旦标签体系对不上，机器可读报告里就有明确字段可查。
    label_degraded = int(getattr(grp, "degraded_ner_label", 0) or 0)
    if label_degraded:
        payload["degraded_ner_label"] = label_degraded
        payload["ner_label_unmapped"] = int(
            getattr(grp, "ner_label_unmapped", 0) or 0)
    return payload


def write_machine_report(path: str, grp, version: str = "") -> dict:
    """原子写出 JSON 报告，返回同一份 payload（便于调用方直接复用）。"""
    if not path:
        raise ValueError("报告路径不能为空")
    payload = to_machine_dict(grp, version)
    target = os.path.abspath(path)
    parent = os.path.dirname(target) or "."
    os.makedirs(parent, exist_ok=True)
    data = (json.dumps(payload, ensure_ascii=False, indent=2,
                       sort_keys=True) + "\n").encode("utf-8")
    fd, tmp = tempfile.mkstemp(prefix="._acala_report_", dir=parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return payload


def assert_zero_plaintext(payload: dict, secrets) -> None:
    """自检辅助：确认任何受保护串都没有进入 JSON（供测试与调用方使用）。"""
    blob = json.dumps(payload, ensure_ascii=False)
    for s in secrets:
        if s and s in blob:
            raise ValueError("机器报告中出现受保护内容")

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""审计摘要预生成：主代理本地跑，产出 audit_digest.json。

背景（2026-11-27）：独立审计子代理多次卡死——根因是子代理自己逐文件做全量
diff（大文件单次工具调用输出爆炸/长 IO 无上限）。本脚本把机械比对部分
（字符量、替换数、强模式残留指纹）在主代理侧一次算完，子代理只读摘要 +
小粒度抽查，任务从「20 目录全量 diff」缩成「读摘要 + 定向复核」。

零明文落盘：残留证据只记 ****尾4位 指纹，不记完整原文。
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

RUNS = ROOT / "self_improve" / "runs"
ROUND = int(sys.argv[1]) if len(sys.argv) > 1 else 486
rdir = RUNS / f"r{ROUND:03d}"

ID18 = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")
PHONE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")


def extract(path: Path) -> str:
    """产物文本抽取（复用产品接口，失败回退纯文本）。"""
    from redact.formats import classify
    from redact.formats.output_audit import extract_output_text

    kind = classify(str(path))
    try:
        return extract_output_text(str(path), kind)
    except Exception:
        try:
            return path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""


def _sha256(path: Path) -> str:
    import hashlib
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def main() -> int:
    manifest = json.load(open(rdir / "manifest.json", encoding="utf-8"))
    results = []
    for case in manifest["results"]:
        if "staged" not in case:  # 跳过目录（无文本类文件）无 staged
            continue
        staged = Path(case["staged"])
        report = json.load(open(case["json_report"], encoding="utf-8"))
        # r819 权威配对：产物名 = 脱敏(源文件名)（文件名里的数字/日期/机构名
        # 也被改写，UK_0001→UK_0112、20240918→1927-05），按文件名猜产物必错
        # （r805 sha 配对教训再现）。改用 JSON 报告的 output_sha256 配对。
        sha2prod: dict[str, Path] = {}
        for p in staged.rglob("*"):
            if p.is_file() and "_脱敏" in p.name:
                sha2prod[_sha256(p)] = p
        # 报告 source_name = 源 basename（嵌套子目录文件亦然，CLI 按输入名记录）
        rep_files = {f.get("source_name"): f for f in report.get("files", [])}
        entries = []
        # staged 下源文件（排除 _脱敏 产物与映射表；staged 是源镜像副本）
        src_files = [p for p in sorted(staged.rglob("*")) if p.is_file()
                     and "_脱敏" not in p.name
                     and not p.name.startswith("脱敏映射表")]
        for sp in src_files:
            # 报告 source_name = 源 basename（CLI 按输入文件名记录）
            rf = rep_files.get(sp.name, {})
            out_p = sha2prod.get(rf.get("output_sha256"))
            try:
                src_txt = sp.read_text(encoding="utf-8", errors="replace")
            except Exception:
                src_txt = ""
            out_txt = extract(out_p) if out_p is not None else ""
            # 强模式残留：源中证件号/手机号是否原样出现在产物
            src_ids = set(ID18.findall(src_txt)) | set(PHONE.findall(src_txt))
            leaked = sorted(v for v in src_ids if v in out_txt)
            leaked_fp = ["****" + v[-4:] for v in leaked]
            entries.append({
                "file": sp.name,
                "src_chars": len(src_txt),
                "out_chars": len(out_txt),
                "replaced": rf.get("replaced", 0),
                "paired": bool(out_p is not None),
                "leaked_strong_fp": leaked_fp,
            })
        results.append({
            "case": case["case"],
            "src_root": case["src"],
            "detected_by_type": report.get("detected_by_type", {}),
            "files": entries,
        })

    digest = {"round": ROUND, "cases": results}
    out = rdir / "audit_digest.json"
    out.write_text(json.dumps(digest, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    n_files = sum(len(c["files"]) for c in results)
    n_leak = sum(1 for c in results for f in c["files"]
                 if f["leaked_strong_fp"])
    print(f"摘要已写: {out}")
    print(f"cases: {len(results)}, files: {n_files}, 强模式疑似残留文件: {n_leak}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

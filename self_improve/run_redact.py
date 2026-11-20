#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""自我迭代②：对抽样案卷逐个跑脱敏 CLI，零污染校验，留 manifest。

每个案卷独立调用 main.py redact（短生命周期，避免内存累积）。产物写入
runs/rNNN/output/<案卷名>_脱敏/，映射表与 JSON 报告一并留存。
源案卷只读：运行前后逐文件 sha256 比对，不一致即判污染并中止。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT / "self_improve" / "runs"
MAIN = ROOT / "main.py"
PY = ROOT / ".venv" / "Scripts" / "python.exe"


def _sha256(path: Path, chunk: int = 1 << 20) -> str:
    """文件 sha256（分块）。"""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def _verify_no_pollution(case: dict[str, Any]) -> bool:
    """校验案卷源文件 sha256 与抽样时一致（零污染）。"""
    base = Path(case["path"])
    for rec in case["files"]:
        f = base / rec["path"]
        if not f.is_file() or _sha256(f) != rec["sha256"]:
            return False
    return True


def run_round(round_no: int, password: str = "AcalaSelfImp2026") -> dict[str, Any]:
    """对本轮全部抽样案卷跑脱敏，返回 manifest。

    Args:
        round_no: 轮次号
        password: 映射表密码（本地自迭代固定值，仅内部用）

    Returns:
        manifest dict，含每个案卷的命令/rc/产物路径/零污染结果
    """
    rdir = RUNS / f"r{round_no:03d}"
    sampled = json.loads((rdir / "sampled.json").read_text(encoding="utf-8"))
    out_root = rdir / "output"
    out_root.mkdir(exist_ok=True)

    results = []
    for case in sampled["cases"]:
        src = Path(case["path"])
        dst = out_root / (src.name + "_脱敏")
        mapping = out_root / (src.name + "_映射.map")
        jreport = out_root / (src.name + "_报告.json")
        # r392（用户口径）：迭代聚焦**规则层**，不跑 OCR。
        # 只喂「文本类」文件（docx/xlsx/txt/md/csv）——.doc 二进制的
        # P0 rescan 每份全量解码数秒、jpg 图片走 OCR、pdf 光栅化，均非
        # 规则层且太慢。按文件而非按目录传，绕开混合案卷里的重格式。
        text_exts = {".docx", ".xlsx", ".xlsm", ".txt", ".md", ".csv", ".xml", ".html", ".htm"}
        text_files = [src / f["path"] for f in case["files"]
                      if Path(f["path"]).suffix.lower() in text_exts
                      and (src / f["path"]).is_file()]
        if not text_files:
            results.append({"case": case["name"], "src": str(src),
                            "rc": 0, "skipped": "无文本类文件", "zero_pollution": True})
            print(f"[case] {case['name']} 跳过（无文本类文件）")
            continue
        # r392 零污染：CLI 无 --output，产物写源同目录会污染案卷。
        # 先把文本文件按案卷镜像复制到隔离区 staged/<案卷名>/，再对副本跑。
        import shutil
        staged = rdir / "staged" / case["name"]
        if staged.exists():
            shutil.rmtree(staged)
        staged.mkdir(parents=True)
        staged_files = []
        for tf in text_files:
            rel = tf.relative_to(src)
            target = staged / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(tf, target)
            staged_files.append(target)

        # 显式 --no-ocr + 三类默认跳过，双保险
        cmd = [str(PY), str(MAIN), "redact"]
        for tf in staged_files:
            cmd += ["-i", str(tf)]
        cmd += [
               "--strategy", "pseudonym", "--write-mapping", "-p", password,
               "--json-report", str(jreport), "--no-ocr",
               "--skip-images", "--skip-pdf", "--skip-ofd"]
        before_ok = _verify_no_pollution(case)
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", cwd=str(ROOT))
        after_ok = _verify_no_pollution(case)
        # r410（P2，r002 审计）：manifest 必须记录**实际**落盘路径——
        # CLI 无 --output，产物写在输入文件旁（staged 内 _脱敏 后缀），
        # 映射表固定名「脱敏映射表.map」落在 staged 根。旧 manifest 声称
        # output=../output/<案卷>_脱敏、mapping 为空，审计按图索骥找不到产物。
        actual_mapping = staged / "脱敏映射表.map"
        produced = []
        for tf in staged_files:
            stem = tf.stem + "_脱敏" + tf.suffix
            produced.append(str(tf.parent / stem))
        results.append({
            "case": case["name"],
            "src": str(src),
            "staged": str(staged),
            "staged_count": len(staged_files),
            "output": str(staged),
            "produced_files": produced,
            "mapping": str(actual_mapping) if actual_mapping.exists() else "",
            "json_report": str(jreport) if jreport.exists() else "",
            "cmd": " ".join(cmd),
            "rc": proc.returncode,
            "stdout_tail": (proc.stdout or "")[-500:],
            "stderr_tail": (proc.stderr or "")[-300:],
            "zero_pollution": before_ok and after_ok,
        })
        print(f"[case] {case['name']} rc={proc.returncode} 零污染={before_ok and after_ok}")

    manifest = {"round": round_no, "password_hint": "内部固定", "results": results}
    (rdir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def main() -> int:
    """CLI 入口。

    Returns:
        0 全部案卷 rc=0 且零污染 / 1 存在失败
    """
    ap = argparse.ArgumentParser(description="自我迭代②：真实案卷脱敏执行")
    ap.add_argument("--round", type=int, required=True, help="轮次号")
    ap.add_argument("--password", default="AcalaSelfImp2026", help="映射表密码")
    args = ap.parse_args()
    m = run_round(args.round, args.password)
    bad = [r for r in m["results"] if r["rc"] != 0 or not r["zero_pollution"]]
    print(f"[{'OK' if not bad else 'FAIL'}] 第 {args.round} 轮 {len(m['results'])} 案卷，"
          f"异常 {len(bad)}")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())

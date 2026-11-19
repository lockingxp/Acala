#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""自我迭代①：从真实案卷随机抽样 10 个案卷目录（可复现、零污染）。

源固定为 ./Desktop/案卷。排除已抽过的目录（历史
清单 runs/_sampled_history.json）、照片子目录、_脱敏 输出目录。每轮种子
= 轮次号，同一轮次重跑得到相同样本。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT / "self_improve" / "runs"
CASE_ROOT = Path("./Desktop/案卷")
HISTORY = RUNS / "_sampled_history.json"
SAMPLE_N = 10
EXCLUDE_PARTS = ("照片", "_DELETED", "_脱敏", "新建文件夹")


def _sha256(path: Path, chunk: int = 1 << 20) -> str:
    """计算文件 sha256（分块读，避免大文件占内存）。"""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def _is_case_dir(p: Path) -> bool:
    """判断是否为案卷目录：年度目录下的一级子目录、非排除项。"""
    if not p.is_dir():
        return False
    if any(x in p.name for x in EXCLUDE_PARTS):
        return False
    # 层级：案卷/<年份>案卷/<案卷名>
    if len(p.relative_to(CASE_ROOT).parts) != 2:
        return False
    return True


def sample(round_no: int, n: int = SAMPLE_N) -> dict[str, Any]:
    """按轮次种子抽样 n 个案卷，返回清单 dict。

    Args:
        round_no: 轮次号（作为随机种子，保证可复现）
        n: 抽样数量，默认 10

    Returns:
        清单 dict，含 seed / cases（路径、文件数、sha256 清单）/ excluded_count
    """
    if not CASE_ROOT.is_dir():
        raise FileNotFoundError(f"案卷根目录不存在：{CASE_ROOT}")

    used: list[str] = []
    if HISTORY.is_file():
        used = json.loads(HISTORY.read_text(encoding="utf-8")).get("sampled", [])

    all_cases = sorted(p for p in CASE_ROOT.glob("*/*") if _is_case_dir(p))
    candidates = [p for p in all_cases if str(p) not in used]
    if len(candidates) < n:
        # 历史用尽：重置（从头再抽，但提示）
        candidates = all_cases[:]
        print("[警告] 未抽案卷不足，已重置历史")

    rng = random.Random(round_no)
    picked = rng.sample(candidates, min(n, len(candidates)))

    cases = []
    for p in picked:
        files = sorted(f for f in p.rglob("*") if f.is_file()
                       and not any(x in f.name for x in EXCLUDE_PARTS))
        cases.append({
            "path": str(p),
            "name": p.name,
            "file_count": len(files),
            "files": [{"path": str(f.relative_to(p)), "sha256": _sha256(f)}
                      for f in files[:200]],  # 每案卷最多 200 文件的指纹
        })

    manifest = {
        "round": round_no,
        "seed": round_no,
        "case_root": str(CASE_ROOT),
        "total_cases": len(all_cases),
        "excluded_history": len(used),
        "cases": cases,
    }
    out_dir = RUNS / f"r{round_no:03d}"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "sampled.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    hist = {"sampled": used + [c["path"] for c in cases]}
    HISTORY.write_text(json.dumps(hist, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def main() -> int:
    """CLI 入口。

    Returns:
        0 成功 / 1 参数或抽样失败
    """
    ap = argparse.ArgumentParser(description="自我迭代①：随机抽样真实案卷")
    ap.add_argument("--round", type=int, required=True, help="轮次号（作为随机种子）")
    ap.add_argument("--n", type=int, default=SAMPLE_N, help="抽样案卷数，默认 10")
    args = ap.parse_args()
    m = sample(args.round, args.n)
    print(f"[OK] 第 {args.round} 轮抽样 {len(m['cases'])} 个案卷 "
          f"（总候选 {m['total_cases']}，历史排除 {m['excluded_history']}）")
    for c in m["cases"]:
        print(f"  - {c['name']}（{c['file_count']} 文件）")
    print(f"清单：{RUNS / f'r{args.round:03d}' / 'sampled.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

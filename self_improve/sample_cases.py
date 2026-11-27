#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""自我迭代①：从真实语料随机抽样 20 个目录（可复现、零污染）。

语料源（2026-11-22 用户扩充，默认 all）：
  - case：真实执法案卷 ./Desktop/案卷副本（年度/案名两级）
  - web ：网络资料 ./Desktop/网络资料（真实公开语料：
          人名数据/机构名录/地址数据/执法案卷/合同/常见脱敏对象分类，
          按「一级分类/二级子目录」取样，纯 .md/.csv 文本）
  - all ：两源合并取样（默认）

排除已抽过的目录（历史清单 runs/_sampled_history.json）、照片子目录、
已带 _脱敏 的输出目录。每轮种子=轮次号，同一轮次重跑得到相同样本。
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
CASE_ROOT = Path("./Desktop/案卷副本")
WEB_ROOT = Path("./Desktop/网络资料")
HISTORY = RUNS / "_sampled_history.json"
SAMPLE_N = 20  # 2026-11-23 用户明令：每批固定 20 个目录
CASE_QUOTA = 5  # 2026-11-27 用户明令：20 目录固定配比 案卷5+网络资料15
EXCLUDE_PARTS = ("照片", "_DELETED", "_脱敏", "新建文件夹", "脱敏报告")
# 网络资料取样的一级分类：真实公开语料目录（排除索引/元数据）
WEB_CATEGORIES = ("人名数据", "机构名录", "地址数据", "执法案卷", "合同",
                  "常见脱敏对象分类")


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


def _is_web_dir(p: Path) -> bool:
    """判断是否为网络资料可取样目录：一级分类下的二级子目录。

    网络资料结构：网络资料/<一级分类>/<二级子目录>/<文件>。
    少量一级分类（地址数据/机构名录）直接平铺文件，取其一级目录本身。
    """
    if not p.is_dir() or WEB_ROOT not in p.parents:
        return False
    if any(x in p.name for x in EXCLUDE_PARTS):
        return False
    rel = p.relative_to(WEB_ROOT)
    if rel.parts and rel.parts[0] not in WEB_CATEGORIES:
        return False
    # 二级子目录（如 网络资料/执法案卷/01-市场监管）或分类根本身
    return len(rel.parts) == 2 or (len(rel.parts) == 1 and rel.parts[0] in
                                   ("地址数据", "机构名录"))


def _collect_dirs(source: str) -> tuple[list[Path], Path]:
    """按语料源收集候选目录，返回 (目录列表, 源根路径)。"""
    if source in ("case", "all"):
        if not CASE_ROOT.is_dir():
            if source == "case":
                raise FileNotFoundError(f"案卷根目录不存在：{CASE_ROOT}")
        else:
            cases = sorted(p for p in CASE_ROOT.glob("*/*") if _is_case_dir(p))
    else:
        cases = []
    if source in ("web", "all"):
        if not WEB_ROOT.is_dir():
            if source == "web":
                raise FileNotFoundError(f"网络资料根目录不存在：{WEB_ROOT}")
        else:
            web_dirs = sorted(p for p in WEB_ROOT.glob("*/*") if _is_web_dir(p))
            # 平铺文件的分类根（地址数据/机构名录）也纳入
            web_dirs += sorted(cat for cat in WEB_ROOT.iterdir()
                               if cat.is_dir() and cat.name in ("地址数据", "机构名录"))
            cases += sorted(set(web_dirs))
    if not cases:
        raise FileNotFoundError(f"语料源 {source} 未找到任何候选目录")
    return cases, CASE_ROOT if source == "case" else (WEB_ROOT if source == "web" else ROOT)


def sample(round_no: int, n: int = SAMPLE_N, source: str = "all",
           max_files: int = 0, min_files: int = 0) -> dict[str, Any]:
    """按轮次种子抽样 n 个语料目录，返回清单 dict。

    Args:
        round_no: 轮次号（作为随机种子，保证可复现）
        n: 抽样数量，默认 20
        source: 语料源 case/web/all（默认 all）
        max_files: 单目录文件数上限，0=不限；>0 时过滤巨型目录（r010 实证：
          77494 文件的「08-行业专项」让脱敏跑几十分钟，规则层迭代用不上）
        min_files: 单目录文件数下限，0=不限；>0 过滤空目录/样本过小的目录

    Returns:
        清单 dict，含 seed / cases（路径、文件数、sha256 清单）/ excluded_count
    """
    all_dirs, _ = _collect_dirs(source)

    # 2026-11-27 用户明令：all 源按固定配比抽样——案卷 5 + 网络资料 15。
    # 记录每目录来源，供审计区分案卷/公开语料口径。
    if source == "all":
        case_dirs, _ = _collect_dirs("case")
        web_dirs, _ = _collect_dirs("web")
        pool = [("case", p) for p in case_dirs] + [("web", p) for p in web_dirs]
    else:
        pool = [(source, p) for p in all_dirs]

    used: list[str] = []
    if HISTORY.is_file():
        used = json.loads(HISTORY.read_text(encoding="utf-8")).get("sampled", [])

    candidates = [item for item in pool if str(item[1]) not in used]
    if max_files > 0 or min_files > 0:
        # r010/r011：先数文件再过滤（中等规模口径）。_collect_dirs 已排除索引/
        # 照片等，这里补齐文件数区间护栏——上限避巨无霸拖死脱敏，
        # 下限避空目录浪费样本位（r011 抽到 2 个 0 文件目录）。
        def _size_ok(p: Path) -> bool:
            cnt = sum(1 for f in p.rglob("*") if f.is_file()
                      and not any(x in str(f.relative_to(p))
                                  for x in EXCLUDE_PARTS))
            return (max_files <= 0 or cnt <= max_files) and cnt >= min_files
        before = len(candidates)
        candidates = [item for item in candidates if _size_ok(item[1])]
        print(f"[规模过滤] {min_files}~{max_files or '∞'} 文件：{before} → {len(candidates)} 个候选")
    if len(candidates) < n:
        # 历史用尽：重置（从头再抽，但提示）
        candidates = pool[:]
        print("[警告] 未抽语料不足，已重置历史")

    rng = random.Random(round_no)
    if source == "all":
        # 固定配比：案卷 CASE_QUOTA 个 + 网络资料补足 n（n=20 → 5+15）
        case_c = [p for s, p in candidates if s == "case"]
        web_c = [p for s, p in candidates if s == "web"]
        case_n = min(CASE_QUOTA, len(case_c))
        web_n = min(n - case_n, len(web_c))
        picked = rng.sample(case_c, case_n) + rng.sample(web_c, web_n)
        rng.shuffle(picked)
        quota = {"case": case_n, "web": web_n}
        print(f"[配比] 案卷 {case_n} + 网络资料 {web_n}（固定 {CASE_QUOTA}+{n - CASE_QUOTA}）")
    else:
        picked = [p for _, p in rng.sample(candidates, min(n, len(candidates)))]
        quota = None

    cases = []
    for p in picked:
        # r486 审计 P0：按**相对路径**匹配排除词——「脱敏报告/」子目录下
        # 的文件自身名字不含关键词，按 f.name 匹配会漏网（历史脱敏报告
        # 含「原文->替换值」节选，混进语料会被审计当产物泄漏误报）。
        files = sorted(f for f in p.rglob("*") if f.is_file()
                       and not any(x in str(f.relative_to(p))
                                   for x in EXCLUDE_PARTS))
        src = next((s for s, q in pool if q == p), source)
        cases.append({
            "path": str(p),
            "name": p.name,
            "source": src,
            "file_count": len(files),
            "files": [{"path": str(f.relative_to(p)), "sha256": _sha256(f)}
                      for f in files[:200]],  # 每案卷最多 200 文件的指纹
        })

    manifest = {
        "round": round_no,
        "seed": round_no,
        "source": source,
        "quota": quota,
        "case_root": str(CASE_ROOT),
        "web_root": str(WEB_ROOT),
        "total_cases": len(all_dirs),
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
    ap = argparse.ArgumentParser(description="自我迭代①：随机抽样真实语料目录")
    ap.add_argument("--round", type=int, required=True, help="轮次号（作为随机种子）")
    ap.add_argument("--n", type=int, default=SAMPLE_N, help="抽样数量，默认 20")
    ap.add_argument("--source", choices=("case", "web", "all"), default="all",
                    help="语料源：case=真实案卷 / web=桌面网络资料 / all=两源合并（默认）")
    ap.add_argument("--max-files", type=int, default=0,
                    help="单目录文件数上限，0=不限（默认）；建议 120 过滤巨型目录")
    ap.add_argument("--min-files", type=int, default=0,
                    help="单目录文件数下限，0=不限（默认）；建议 3 过滤空目录")
    args = ap.parse_args()
    m = sample(args.round, args.n, args.source, args.max_files, args.min_files)
    print(f"[OK] 第 {args.round} 轮从 {args.source} 抽样 {len(m['cases'])} 个语料目录 "
          f"（总候选 {m['total_cases']}，历史排除 {m['excluded_history']}）")
    for c in m["cases"]:
        print(f"  - {c['name']}（{c['file_count']} 文件）")
    print(f"清单：{RUNS / f'r{args.round:03d}' / 'sampled.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

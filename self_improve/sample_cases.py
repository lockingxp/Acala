#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""自我迭代①：按「案卷 1 文件夹 : 网络资料 15 倍文件数」抽样（可复现、零污染）。

语料源（2026-12-08 用户令：网络资料 与 网络资料2 已合并，单一语料根）：
  - case：真实执法案卷 ./Desktop/案卷副本（年度/案名两级）
  - web ：网络资料 ./Desktop/网络资料（合并后六个一级分类：
          01-政府采购公告 / 02-合同 / 03-执法案卷 / 04-简中报纸杂志 /
          05-常见脱敏对象分类 / 06-人名数据）

**配比口径（2026-12-08 23:41 用户澄清，覆盖此前一切目录级口径）**：
  先从案卷抽 1 个文件夹，设其内有 N 个文件；再从网络资料抽 **15×N 个文件**
  （散文件、跨目录），不是抽 15 个文件夹。网络文件按 30 文件 / 2MB 分批，
  每批作为一个 case 喂脱敏脚本。

排除已抽过的目录/文件（runs/_sampled_history.json）、照片子目录、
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
# 2026-12-08 用户令：网络资料2 已并入 网络资料，只保留单一语料根。
WEB_ROOT = Path("./Desktop/网络资料")
HISTORY = RUNS / "_sampled_history.json"
RATIO = 15  # 2026-12-08 用户令：网络文件数 = 案卷文件夹文件数 × 15
MAX_PER_BATCH = 30  # 与 run_redact.MAX_FILES_PER_CASE 对齐
MAX_BYTES_PER_BATCH = 2 * 1024 * 1024  # 与 run_redact.MAX_BYTES_PER_CASE 对齐
CASE_MIN_FILES = 3   # 案卷文件夹文件数下限（避免 N 太小网络样本不足）
CASE_MAX_FILES = 30  # 案卷文件夹文件数上限（避免 15N 过大拖死脱敏）
EXCLUDE_PARTS = ("照片", "_DELETED", "_脱敏", "新建文件夹", "脱敏报告")
# 合并后的六个一级分类（已剔除 PII 门禁不达标类目：英文公文/繁体公文/
# 简中小说/英文文学/arxiv/RFC/W3C 均已永久弃用）
WEB_CATEGORIES = (
    "01-政府采购公告", "02-合同", "03-执法案卷",
    "04-简中报纸杂志", "05-常见脱敏对象分类", "06-人名数据",
)
TEXT_EXTS = {".docx", ".doc", ".wps", ".xlsx", ".xlsm", ".txt", ".md",
             ".csv", ".xml", ".html", ".htm"}


def _sha256(path: Path, chunk: int = 1 << 20) -> str:
    """计算文件 sha256（分块读，避免大文件占内存）。"""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def _excluded(rel: Path) -> bool:
    """相对路径是否命中排除词（含子目录，防「脱敏报告/」内文件漏网）。"""
    return any(x in str(rel) for x in EXCLUDE_PARTS)


def _is_hist_report(p: Path) -> bool:
    """r486 审计 P0：历史脱敏报告非真实语料，排除。"""
    if any(x == "脱敏报告" or x.endswith("报告") for x in p.parts[:-1]):
        return True
    n = p.name
    return n.endswith("报告.txt") or n.endswith("_报告.txt") or "不动脱敏报告" in n


def _collect_case_dirs() -> list[Path]:
    """收集案卷候选：年度目录下的案卷文件夹，非排除项。"""
    if not CASE_ROOT.is_dir():
        return []
    return sorted(p for p in CASE_ROOT.glob("*/*")
                  if p.is_dir() and len(p.relative_to(CASE_ROOT).parts) == 2
                  and not _excluded(Path(p.name)))


def _collect_web_files() -> list[Path]:
    """收集网络资料候选**文件**（六个一级分类下所有文本类文件）。"""
    if not WEB_ROOT.is_dir():
        return []
    out: list[Path] = []
    for cat in WEB_CATEGORIES:
        root = WEB_ROOT / cat
        if not root.is_dir():
            continue
        for p in root.rglob("*"):
            if not p.is_file():
                continue
            rel = p.relative_to(WEB_ROOT)
            if _excluded(rel) or _is_hist_report(p):
                continue
            if p.suffix.lower() not in TEXT_EXTS:
                continue
            out.append(p)
    return sorted(out)


def _load_history() -> tuple[list[str], list[str]]:
    """返回 (已抽目录路径, 已抽文件路径)。兼容旧版仅 sampled 键的历史。"""
    if not HISTORY.is_file():
        return [], []
    h = json.loads(HISTORY.read_text(encoding="utf-8"))
    return h.get("sampled", []), h.get("sampled_files", [])


def sample(round_no: int, n: int = 0, source: str = "all",
           max_files: int = 0, min_files: int = 0) -> dict[str, Any]:
    """按轮次种子抽样，返回清单 dict。

    Args:
        round_no: 轮次号（随机种子，可复现）
        n: 兼容旧 CLI 参数，新口径忽略（配比固定 1 文件夹 : 15N 文件）
        source: case/web/all（默认 all；web 模式纯抽网络文件，案卷 N 取默认 20）
        max_files/min_files: 兼容旧 CLI 参数，新口径忽略

    Returns:
        清单 dict，含 ratio / quota / cases（含批次 case）
    """
    def _case_n(p: Path) -> int:
        """案卷在 30 文件 / 2MB 护栏下实际能喂的文件数（与 run_redact 同口径）。"""
        fs = sorted(f for f in p.rglob("*") if f.is_file()
                    and not _excluded(f.relative_to(p))
                    and not _is_hist_report(f)
                    and f.suffix.lower() in TEXT_EXTS)
        budget, kept = 0, 0
        for f in fs:
            sz = f.stat().st_size
            if kept and budget + sz > MAX_BYTES_PER_BATCH:
                break
            kept += 1
            budget += sz
        return min(kept, MAX_PER_BATCH)

    used_dirs, used_files = _load_history()
    rng = random.Random(round_no)

    # ① 案卷抽 1 个文件夹，数其内文件数 N
    if source in ("case", "all"):
        case_dirs = [p for p in _collect_case_dirs() if str(p) not in used_dirs]
        if not case_dirs:
            case_dirs = _collect_case_dirs()
            print("[警告] 案卷历史用尽，已重置")
        # 限制文件数区间，保证 15N 可控（抽样口径，不改配比语义）
        sized = []
        for p in case_dirs:
            cnt = _case_n(p)
            if CASE_MIN_FILES <= cnt <= CASE_MAX_FILES:
                sized.append(p)
        if not sized:
            # 历史用尽（案卷副本 97 个已抽大半）：重置后从全部案卷重筛，
            # 保证 N>=3（r827 曾回退到 1 文件案卷致网络仅 15 文件、审计无价值）
            print("[警告] 符合规模案卷耗尽，重置历史重筛")
            sized = []
            for p in _collect_case_dirs():
                cnt = _case_n(p)
                if CASE_MIN_FILES <= cnt <= CASE_MAX_FILES:
                    sized.append(p)
            if not sized:
                sized = _collect_case_dirs()
        picked_case = rng.choice(sized)
        case_file_list = sorted(f for f in picked_case.rglob("*") if f.is_file()
                                and not _excluded(f.relative_to(picked_case))
                                and not _is_hist_report(f)
                                and f.suffix.lower() in TEXT_EXTS)
        # N = 实际喂给脱敏的文件数（再受 30/2MB 护栏约束，与 run_redact 一致）
        _budget, n_count = 0, []
        for f in case_file_list:
            sz = f.stat().st_size
            if n_count and _budget + sz > MAX_BYTES_PER_BATCH:
                break
            n_count.append(f)
            _budget += sz
        n_count = n_count[:MAX_PER_BATCH]
        N = len(n_count)
    else:
        picked_case, n_count, N = None, [], 20  # web 模式默认 N=20（即 300 文件）

    # ② 网络资料抽 15N 个文件（散文件、跨目录）
    web_all = [p for p in _collect_web_files() if str(p) not in used_files]
    need = RATIO * N
    if len(web_all) < need:
        print(f"[警告] 未抽网络文件不足（{len(web_all)} < {need}），已重置历史")
        web_all = _collect_web_files()
    picked_web = rng.sample(web_all, min(need, len(web_all)))

    # ③ 组 case：案卷 1 个 + 网络文件按 30 文件 / 2MB 分批
    cases: list[dict[str, Any]] = []
    if picked_case is not None:
        cases.append({
            "path": str(picked_case),
            "name": picked_case.name,
            "source": "case",
            "file_count": N,
            "files": [{"path": str(f.relative_to(picked_case)), "sha256": _sha256(f)}
                      for f in n_count],
        })

    batches: list[list[Path]] = []
    cur: list[Path] = []
    budget = 0
    for f in picked_web:
        sz = f.stat().st_size
        if cur and (len(cur) >= MAX_PER_BATCH or budget + sz > MAX_BYTES_PER_BATCH):
            batches.append(cur)
            cur, budget = [], 0
        cur.append(f)
        budget += sz
    if cur:
        batches.append(cur)
    for i, batch in enumerate(batches, 1):
        cases.append({
            "path": str(WEB_ROOT),  # 基准目录=网络资料根，files 用相对路径
            "name": f"网络散文件_批次{i:02d}",
            "source": "web",
            "file_batch": True,  # run_redact 跳过整目录污染扫描（散文件抽样）
            "file_count": len(batch),
            "files": [{"path": str(f.relative_to(WEB_ROOT)), "sha256": _sha256(f)}
                      for f in batch],
        })

    manifest = {
        "round": round_no,
        "seed": round_no,
        "source": source,
        "ratio": f"1 case folder : {RATIO}N web files",
        "quota": {"case_folders": 1 if picked_case else 0, "case_files": N,
                  "web_files": len(picked_web), "web_batches": len(batches),
                  "ratio": RATIO},
        "case_root": str(CASE_ROOT),
        "web_root": str(WEB_ROOT),
        "cases": cases,
    }
    out_dir = RUNS / f"r{round_no:03d}"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "sampled.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    hist = {"sampled": used_dirs + ([str(picked_case)] if picked_case else []),
            "sampled_files": used_files + [str(p) for p in picked_web]}
    HISTORY.write_text(json.dumps(hist, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def main() -> int:
    """CLI 入口。"""
    ap = argparse.ArgumentParser(description="自我迭代①：案卷1文件夹 : 网络15N文件 抽样")
    ap.add_argument("--round", type=int, required=True, help="轮次号（随机种子）")
    ap.add_argument("--n", type=int, default=0, help="兼容旧参数，新口径忽略")
    ap.add_argument("--source", choices=("case", "web", "all"), default="all",
                    help="语料源：case=案卷 / web=网络文件 / all=两源（默认）")
    ap.add_argument("--max-files", type=int, default=0, help="兼容旧参数，忽略")
    ap.add_argument("--min-files", type=int, default=0, help="兼容旧参数，忽略")
    args = ap.parse_args()
    m = sample(args.round, args.n, args.source, args.max_files, args.min_files)
    q = m["quota"]
    print(f"[OK] 第 {args.round} 轮：案卷 {q['case_folders']} 文件夹（{q['case_files']} 文件）"
          f" + 网络资料 {q['web_files']} 文件（1:{RATIO}，分 {q['web_batches']} 批）")
    for c in m["cases"]:
        print(f"  - {c['source']} {c['name']}（{c['file_count']} 文件）")
    print(f"清单：{RUNS / f'r{args.round:03d}' / 'sampled.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

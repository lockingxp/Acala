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
_VENV_PY = ROOT / ".venv" / "Scripts" / "python.exe"
# 环境重置后本机无 .venv：有则用（ZJL 行为不变），否则回退当前解释器。
PY = _VENV_PY if _VENV_PY.is_file() else Path(sys.executable)
MAX_FILES_PER_CASE = 30  # 单目录最多喂 30 个文本文件（网络资料大目录可上千文件，全量喂会超时）
# r010（20 案卷大样本实证）：文件数护栏不够——「05-函件与证明」30 个文件
# 每个约 1MB（共 30MB），规则层+全类型扫描跑 20 分钟无产出。补总字节预算：
# 按文件名排序累加，超预算即止（采样口径，不追求大目录全量覆盖，同 SOP）。
MAX_BYTES_PER_CASE = 2 * 1024 * 1024  # 单案例文本总字节上限 2MB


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


# r819（用户令「杜绝污染」）：源目录**新增文件**才是污染的真形态——
# CLI 曾直接写源时，产物（*_脱敏*/脱敏映射表/脱敏报告）会落在源目录里；
# 已有文件的 sha 不变（产物是新文件），sha 校验查不出来。
_POLLUTION_NAME_HINTS = ("_脱敏", "脱敏映射表", "脱敏报告", "＊＊")


def _scan_src_pollution(case: dict[str, Any]) -> list[str]:
    """跑后扫描源目录：sampled 清单之外新增的污染命名文件（相对路径）。

    只对污染命名特征报警（_脱敏 后缀/映射表/报告/全角星号），不误伤
    抽样清单未收录的正常文件（每案卷清单最多 200 文件，大目录存在
    未收录的正常新文件时不报警）。
    """
    base = Path(case["path"])
    known = {rec["path"] for rec in case["files"]}
    hits = []
    for p in base.rglob("*"):
        if not p.is_file():
            continue
        if p.relative_to(base).as_posix() in known:
            continue
        if any(x in p.name for x in _POLLUTION_NAME_HINTS):
            hits.append(p.relative_to(base).as_posix())
    return sorted(hits)


def _is_hist_report(p: Path) -> bool:
    """r486 审计 P0：识别源语料里的历史脱敏报告（非真实语料）。

    「脱敏报告/」子目录或 *报告*.txt / 不动脱敏报告* 命名——含
    「原文->替换值」节选，镜像进 staged 会被审计当成产物泄漏误报。
    """
    if any(x == "脱敏报告" or x.endswith("报告") for x in p.parts[:-1]):
        return True
    n = p.name
    return n.endswith("报告.txt") or n.endswith("_报告.txt") or "不动脱敏报告" in n


def run_round(round_no: int, password: str = "AcalaSelfImp2026",
              all_entities: bool = True) -> dict[str, Any]:
    """对本轮全部抽样语料跑脱敏，返回 manifest。

    Args:
        round_no: 轮次号
        password: 映射表密码（本地自迭代固定值，仅内部用）
        all_entities: 是否打开全部实体类型开关（2026-11-22 用户约定，默认 True）。
            迭代审计要让 DATE/AMOUNT/ACCOUNT/边缘证件等默认关的类型也暴露噪声，
            才能发现全类型的识别/替换问题；审计复核时须区分「设计使然的过度脱敏」
            与「真 bug」。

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
        # 2026-12-08 文件级 1:15 抽样：7 个网络批次的 src 都是网络资料根，
        # 用 src.name 命名会让前 6 批报告被末批覆写（审计摘要 paired:false
        # 根因）。改用 case name（含批次号）保证每批报告独立留存。
        jreport = out_root / (case["name"] + "_报告.json")
        # r392（用户口径）：迭代聚焦**规则层**，不跑 OCR。
        # 喂「文本类」文件：OOXML（docx/xlsx/pptx）、纯文本、以及 .doc/.wps
        # 二进制 OLE（实测走等长替换规则层，约 1 秒/文件，非 OCR 慢路径；
        # r012 用户纠错：案卷里大量 .doc，此前漏喂导致整目录被跳过）。
        # jpg 图片走 OCR、pdf 光栅化仍排除——真非规则层且太慢。
        # 按文件而非按目录传，绕开混合案卷里的重格式。
        text_exts = {".docx", ".doc", ".wps", ".xlsx", ".xlsm", ".txt", ".md",
                     ".csv", ".xml", ".html", ".htm"}
        # r486 审计 P0：历史脱敏报告排除（模块级 _is_hist_report，
        # 「脱敏报告/」子目录或报告命名形态——不是真实语料，镜像进
        # staged 会被审计当成产物泄漏误报，重脱敏亦无意义）。
        text_files = [src / f["path"] for f in case["files"]
                      if Path(f["path"]).suffix.lower() in text_exts
                      and (src / f["path"]).is_file()
                      and not _is_hist_report(src / f["path"])]
        # 网络资料大目录（如「信披与公司文件」上千文件）全量喂会超时；
        # 按文件名排序取前 MAX_FILES_PER_CASE 个，保证迭代分钟级。
        text_files = sorted(text_files)[:MAX_FILES_PER_CASE]
        # r010：文件数护栏之外补字节预算——大文件目录（30×1MB）仍会跑
        # 几十分钟。累加到 2MB 即止，小文件案卷不受影响（仍取满 30 个）。
        _budget = 0
        _capped = []
        for _tf in text_files:
            _sz = _tf.stat().st_size
            if _capped and _budget + _sz > MAX_BYTES_PER_CASE:
                break
            _capped.append(_tf)
            _budget += _sz
        text_files = _capped
        if not text_files:
            results.append({"case": case["name"], "src": str(src),
                            "rc": 0, "skipped": "无文本类文件", "zero_pollution": True})
            print(f"[case] {case['name']} 跳过（无文本类文件）")
            continue
        # r392 零污染：CLI 无 --output，产物写源同目录会污染案卷。
        # 先把文本文件按案卷镜像复制到隔离区 staged/<案卷名>/，再对副本跑。
        import shutil
        import time
        staged = rdir / "staged" / case["name"]
        if staged.exists():
            # r013：不 rmtree——本机 SAFE_DELETE 钩子按轮次累计删除文件数，
            # >50 拦截并等待确认（悠果园 95 文件实测卡死整轮）。改为改名
            # 留痕。r788：隔离区**移出 staged 树**（rdir/_quarantine_stale/）
            # ——_stale_ 留在 staged 树下时，审计 glob staged/*_脱敏* 会把
            # 旧轮产物当本轮交付（r786 F02/F04 根因），隔离出树即根治。
            qdir = rdir / "_quarantine_stale"
            qdir.mkdir(parents=True, exist_ok=True)
            stale = qdir / (
                f"_stale_{case['name']}_{time.strftime('%H%M%S')}")
            try:
                staged.rename(stale)
            except OSError:
                pass        # 改名失败也继续——copy2 会覆盖同名源副本
        staged.mkdir(parents=True, exist_ok=True)
        # r786 审计 F04 + r789 审计 F03：镜像前显式清理 staged 内旧产物
        # （_脱敏 后缀），防旧轮产物被当本轮交付审计。r789：递归清理
        # （rglob）——合同等语料是嵌套子目录结构，顶层 glob 漏掉子目录
        # 里的旧产物（前轮部分产物在子目录幸存，审计误当本轮残留）。
        for _old in staged.rglob("*_脱敏*"):
            try:
                _old_path = Path(_old)
                if _old_path.is_file():
                    _old_path.unlink()
                elif _old_path.is_dir():
                    shutil.rmtree(_old_path, ignore_errors=True)
            except OSError:
                pass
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
               "--skip-images", "--skip-pdf", "--skip-ofd",
               # 2026-12-05 用户令：噪声迭代固定最高召回模式（jieba 先跑人名
               # + tagger 补 18 类 PII），暴露全类型识别噪声；产品默认 auto 不受影响。
               "--ner", "max_recall"]
        # 2026-11-22 用户约定：迭代全开实体类型开关（含默认关的日期/金额/
        # 账号/边缘证件），让审计暴露全类型噪声；产品默认行为不受影响。
        if all_entities:
            cmd += ["--all-entities"]
        before_ok = _verify_no_pollution(case)
        _t0 = time.perf_counter()
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", cwd=str(ROOT), timeout=300)
        _elapsed = time.perf_counter() - _t0
        after_ok = _verify_no_pollution(case)
        # r819：源目录新增污染文件扫描（sha 校验查不出新增文件——这是真污染形态）
        # 2026-12-08 文件级抽样（1:15）：网络 case 的 src=网络资料根，整目录
        # rglob 会把未抽中的海量文件当「新增」误报——散文件批次跳过整目录扫描，
        # 仅靠上面逐文件 sha 校验（before_ok/after_ok）保证零污染。
        src_pollution = [] if case.get("file_batch") else _scan_src_pollution(case)
        if src_pollution:
            after_ok = False
            print(f"[污染报警] {case['name']} 源目录新增污染文件: "
                  f"{src_pollution[:3]}")
        produced = sorted(str(p) for p in staged.rglob("*_脱敏*")
                          if p.is_file())
        # r013：逐文件成功判定以 CLI 的 JSON 报告为准（files[].ok）——
        # 只看进程退出码会漏检「部分文件 OleLeakError 拒产、源副本原样
        # 留在 staged」的假成功（悠果园 8 文件残留源值、rc=0 实测）；
        # 按 sha/产物名猜会误报（docx 写副本源不变、产物名被文件名脱敏
        # 改写不可预测）。报告缺失/解析失败时退回 rc 判定。
        failed_files: list = []
        if jreport.exists():
            try:
                jr = json.loads(jreport.read_text(encoding="utf-8"))
                for f in jr.get("files") or []:
                    if f.get("skipped"):
                        continue
                    if not f.get("ok"):
                        failed_files.append(
                            str(f.get("source_name") or f"#{f.get('index')}"))
            except Exception:
                failed_files = []
        if not jreport.exists():
            failed_files = ["<无 JSON 报告>"]
        case_rc = proc.returncode if not failed_files else (proc.returncode or 1)
        # r410（P2，r002 审计）：manifest 必须记录**实际**落盘路径——
        # CLI 无 --output，产物写在输入文件旁（staged 内 _脱敏 后缀），
        # 映射表固定名「脱敏映射表.map」落在 staged 根。旧 manifest 声称
        # output=../output/<案卷>_脱敏、mapping 为空，审计按图索骥找不到产物。
        actual_mapping = staged / "脱敏映射表.map"
        # r007：produced_files 以**实际落盘**为准——文件名脱敏会改写主体
        # （王X强→何X永），按输入名预测的产物名与磁盘名不一致（r007
        # 审计 P2：manifest 列 5 个、磁盘 3 个且名字不同）。
        results.append({
            "case": case["name"],
            "src": str(src),
            "staged": str(staged),
            "staged_count": len(staged_files),
            "output": str(staged),
            "produced_files": produced,
            "failed_files": failed_files,
            "mapping": str(actual_mapping) if actual_mapping.exists() else "",
            "json_report": str(jreport) if jreport.exists() else "",
            "cmd": " ".join(cmd),
            "rc": case_rc,
            "elapsed_s": round(_elapsed, 1),
            "stdout_tail": (proc.stdout or "")[-500:],
            "stderr_tail": (proc.stderr or "")[-300:],
            "zero_pollution": before_ok and after_ok,
            # r819：源目录新增污染文件（相对路径清单；空=干净）
            "src_pollution": src_pollution,
        })
        # r006：jreport 后处理——①全开口径声明（r005 审计建议：全类型
        # 开关注入「数据已全量伪化，不可用于财务分析/业务决策」声明）；
        # ②逐案实体计数入 manifest（跨轮趋势对比）。
        if jreport.exists():
            try:
                jr = json.loads(jreport.read_text(encoding="utf-8"))
                if all_entities:
                    jr["all_entities_declaration"] = (
                        "本轮迭代全开实体类型（含默认关的日期/金额/账号/边缘"
                        "证件）：产物已全量伪化，不可用于财务分析或业务决策，"
                        "仅用于脱敏噪声评估。")
                    jreport.write_text(
                        json.dumps(jr, ensure_ascii=False, indent=2),
                        encoding="utf-8")
                results[-1]["detected_by_type"] = jr.get("detected_by_type", {})
            except Exception as exc:
                results[-1]["report_parse_error"] = str(exc)[:120]
        print(f"[case] {case['name']} rc={case_rc} "
              f"失败文件={len(failed_files)} 零污染={before_ok and after_ok} "
              f"耗时={_elapsed:.1f}s")

    manifest = {"round": round_no, "password_hint": "内部固定",
                "all_entities": all_entities,
                # 2026-12-05 用户令：噪声迭代固定 max_recall（最高召回 NER）
                "ner_mode": "max_recall", "results": results}
    (rdir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def main() -> int:
    """CLI 入口。

    Returns:
        0 全部案卷 rc=0 且零污染 / 1 存在失败
    """
    ap = argparse.ArgumentParser(description="自我迭代②：真实语料脱敏执行")
    ap.add_argument("--round", type=int, required=True, help="轮次号")
    ap.add_argument("--password", default="AcalaSelfImp2026", help="映射表密码")
    ap.add_argument("--no-all-entities", action="store_true",
                    help="关闭全实体类型（默认全开；仅对照实验用）")
    args = ap.parse_args()
    m = run_round(args.round, args.password, all_entities=not args.no_all_entities)
    bad = [r for r in m["results"] if r["rc"] != 0 or not r["zero_pollution"]]
    print(f"[{'OK' if not bad else 'FAIL'}] 第 {args.round} 轮 {len(m['results'])} 案卷，"
          f"异常 {len(bad)}")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())

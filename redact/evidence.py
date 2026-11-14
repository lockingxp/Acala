"""r226：合规审计证据导出包（compliance evidence bundle，零原文，默认关）。

背景
----
r221 搜索轮锁定 GB/T 46903-2025《数据安全技术 个人信息保护合规审计要求》
（2026-07-01 实施）强需求；r222 落地「脱敏处理审计台账」（append-only + 链式哈希）。
r225 搜索轮进一步确认：GB/T 35273 修订草案把「处理活动记录」从「宜建立」升级为
「应妥善记录」（至少 15 项、至少保存 3 年、须电子化结构化机器可读）；46903 §4.2.2
要求证据为「未经篡改的原始记录」并登记哈希值/收录时间/类型；§4.2.5 要求审计底稿
（附录 B）与审计报告（附录 C）。

本模块把 r222 台账（防篡改操作日志）+ 派生的「处理活动记录（类型/数量/时间跨度）」
+ 可选的 report_json（机器可读报告）组装成一个**审计员可直接采信的证据包**：
  out_dir/
    ledger.jsonl                      原样复制的防篡改操作日志（证据类型：操作日志）
    processing_activity_record.json   派生处理活动记录（证据类型：处理活动记录-分类型计数）
    reports/                          可选：report_json 副本（证据类型：机器可读报告）
    manifest.json                     证据清单（逐条：类型/来源/sha256/收录时间/说明）
    bundle.sha256.txt                 包级完整性摘要

红线（与 ledger 同口径）
- 仅含计数 / 策略 / 哈希 / 时间 / 路径，**绝不写实体原文、假名、命中明细或条目内容**。
- 纯标准库、零联网；默认关，由 `evidence bundle` 显式触发；不写入脱敏输出树
  （默认链路产物逐字节不变）。
- 证据包是用户主动导出的归档产物，与 r222 台账「运行时不写输出树」互不冲突。

CLI：
    不动脱敏_CLI.exe evidence bundle -m D:/审计/台账.jsonl -o D:/证据包
    不动脱敏_CLI.exe evidence bundle -m D:/审计/台账.jsonl -o D:/证据包 --reports-dir D:/报告
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import shutil
import sys
from typing import Dict, List, Optional, Sequence, Tuple

from . import __version__ as TOOL_VERSION
from .ledger import (PRIVACY_NOTE, SCHEMA as LEDGER_SCHEMA, _sha256_file,
                     verify)

SCHEMA = "acala.evidence.v1"


# ------------------------------------------------------------------ 派生记录


def _aggregate(records: List[dict]) -> dict:
    """把多条台账记录聚合成一条「处理活动记录」（类型/数量/时间跨度）。

    只做求和与合并，绝不回带任何条目内容；detected_by_type 逐类型累加。
    """
    by_type: Dict[str, int] = {}
    replaced_total = 0
    audit = {"pass": 0, "residual": 0, "suspect": 0, "errors": 0}
    run_count = len(records)
    first_time = last_time = ""
    versions = set()
    strategies = set()
    enabled_union: List[str] = []
    seen_enabled = set()
    flags_seen: Dict[str, set] = {}

    for rec in records:
        for k, v in (rec.get("detected_by_type") or {}).items():
            by_type[k] = by_type.get(k, 0) + int(v)
        replaced_total += int(rec.get("replaced_total", 0) or 0)
        for ak in audit:
            audit[ak] += int((rec.get("audit") or {}).get(ak, 0) or 0)
        t = str(rec.get("time", "") or "")
        if not first_time or t < first_time:
            first_time = t
        if not last_time or t > last_time:
            last_time = t
        versions.add(str(rec.get("version", "") or ""))
        strategies.add(str(rec.get("strategy", "") or ""))
        for et in (rec.get("enabled_types") or []):
            if et not in seen_enabled:
                seen_enabled.add(et)
                enabled_union.append(et)
        for fk, fv in (rec.get("flags") or {}).items():
            flags_seen.setdefault(fk, set()).add(bool(fv))

    # 把「每轮都一致的开关」收敛为布尔；发生过分歧的标记为 mixed。
    flags: Dict[str, object] = {}
    for fk, vals in flags_seen.items():
        if len(vals) == 1:
            flags[fk] = next(iter(vals))
        else:
            flags[fk] = "mixed"

    return {
        "schema": SCHEMA,
        "generated_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "tool_versions": sorted(v for v in versions if v),
        "run_count": run_count,
        "time_span": {"first": first_time, "last": last_time},
        "strategy": sorted(strategies),
        "enabled_types": enabled_union,
        "flags": flags,
        # GB/T 35273「处理活动记录」核心维度：类型 + 数量
        "detected_by_type_total": {k: by_type[k] for k in sorted(by_type)},
        "replaced_total": replaced_total,
        "audit": audit,
        "compliance_note": (
            "本记录为技术措施层「处理活动记录」，覆盖个人信息类型与处理数量、"
            "时间跨度、策略快照与完整性哈希；业务层来源/目的/委托共享/出境等项"
            "由业务系统另行留痕。证据保存期须不少于 3 年（GB/T 35273 / PIPL 56条）。"
        ),
    }


# ------------------------------------------------------------------ 包组装


def _sha256_of_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def build_bundle(ledger_path: str, out_dir: str,
                 reports_dir: str = "") -> Tuple[bool, List[str]]:
    """组装证据包。返回 (成功, 信息行)。失败不写半成品（先全算完再落盘）。"""
    res = verify(ledger_path)
    if not res["ok"]:
        msg = res.get("error") or f"链式哈希在以下行断裂：{res['breaks']}"
        return False, [f"[FAIL] 台账校验未通过，已中止导出：{msg}"]

    # ---- 读取全部记录（verify 已证明完整）----
    records: List[dict] = []
    try:
        with open(ledger_path, "r", encoding="utf-8") as fh:
            for line in fh:
                s = line.strip()
                if not s:
                    continue
                try:
                    records.append(json.loads(s))
                except ValueError:
                    return False, ["[FAIL] 台账含非法 JSON 行，已中止导出"]
    except OSError as exc:
        return False, [f"[FAIL] 读取台账失败：{exc}"]

    activity = _aggregate(records)
    manifest_items: List[dict] = []
    writes: List[Tuple[str, str]] = []  # (绝对路径, 内容 or '<copy:src>')

    # 1) 台账原样复制（防篡改操作日志）
    ledger_copy = os.path.join(out_dir, "ledger.jsonl")
    writes.append((ledger_copy, f"<copy:{os.path.abspath(ledger_path)}>"))
    manifest_items.append({
        "type": "操作日志",
        "title": "脱敏处理审计台账（append-only + 链式哈希）",
        "source": os.path.basename(ledger_copy),
        "sha256": _sha256_file(ledger_path),
        "collected_at": activity["generated_at"],
        "description": f"共 {res['records']} 条只增不改记录，链式哈希完整，"
                       f"满足 46903 §4.2.2「未经篡改的原始记录」；{PRIVACY_NOTE}",
    })

    # 2) 派生处理活动记录（类型/数量/时间跨度）
    activity_path = os.path.join(out_dir, "processing_activity_record.json")
    writes.append((activity_path,
                   json.dumps(activity, ensure_ascii=False, indent=2)))
    manifest_items.append({
        "type": "处理活动记录",
        "title": "脱敏处理活动记录（分类型计数，派生）",
        "source": os.path.basename(activity_path),
        "sha256": _sha256_of_text(
            json.dumps(activity, ensure_ascii=False, sort_keys=True)),
        "collected_at": activity["generated_at"],
        "description": "聚合台账得到的类型/数量/时间跨度/策略快照，对应 GB/T 35273 "
                       "「处理活动记录」类型与数量维度与 46903 §6.2.3 最小必要。",
    })

    # 3) 可选 report_json 副本（机器可读报告，本身零原文）
    report_files: List[str] = []
    if reports_dir and os.path.isdir(reports_dir):
        for fn in sorted(os.listdir(reports_dir)):
            fp = os.path.join(reports_dir, fn)
            if os.path.isfile(fp) and fn.lower().endswith(".json"):
                report_files.append(fp)
    if report_files:
        rep_dir = os.path.join(out_dir, "reports")
        for fp in report_files:
            dest = os.path.join(rep_dir, os.path.basename(fp))
            writes.append((dest, f"<copy:{os.path.abspath(fp)}>"))
        manifest_items.append({
            "type": "机器可读报告",
            "title": f"脱敏机器可读报告（{len(report_files)} 份）",
            "source": "reports/",
            "sha256": _sha256_of_text("".join(
                _sha256_file(f) for f in report_files)),
            "collected_at": activity["generated_at"],
            "description": "r163 report_json 产出的机器可读报告副本，零原文零假名，"
                           "供下游数据目录 / 合规看板集成（Presidio 同类做法）。",
        })

    # 4) 包级完整性 + manifest
    bundle_sha_inputs: List[str] = []
    for p, _c in writes:
        bundle_sha_inputs.append(_sha256_file(p) if os.path.isfile(p)
                                 else "<pending>")
    manifest = {
        "schema": SCHEMA,
        "generated_at": activity["generated_at"],
        "tool_version": TOOL_VERSION,
        "evidence_items": manifest_items,
        "ledger_chain": {
            "records": res["records"],
            "breaks": res["breaks"],
            "intact": not res["breaks"],
        },
        "bundle_sha256": _sha256_of_text(
            "".join(bundle_sha_inputs) + json.dumps(
                manifest_items, ensure_ascii=False, sort_keys=True)),
        "compliance_mapping": {
            "GB/T 46903-2025 §4.2.2 证据管理": "哈希值/收录时间/类型登记 + 未经篡改（链式哈希）",
            "GB/T 46903-2025 §4.2.5 文档": "证据包=电子化审计底稿；审计报告附录 C 由人工编撰",
            "GB/T 35273 处理活动记录": "分类型计数 + 时间跨度（类型/数量维度）",
            "PIPL 第五十六条": "保存期不少于 3 年、举证倒置（包内 evidence_items 可归档）",
        },
        "privacy_note": PRIVACY_NOTE,
    }
    manifest_path = os.path.join(out_dir, "manifest.json")
    writes.append((manifest_path,
                   json.dumps(manifest, ensure_ascii=False, indent=2)))

    bundle_txt = (
        f"ACALA 合规审计证据包 校验摘要\n"
        f"schema: {SCHEMA}\n"
        f"生成时间: {activity['generated_at']}\n"
        f"工具版本: {TOOL_VERSION}\n"
        f"台账记录数: {res['records']}  链式完整: {not res['breaks']}\n"
        f"包级 sha256: {manifest['bundle_sha256']}\n"
        f"\n证据清单:\n"
        + "\n".join(
            f"  - [{it['type']}] {it['title']}\n"
            f"      source={it['source']}\n"
            f"      sha256={it['sha256']}\n"
            f"      collected_at={it['collected_at']}"
            for it in manifest_items
        )
        + f"\n\n{PRIVACY_NOTE}\n"
    )
    writes.append((os.path.join(out_dir, "bundle.sha256.txt"), bundle_txt))

    # ---- 落盘（先建目录，再原子写；复制项用 copy2 保留元数据）----
    os.makedirs(out_dir, exist_ok=True)
    for p, content in writes:
        parent = os.path.dirname(p) or "."
        os.makedirs(parent, exist_ok=True)
        if content.startswith("<copy:"):
            src = content[len("<copy:"):-1]
            try:
                shutil.copy2(src, p)
            except (OSError, shutil.Error) as exc:
                return False, [f"[FAIL] 复制证据文件失败 {src}：{exc}"]
        else:
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(content)

    info = [
        f"[OK] 证据包已生成：{out_dir}",
        f"  台账记录数：{res['records']}（链式哈希完整）",
        f"  处理类型数：{len(activity['detected_by_type_total'])}",
        f"  总替换数：{activity['replaced_total']}",
        f"  证据项：{len(manifest_items)}（操作日志/处理活动记录"
        + (f"/机器可读报告 {len(report_files)} 份" if report_files else "")
        + "）",
        f"  包级 sha256：{manifest['bundle_sha256']}",
        f"  {PRIVACY_NOTE}",
    ]
    return True, info


# ------------------------------------------------------------------ CLI


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="不动脱敏 evidence",
        description="组装合规审计证据导出包（r226，零原文，默认关）。",
    )
    sub = ap.add_subparsers(dest="cmd")
    b = sub.add_parser("bundle", help="把台账 + 派生记录组装成证据包")
    b.add_argument("-m", "--ledger", required=True,
                   help="台账文件路径（.jsonl，须先通过链式校验）")
    b.add_argument("-o", "--out-dir", required=True,
                   help="证据包输出目录（建议放在脱敏输出树之外）")
    b.add_argument("--reports-dir", default="",
                   help="可选：report_json 副本所在目录，一并收入证据包")
    return ap


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    except Exception:
        pass

    if args.cmd != "bundle":
        ap.print_help()
        return 1
    ok, info = build_bundle(args.ledger, args.out_dir, args.reports_dir or "")
    for line in info:
        print(line)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

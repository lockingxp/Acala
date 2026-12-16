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
                                      + bundle_files（参与包级摘要的文件清单，r393）
    bundle.sha256.txt                 包级完整性摘要

红线（与 ledger 同口径）
- 仅含计数 / 策略 / 哈希 / 时间 / 路径，**绝不写实体原文、假名、命中明细或条目内容**。
- 纯标准库、零联网；默认关，由 `evidence bundle` 显式触发；不写入脱敏输出树
  （默认链路产物逐字节不变）。
- 证据包是用户主动导出的归档产物，与 r222 台账「运行时不写输出树」互不冲突。

r393 补强
---------
r221-r226 审计证据链上，ledger（r222）/ retention（r392）/ integrity（r151）
都有 `--verify` 自校验，唯独证据包**只有导出、没有校验**：包级摘要在
生成时由源台账与 manifest_items 算出，复算需原样重建规范 JSON，审计员
拿到包后对包内副本文件的任何改动/替换/部分删除都无从发现——而证据包恰是
交给审计员归档的那一环（GB/T 46903-2025 §4.2.2 要求证据「登记哈希值」
且可复算验证）。r393 补两件事：
  1) bundle_sha256 改为**基于包内已落盘文件**计算（manifest 新增
     bundle_files 清单），摘要真正绑定证据包自身内容；
  2) 新增 `evidence verify -o <证据包目录>`：复算包级摘要 + 逐证据项
     sha256 比对 + 台账副本链式校验，任何一项不符即 FAIL。

CLI：
    走马楼_CLI.exe evidence bundle -m D:/审计/台账.jsonl -o D:/证据包
    走马楼_CLI.exe evidence bundle -m D:/审计/台账.jsonl -o D:/证据包 --reports-dir D:/报告
    走马楼_CLI.exe evidence verify -o D:/证据包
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
from .ledger import (PRIVACY_NOTE, _sha256_file,
                     verify)

SCHEMA = "zoumalou.evidence.v1"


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
    # r393：item sha256 取**落盘字节**的摘要（旧版用 sort_keys 规范形态，
    # 与 indent=2 的可读落盘永远不等，逐项校验必不符）。
    activity_payload = json.dumps(activity, ensure_ascii=False, indent=2)
    writes.append((activity_path, activity_payload))
    manifest_items.append({
        "type": "处理活动记录",
        "title": "脱敏处理活动记录（分类型计数，派生）",
        "source": os.path.basename(activity_path),
        "sha256": _sha256_of_text(activity_payload),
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

    # 4) manifest 骨架（bundle_files / bundle_sha256 在数据文件落盘后回填）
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
        "compliance_mapping": {
            "GB/T 46903-2025 §4.2.2 证据管理": "哈希值/收录时间/类型登记 + 未经篡改（链式哈希）",
            "GB/T 46903-2025 §4.2.5 文档": "证据包=电子化审计底稿；审计报告附录 C 由人工编撰",
            "GB/T 35273 处理活动记录": "分类型计数 + 时间跨度（类型/数量维度）",
            "PIPL 第五十六条": "保存期不少于 3 年、举证倒置（包内 evidence_items 可归档）",
        },
        "privacy_note": PRIVACY_NOTE,
    }

    # 5) 落盘数据文件（先建目录，再复制/写正文；manifest 与摘要文件随后）
    # newline=""：Windows 文本模式会把 JSON 换行翻成 CRLF，使「落盘字节
    # 摘要」与文件实际字节不符（r393 逐项校验前提）。台账副本走 copy2
    # 二进制复制，不受影响。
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
            with open(p, "w", encoding="utf-8", newline="") as fh:
                fh.write(content)

    # r393：包级摘要改为基于**包内已落盘文件**计算。旧版在落盘前对 writes
    # 取摘要（目标文件尚不存在 -> 全走 "<pending>" 占位，实际只由
    # manifest_items 里的来源哈希绑定生成时的源文件），导致包内副本事后被
    # 改动/替换/删减时无任何可复算入口。manifest 现在登记 bundle_files
    # 清单，verify 子命令据此复算。
    covered = sorted(
        os.path.relpath(p, out_dir).replace(os.sep, "/")
        for p, _c in writes
        if os.path.basename(p) not in ("manifest.json", "bundle.sha256.txt")
    )
    manifest["bundle_files"] = covered
    manifest["bundle_sha256"] = compute_bundle_digest(
        out_dir, covered, manifest_items)

    bundle_txt = (
        f"ZOUMALOU 合规审计证据包 校验摘要\n"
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
        + f"\n\n校验方法：运行 走马楼_CLI.exe evidence verify -o \"{out_dir}\"\n"
        + f"{PRIVACY_NOTE}\n"
    )

    # 6) 写 manifest 与摘要文件（数据文件已就位，摘要可复算）
    for rel, payload in (
            ("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2)),
            ("bundle.sha256.txt", bundle_txt),
    ):
        target = os.path.join(out_dir, rel)
        try:
            with open(target, "w", encoding="utf-8", newline="") as fh:
                fh.write(payload)
        except OSError as exc:
            return False, [f"[FAIL] 写 {rel} 失败：{exc}"]

    info = [
        f"[OK] 证据包已生成：{out_dir}",
        f"  台账记录数：{res['records']}（链式哈希完整）",
        f"  处理类型数：{len(activity['detected_by_type_total'])}",
        f"  总替换数：{activity['replaced_total']}",
        f"  证据项：{len(manifest_items)}（操作日志/处理活动记录"
        + (f"/机器可读报告 {len(report_files)} 份" if report_files else "")
        + "）",
        f"  纳入包级摘要的文件数：{len(covered)}",
        f"  包级 sha256：{manifest['bundle_sha256']}",
        f"  校验：走马楼_CLI.exe evidence verify -o \"{out_dir}\"",
        f"  {PRIVACY_NOTE}",
    ]
    return True, info


# ------------------------------------------------------------------ 校验（r393）


def compute_bundle_digest(bundle_dir: str, rel_files: Sequence[str],
                          manifest_items: List[dict]) -> str:
    """按 bundle_files 清单复算包级摘要（与 build_bundle 生成时同口径）。

    摘要输入：逐文件（相对路径 \\0 sha256 \\n，按路径排序）+ manifest_items
    的规范化 JSON。manifest.json 与 bundle.sha256.txt 自身不纳入（自述不能
   自证，与 integrity.py 清单自身排除同口径）。
    """
    h = hashlib.sha256()
    for rel in sorted(rel_files):
        h.update(rel.encode("utf-8"))
        h.update(b"\0")
        h.update(_sha256_file(os.path.join(bundle_dir, rel)).encode("ascii"))
        h.update(b"\n")
    h.update(json.dumps(manifest_items, ensure_ascii=False,
                        sort_keys=True).encode("utf-8"))
    return h.hexdigest()


def verify_bundle(bundle_dir: str) -> dict:
    """校验证据包完整性：包级摘要复算 + 逐证据项 sha256 + 台账副本链式校验。

    :param bundle_dir: evidence bundle 生成的证据包目录（含 manifest.json）。
    :return: dict，ok=False 时附中文 error / 逐项差异清单：
        - missing：bundle_files 中磁盘缺失的文件
        - digest_match：复算包级摘要与 manifest 记录是否一致
        - item_mismatch：evidence_items 中 sha256 与磁盘文件不符的来源
        - ledger_chain：台账副本链式校验结果（复用 ledger.verify）
    """
    manifest_path = os.path.join(bundle_dir, "manifest.json")
    if not os.path.isdir(bundle_dir) or not os.path.isfile(manifest_path):
        return {"ok": False, "error": f"证据包目录或 manifest.json 不存在：{bundle_dir}",
                "missing": [], "digest_match": False, "item_mismatch": [],
                "ledger_chain": {}}
    try:
        with open(manifest_path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        return {"ok": False, "error": f"manifest.json 不可读：{exc}",
                "missing": [], "digest_match": False, "item_mismatch": [],
                "ledger_chain": {}}
    # r939 更名兼容：schema 标识 acala.* → zoumalou.*，旧包（更名前导出）仍可校验。
    if str(data.get("schema", "")) not in (SCHEMA, "acala.evidence.v1"):
        return {"ok": False, "error": f"manifest schema 非 {SCHEMA}",
                "missing": [], "digest_match": False, "item_mismatch": [],
                "ledger_chain": {}}

    items = data.get("evidence_items") or []
    covered = data.get("bundle_files")
    if not isinstance(covered, list) or not covered:
        # 旧版（r393 前）包：bundle_sha256 未绑定包内文件，无法复算。
        return {"ok": False,
                "error": "旧版证据包（r393 前生成）：bundle_sha256 未绑定包内文件，"
                        "无法复算；请用当前版本重新导出后再校验",
                "missing": [], "digest_match": False, "item_mismatch": [],
                "ledger_chain": {}}

    missing = [rel for rel in covered
               if not os.path.isfile(os.path.join(bundle_dir, rel))]
    digest_match = False
    if not missing:
        digest_match = (compute_bundle_digest(bundle_dir, covered, items)
                        == str(data.get("bundle_sha256", "")))

    # 逐证据项 sha256 比对（只校验能直接落到单一文件 / reports 目录的项）
    item_mismatch: List[str] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        src = str(it.get("source", ""))
        want = str(it.get("sha256", ""))
        if not src or not want:
            continue
        if src == "reports/":
            rep_dir = os.path.join(bundle_dir, "reports")
            if not os.path.isdir(rep_dir):
                item_mismatch.append(src)
                continue
            names = sorted(fn for fn in os.listdir(rep_dir)
                           if os.path.isfile(os.path.join(rep_dir, fn)))
            got = _sha256_of_text("".join(
                _sha256_file(os.path.join(rep_dir, fn)) for fn in names))
            if got != want:
                item_mismatch.append(src)
            continue
        fp = os.path.join(bundle_dir, src)
        if os.path.isfile(fp) and _sha256_file(fp) != want:
            item_mismatch.append(src)

    # 台账副本链式校验（副本与源 byte 一致，链式复算等价）
    ledger_copy = os.path.join(bundle_dir, "ledger.jsonl")
    ledger_chain = verify(ledger_copy) if os.path.isfile(ledger_copy) else {
        "ok": False, "error": "台账副本 ledger.jsonl 缺失", "records": 0,
        "breaks": []}

    ok = (not missing and digest_match and not item_mismatch
          and bool(ledger_chain.get("ok")))
    return {"ok": ok, "error": "", "missing": missing,
            "digest_match": digest_match, "item_mismatch": item_mismatch,
            "ledger_chain": ledger_chain}


def render_verify_text(bundle_dir: str, res: dict) -> str:
    lines = [f"证据包校验：{bundle_dir}"]
    if res.get("error"):
        lines.append(f"  [FAIL] {res['error']}")
        return "\n".join(lines)
    lines.append(f"  台账副本记录数：{res['ledger_chain'].get('records', 0)}")
    if res["missing"]:
        lines.append(f"  [FAIL] 包内文件缺失：{res['missing']}")
    else:
        lines.append("  [PASS] 包内文件齐全")
    lines.append("  [%s] 包级摘要复算一致" % ("PASS" if res["digest_match"] else "FAIL"))
    if res["item_mismatch"]:
        lines.append(f"  [FAIL] 证据项哈希不符：{res['item_mismatch']}")
    else:
        lines.append("  [PASS] 逐证据项 sha256 一致")
    lc = res["ledger_chain"]
    if lc.get("ok"):
        lines.append("  [PASS] 台账副本链式哈希完整")
    else:
        lines.append(f"  [FAIL] 台账副本链式校验未通过：{lc.get('error') or lc.get('breaks')}")
    lines.append("  结论：" + ("通过——证据包未被改动" if res["ok"]
                               else "不一致（发现差异，须人工复核）"))
    lines.append("")
    lines.append(PRIVACY_NOTE)
    return "\n".join(lines)


# ------------------------------------------------------------------ CLI


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="走马楼 evidence",
        description="组装合规审计证据导出包（r226，零原文，默认关）；"
                    "校验证据包完整性（r393）。",
    )
    sub = ap.add_subparsers(dest="cmd")
    b = sub.add_parser("bundle", help="把台账 + 派生记录组装成证据包")
    b.add_argument("-m", "--ledger", required=True,
                   help="台账文件路径（.jsonl，须先通过链式校验）")
    b.add_argument("-o", "--out-dir", required=True,
                   help="证据包输出目录（建议放在脱敏输出树之外）")
    b.add_argument("--reports-dir", default="",
                   help="可选：report_json 副本所在目录，一并收入证据包")
    v = sub.add_parser("verify", help="校验证据包完整性（r393：复算包级摘要 + 逐证据项 + 台账链）")
    v.add_argument("-o", "--bundle-dir", required=True,
                   help="证据包目录（含 manifest.json / bundle.sha256.txt）")
    return ap


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    except Exception:
        pass

    if args.cmd == "verify":
        res = verify_bundle(args.bundle_dir)
        print(render_verify_text(args.bundle_dir, res))
        return 0 if res["ok"] else 1

    if args.cmd != "bundle":
        ap.print_help()
        return 1
    ok, info = build_bundle(args.ledger, args.out_dir, args.reports_dir or "")
    for line in info:
        print(line)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

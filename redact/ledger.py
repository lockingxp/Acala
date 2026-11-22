"""r222：脱敏处理审计台账（audit ledger，append-only + 链式哈希，零原文，默认关）。

背景
----
r221 搜索轮发现：GB/T 46903-2025《数据安全技术 个人信息保护合规审计要求》
已于 2026-07-01 实施，要求个人信息处理者建立「处理情况记录、操作行为日志」
等**合规审计证据体系**，且证据须为「未经篡改的原始记录」；GB/T 35273-2020
11.7(d) 亦要求防止非授权访问、篡改或删除审计记录。实务中「只记谁查询了、
不记脱敏策略是否执行」会被认定「审计记录不完整」。本模块把每次脱敏批处理
固化成一条**只增不改**的处理情况记录，让工具产出可被合规审计的证据。

设计（与 r163 report_json 同口径，纯附加、默认关）
- 每条记录：时间、工具版本、策略快照（策略名 / 启用类型 / 关键开关）、
  输入根哈希、输出文件哈希、分类型检测计数、文件计数、审计计数、
  映射表 sha256（若有，不含内容）、批次标识。
- **链式哈希**：每条含 prev_hash，hash = sha256(prev_hash + 规范化记录)；
  `ledger --verify` 重算全链，任何一行被改即断裂，满足「防篡改」语义。
- 红线：只含计数 / 策略 / 哈希 / 时间 / 路径，**绝不写实体原文、假名、
  命中明细或条目内容**；路径沿用 report_json 口径原样保留并附 privacy_note。
- 纯标准库、零联网；台账文件由 `redact --audit-ledger <路径>` 显式指定，
  **不写入输出树**（默认链路产物逐字节不变，r219 教训），默认关。
- 分片批处理（batch_runner）暂不支持台账：该路径无完整 BatchReport 对象，
  台账面向单进程 / 交互式批处理。

CLI：
    不动脱敏_CLI.exe redact -i <输入> --audit-ledger D:/审计/台账.jsonl
    不动脱敏_CLI.exe ledger --ledger D:/审计/台账.jsonl --verify
    不动脱敏_CLI.exe ledger --ledger D:/审计/台账.jsonl --export D:/证据/台账.jsonl
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import shutil
import sys
import uuid
from typing import Dict, List, Optional, Sequence

from . import __version__ as TOOL_VERSION

SCHEMA = "acala.ledger.v1"
PRIVACY_NOTE = (
    "本台账只含时间、策略快照、计数与哈希；不含实体原文、假名、命中明细"
    "或任何条目内容。路径字段按源路径原样保留，若路径本身含敏感信息请先行改名。"
)


# ------------------------------------------------------------------ 哈希


def _sha256_file(path: str) -> str:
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


def _iter_files(paths: Sequence[str]):
    """把输入（文件或目录）展开为排序后的 (相对展示名, 绝对路径) 序列。"""
    out: List[tuple] = []
    for p in paths:
        ap = os.path.abspath(p)
        if os.path.isdir(ap):
            for root, _dirs, files in os.walk(ap):
                for fn in sorted(files):
                    fp = os.path.join(root, fn)
                    out.append((os.path.relpath(fp, ap), fp))
        elif os.path.isfile(ap):
            out.append((os.path.basename(ap), ap))
    return sorted(out)


def tree_hash(paths: Sequence[str]) -> str:
    """对输入树做确定性摘要（排序后 相对名 + 文件 sha256 级联）。"""
    h = hashlib.sha256()
    for rel, fp in _iter_files(paths):
        h.update(rel.encode("utf-8"))
        h.update(b"\0")
        h.update(_sha256_file(fp).encode("ascii"))
        h.update(b"\0")
    return h.hexdigest()


def outputs_hash(results) -> str:
    """对批处理产物做确定性摘要（排序后 basename + 文件 sha256 级联）。"""
    items: List[tuple] = []
    for r in results or []:
        out = str(getattr(r, "output", "") or "")
        if out and os.path.isfile(out):
            items.append((os.path.basename(out), _sha256_file(out)))
    h = hashlib.sha256()
    for name, digest in sorted(items):
        h.update(name.encode("utf-8"))
        h.update(b"\0")
        h.update(digest.encode("ascii"))
        h.update(b"\0")
    return h.hexdigest()


# ------------------------------------------------------------------ 记录


def _counts(d: Optional[dict]) -> Dict[str, int]:
    return {str(k): len(v) for k, v in sorted((d or {}).items())}


def build_record(report, cfg, inputs: Sequence[str], version: str = "") -> dict:
    """从 BatchReport + 配置构造一条纯计数处理情况记录（不含哈希字段）。

    绝不回带任何条目内容：detected/review/suspect 只取 len。
    """
    results = list(getattr(report, "results", []) or [])
    mapping_files: List[str] = list(getattr(report, "mapping_files", []) or [])
    return {
        "schema": SCHEMA,
        "time": datetime.datetime.now().isoformat(timespec="seconds"),
        "version": version or TOOL_VERSION,
        "batch_id": uuid.uuid4().hex,
        "strategy": str(getattr(cfg, "strategy", "") or ""),
        "enabled_types": sorted(list(getattr(cfg, "enabled", []) or [])),
        "flags": {
            "write_mapping": bool(getattr(cfg, "write_mapping", False)),
            "verify_output": bool(getattr(cfg, "verify_output", True)),
            "use_ner": bool(getattr(cfg, "use_ner", True)),
            "use_ocr": bool(getattr(cfg, "use_ocr", True)),
        },
        "inputs": [str(p) for p in inputs],
        "input_hash": tree_hash(inputs),
        "output_hash": outputs_hash(results),
        "detected_by_type": _counts(getattr(report, "detected", None)),
        "review_by_type": _counts(getattr(report, "review", None)),
        "suspect_by_type": _counts(getattr(report, "suspect", None)),
        "replaced_total": int(getattr(report, "replaced_total", 0) or 0),
        "counts": {
            "total": len(results),
            "ok": int(getattr(report, "ok_count", 0) or 0),
        },
        "audit": {
            "pass": int(getattr(report, "audit_pass", 0) or 0),
            "residual": int(getattr(report, "audit_residual", 0) or 0),
            "suspect": int(getattr(report, "audit_suspect", 0) or 0),
            "errors": int(getattr(report, "audit_errors", 0) or 0),
        },
        "mapping_sha256": [
            _sha256_file(str(m)) for m in mapping_files if os.path.isfile(str(m))
        ],
    }


def _canonical(record: dict) -> str:
    return json.dumps(record, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def _line_hash(prev_hash: str, record: dict) -> str:
    return hashlib.sha256(
        (prev_hash + "|" + _canonical(record)).encode("utf-8")
    ).hexdigest()


def _last_hash(ledger_path: str) -> str:
    if not os.path.isfile(ledger_path):
        return ""
    prev = ""
    try:
        with open(ledger_path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    prev = str(json.loads(line).get("hash", "") or "")
                except (ValueError, UnicodeDecodeError):
                    prev = ""
                except AttributeError:
                    # r435：顶层非对象（null/list）行——下一条从空链重算，
                    # 与损坏行同待（verify 会对该行报 break）。
                    prev = ""
    except OSError:
        return ""
    return prev


def append_record(ledger_path: str, record: dict) -> str:
    """向台账追加一条记录（append-only + 链式哈希）。返回本条 hash。"""
    parent = os.path.dirname(os.path.abspath(ledger_path)) or "."
    os.makedirs(parent, exist_ok=True)
    prev = _last_hash(ledger_path)
    this = _line_hash(prev, record)
    line = json.dumps({**record, "prev_hash": prev, "hash": this},
                      ensure_ascii=False) + "\n"
    # 追加写（O_APPEND 语义）：只增不改；flush + fsync 防丢失。
    with open(ledger_path, "a", encoding="utf-8") as fh:
        fh.write(line)
        fh.flush()
        os.fsync(fh.fileno())
    return this


def write_ledger_after_run(ledger_path: str, report, cfg,
                           inputs: Sequence[str], version: str = "") -> str:
    """批处理结束后写一条台账（供 cli 调用）。失败抛异常由调用方降级。"""
    record = build_record(report, cfg, inputs, version)
    return append_record(ledger_path, record)


def verify(ledger_path: str) -> dict:
    """重算全链哈希，返回 {ok, records, breaks, first_time, last_time}。"""
    if not os.path.isfile(ledger_path):
        return {"ok": False, "records": 0, "breaks": [],
                "first_time": "", "last_time": "", "error": "台账文件不存在"}
    prev = ""
    records = 0
    breaks: List[int] = []
    first_time = ""
    last_time = ""
    try:
        with open(ledger_path, "r", encoding="utf-8") as fh:
            for idx, line in enumerate(fh, 1):
                s = line.strip()
                if not s:
                    continue
                try:
                    obj = json.loads(s)
                except ValueError:
                    breaks.append(idx)
                    continue
                if not isinstance(obj, dict):
                    # r435：顶层非对象（null/list）与解码失败同待——verify 是
                    # 防篡改取证工具，对损坏/被篡改输入只能报 break，绝不能裸崩。
                    breaks.append(idx)
                    continue
                stored_prev = str(obj.pop("prev_hash", "") or "")
                stored_hash = str(obj.pop("hash", "") or "")
                if stored_prev != prev:
                    breaks.append(idx)
                recomputed = _line_hash(stored_prev, obj)
                if recomputed != stored_hash:
                    breaks.append(idx)
                prev = stored_hash
                records += 1
                t = str(obj.get("time", ""))
                if not first_time:
                    first_time = t
                last_time = t
    except (OSError, UnicodeDecodeError) as exc:
        return {"ok": False, "records": records, "breaks": breaks,
                "first_time": first_time, "last_time": last_time,
                "error": f"读取失败：{exc}"}
    return {"ok": not breaks and records > 0, "records": records,
            "breaks": breaks, "first_time": first_time,
            "last_time": last_time, "error": ""}


def render_verify_text(ledger_path: str, res: dict) -> str:
    lines = [f"台账校验：{ledger_path}"]
    if res.get("error") and not res["records"]:
        lines.append(f"  [FAIL] {res['error']}")
        return "\n".join(lines)
    lines.append(f"  记录数：{res['records']}")
    lines.append(f"  首条时间：{res['first_time'] or '—'}")
    lines.append(f"  末条时间：{res['last_time'] or '—'}")
    if res["breaks"]:
        lines.append(f"  [FAIL] 链式哈希在以下行断裂：{res['breaks']}")
    else:
        lines.append("  [PASS] 链式哈希完整（append-only 未被篡改）")
    lines.append("")
    lines.append(PRIVACY_NOTE)
    return "\n".join(lines)


# ------------------------------------------------------------------ CLI


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="不动脱敏 ledger",
        description="校验 / 导出脱敏处理审计台账（append-only + 链式哈希，r222）。",
    )
    ap.add_argument("-m", "--ledger", required=True,
                    help="台账文件路径（.jsonl）")
    ap.add_argument("--verify", action="store_true",
                    help="校验链式哈希完整性（默认动作）")
    ap.add_argument("--export", default="",
                    help="把台账复制为只读证据副本到该路径（先校验后复制）")
    return ap


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    except Exception:
        pass

    res = verify(args.ledger)
    print(render_verify_text(args.ledger, res))
    if not res["ok"]:
        return 1
    if args.export:
        try:
            parent = os.path.dirname(os.path.abspath(args.export)) or "."
            os.makedirs(parent, exist_ok=True)
            shutil.copy2(args.ledger, args.export)
            print(f"证据副本已导出：{args.export}")
        except (OSError, shutil.Error) as exc:
            print(f"[ledger] 导出失败：{exc}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

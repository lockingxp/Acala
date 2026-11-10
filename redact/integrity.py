"""
离线完整性证明与结构化审计档案（r151）。

背景（r150 调研轴 10）：脱敏副本会破坏原 PDF 数字签名，司法/归档场景需要
「产物未被改动」的可独立复算凭证，以及一份可提交审计员的结构化留痕档案。
但国密 SM2/SM3 重新签章 + RFC3161 可信时间戳需要 PKI/CA/在线 TSA 与私钥
管理，与本工具「完全离线、零联网」的最高红线冲突，故本模块**不做签章**，
只提供纯标准库的哈希链完整性凭证，并诚实界定其边界（见 DISCLAIMER）。

设计约束（勿回退）：
  * 纯标准库（hashlib/json/os/time/argparse/sys），零联网、零第三方依赖；
  * **零原文落盘**：清单只记录相对路径 / 字节数 / SHA256 / 计数 / 常量，
    绝不写入任何原文、假名、映射键值或文件正文片段；
  * 复用 redact/atomic.py 的唯一原子写信源（mkstemp+fsync+os.replace+finally），
    失败不留半成品；
  * **不进 pipeline 默认链路**：本模块是独立 CLI 子命令（与 audit 同构），
    不从 pipeline.run 调用，默认脱敏链路逐字节不变；
  * 哈希链按「相对路径排序 → 逐条喂入 sha256」，任何产物增/删/改/改名都会
    改变批次聚合哈希，可离线复算；
  * created 取本机本地时钟，未做可信时间锚定——这一点在清单里显式声明，
    不冒充 RFC3161 时间戳。

用法
----
    # 生成（对脱敏输出根）
    python -m redact.cli integrity -i <脱敏输出根> [--actor 审计员代号]
    # 校验（复算并比对）
    python -m redact.cli integrity -i <脱敏输出根> --verify
    # 也可直接
    python -m redact.integrity -i <脱敏输出根> --verify

退出码：0 = 生成成功 / 校验一致；1 = 校验发现差异；2 = 参数 / IO / 格式错误。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence

from . import __version__ as TOOL_VERSION
from .atomic import atomic_write

SCHEMA = "redact-integrity/1.0"
MANIFEST_FILENAME = "脱敏完整性清单.json"
CHAIN_ALGORITHM = "sha256 (sorted relpath + sha256 per file)"

# 诚实的边界声明：写入每一份清单，避免被误当作电子签章 / 可信时间戳使用。
DISCLAIMER = (
    "本清单为完全离线的 SHA256 哈希链完整性凭证，可检出脱敏产物被增/删/改，"
    "用于归档复核与 tamper-evident 留痕。它不是数字签名、不是国密 SM2/SM3 "
    "电子签章、不是 RFC3161 可信时间戳，不含任何密码学密钥，也不构成电子签章"
    "或司法采信认定；created 取本机本地时钟，未做可信时间锚定。防篡改强度取决于"
    "清单本身是否与产物分开独立保管（建议异地 / 只读取证留存）——若清单与产物"
    "一并被改写，本工具无法自证，须由外部锚定（如纸质留存 / 独立系统）兜底。"
)


# ---------------------------------------------------------------- 基础工具


def sha256_file(path: str) -> str:
    """分块计算文件 SHA256（大文件不全量读入内存），返回小写十六进制。"""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _scan_files(root: str, exclude_basename: str) -> List[Dict[str, object]]:
    """递归收集 root 下所有普通文件，排除清单文件自身。

    返回按相对路径（posix 分隔符）排序的 [{path, size, sha256}, ...]。
    相对路径绝不出现 ``..``（防路径穿越）；只写元数据，不读正文。
    """
    out: List[Dict[str, object]] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for fn in sorted(filenames):
            if fn == exclude_basename:
                continue
            full = os.path.join(dirpath, fn)
            if not os.path.isfile(full):
                continue
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            if rel.startswith(".."):
                raise ValueError(f"产物路径越出输出根，拒绝纳入清单：{rel}")
            size = os.path.getsize(full)
            out.append({"path": rel, "size": size,
                        "sha256": sha256_file(full)})
    out.sort(key=lambda d: str(d["path"]))
    return out


def compute_batch_digest(files: Sequence[Dict[str, object]]) -> str:
    """哈希链：按（已排序）相对路径 + 每文件 sha256 逐条喂入 sha256。

    顺序敏感且确定性：任何产物内容变化 / 增删 / 改名都会改变聚合值。
    """
    h = hashlib.sha256()
    for f in files:
        h.update(str(f["path"]).encode("utf-8"))
        h.update(b"\x00")
        h.update(str(f["sha256"]).encode("ascii"))
        h.update(b"\n")
    return h.hexdigest()


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())


# ---------------------------------------------------------------- 生成


def build_manifest(root: str, actor: str = "") -> Dict[str, object]:
    """对输出根构建完整性清单 + 结构化审计档案（纯内存，不落盘）。

    :param root: 脱敏输出根目录（其下所有普通文件都纳入，清单自身除外）。
    :param actor: 审计主体代号，由调用方自愿填写；默认「未署名」，
        本工具不采集任何系统 / 用户信息。
    :raises ValueError: root 不是目录，或产物路径越界。
    """
    if not os.path.isdir(root):
        raise ValueError(f"输出根不存在或不是目录：{root}")
    files = _scan_files(root, MANIFEST_FILENAME)
    total_bytes = sum(int(f["size"]) for f in files)
    return {
        "schema": SCHEMA,
        "tool": "执法案卷脱敏工具",
        "tool_version": TOOL_VERSION,
        "created": _now(),
        "action": "create",
        "actor": actor.strip() or "未署名",
        "policy": {
            "algorithm": "sha256",
            "chain": CHAIN_ALGORITHM,
            "offline": True,
            "network_calls": 0,
            "original_text_written": False,
            "disclaimer": DISCLAIMER,
        },
        "summary": {
            "file_count": len(files),
            "total_bytes": total_bytes,
            "batch_digest": compute_batch_digest(files),
        },
        # 结构化审计档案：动作 / 主体 / 时间 / 计数 / 批次校验和，全为零原文元数据。
        "audit": {
            "actor": actor.strip() or "未署名",
            "action": "generate-integrity-manifest",
            "timestamp": _now(),
            "field_counts": {"files": len(files), "bytes": total_bytes},
            "batch_checksum": compute_batch_digest(files),
        },
        "files": files,
    }


def create_manifest(root: str, actor: str = "",
                    out_path: str = "") -> tuple[str, Dict[str, object]]:
    """构建并原子写出清单，返回 (清单路径, 清单字典)。

    清单默认写在输出根下 ``脱敏完整性清单.json``；显式 ``out_path`` 可改到
    别处（此时 scan 已排除同名文件，不会把自己算进去）。
    """
    manifest = build_manifest(root, actor)
    target = out_path or os.path.join(root, MANIFEST_FILENAME)
    payload = json.dumps(manifest, ensure_ascii=False, indent=2,
                         sort_keys=True) + "\n"
    # 复用唯一原子写信源：同目录临时文件 + fsync + os.replace + finally 清理。
    atomic_write(target, payload, prefix=".integrity_tmp_",
                 encoding="utf-8", fsync=True)
    return target, manifest


# ---------------------------------------------------------------- 校验


@dataclass
class VerifyReport:
    """一次完整性校验的结论（全部为元数据，不含任何原文）。"""

    manifest_path: str = ""
    recorded_count: int = 0
    current_count: int = 0
    batch_digest_recorded: str = ""
    batch_digest_recomputed: str = ""
    chain_match: bool = False
    missing: List[str] = field(default_factory=list)   # 清单有、磁盘无
    added: List[str] = field(default_factory=list)     # 磁盘有、清单无
    changed: List[str] = field(default_factory=list)   # 路径同、sha256 或 size 不符
    schema: str = ""

    @property
    def passed(self) -> bool:
        return (not self.missing and not self.added and not self.changed
                and self.chain_match)

    def render(self) -> str:
        lines: List[str] = []
        lines.append("=" * 60)
        lines.append("执法案卷脱敏产物 · 离线完整性校验报告")
        lines.append("=" * 60)
        verdict = "一致（产物未被改动）" if self.passed else "不一致（发现差异，须人工复核）"
        lines.append(f"校验结论：{verdict}")
        lines.append(f"清单文件：{self.manifest_path}")
        lines.append(f"清单 schema：{self.schema or '（缺失）'}")
        lines.append(f"清单登记文件数：{self.recorded_count}")
        lines.append(f"当前磁盘文件数：{self.current_count}")
        lines.append(f"批次聚合哈希（登记）：{self.batch_digest_recorded or '（缺失）'}")
        lines.append(f"批次聚合哈希（复算）：{self.batch_digest_recomputed}")
        lines.append(f"哈希链一致：{'是' if self.chain_match else '否'}")
        lines.append("")
        for label, items in (("缺失（清单有、磁盘无）", self.missing),
                             ("新增（磁盘有、清单无）", self.added),
                             ("改动（sha256 / size 不符）", self.changed)):
            lines.append(f"--- {label}：{len(items)} 项 ---")
            for p in items[:50]:
                lines.append(f"  {p}")
            if len(items) > 50:
                lines.append(f"  …… 另有 {len(items) - 50} 项")
            lines.append("")
        lines.append("--- 边界声明 ---")
        lines.append("  " + DISCLAIMER)
        lines.append("  校验仅比对元数据（相对路径 / 大小 / SHA256），不读取也不写出任何原文。")
        return "\n".join(lines)


def _load_manifest(path: str) -> Dict[str, object]:
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict) or not isinstance(data.get("files"), list):
        raise ValueError("清单格式错误：缺少 files 列表")
    return data


def verify_manifest(root: str, manifest_path: str = "") -> VerifyReport:
    """复算输出根所有产物 SHA256，与清单比对，返回 VerifyReport。

    :raises ValueError: root 非目录、路径越界、清单格式错误。
    :raises FileNotFoundError: 清单文件不存在。
    :raises OSError: 读盘失败。
    """
    if not os.path.isdir(root):
        raise ValueError(f"输出根不存在或不是目录：{root}")
    path = manifest_path or os.path.join(root, MANIFEST_FILENAME)
    data = _load_manifest(path)

    recorded_list = data["files"]
    recorded: Dict[str, Dict[str, object]] = {}
    for item in recorded_list:  # type: ignore[union-attr]
        if isinstance(item, dict) and "path" in item:
            recorded[str(item["path"])] = item

    current_list = _scan_files(root, os.path.basename(path))
    current = {str(f["path"]): f for f in current_list}

    rep = VerifyReport(manifest_path=path,
                       recorded_count=len(recorded),
                       current_count=len(current),
                       schema=str(data.get("schema", "")))
    summary = data.get("summary") or {}
    if isinstance(summary, dict):
        rep.batch_digest_recorded = str(summary.get("batch_digest", ""))
    rep.batch_digest_recomputed = compute_batch_digest(current_list)
    rep.chain_match = (rep.batch_digest_recorded != ""
                       and rep.batch_digest_recorded == rep.batch_digest_recomputed)

    rep.missing = sorted(set(recorded) - set(current))
    rep.added = sorted(set(current) - set(recorded))
    rep.changed = sorted(
        p for p in (set(recorded) & set(current))
        if (str(recorded[p].get("sha256", "")) != str(current[p]["sha256"])
            or int(recorded[p].get("size", -1)) != int(current[p]["size"]))
    )
    return rep


# ---------------------------------------------------------------- CLI


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="integrity",
        description="脱敏产物离线完整性清单与结构化审计档案（r151，纯标准库、零联网）",
    )
    p.add_argument("-i", "--input", required=True,
                   help="脱敏输出根目录（其下所有普通文件纳入清单）")
    p.add_argument("--verify", action="store_true",
                   help="校验模式：复算并比对已有清单（默认生成模式）")
    p.add_argument("--actor", default="",
                   help="审计主体代号（可选，自愿填写；默认「未署名」，不采集系统/用户信息）")
    p.add_argument("--out", default="",
                   help="清单输出路径（默认 <输出根>/脱敏完整性清单.json）")
    p.add_argument("--manifest", default="",
                   help="校验模式下指定清单路径（默认 <输出根>/脱敏完整性清单.json）")
    p.add_argument("--json-out", default="",
                   help="把校验结论另存为 JSON（可选）")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    except Exception:
        pass

    # 让 stdout 支持中文（Windows 控制台）。
    if args.verify:
        try:
            rep = verify_manifest(args.input, args.manifest)
        except FileNotFoundError:
            print(f"[integrity] 清单文件不存在："
                  f"{args.manifest or os.path.join(args.input, MANIFEST_FILENAME)}",
                  file=sys.stderr)
            print("[integrity] 请先在生成模式运行一次以产出清单。", file=sys.stderr)
            return 2
        except (OSError, ValueError, KeyError, TypeError,
                json.JSONDecodeError) as exc:
            print(f"[integrity] 校验失败：{type(exc).__name__}: {exc}",
                  file=sys.stderr)
            return 2
        print(rep.render())
        if args.json_out:
            with open(args.json_out, "w", encoding="utf-8") as fh:
                json.dump({
                    "passed": rep.passed,
                    "schema": rep.schema,
                    "recorded_count": rep.recorded_count,
                    "current_count": rep.current_count,
                    "batch_digest_recorded": rep.batch_digest_recorded,
                    "batch_digest_recomputed": rep.batch_digest_recomputed,
                    "chain_match": rep.chain_match,
                    "missing": rep.missing,
                    "added": rep.added,
                    "changed": rep.changed,
                }, fh, ensure_ascii=False, indent=2)
        return 0 if rep.passed else 1

    try:
        target, manifest = create_manifest(args.input, args.actor, args.out)
    except (OSError, ValueError, TypeError) as exc:
        print(f"[integrity] 生成失败：{type(exc).__name__}: {exc}",
              file=sys.stderr)
        return 2
    s = manifest["summary"]  # type: ignore[index]
    print("=" * 60)
    print("执法案卷脱敏产物 · 离线完整性清单已生成")
    print("=" * 60)
    print(f"清单路径：{target}")
    print(f"纳入文件数：{s['file_count']}")       # type: ignore[index]
    print(f"总字节数：{s['total_bytes']}")        # type: ignore[index]
    print(f"批次聚合哈希：{s['batch_digest']}")    # type: ignore[index]
    print("")
    print("建议：把「批次聚合哈希」抄录到与产物分开保管的介质（纸质 / 独立系统），")
    print("      作为外部信任锚点；核验时运行：")
    print(f"      python -m redact.cli integrity -i \"{args.input}\" --verify")
    print("")
    print("边界：" + DISCLAIMER)
    return 0


__all__ = [
    "SCHEMA", "MANIFEST_FILENAME", "DISCLAIMER",
    "sha256_file", "compute_batch_digest", "build_manifest",
    "create_manifest", "verify_manifest", "VerifyReport",
    "build_parser", "main",
]


if __name__ == "__main__":
    sys.exit(main())

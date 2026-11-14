"""r218：映射表分类型统计（只读、零原文、零联网）。

背景：``MappingStore.summary_by_type`` 早已存在，但从未有任何用户界面入口。
用户想回答「这批材料究竟脱敏了多少人 / 多少地址」只能肉眼数映射表——而映射表
含全部原文与假名，本身就是最高密级文件，不该为了数个数而打开它。本子命令把
「分类型计数」从映射表里剥离出来，单独回答这个问题。

红线（与 r93「默认不写原文」一脉相承）：
  * 输出只含类型代码、中文标签、计数、总数与映射表文件哈希；
    绝不输出实体原文、假名、归一化键或任何条目内容；
  * 只读打开映射表，不做任何写回、不改动映射表；
  * 纯标准库、零联网；``--json`` 为可选附加输出（原子写，失败不留半成品）。

CLI：
    不动脱敏_CLI.exe stats -m <映射表.map> [-p 密码] [--json out.json]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from typing import Dict, Optional, Sequence

from . import __version__ as TOOL_VERSION
from .atomic import atomic_write
from .config import ENTITY_LABELS
from .mapping import MappingStore

SCHEMA = "acala.stats.v1"
PRIVACY_NOTE = (
    "本输出只含类型、计数与映射表文件哈希；不含实体原文、假名或任何条目内容。"
)


def _sha256(path: str) -> str:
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


def _is_encrypted(path: str) -> bool:
    """按映射表正文首字符判断是否加密（与 MappingStore.loads 同口径）。"""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            head = fh.read(4096)
    except (OSError, UnicodeDecodeError):
        return False
    parts = head.split("\n", 1)
    body = parts[1] if len(parts) > 1 else ""
    return not body.lstrip().startswith("{")


def collect(mapping_path: str, password: str) -> dict:
    """加载映射表并汇总为纯计数 dict（绝不回带条目内容）。

    Args:
        mapping_path: 映射表文件路径。
        password: 映射表口令（加密表必填）。

    Returns:
        只含路径 / 哈希 / 计数的字典；任何字段都不含原文或假名。
    """
    store = MappingStore.load(mapping_path, password)
    by_type = store.summary_by_type()
    manual_total = sum(1 for key in store.order if key in store.manual_keys)
    return {
        "mapping_file": os.path.abspath(mapping_path),
        "sha256": _sha256(mapping_path),
        "encrypted": _is_encrypted(mapping_path),
        "total_entities": len(store),
        "manual_entries": manual_total,
        "by_type": dict(sorted(by_type.items())),
    }


def render_text(data: dict) -> str:
    """把纯计数 dict 渲染为中文文本报告。"""
    lines: list[str] = ["映射表统计（只读 · 零原文）"]
    lines.append(f"映射表：{data['mapping_file']}")
    lines.append(f"是否加密：{'是' if data['encrypted'] else '否'}")
    lines.append("")
    by = data["by_type"]
    if not by:
        lines.append("（空映射表，没有任何实体记录）")
    else:
        lines.append("分类型计数：")
        for t, n in sorted(by.items(), key=lambda kv: (-kv[1], kv[0])):
            label = ENTITY_LABELS.get(t, t)
            lines.append(f"  {t}（{label}）：{n}")
        lines.append("")
        lines.append(
            f"合计不同实体：{data['total_entities']} 个"
            f"（其中人工补录 {data['manual_entries']} 条）"
        )
    lines.append("")
    lines.append(PRIVACY_NOTE)
    return "\n".join(lines)


def to_json_dict(data: dict) -> dict:
    """纯计数 dict + schema 元信息（供脚本 / 办案系统消费）。"""
    return {
        "schema": SCHEMA,
        "version": TOOL_VERSION,
        "privacy_note": PRIVACY_NOTE,
        **data,
    }


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="不动脱敏 stats",
        description="统计映射表里分类型的去重实体数（只读，只含计数，零原文）。",
    )
    ap.add_argument("-m", "--mapping", required=True,
                    help="映射表文件路径（.map）")
    ap.add_argument("-p", "--password", default="",
                    help="映射表口令（若加密）")
    ap.add_argument("--json", default="",
                    help="可选：把统计写成 JSON 文件（原子写，失败不留半成品）")
    return ap


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    # 让 stdout 支持中文（Windows 控制台）。
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    except Exception:
        pass

    if not os.path.isfile(args.mapping):
        print(f"[stats] 映射表不存在：{args.mapping}", file=sys.stderr)
        return 1
    try:
        data = collect(args.mapping, args.password)
    except (ValueError, OSError) as exc:
        # ValueError 覆盖：格式不正确 / 缺口令 / 口令错误（解密出乱码致 JSON 解析失败）。
        print(f"[stats] 映射表读取失败（格式或口令错误）：{exc}", file=sys.stderr)
        return 1

    print(render_text(data))

    if args.json:
        try:
            atomic_write(
                args.json,
                json.dumps(to_json_dict(data), ensure_ascii=False, indent=2) + "\n",
            )
        except (OSError, TypeError, ValueError) as exc:
            print(f"[stats] JSON 写出失败：{exc}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

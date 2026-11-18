# -*- coding: utf-8 -*-
"""J-0201：映射表保管期限与到期安全销毁（只读检查 + 显式销毁，零联网）。

背景：竞品 anonym.legal 对加密回溯映射表设置保管期限并到期安全销毁（存储限制
原则），俄罗斯新规亦禁止匿名化数据与原始数据同库存储。本模块让映射表可携带
保管期限元数据，到期后销毁「回溯能力」——注意：产物中的假名本身不可改也不需
改，销毁的是能把假名还原成原文的映射表，销毁后假名即事实不可逆。

红线：
  * 销毁操作只在到期（或显式 --force）后执行，且必须二次确认语义由调用方保证；
  * 全程不落明文到系统临时目录：原地覆写，不建临时文件；
  * 销毁留痕只含文件路径 / 哈希 / 时间 / 原因 / 实体数，零原文零假名；
  * 纯标准库 + 复用 mapping 的 AES-GCM 工具，零新增依赖、零联网。

CLI：
    不动脱敏_CLI.exe retention set -m <映射表.map> --days 90 [-p 密码]
    不动脱敏_CLI.exe retention check -m <映射表.map> [-p 密码]
    不动脱敏_CLI.exe retention destroy -m <映射表.map> [-p 密码] [--force] --log <留痕.jsonl>
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import sys
from datetime import date, datetime, timedelta
from typing import Any, Dict, Optional, Sequence, Tuple

from . import __version__ as TOOL_VERSION
from .mapping import MAGIC, _decrypt, _encrypt

# 保管期限元数据在映射表 JSON 里的键名（与 pairs / session_salt 平级）
RETENTION_KEY = "retention"


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
    except OSError:
        return ""
    return h.hexdigest()


def _read_data(path: str, password: str) -> Tuple[Dict[str, Any], bool]:
    """读映射表为原始 data dict。

    Returns:
        (data, encrypted)：data 是 JSON dict；encrypted 表示原文件是否加密。
    Raises:
        ValueError: 格式错误或口令不对。
    """
    with open(path, "r", encoding="utf-8") as fh:
        content = fh.read()
    lines = content.split("\n", 1)
    if lines[0].strip() != MAGIC:
        raise ValueError("映射表格式不正确")
    body = lines[1] if len(lines) > 1 else ""
    if body.lstrip().startswith("{"):
        return json.loads(body), False
    if not password:
        raise ValueError("该映射表已加密，请用 --password 提供密码")
    payload = _decrypt(base64.b64decode(body.strip()), password)
    return json.loads(payload.decode("utf-8")), True


def _write_data(path: str, data: Dict[str, Any], password: str, encrypted: bool) -> None:
    """按原加密状态写回映射表（加密表仍用 AES-GCM）。"""
    body = json.dumps(data, ensure_ascii=False, indent=2)
    if encrypted:
        blob = _encrypt(body.encode("utf-8"), password)
        content = MAGIC + "\n" + base64.b64encode(blob).decode("ascii")
    else:
        content = MAGIC + "\n" + body
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(content)


def set_retention(path: str, password: str, days: int) -> Dict[str, Any]:
    """设置/更新映射表保管期限（从今天起 days 天后到期）。

    Args:
        path: 映射表文件路径。
        password: 口令（加密表必填）。
        days: 保管天数（1~36500）。

    Returns:
        保管期限元数据 dict。
    Raises:
        ValueError: days 超范围或映射表异常。
    """
    if days < 1 or days > 36500:
        raise ValueError("保管天数须在 1 到 36500 之间")
    data, encrypted = _read_data(path, password)
    today = date.today()
    meta = {
        "created_at": today.isoformat(),
        "retain_days": days,
        "destroy_after": (today + timedelta(days=days)).isoformat(),
    }
    data[RETENTION_KEY] = meta
    _write_data(path, data, password, encrypted)
    return meta


def check_retention(path: str, password: str) -> Dict[str, Any]:
    """读取并检查保管期限状态（只读，不修改映射表）。

    Returns:
        status 取 unset / active / expired；含剩余天数与到期日。
    """
    data, encrypted = _read_data(path, password)
    meta = data.get(RETENTION_KEY)
    if not isinstance(meta, dict) or not meta.get("destroy_after"):
        return {"status": "unset", "encrypted": encrypted}
    try:
        deadline = date.fromisoformat(str(meta["destroy_after"]))
    except ValueError:
        return {"status": "unset", "encrypted": encrypted, "error": "到期日格式非法"}
    today = date.today()
    remaining = (deadline - today).days
    return {
        "status": "expired" if remaining < 0 else "active",
        "encrypted": encrypted,
        "created_at": meta.get("created_at", ""),
        "retain_days": int(meta.get("retain_days", 0) or 0),
        "destroy_after": str(meta["destroy_after"]),
        "remaining_days": remaining,
    }


def secure_destroy(path: str, password: str, reason: str,
                   log_path: str, force: bool = False) -> Dict[str, Any]:
    """到期安全销毁映射表：覆写 → 截断 → 删除 → 写留痕。

    销毁前强制检查到期状态；未到期须显式 force=True。销毁的是回溯能力，
    产物中的假名不受影响（也无法回溯）。

    Args:
        path: 映射表文件路径。
        password: 口令（加密表必填，仅用于读实体数）。
        reason: 销毁原因（写入留痕）。
        log_path: 销毁留痕 JSONL 路径（不含原文/假名）。
        force: 未到期时强制销毁开关。

    Returns:
        留痕记录 dict。
    Raises:
        ValueError: 未到期且未 force。
    """
    # r386 审计轮修复：加密表口令遗失时 check_retention 会抛 ValueError，
    # 原实现直接传出，导致下方「口令遗失也允许销毁」的分支永远不可达。
    # 改为：读不出期限时按「无法判定」处理，要求显式 force 才销毁（安全默认）。
    try:
        status = check_retention(path, password)
    except (ValueError, OSError):
        status = {"status": "unknown", "encrypted": True}
    if status["status"] == "active" and not force:
        raise ValueError("映射表未到期（剩余 %d 天），拒绝销毁；如确需销毁请加 --force"
                         % status["remaining_days"])
    if status["status"] == "unknown" and not force:
        raise ValueError("无法读取映射表到期状态（口令错误或文件损坏）；"
                         "如确需销毁请加 --force")
    # 先取实体数用于留痕（只读，不落盘）
    try:
        data, _ = _read_data(path, password)
        entity_count = len(data.get("pairs", []))
    except (ValueError, OSError):
        entity_count = -1  # 无法读取时也允许销毁（如口令已遗失）
    sha_before = _sha256(path)

    # 原地覆写 3 轮随机字节后删除——不建临时文件，绝不落明文到临时目录。
    size = os.path.getsize(path)
    try:
        with open(path, "r+b") as fh:
            for _ in range(3):
                fh.seek(0)
                fh.write(os.urandom(size))
                fh.flush()
                os.fsync(fh.fileno())
            fh.truncate(0)
        os.remove(path)
    except OSError as exc:
        raise RuntimeError("销毁失败：%s" % exc)

    record = {
        "tool": "不动脱敏",
        "version": TOOL_VERSION,
        "action": "mapping_destroy",
        "at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "file": os.path.basename(path),
        "sha256_before": sha_before,
        "entity_count": entity_count,
        "reason": reason,
        "expired": status["status"] == "expired",
        "forced": bool(force and status["status"] != "expired"),
    }
    if log_path:
        os.makedirs(os.path.dirname(os.path.abspath(log_path)) or ".", exist_ok=True)
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


# ---------------------------------------------------------------- CLI

def _render_check(status: Dict[str, Any]) -> str:
    if status["status"] == "unset":
        return "保管期限：未设置（该映射表无到期销毁计划）"
    if status["status"] == "expired":
        return ("保管期限：已到期（到期日 %s，超期 %d 天）——可执行 destroy 销毁"
                % (status["destroy_after"], -status["remaining_days"]))
    return ("保管期限：有效（到期日 %s，剩余 %d 天，设置时保管 %d 天）"
            % (status["destroy_after"], status["remaining_days"], status["retain_days"]))


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="retention", description="映射表保管期限与到期安全销毁（J-0201）")
    sub = parser.add_subparsers(dest="action", required=True)
    for name, help_text in (("set", "设置保管期限"), ("check", "检查到期状态"),
                            ("destroy", "到期安全销毁")):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("-m", "--mapping", required=True, help="映射表文件路径（.map）")
        p.add_argument("-p", "--password", default="", help="映射表口令（若加密）")
        if name == "set":
            p.add_argument("--days", type=int, required=True, help="保管天数")
        if name == "destroy":
            p.add_argument("--force", action="store_true", help="未到期也强制销毁")
            p.add_argument("--reason", default="到期销毁", help="销毁原因（写入留痕）")
            p.add_argument("--log", default="", help="销毁留痕 JSONL 路径")

    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        if args.action == "set":
            meta = set_retention(args.mapping, args.password, args.days)
            print("已设置保管期限：到期日 %s（保管 %d 天）"
                  % (meta["destroy_after"], meta["retain_days"]))
        elif args.action == "check":
            print(_render_check(check_retention(args.mapping, args.password)))
        else:
            rec = secure_destroy(args.mapping, args.password, args.reason,
                                 args.log, force=args.force)
            print("已安全销毁映射表 %s（实体 %d 条），留痕已写入%s"
                  % (rec["file"], rec["entity_count"],
                     args.log if args.log else "调用方"))
    except (ValueError, RuntimeError, OSError) as exc:
        print("错误：%s" % exc)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
_sync.py —— 不依赖 git 的「云端 <-> 电脑端」双向异步同步工具。

设计目标（针对"电脑会关机、需非即时机制"）：
  以 WorkBuddy 资料库(云端) 作为永远在线的中转枢纽。
  - 电脑在线时：把自己的改动打包推到云端（pack）。
  - 云端/手机在线时：从云端拉取对端改动并合并（unpack）。
  - 两端无需同时在线：各自上线时与"枢纽"对账即可。

三路合并原理：
  每个端本地保留 .sync_state.json = 上一次成功同步后的文件指纹基线。
  pack 时：当前文件 vs 本地基线 -> 仅打包有差异的文件。
  unpack 时：云端包(对端基线->对端当前) vs 本地基线 -> 三路判定：
      对端改了、本地没改 -> 采用对端（覆盖本地）
      对端没改、本地改了 -> 保留本地（下次 pack 推上去）
      两边都改了       -> 冲突：保留本地，另存 <file>.conflict 让人工定夺
      对端删除、本地没动 -> 本地删除
      对端删除、本地改了 -> 冲突：保留本地

用法：
  python _sync.py pack                把本地改动打包为 sync_bundle.zip（并刷新本地基线）
  python _sync.py status              显示"本地相对上次同步"有哪些待推送改动
  python _sync.py unpack sync_bundle.zip  应用云端包到本地（三路合并 + 冲突检测）
  python _sync.py reset               清空本地基线（下次 pack 视为全量）
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(ROOT, ".sync_state.json")
BUNDLE = os.path.join(ROOT, "sync_bundle.zip")
MANIFEST_NAME = "SYNC_MANIFEST.json"

# 同步时排除的内容：大模型/构建产物/缓存/版本库/同步状态本身
EXCLUDE_DIRS = {".git", "__pycache__", "models", "dist", "build", ".workbuddy"}
EXCLUDE_FILES = {".gitignore", ".sync_state.json", "sync_bundle.zip"}
KEEP_SUFFIX = (
    ".py", ".txt", ".md", ".json", ".spec", ".bat", ".toml",
    ".cfg", ".yml", ".yaml", ".png", ".jpg", ".jpeg", ".otf", ".ttf",
)


def _sha(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def _manifest() -> dict:
    """扫描工程，返回 {rel_path: sha256}。仅包含允许同步的文本/资源文件。"""
    out = {}
    for dp, dns, fns in os.walk(ROOT):
        dns[:] = [d for d in dns if d not in EXCLUDE_DIRS]
        for fn in fns:
            full = os.path.join(dp, fn)
            rel = os.path.relpath(full, ROOT).replace("\\", "/")
            top = rel.split("/", 1)[0]
            if top in EXCLUDE_DIRS or rel in EXCLUDE_FILES:
                continue
            if not rel.endswith(KEEP_SUFFIX):
                continue
            out[rel] = _sha(full)
    return out


def _load_state() -> dict:
    if os.path.isfile(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def _save_state(manifest: dict) -> None:
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)


def cmd_pack() -> None:
    current = _manifest()
    base = _load_state()
    changed, added, removed = [], [], []
    for k in current:
        if k not in base:
            added.append(k)
            changed.append(k)
        elif base[k] != current[k]:
            changed.append(k)
    for k in base:
        if k not in current:
            removed.append(k)

    if not (changed or removed):
        print("✓ 本地相对上次同步没有改动，无需打包。")
        return

    # 写入带完整 manifest 的 zip（仅含变更文件 + manifest）
    with zipfile.ZipFile(BUNDLE, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(MANIFEST_NAME, json.dumps(current, ensure_ascii=False, indent=2))
        for rel in changed:
            z.write(os.path.join(ROOT, rel), rel)
        # 记录被删除的文件，便于对端同步删除
        z.writestr("_deleted.json", json.dumps(removed, ensure_ascii=False))

    _save_state(current)  # 乐观刷新基线：本地已把自己这份状态推上去了
    print(f"✓ 已打包 {len(changed)} 个变更、{len(removed)} 个删除 -> sync_bundle.zip")
    print(f"  新增: {added}")
    print(f"  修改: {[c for c in changed if c not in added]}")
    if removed:
        print(f"  删除: {removed}")


def cmd_status() -> None:
    current = _manifest()
    base = _load_state()
    pending = [k for k in current if base.get(k) != current[k]]
    removed = [k for k in base if k not in current]
    if not pending and not removed:
        print("✓ 本地与上次同步一致，没有待推送改动。")
        return
    print(f"待推送（下次 pack 会上传）：新增/修改 {len(pending)} 个，删除 {len(removed)} 个")
    for k in pending:
        print("  ~", k)
    for k in removed:
        print("  -", k)


def cmd_unpack(bundle: str) -> None:
    if not os.path.isfile(bundle):
        print(f"✗ 找不到包: {bundle}")
        return
    with zipfile.ZipFile(bundle) as z:
        incoming = json.loads(z.read(MANIFEST_NAME))
        deleted = set()
        if "_deleted.json" in z.namelist():
            deleted = set(json.loads(z.read("_deleted.json")))
        names = [n for n in z.namelist() if n not in (MANIFEST_NAME, "_deleted.json")]
        zipped = {n: z.read(n) for n in names}

    base_local = _load_state()
    current = _manifest()

    applied, conflicts, kept = [], [], []
    for rel in set(list(incoming.keys()) + list(deleted)):
        inc = incoming.get(rel)          # 对端当前指纹（None=被删）
        base = base_local.get(rel)       # 本地上一次同步基线
        cur = current.get(rel)            # 本地当前指纹（None=已删）
        target = os.path.join(ROOT, rel)

        if inc is None:  # 对端删除
            if cur == base:
                if os.path.isfile(target):
                    os.remove(target)
                    applied.append(f"删 {rel}")
            else:
                conflicts.append(f"对端删 / 本地改 -> 保留本地: {rel}")
                kept.append(rel)
            continue

        if cur == base:  # 本地没动 -> 采用对端
            os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
            with open(target, "wb") as f:
                f.write(zipped[rel])
            applied.append(f"更 {rel}")
        elif inc == base:  # 对端没动、本地动了 -> 保留本地
            kept.append(rel)
        else:  # 两边都动 -> 冲突
            conflict_path = target + ".conflict"
            with open(conflict_path, "wb") as f:
                f.write(zipped[rel])
            conflicts.append(f"冲突(已存 .conflict): {rel}")

    _save_state(incoming)  # 以对端包为新的共同基线
    print(f"✓ 已应用云端包：{len(applied)} 项变更，{len(kept)} 项本地保留，{len(conflicts)} 项冲突")
    for a in applied:
        print("  ", a)
    for c in conflicts:
        print("  ⚠", c)


def cmd_reset() -> None:
    if os.path.isfile(STATE_FILE):
        os.remove(STATE_FILE)
    print("✓ 已清空本地同步基线（下次 pack 将视为全量）。")


def main() -> None:
    p = argparse.ArgumentParser(description="云端<->电脑端 异步同步工具")
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("pack", help="打包本地改动 -> sync_bundle.zip")
    sub.add_parser("status", help="显示待推送改动")
    sub.add_parser("unpack", help="应用云端包到本地").add_argument("bundle", nargs="?", default=BUNDLE)
    sub.add_parser("reset", help="清空本地基线（下次全量）")
    args = p.parse_args()

    if args.cmd == "pack":
        cmd_pack()
    elif args.cmd == "status":
        cmd_status()
    elif args.cmd == "unpack":
        cmd_unpack(args.bundle)
    elif args.cmd == "reset":
        cmd_reset()
    else:
        p.print_help()


if __name__ == "__main__":
    main()

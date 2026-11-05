# -*- coding: utf-8 -*-
"""对齐校验：资料库基线全量包 + 补丁链 v1.0.12~v1.0.24 重建，与工程源码逐文件 sha256 比对。

用法：python _align_verify.py
退出码 0 = 完全一致；1 = 存在差异（打印明细）。
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import tempfile
import zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))
ARCH = os.path.join(ROOT, "dist", "archive")
BASE_PKG = os.path.join(ARCH, "脱敏工程_云端同步包.zip")

# 1104 23:3x 起补丁前缀统一为「脱敏工具_」；校验工具兼容旧前缀历史副本。
PATCH_PREFIXES = ("脱敏工具_补丁_v1.0.", "执法案卷脱敏工具_补丁_v1.0.")


def sha(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def rel_of(path: str, base: str) -> str:
    return os.path.relpath(path, base).replace(os.sep, "/")


def main() -> int:
    if not os.path.isfile(BASE_PKG):
        print("[FAIL] 缺少基线全量包:", BASE_PKG)
        return 1

    tmp = tempfile.mkdtemp(prefix="align_")
    try:
        with zipfile.ZipFile(BASE_PKG) as z:
            z.extractall(tmp)
        base_ver = _version(os.path.join(tmp, "redact", "__init__.py"))
        print(f"基线包解压完成：v{base_ver}，顶层 {len(os.listdir(tmp))} 项")

        patches = sorted(
            [f for f in os.listdir(ARCH)
             if any(f.startswith(p) for p in PATCH_PREFIXES) and f.endswith(".zip")],
            key=lambda s: int(re.search(r"v1\.0\.(\d+)", s).group(1)),
        )
        print(f"补丁链 {len(patches)} 个：{patches[0][-22:]} -> {patches[-1][-22:]}")

        applied = 0
        for p in patches:
            with zipfile.ZipFile(os.path.join(ARCH, p)) as z:
                for n in z.namelist():
                    if n.endswith("/") or n in ("_patch_meta.json", "WHATSNEW.md"):
                        continue
                    rel = n[4:] if n.startswith("app/") else n
                    dst = os.path.join(tmp, rel)
                    os.makedirs(os.path.dirname(dst) or tmp, exist_ok=True)
                    with open(dst, "wb") as f:
                        f.write(z.read(n))
                    applied += 1
        print(f"累计覆盖文件 {applied} 次，重建版本号：v{_version(os.path.join(tmp, 'redact', '__init__.py'))}")

        same, diff, only_local = 0, [], []
        tmp_redact = os.path.join(tmp, "redact")
        for dp, dns, fns in os.walk(tmp_redact):
            dns[:] = [d for d in dns if d != "__pycache__"]
            for fn in fns:
                tp = os.path.join(dp, fn)
                rel = rel_of(tp, tmp)
                lp = os.path.join(ROOT, rel)
                if not os.path.isfile(lp):
                    diff.append((rel, "本地缺失"))
                elif sha(tp) == sha(lp):
                    same += 1
                else:
                    diff.append((rel, "内容不同"))

        local_redact = os.path.join(ROOT, "redact")
        for dp, dns, fns in os.walk(local_redact):
            dns[:] = [d for d in dns if d != "__pycache__"]
            for fn in fns:
                lp = os.path.join(dp, fn)
                rel = rel_of(lp, ROOT)
                if not os.path.isfile(os.path.join(tmp, rel)):
                    only_local.append(rel)

        print(f"\n比对结果：一致 {same} / 不一致 {len(diff)} / 工程独有 {len(only_local)}")
        for rel, why in diff:
            print(f"  x {rel}  ({why})")
        for rel in only_local:
            print(f"  + 本地独有 {rel}")
        if not diff and not only_local:
            print("=> 工程与资料库补丁链 v1.0.24 完全一致（逐字节）")
            return 0
        print("=> 存在差异，需人工确认")
        return 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _version(init_path: str) -> str:
    try:
        txt = open(init_path, encoding="utf-8").read()
    except OSError:
        return "?"
    m = re.search(r'__version__\s*=\s*"([^"]+)"', txt)
    return m.group(1) if m else "?"


if __name__ == "__main__":
    raise SystemExit(main())

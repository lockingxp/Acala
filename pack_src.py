"""
打一个「最小源码包」：只有代码和脚本，不含任何依赖、不含 Python 运行时、
不含 NER/OCR 组件。用于把源码交给别人审阅或在有 Python 的机器上直接跑。

用法：
    python pack_src.py
产物：
    dist/执法案卷脱敏工具_源码_YYYYMMDD.zip
"""

from __future__ import annotations

import os
import time
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))

INCLUDE_FILES = [
    "main.py",
    "selftest.py",
    "pack_src.py",
    "build.bat",
    "requirements.txt",
    "requirements-ai.txt",
    "redact.spec",
    "README.md",
    "脱敏工具_GUI.bat",
    "脱敏工具_CLI.bat",
]

INCLUDE_PKGS = ["redact", os.path.join("redact", "formats")]

EXCLUDE_DIRS = {"__pycache__", ".git", ".idea", ".vscode", "dist", "build"}


def _iter_package_py(pkg_dir: str):
    for name in sorted(os.listdir(pkg_dir)):
        path = os.path.join(pkg_dir, name)
        if os.path.isfile(path) and name.endswith(".py"):
            yield path


def main() -> int:
    stamp = time.strftime("%Y%m%d")
    dist = os.path.join(HERE, "dist")
    os.makedirs(dist, exist_ok=True)
    out = os.path.join(dist, f"执法案卷脱敏工具_源码_{stamp}.zip")

    files: list[str] = []
    for rel in INCLUDE_FILES:
        p = os.path.join(HERE, rel)
        if os.path.isfile(p):
            files.append(rel)
        else:
            print(f"  跳过（不存在）：{rel}")

    for pkg in INCLUDE_PKGS:
        pkg_dir = os.path.join(HERE, pkg)
        if not os.path.isdir(pkg_dir):
            continue
        for p in _iter_package_py(pkg_dir):
            files.append(os.path.relpath(p, HERE))

    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel in files:
            zf.write(os.path.join(HERE, rel), rel.replace("\\", "/"))

    size = os.path.getsize(out)
    print(f"已打包 {len(files)} 个文件 -> {out}")
    print(f"大小：{size / 1024:.1f} KB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

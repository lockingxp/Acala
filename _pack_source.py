"""把源码打包成 zip（不含构建产物与模型大文件）。

用法：
    python _pack_source.py

产出：
    dist/执法案卷脱敏工具_源码_YYYYMMDD.zip

包含：源码、spec、构建脚本、测试、文档、批处理。
不含：build/、dist/、模型大文件、虚拟环境。
"""

from __future__ import annotations

import datetime
import os
import zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))
DIST = os.path.join(ROOT, "dist")
DATE = datetime.date.today().strftime("%Y%m%d")
ZIP_PATH = os.path.join(DIST, f"执法案卷脱敏工具_源码_{DATE}.zip")

# 明确排除的目录/文件
EXCLUDE_DIRS = {
    "build", "dist", "_obsolete", "_patchtest", "__pycache__",
    "_model_src", "_msvcrt", "_vcredist", "_vcredist_crt", "_nuget",
    "models", "_patch_baseline", ".git", ".workbuddy", ".venv", "venv",
    ".idea", ".vscode", "tests/__pycache__",
}
EXCLUDE_FILES = {
    "脱敏报告.txt", "脱敏映射表.map", ".gitignore",
}


def _should_skip(path: str, name: str) -> bool:
    if name in EXCLUDE_FILES:
        return True
    rel = os.path.relpath(path, ROOT).replace("\\", "/")
    for part in rel.split("/"):
        if part in EXCLUDE_DIRS:
            return True
    return False


def main() -> None:
    os.makedirs(DIST, exist_ok=True)

    # 纯目录遍历打包，不依赖任何版本控制工具（git 等）
    files: list[str] = []
    for dirpath, dirs, fnames in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in EXCLUDE_DIRS]
        for fn in fnames:
            full = os.path.join(dirpath, fn)
            if _should_skip(full, fn):
                continue
            files.append(os.path.relpath(full, ROOT).replace("\\", "/"))

    # 补上未跟踪但重要的构建脚本
    for extra in ("_pack_dist.py", "_pack_patch.py", "_copy_payload.py",
                  "_export_onnx.py", "redact.spec", "build.bat"):
        if os.path.isfile(os.path.join(ROOT, extra)) and extra not in files:
            files.append(extra)

    if os.path.isfile(ZIP_PATH):
        os.remove(ZIP_PATH)
    with zipfile.ZipFile(ZIP_PATH, "w", zipfile.ZIP_DEFLATED) as z:
        for rel in sorted(set(files)):
            full = os.path.join(ROOT, rel)
            if os.path.isfile(full):
                z.write(full, os.path.join("desensitizer", rel))

    print(f"源码包：{ZIP_PATH}")
    print(f"文件数：{len(set(files))}")
    print(f"大小：{os.path.getsize(ZIP_PATH)/1024/1024:.2f} MB")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""走马楼 / Zoumalou —— Linux 分支打包脚本（源码 + 模型 + 依赖 + 启动脚本）。

语义（2026-12-18 用户令）
------------------------
Linux 分支不再打 PyInstaller exe，产物是「可直接运行的源码目录」，四件套：

    dist/走马楼_Linux_<版本>/
        main.py / redact/ / 运行必需根文件     源码（补丁只覆盖 redact/）
        assets/                                模型（NER int8 ONNX + 人脸检测）
        _deps/wheels/*.whl + requirements.txt  依赖（Linux wheel，离线安装）
        run.sh                                 启动脚本（首次离线建 venv）
        README.md / WHATSNEW.md / 快速使用.txt 文档

设计要点
--------
1. 完全离线：run.sh 用 ``pip install --no-index --find-links=_deps/wheels``
   从随包 wheel 建 .venv，运行时零联网。
2. venv 不随包搬运（含构建机绝对路径 + python 软链，换机即断链），
   改为 wheel + 首次启动离线重建，产物可跨机器移动。
3. 版本与 win 同步（2026-12-18 用户令）：Linux 产物版本号直接取主仓
   ``redact/__init__.py`` 的 ``__version__``（如 1.0.321-20261217），
   不再用独立 2.0.0 序列；双机共用一条版本线，产物同号。
4. 依赖取材：--fetch-deps 下载精确版本 wheel 到缓存；正式打包从缓存复制。

用法
----
    python3 build_linux.py --fetch-deps     # 下载 Linux wheel 到缓存（需联网，一次性）
    python3 build_linux.py                  # 完整打包（用缓存 wheel）
    python3 build_linux.py --skip-deps      # 跳过 wheel 复制（快速验证结构）
    python3 build_linux.py --version 2.1.0 --zip

约定：全 LF 行尾；全中文输出；不联网（除 --fetch-deps）。
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DIST = ROOT / "dist"
WHEEL_CACHE = DIST / "_env_lock" / "linux_wheels"
PRODUCT_PREFIX = "走马楼_Linux"
# 版本与 win 同步：从 redact/__init__.py 读取，不再独立 2.0.0 序列。
def _main_version() -> str:
    import re as _re
    init = Path(__file__).resolve().parent / "redact" / "__init__.py"
    m = _re.search(r'__version__\s*=\s*["\']([^"\']+)["\']', init.read_text(encoding="utf-8"))
    if not m:
        raise RuntimeError("无法从 redact/__init__.py 读取 __version__")
    return m.group(1)

# 源码：主入口 + 运行必需的根文件（不含开发/历史脚本）
SOURCE_FILES = (
    "main.py",
    "README.md",
    "WHATSNEW.md",
    "ARCHITECTURE.md",
    "DEVELOPING.md",
    "HISTORY.md",
    "LICENSE",
    "requirements.txt",
    "requirements-ai.txt",
    "ruff.toml",
    "更新说明.txt",
    "豁免词库.txt",
)
OPTIONAL_FILES = ("config.json",)
SOURCE_DIRS = ("redact",)
MODEL_DIRS = ("assets",)

# 精确锁定版本（本机 Python 3.13 已验证环境，pip freeze 导出）
# sdist 构建工具：jieba 仅发布 tar.gz，Python 3.13 venv 默认无 setuptools，
# 必须先离线装这两个，否则 jieba 安装失败。随 wheel 一起进缓存。
BUILD_TOOLS = ("setuptools==80.9.0", "wheel==0.45.1")

LOCKED_REQS = (
    "cffi==2.1.1",
    "charset-normalizer==3.5.3",
    "coloredlogs==15.0.1",
    "cryptography==51.0.1",
    "et-xmlfile==2.0.0",
    "flatbuffers==26.12.11",
    "humanfriendly==10.1",
    "jieba==0.42.1",
    "lxml==6.2.1",
    "mpmath==1.3.0",
    "numpy==2.5.4",
    "olefile==0.47",
    "onnxruntime==1.20.1",
    "opencv-python==5.1.0.95",
    "opencv-python-headless==5.0.0.93",
    "openpyxl==3.1.5",
    "packaging==26.4",
    "pillow==13.0.0",
    "protobuf==7.37.0",
    "pyclipper==1.4.0",
    "pycparser==3.12",
    "pypdf==6.21.4",
    "pypdfium2==5.15.2",
    "PySide6-Essentials==6.9.3",
    "PyYAML==6.0.5",
    "rapidocr-onnxruntime==1.2.3",
    "reportlab==5.1.3",
    "shapely==2.2.0",
    "shiboken6==6.9.3",
    "six==1.17.0",
    "sympy==1.14.0",
)


def _mb(n: int) -> str:
    return f"{n / 1024 / 1024:.1f} MB"


def _dir_size(path: Path) -> int:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def _write_text(path: Path, text: str) -> None:
    """统一 LF 写入（避免 Windows 构建时转 CRLF）。"""
    path.write_text(text, encoding="utf-8", newline="\n")


def next_version() -> str:
    """版本与 win 同步：直接取主仓 redact/__init__.py 的 __version__。

    2026-12-18 用户令：Linux 不再用独立 2.0.0 序列，与 win 共用一条版本线。
    """
    return _main_version()


def fetch_deps() -> int:
    """下载精确版本 Linux wheel 到缓存（需联网，仅构建期执行一次）。"""
    WHEEL_CACHE.mkdir(parents=True, exist_ok=True)
    py = sys.executable
    all_reqs = BUILD_TOOLS + LOCKED_REQS
    print(f"[下载] {len(all_reqs)} 个依赖（含 {len(BUILD_TOOLS)} 构建工具）-> {WHEEL_CACHE}")
    failed = []
    for req in all_reqs:
        whl_name = req.split("==")[0].replace("-", "_").lower()
        if any(p.name.lower().startswith(whl_name + "-") for p in WHEEL_CACHE.iterdir()):
            print(f"[已有] {req}")
            continue
        r = subprocess.run(
            [py, "-m", "pip", "download", "--no-deps", "--dest", str(WHEEL_CACHE), req],
            capture_output=True, text=True,
        )
        if r.returncode != 0:
            failed.append(req)
            print(f"[失败] {req}: {r.stderr.strip()[-200:]}")
        else:
            print(f"[OK] {req}")
    if failed:
        print(f"\n[结论] {len(failed)} 个依赖下载失败，缓存不完整：{', '.join(failed)}")
        return 1
    print("\n[完成] 依赖缓存就绪")
    return 0


def _write_quickstart(out: Path) -> None:
    txt = (
        "走马楼 Linux 版 · 快速使用\n"
        "============================\n\n"
        "1. 本机需 Python 3.13（其余依赖随包离线提供）。\n"
        "2. 运行 ./run.sh 启动图形界面；首次启动自动用随包 wheel 离线安装依赖，\n"
        "   全程不联网。\n"
        "3. 命令行示例：\n"
        "     ./run.sh redact -i /path/to/案卷\n"
        "     ./run.sh restore -i <脱敏稿> -m <映射表.map> -p <密码>\n"
        "     ./run.sh test                运行快层测试\n\n"
        "说明：\n"
        "- 业务源码在 redact/ 目录，更新时覆盖该目录即可（补丁只含源码）。\n"
        "- 模型在 assets/，依赖 wheel 在 _deps/wheels/，均不随补丁变动。\n"
        "- 完全离线：不上传任何案卷内容，运行时零联网。\n"
        "- 老式 .doc/.wps：Linux 无 WPS/Word，自动以纯 Python 重建为 .docx 后脱敏，\n"
        "  正文与内嵌图片（照片/扫描件）均处理；重建只保留文字与图片内容，\n"
        "  不保留原排版/表格样式。产物为 .docx。\n"
    )
    _write_text(out / "快速使用.txt", txt)


def main() -> int:
    ap = argparse.ArgumentParser(
        description="走马楼 Linux 版打包（源码+模型+依赖+启动脚本）"
    )
    ap.add_argument("--fetch-deps", action="store_true", help="下载 Linux wheel 到缓存（需联网）")
    ap.add_argument("--skip-deps", action="store_true", help="跳过 wheel 复制（快速验证结构）")
    ap.add_argument("--version", default=None, help="指定版本号（默认取主仓 __version__，与 win 同步）")
    ap.add_argument("--zip", action="store_true", help="额外生成 zip 分发包")
    args = ap.parse_args()

    if args.fetch_deps:
        return fetch_deps()

    version = args.version or next_version()
    product = DIST / f"{PRODUCT_PREFIX}_{version}"
    if product.exists():
        shutil.rmtree(product, ignore_errors=True)
    product.mkdir(parents=True)

    print(f"=== 走马楼 Linux 打包 v{version} ===")

    # 1) 源码
    copied = 0
    for name in SOURCE_FILES:
        src = ROOT / name
        if src.is_file():
            shutil.copy2(src, product / name)
            copied += 1
        else:
            print(f"[警告] 缺少源码文件：{name}")
    for name in OPTIONAL_FILES:
        src = ROOT / name
        if src.is_file():
            shutil.copy2(src, product / name)
    for name in SOURCE_DIRS:
        src = ROOT / name
        if src.is_dir():
            shutil.copytree(src, product / name)
        else:
            print(f"[错误] 缺少源码目录：{name}")
            return 1
    print(f"[源码] {copied} 根文件 + {len(SOURCE_DIRS)} 目录")

    # 2) 模型
    for name in MODEL_DIRS:
        src = ROOT / name
        if src.is_dir():
            shutil.copytree(src, product / name)
            print(f"[模型] {name}/ {_mb(_dir_size(src))}")
        else:
            print(f"[错误] 缺少模型目录：{name}")
            return 1

    # 3) 依赖（离线 wheel）
    deps = product / "_deps"
    deps.mkdir()
    _write_text(deps / "requirements.txt", "\n".join(LOCKED_REQS) + "\n")
    _write_text(deps / "build-tools.txt", "\n".join(BUILD_TOOLS) + "\n")
    if args.skip_deps:
        print("[依赖] --skip-deps 跳过（产物不可离线安装）")
    else:
        if not WHEEL_CACHE.is_dir() or not list(WHEEL_CACHE.glob("*.whl")):
            print(f"[错误] wheel 缓存为空：{WHEEL_CACHE}")
            print("       先运行：python3 build_linux.py --fetch-deps")
            return 1
        shutil.copytree(WHEEL_CACHE, deps / "wheels")
        print(f"[依赖] {len(list((deps / 'wheels').glob('*.whl')))} wheel / "
              f"{_mb(_dir_size(deps / 'wheels'))}")

    # 4) 启动脚本 + 版本标识 + 快速说明
    run_src = ROOT / "run.sh"
    if not run_src.is_file():
        print(f"[错误] 缺少启动脚本：{run_src}")
        return 1
    shutil.copy2(run_src, product / "run.sh")
    os.chmod(product / "run.sh", 0o755)
    version_meta = {
        "linux_version": version,
        "built": datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "python": "3.13",
        "deps": "offline-wheels",
        "win_base_version": "1.0.321-20261217 (仅参考，win 域)",
    }
    _write_text(
        product / "_linux_version.json",
        json.dumps(version_meta, ensure_ascii=False, indent=2) + "\n",
    )
    _write_quickstart(product)
    print(f"[启动] run.sh（可执行）+ 版本标识 + 快速说明")

    print(f"\n[完成] {product}")
    print(f"[体积] {_mb(_dir_size(product))}")

    if args.zip:
        zpath = DIST / f"{PRODUCT_PREFIX}_{version}.zip"
        if zpath.exists():
            zpath.unlink()
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
            for p in sorted(product.rglob("*")):
                if p.is_file():
                    z.write(p, p.relative_to(product))
        print(f"[zip] {zpath}（{_mb(zpath.stat().st_size)}）")

    return 0


if __name__ == "__main__":
    sys.exit(main())

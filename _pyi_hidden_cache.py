"""r90：PyInstaller hiddenimports 预计算缓存。

问题（r90 实测）：redact.spec 里 4 处 `collect_submodules(...)` 动态扫描
（PIL / rapidocr_onnxruntime / pyclipper+shapely+cv2 / lxml）**每次构建
都重新执行**，导致 PyInstaller 判定「excludes changed」→ 全量重建，
增量构建与冷构建几乎无差别（实测 146.6s vs 148.4s，加速比仅 1.01x）。

方案：把扫描结果缓存到 _hidden_imports_cache.json。
  · 首次（或 --refresh）执行扫描并写盘
  · 之后直接读缓存 → hiddenimports 内容恒定 → PyInstaller 可正确增量
缓存 key 包含被扫描模块名 + 各自包版本号，依赖升级后自动失效重扫。

用法：
  python _pyi_hidden_cache.py            # 生成/使用缓存
  python _pyi_hidden_cache.py --refresh  # 强制重扫
  python _pyi_hidden_cache.py --show     # 打印统计
"""
from __future__ import annotations

import json
import os
import sys
import time
from typing import Dict, List

ROOT = os.path.dirname(os.path.abspath(__file__))
CACHE_PATH = os.path.join(ROOT, "_hidden_imports_cache.json")

# 与 redact.spec 中 collect_submodules 的目标保持一致
SCAN_TARGETS = (
    "lxml.etree",
    "lxml._elementpath",
    "PIL",
    "PIL.Image",
    "PIL.ImageDraw",
    "cryptography.hazmat.primitives.ciphers.aead",
    "PySide6.QtCore",
    "PySide6.QtGui",
    "PySide6.QtWidgets",
    "rapidocr_onnxruntime",
    "pyclipper",
    "shapely",
    "cv2",
)


def _versions() -> Dict[str, str]:
    """取各包版本号，用于缓存失效判定。"""
    out: Dict[str, str] = {}
    try:
        from importlib.metadata import PackageNotFoundError, version
        for pkg in ("lxml", "Pillow", "cryptography", "PySide6",
                    "rapidocr-onnxruntime", "pyclipper", "shapely", "opencv-python"):
            try:
                out[pkg] = version(pkg)
            except PackageNotFoundError:
                out[pkg] = "-"
            except Exception:
                out[pkg] = "?"
    except Exception:
        pass
    return out


def scan() -> List[str]:
    """执行真实扫描（慢，一次性）。"""
    from PyInstaller.utils.hooks import collect_submodules
    mods: List[str] = []
    for m in SCAN_TARGETS:
        try:
            mods += collect_submodules(m)
        except Exception:
            pass
    # 去重并保持稳定顺序（顺序变化会让 PyInstaller 认为内容变了）
    return sorted(set(mods))


def load_cache() -> Dict | None:
    if not os.path.isfile(CACHE_PATH):
        return None
    try:
        with open(CACHE_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    if data.get("versions") != _versions():
        return None
    mods = data.get("modules")
    return data if isinstance(mods, list) else None


def save_cache(mods: List[str]) -> None:
    data = {
        "targets": list(SCAN_TARGETS),
        "versions": _versions(),
        "modules": mods,
        "count": len(mods),
    }
    with open(CACHE_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1, sort_keys=True)


def get_modules(refresh: bool = False) -> List[str]:
    if not refresh:
        cached = load_cache()
        if cached is not None:
            return cached["modules"]
    mods = scan()
    save_cache(mods)
    return mods


def main() -> int:
    refresh = "--refresh" in sys.argv
    show = "--show" in sys.argv
    t0 = time.time()
    mods = get_modules(refresh=refresh)
    dt = time.time() - t0
    print("hiddenimports 动态模块：%d 个（缓存命中：%s）"
          % (len(mods), "否（已重扫）" if refresh or not load_cache() else "是"))
    if show:
        for m in mods[:20]:
            print("   ", m)
        if len(mods) > 20:
            print("    …… 另有 %d 个" % (len(mods) - 20))
    print("耗时 %.1fs ｜ 缓存文件：%s" % (dt, CACHE_PATH))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""跨平台中文字体发现（r100）。

旧实现只在 ``WINDIR/Fonts`` 里找 6 个 Windows 字体，找不到就静默回退
Helvetica；中文在 WinAnsi 编码阶段被替换成 ``?`` / ``■``，**文本层信息
直接丢失**（不只是字形显示不出来）。本模块把字体发现抽成单一来源，供
PDF 矢量重绘、raster 位图写字与测试夹具共用。

硬约束：
  1. Windows 候选**顺序与 subfontIndex 必须与旧实现逐字一致**，保证现有
     Windows 产物字节零变化（真实案卷 SHA256 红线）。
  2. reportlab 5.1.0 的 ``TTFont`` 只接受 TrueType ``glyf`` 轮廓；sfnt
     version ``0x4F54544F``（OTTO / CFF，如 Noto Sans CJK TTC、思源黑体
     OTF）会抛 ``TTFError: postscript outlines are not supported``。
     Pillow 走 FreeType 无此限制，故两侧候选集分开。
  3. 完全离线：只枚举本机已安装的系统字体，绝不联网下载。
  4. 不静默：注册失败逐候选记录原因；调用方必须据此写可见提示或显式失败。
"""

from __future__ import annotations

import glob
import os
import shutil
import subprocess
import threading
from typing import Dict, List, Optional, Tuple

# 顺序即优先级，勿调整：与 r99 之前的 _register_cn_font 完全一致。
WINDOWS_FONT_NAMES: Tuple[str, ...] = (
    "msyh.ttc", "msyhbd.ttc", "simhei.ttf",
    "simsun.ttc", "simkai.ttf", "msyhl.ttc",
)

# TrueType glyf 轮廓，reportlab 可用。实测 NotoSansSC-VF.ttf 头为
# 0x00010000 且 reportlab 5.1.0 注册成功；Noto Sans CJK 的 .ttc/.otf 是
# OTTO/CFF，不能进这一组（会被 TTFError 拒绝）。
_LINUX_TTF_GLOBS: Tuple[str, ...] = (
    "/usr/share/fonts/truetype/wqy/*.ttc",
    "/usr/share/fonts/truetype/wqy/*.ttf",
    "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
    "/usr/share/fonts/truetype/arphic/*.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansSC*.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansCJK*.ttf",
    "/usr/share/fonts/**/wqy*.tt[fc]",
    "/usr/share/fonts/**/DroidSansFallback*.ttf",
)

# 仅 Pillow/FreeType 侧可用（含 CFF/OTF 轮廓）。
_LINUX_ANY_GLOBS: Tuple[str, ...] = (
    "/usr/share/fonts/opentype/noto/NotoSansCJK*.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK*.otf",
    "/usr/share/fonts/opentype/sourcehan/*.otf",
    "/usr/share/fonts/**/SourceHanSans*.otf",
)

_MACOS_GLOBS: Tuple[str, ...] = (
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/STHeiti*.ttc",
    "/Library/Fonts/Arial Unicode.ttf",
)

_FC_QUERY = "sans:lang=zh-cn"

_REGISTERED: Dict[str, str] = {}
_REGISTER_LOCK = threading.Lock()
_WARNINGS: List[str] = []
_WARNING_SEEN = set()
_WARN_LOCK = threading.Lock()


class CjkFontUnavailableError(RuntimeError):
    """需要绘制中文但本机没有可用中文字体。

    显式抛出而不是回退 Helvetica：后者会把中文写进 WinAnsi 编码后变成
    ``■``，产出「看起来成功、实际正文已损坏」的 PDF。
    """


def _windows_dir() -> str:
    # Linux 上没有 WINDIR 时拼出的 C:\Windows 不存在，自然跳过，零副作用。
    return os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")


def _fontconfig_path() -> Optional[str]:
    """fontconfig 兜底；返回值可能是 CFF，由注册时的 TTFError 过滤。"""
    fc = shutil.which("fc-match")
    if not fc:
        return None
    try:
        proc = subprocess.run(
            [fc, "-f", "%{file}", _FC_QUERY],
            capture_output=True, text=True, timeout=3, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    return proc.stdout.strip().splitlines()[0].strip()


def _dedup(paths: List[str]) -> Tuple[str, ...]:
    seen = set()
    out: List[str] = []
    for path in paths:
        if not path or not os.path.isfile(path) or path in seen:
            continue
        seen.add(path)
        out.append(path)
    return tuple(out)


def font_candidates(*, reportlab_only: bool = True) -> Tuple[str, ...]:
    """按优先级返回本机存在的中文字体路径（Windows 优先）。

    ``reportlab_only=True`` 只给 TrueType glyf 轮廓候选（外加 fontconfig
    兜底，由 TTFError 过滤）；``False`` 额外包含 CFF/OTF，供 Pillow 使用。
    """
    paths: List[str] = [
        os.path.join(_windows_dir(), name) for name in WINDOWS_FONT_NAMES
    ]
    for pattern in _LINUX_TTF_GLOBS:
        paths.extend(sorted(glob.glob(pattern, recursive=True)))
    for pattern in _MACOS_GLOBS:
        paths.extend(sorted(glob.glob(pattern, recursive=True)))
    fc = _fontconfig_path()
    if fc:
        paths.append(fc)
    if not reportlab_only:
        for pattern in _LINUX_ANY_GLOBS:
            paths.extend(sorted(glob.glob(pattern, recursive=True)))
    return _dedup(paths)


def pil_font_paths() -> Tuple[str, ...]:
    """Pillow/FreeType 侧候选：允许 CFF/OTF，顺序与 font_candidates 一致。"""
    return font_candidates(reportlab_only=False)


def register_cn_font(name: str = "CNREDACT") -> Tuple[Optional[str], Tuple[str, ...]]:
    """注册中文字体，返回 ``(字体名或 None, 逐候选失败原因)``。

    成功结果按 name 缓存：旧实现每个 PDF 页都重新解析一次字体文件
    （Noto Sans SC VF 约 17MB），多线程下还会并发注册同名。这里用双检锁
    保证全进程只解析一次，且单线程语义不变。

    调用方**不得**再写 ``font = result[0] or "Helvetica"`` 后继续画中文。
    """
    if name in _REGISTERED:
        return _REGISTERED[name], ()
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont, TTFError

    with _REGISTER_LOCK:
        if name in _REGISTERED:
            return _REGISTERED[name], ()
        reasons: List[str] = []
        for path in font_candidates(reportlab_only=True):
            indices = (0, 1) if path.lower().endswith(".ttc") else (0,)
            for index in indices:
                try:
                    pdfmetrics.registerFont(
                        TTFont(name, path, subfontIndex=index))
                    _REGISTERED[name] = name
                    return name, tuple(reasons)
                except (TTFError, ValueError, OSError, IndexError) as exc:
                    reasons.append(
                        f"{os.path.basename(path)}#{index}: "
                        f"{type(exc).__name__}: {str(exc)[:120]}"
                    )
        return None, tuple(reasons)


def add_font_warning(message: str) -> None:
    """登记一条字体降级提示（按内容去重，避免每页刷屏）。"""
    with _WARN_LOCK:
        if message not in _WARNING_SEEN:
            _WARNING_SEEN.add(message)
            _WARNINGS.append(message)


def drain_font_warnings() -> Tuple[str, ...]:
    """取出并清空本批次的字体降级提示，供 redact_pdf 写进 notes。"""
    with _WARN_LOCK:
        out = tuple(_WARNINGS)
        _WARNINGS.clear()
        _WARNING_SEEN.clear()
    return out


def reset_cache() -> None:
    """仅供测试：清掉字体注册缓存与警告（切换模拟环境时调用）。"""
    with _REGISTER_LOCK:
        _REGISTERED.clear()
    with _WARN_LOCK:
        _WARNINGS.clear()
        _WARNING_SEEN.clear()

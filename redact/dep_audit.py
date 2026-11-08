"""r128：随包 PDFium 安全基线运行时自检（纯只读、零联网、零新依赖）。

背景
----
r123 发现随包 ``pypdfium2 5.14.0`` 捆绑的 PDFium 命中 CVE-2026-110155
（AGG 光栅化器堆缓冲区溢出），而 pip-audit / OSV 因公告未与 PyPI 包绑定
至今仍报 clean；r126 确认上游修复版 5.15.1 已发布且升级不会改变产物字节。
本模块把「当前这台机器到底跑的是哪个 PDFium build」变成用户可见的事实，
避免后续轮次再靠人工翻上游议题判断。

硬口径
------
* 只读本地 ``pypdfium2_raw/version.json``，不联网、不下载、不写文件；
* 任何异常（缺包、缺文件、非法 JSON、字段类型错误）都回退 ``unknown``，
  绝不抛出、绝不阻断主链路；
* 只报告版本号与 build 号，绝不携带任何案卷原文；
* 不进 ``pipeline._dispatch`` 热路径，只在关于页展示时调用一次。

判定基线：AGG 修复首现于 pdfium-binaries chromium/8100（PDFium 157.0.8100.0，
2026-10-12），故 build >= 8100 视为已含该修复。这是针对 CVE-2026-110155
的单一基线，不代表对其它漏洞或恶意输入的免疫。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

CVE_ID = "CVE-2026-110155"
CVE_FIX_FIRST_BUILD = 8100
OFFLINE_UPGRADE_HINT = "pypdfium2 5.15.1 离线升级包"


@dataclass(frozen=True)
class PdfiumStatus:
    """随包 PDFium 的只读状态；``note`` 可直接展示给用户。"""

    available: bool
    build: Optional[int]
    version: str
    note: str

    @property
    def has_cve_fix(self) -> bool:
        return self.build is not None and self.build >= CVE_FIX_FIRST_BUILD


def status_from_version_json(path: Path) -> PdfiumStatus:
    """解析 ``version.json``；失败一律返回 unknown，不抛异常。

    ``path`` 显式暴露是为了让测试可以喂临时文件，不必动真实安装包。
    """
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("version.json 顶层不是对象")
        build = int(data["build"])
        major = int(data.get("major", 0))
        minor = int(data.get("minor", 0))
        patch = int(data.get("patch", 0))
        origin = str(data.get("origin") or "unknown")
        version = f"{major}.{minor}.{build}.{patch}"
    except (OSError, KeyError, TypeError, ValueError) as exc:
        return PdfiumStatus(
            False, None, "",
            f"随包 PDFium 版本不可读（{type(exc).__name__}），无法判断安全基线",
        )

    if build >= CVE_FIX_FIRST_BUILD:
        note = (f"随包 PDFium {version}（{origin}）已含 {CVE_ID} 修复"
                f"（基线 build ≥ {CVE_FIX_FIRST_BUILD}）")
    else:
        note = (f"⚠ 随包 PDFium {version} 早于 {CVE_FIX_FIRST_BUILD}，"
                f"未含 {CVE_ID} 修复；处理外部交换来的 PDF 前建议应用"
                f"{OFFLINE_UPGRADE_HINT}")
    return PdfiumStatus(True, build, version, note)


def read_pdfium_status(version_json: Optional[Path] = None) -> PdfiumStatus:
    """从已安装的 pypdfium2 推导 ``version.json`` 并返回状态。

    ``version_json`` 仅供测试注入；生产路径不传，永远只读本机安装目录。
    """
    if version_json is not None:
        return status_from_version_json(version_json)
    try:
        import pypdfium2
    except ImportError as exc:
        return PdfiumStatus(
            False, None, "",
            f"pypdfium2 未安装（{type(exc).__name__}），无法判断安全基线",
        )
    raw = (Path(pypdfium2.__file__).resolve().parent.parent
           / "pypdfium2_raw" / "version.json")
    return status_from_version_json(raw)

"""不动脱敏包。"""

from __future__ import annotations

import importlib.util
import sys

__version__ = "1.0.196-20261120"


def _preload_qt_before_onnxruntime() -> None:
    """Windows 上先加载 Qt6Core，规避与 onnxruntime 的 DLL 加载顺序冲突。

    PySide6 自带私有 MSVC/Qt 运行库；若 onnxruntime 先加载，进程里同名
    系统 DLL 会被占住，之后导入 ``PySide6.QtCore`` 会在扩展模块
    ``create_module`` 阶段触发 access violation（进程直接退出，Python 层
    try/except 捕获不到，faulthandler 只能看到栈帧）。
    实测：只有「Qt 先于 onnxruntime」有效；onnxruntime 已加载后再预加载
    Qt DLL、MSVC runtime 或调用 ``os.add_dll_directory`` 均无效。

    ``redact`` 是 CLI / GUI / Web / tests 全部入口的公共包初始化点，在这里
    固定顺序，保证「先跑 OCR、后开 GUI」的任意调用路径都不会崩。

    Notes:
        仅在 Windows 且 PySide6 已安装时生效。任何失败都静默跳过，不影响
        纯文本脱敏、无 GUI 的服务器部署与 PySide6 缺失的环境。
    """
    if sys.platform != "win32":
        return
    try:
        # find_spec 在父包不存在时抛 ModuleNotFoundError，故一并包进 try。
        if importlib.util.find_spec("PySide6.QtCore") is None:
            return
        import PySide6.QtCore  # noqa: F401  （只要加载 DLL，不需要 QApplication）
    except Exception:
        pass


_preload_qt_before_onnxruntime()

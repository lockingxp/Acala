"""
执法案卷脱敏工具 —— 程序入口。

不带参数运行 = 启动图形界面。
    python main.py
    python main.py gui
    python main.py redact -i "D:\\案卷\\张三案"
    python main.py restore -i "..." -m "脱敏映射表.map" -p 密码
    python main.py types

打包后的目录结构（支持「补丁更新」）：
    执法案卷脱敏工具.exe          <- 薄启动器（只做引导）
    app\\redact\\*.py              <- 业务源码（补丁直接覆盖这里）
    _internal\\                   <- 第三方依赖与模型（大文件，不随补丁变动）
    models\\                       <- NER 模型
"""

from __future__ import annotations

import os
import sys


def _app_dir() -> str:
    """安装目录中的 app/ 路径（打包后与 exe 同级）。"""
    if getattr(sys, "frozen", False):
        exe_dir = os.path.dirname(os.path.abspath(sys.executable))
        for cand in (os.path.join(exe_dir, "app"),
                     os.path.join(exe_dir, "_internal", "app")):
            if os.path.isdir(os.path.join(cand, "redact")):
                return cand
        return os.path.join(exe_dir, "app")
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "app")


class _AppPackageFinder:
    """让 app/ 目录里的 redact 源码优先于 exe 内嵌的 pyc 版本。

    PyInstaller 的 PYZ 导入器位于 sys.meta_path 前段，比基于路径的
    PathFinder 优先，因此仅把 app/ 放进 sys.path 并不足以让源码生效。
    这里注册一个自定义 finder（插到 meta_path 最前），专门接管 redact 包。
    """

    def __init__(self, app_dir: str):
        self.root = os.path.join(app_dir, "redact")

    def find_spec(self, fullname, path=None, target=None):
        if fullname != "redact" and not fullname.startswith("redact."):
            return None
        import importlib.util

        parts = fullname.split(".")[1:]
        base = os.path.join(self.root, *parts) if parts else self.root
        if os.path.isdir(base):
            init = os.path.join(base, "__init__.py")
            if os.path.isfile(init):
                return importlib.util.spec_from_file_location(
                    fullname, init, submodule_search_locations=[base]
                )
            return None
        f = base + ".py"
        if os.path.isfile(f):
            return importlib.util.spec_from_file_location(fullname, f)
        return None


def _bootstrap() -> None:
    """
    保证无论从哪运行，都能 import 到 redact 包。

    打包后的优先级：app/ 里的**源码版** redact 优先于 exe 内嵌的 pyc 版。
    这样更新补丁只需要覆盖 app/ 目录，无需重新打包几百 MB 的依赖与模型。
    """
    here = os.path.dirname(os.path.abspath(__file__))

    if not getattr(sys, "frozen", False):
        # 源码运行：项目根目录即可
        if here not in sys.path:
            sys.path.insert(0, here)
        return

    # 打包运行：app/ 优先，其次 exe 同级，最后 _internal
    for cand in (_app_dir(), here):
        if os.path.isdir(cand) and cand not in sys.path:
            sys.path.insert(0, cand)

    app = _app_dir()
    if os.path.isdir(os.path.join(app, "redact")):
        finder = _AppPackageFinder(app)
        sys.meta_path.insert(0, finder)
        # 同时确保路径顺序一致（便于其它模块用相对路径找资源）
        if app not in sys.path:
            sys.path.insert(0, app)


def _ensure_streams() -> None:
    """windowed 打包（console=False）下 sys.stdout/stderr 为 None。

    主 exe 双击走 GUI 不受影响；但若用户带参数调用主 exe 走 CLI 分支，
    print()/日志写到 None 会抛异常。这里把 None 流重定向到 devnull 兜底。
    CLI 版 exe（console=True）不受影响，仍保留真实控制台输出。
    """
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8", errors="replace")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8", errors="replace")


def main() -> int:
    _bootstrap()
    _ensure_streams()
    try:
        from redact.cli import main as cli_main
    except ImportError as exc:
        print(f"依赖缺失：{exc}", file=sys.stderr)
        print("请先执行 build.bat 安装依赖，或直接运行打包好的 exe。", file=sys.stderr)
        return 1
    return cli_main()


if __name__ == "__main__":
    raise SystemExit(main())

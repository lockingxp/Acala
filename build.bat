@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo ============================================================
echo  执法案卷脱敏工具 —— 打包脚本
echo  作用：把源码打成目录版（onedir），之后使用者无需安装 Python / pip
echo  说明：只有"打包者"这台机器需要装 Python，使用者不需要
echo ============================================================
echo.

where python >nul 2>nul
if errorlevel 1 (
    echo [错误] 未检测到 Python。请先安装 Python 3.10 及以上版本：
    echo        https://www.python.org/downloads/
    echo        安装时务必勾选 "Add Python to PATH"
    pause
    exit /b 1
)

echo [1/4] 升级 pip ...
python -m pip install --upgrade pip -i https://pypi.tuna.tsinghua.edu.cn/simple
echo.

echo [2/4] 安装核心依赖 ...
python -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
if errorlevel 1 (
    echo [错误] 核心依赖安装失败
    pause
    exit /b 1
)
echo.

echo [3/4] 安装可选 AI 组件（中文 NER + OCR）...
echo       失败也没关系，工具会自动降级为"仅规则识别 + 跳过扫描件"
python -m pip install -r requirements-ai.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
echo.

echo [4/4] 打包（首次较慢，请耐心等待）...
python -m pip install pyinstaller -i https://pypi.tuna.tsinghua.edu.cn/simple
python -m PyInstaller --noconfirm --clean redact.spec
if errorlevel 1 (
    echo [错误] 打包失败
    pause
    exit /b 1
)

echo.
echo ============================================================
echo  打包完成：dist\执法案卷脱敏工具\ 文件夹
echo  （里面是 执法案卷脱敏工具.exe 和全部依赖）
echo.
echo  使用方式：
echo    双击 脱敏工具_GUI.bat     -> 图形界面（可拖放）
echo    双击 脱敏工具_CLI.bat     -> 命令行（也可把文件夹拖到它上面）
echo.
echo  想做成可分发的压缩包，再运行一次：
echo    python _pack_dist.py
echo  -> 生成 dist\执法案卷脱敏工具_<版本号>.zip（按当前发布版本命名，非日期）
echo ============================================================
pause

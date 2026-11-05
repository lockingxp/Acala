@echo off
chcp 65001 >nul
set PYTHONUTF8=1
setlocal ENABLEDELAYEDEXPANSION
cd /d "%~dp0"

rem 可以把文件或文件夹直接拖到本 bat 上，作为第一个参数
set "TARGET=%~1"
if "!TARGET!"=="" (
    set /p TARGET=请输入要脱敏的文件或文件夹路径（也可直接拖到本 bat 上）：
)
set "TARGET=!TARGET:"=!"

if "!TARGET!"=="" (
    echo 未输入路径，已取消。
    pause
    exit /b 0
)

echo 正在脱敏：!TARGET!
echo ------------------------------------------------------------

rem r85：优先用 CLI 版 exe（执法案卷脱敏工具_CLI.exe）。
rem 主 exe 是无黑窗的 GUI 版（console=False），命令行输出会被静默丢弃，
rem 这里必须优先找 CLI 版，否则用户看不到任何进度与结果提示。
if exist "执法案卷脱敏工具_CLI.exe" (
    "执法案卷脱敏工具_CLI.exe" redact -i "!TARGET!"
) else if exist "dist\执法案卷脱敏工具\执法案卷脱敏工具_CLI.exe" (
    "dist\执法案卷脱敏工具\执法案卷脱敏工具_CLI.exe" redact -i "!TARGET!"
) else if exist "dist\执法案卷脱敏工具\执法案卷脱敏工具.exe" (
    "dist\执法案卷脱敏工具\执法案卷脱敏工具.exe" redact -i "!TARGET!"
) else if exist "dist\执法案卷脱敏工具.exe" (
    "dist\执法案卷脱敏工具.exe" redact -i "!TARGET!"
) else if exist "执法案卷脱敏工具.exe" (
    "执法案卷脱敏工具.exe" redact -i "!TARGET!"
) else (
    echo 未找到打包好的 exe，改用源码方式运行（需要本机装了 Python）
    python main.py redact -i "!TARGET!"
)

echo ------------------------------------------------------------
pause

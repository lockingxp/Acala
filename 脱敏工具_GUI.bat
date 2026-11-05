@echo off
chcp 65001 >nul
set PYTHONUTF8=1
cd /d "%~dp0"

if exist "dist\执法案卷脱敏工具\执法案卷脱敏工具.exe" (
    start "" "dist\执法案卷脱敏工具\执法案卷脱敏工具.exe" gui
) else if exist "dist\执法案卷脱敏工具.exe" (
    start "" "dist\执法案卷脱敏工具.exe" gui
) else if exist "执法案卷脱敏工具.exe" (
    start "" "执法案卷脱敏工具.exe" gui
) else (
    echo 未找到打包好的 exe，改用源码方式启动（需要本机装了 Python）
    echo 若不想装 Python，请先运行 build.bat 打包。
    echo.
    python main.py gui
    if errorlevel 1 pause
)

@echo off
chcp 65001 >nul
setlocal
REM ============================================================
REM  执法案卷脱敏工具 —— 补丁应用脚本
REM  用法：把本补丁包解压到安装目录（含 执法案卷脱敏工具.exe 的目录），
REM        然后双击本文件。或直接把本补丁包拖到该目录下再运行本文件。
REM ============================================================

set "PATCH_DIR=%~dp0"

REM 自动定位安装目录（exe 所在目录）
set "TARGET="
if exist "%PATCH_DIR%执法案卷脱敏工具.exe" (
    set "TARGET=%PATCH_DIR%"
) else (
    REM 往上找两级
    if exist "%PATCH_DIR%..\执法案卷脱敏工具.exe" (
        set "TARGET=%PATCH_DIR%..\"
    ) else (
        if exist "%PATCH_DIR%..\..\执法案卷脱敏工具.exe" (
            set "TARGET=%PATCH_DIR%..\..\"
        )
    )
)

if "%TARGET%"=="" (
    echo [错误] 附近找不到「执法案卷脱敏工具.exe」。
    echo.
    echo 请把补丁包里的 app 文件夹和本文件一起复制到安装目录，
    echo 即：包含「执法案卷脱敏工具.exe」的那个文件夹，然后再运行本文件。
    echo.
    pause
    exit /b 1
)

echo 安装目录：%TARGET%
echo 正在应用补丁…
if exist "%PATCH_DIR%app" (
    xcopy /E /I /Y /Q "%PATCH_DIR%app" "%TARGET%app" >nul
    if errorlevel 1 (
        echo [错误] 覆盖失败，请确认目录权限。
        pause
        exit /b 1
    )
)

echo.
echo [完成] 补丁已应用，直接运行「执法案卷脱敏工具.exe」即可。
echo.
pause

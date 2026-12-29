@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo [amdesktoplyrics] 正在检查 Python 环境...
set "PY_CMD="
where py >nul 2>nul
if %errorlevel%==0 (
    py -3.13 --version >nul 2>nul && set "PY_CMD=py -3.13"
    if not defined PY_CMD py -3.12 --version >nul 2>nul && set "PY_CMD=py -3.12"
    if not defined PY_CMD py -3.11 --version >nul 2>nul && set "PY_CMD=py -3.11"
)
if not defined PY_CMD (
    where python >nul 2>nul && set "PY_CMD=python"
)
if not defined PY_CMD (
    echo [错误] 未检测到 Python。请先安装 Python 3.11 - 3.13（推荐 3.13）。
    pause
    exit /b 1
)

echo [amdesktoplyrics] 使用解释器: %PY_CMD%
if not exist ".venv\Scripts\python.exe" (
    echo [amdesktoplyrics] 正在创建虚拟环境 .venv ...
    %PY_CMD% -m venv .venv
    if errorlevel 1 (
        echo [错误] 创建虚拟环境失败。
        pause
        exit /b 1
    )
)

echo [amdesktoplyrics] 正在安装依赖...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
    echo [错误] 依赖安装失败，请检查网络连接。
    pause
    exit /b 1
)

echo.
echo [完成] 安装成功！
echo   - 双击 start.bat 可直接启动桌面歌词
echo   - 双击 enable_autostart.bat 可开启“随 Apple Music 自动启停”
echo.
pause

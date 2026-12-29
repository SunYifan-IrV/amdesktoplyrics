@echo off
chcp 65001 >nul
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" "setup_autostart.py" uninstall
) else (
    where py >nul 2>nul
    if %errorlevel%==0 (
        py -3.13 "setup_autostart.py" uninstall
    ) else (
        python "setup_autostart.py" uninstall
    )
)
echo.
pause

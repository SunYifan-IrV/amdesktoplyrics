@echo off
cd /d "%~dp0"

if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" "main.py"
    exit /b 0
)

where py >nul 2>nul
if %errorlevel%==0 (
    py -3.13 --version >nul 2>nul && (
        start "" pyw -3.13 "main.py"
        exit /b 0
    )
)

start "" pythonw "main.py"

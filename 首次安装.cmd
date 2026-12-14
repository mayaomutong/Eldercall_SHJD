@echo off
cd /d "%~dp0" || exit /b 1
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\install.ps1" -Server
if errorlevel 1 (
    echo Installation did not finish. Review the error above and run this file again.
    pause
    exit /b 1
)
start "" ".venv\Scripts\pythonw.exe" "run_butler.py" operations

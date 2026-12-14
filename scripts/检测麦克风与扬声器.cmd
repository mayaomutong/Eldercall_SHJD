@echo off
cd /d "%~dp0.." || exit /b 1
if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" "scripts\check_audio.py"
) else (
    echo Please run scripts\install.ps1 first.
    pause
)

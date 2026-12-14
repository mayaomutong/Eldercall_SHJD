@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" "run_butler.py" desktop
) else if exist "dist\v0.1.5\CommunityButler\CommunityButler.exe" (
    start "" "dist\v0.1.4\CommunityButler\CommunityButler.exe" desktop
) else if exist "dist\CommunityButler\CommunityButler.exe" (
    start "" "dist\CommunityButler\CommunityButler.exe" desktop
) else (
    echo Please run scripts\install.ps1 first.
    pause
)

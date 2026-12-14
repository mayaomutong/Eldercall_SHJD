$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $projectRoot
$env:PYTHONUTF8 = '1'
$env:PYINSTALLER_CONFIG_DIR = Join-Path $projectRoot '.cache\pyinstaller'
& '.venv\Scripts\python.exe' -m PyInstaller --noconfirm packaging\CommunityButler.spec
if ($LASTEXITCODE -ne 0) { throw 'Build failed.' }
& '.venv\Scripts\python.exe' scripts\check_bundle.py
if ($LASTEXITCODE -ne 0) { throw 'Native dependency check failed.' }
& '.venv\Scripts\python.exe' scripts\export_licenses.py
if ($LASTEXITCODE -ne 0) { throw 'License collection failed.' }
& '.venv\Scripts\python.exe' scripts\smoke_native.py
if ($LASTEXITCODE -ne 0) { throw 'Native window startup check failed.' }
Write-Host 'Built dist\CommunityButler\CommunityButler.exe. Copy the entire directory to deploy.'

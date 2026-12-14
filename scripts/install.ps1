param([switch]$Server, [switch]$WithLanguageModel)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $projectRoot
$env:PYTHONUTF8 = '1'
$env:UV_CACHE_DIR = Join-Path $projectRoot '.cache\uv'
$venvPython = Join-Path $projectRoot '.venv\Scripts\python.exe'
$supportedPython = 'import sys; sys.exit(not ((3, 12) <= sys.version_info[:2] < (3, 14)))'
if (-not (Test-Path -LiteralPath $venvPython)) {
    if (Get-Command uv -ErrorAction SilentlyContinue) {
        uv venv --python 3.13 .venv
    } elseif (Get-Command py -ErrorAction SilentlyContinue) {
        py -3.13 -c $supportedPython 2>$null
        if ($LASTEXITCODE -eq 0) {
            py -3.13 -m venv .venv
        } else {
            py -3.12 -m venv .venv
        }
    } else {
        python -c $supportedPython
        if ($LASTEXITCODE -ne 0) { throw 'Install Python 3.12, Python 3.13, or uv, then rerun this script.' }
        python -m venv .venv
    }
    if ($LASTEXITCODE -ne 0) { throw 'Could not create the virtual environment. Check Python 3.12 or 3.13 and network access.' }
}
& $venvPython -c $supportedPython
if ($LASTEXITCODE -ne 0) { throw 'The existing .venv needs Python 3.12 or 3.13. Rename it and rerun this script.' }
if (Get-Command uv -ErrorAction SilentlyContinue) {
    uv pip install --python $venvPython -r requirements.lock
} else {
    & $venvPython -m pip install -r requirements.lock
}
if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed.' }
if ($Server) {
    $modelRoot = & $venvPython -c "from community_butler.config import settings; print(settings()['models_dir'])"
    if ($LASTEXITCODE -ne 0) { throw 'Could not read the configured speech model directory.' }
    & $venvPython scripts\download_models.py --destination $modelRoot
    if ($LASTEXITCODE -ne 0) { throw 'Speech model installation failed.' }
    if ($WithLanguageModel) {
        & $venvPython scripts\download_llm.py --destination (Join-Path $modelRoot 'llm')
        if ($LASTEXITCODE -ne 0) { throw 'Language model installation failed.' }
    }
}
Write-Host 'Installation complete. Run the launcher in the project root.'

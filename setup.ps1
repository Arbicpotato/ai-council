param([string]$PythonPath)
$ErrorActionPreference = 'Stop'
$local = Join-Path $env:LOCALAPPDATA 'AI-Council'
$venv = Join-Path $local 'venv'
$python = Join-Path $venv 'Scripts\python.exe'
Write-Host 'AI Council | Local setup (no model calls)' -ForegroundColor Cyan
Write-Host "Python environment and private data: $local"
if (!(Test-Path -LiteralPath $python)) {
    if (!$PythonPath -and (Get-Command uv -ErrorAction SilentlyContinue)) {
        $PythonPath = & uv python find --offline --system 3.12 2>$null
    }
    if (!$PythonPath -and (Get-Command py -ErrorAction SilentlyContinue)) {
        $PythonPath = & py -3.12 -c 'import sys; print(sys.executable)'
    }
    if (!$PythonPath -and (Get-Command python -ErrorAction SilentlyContinue)) {
        $PythonPath = (Get-Command python).Source
    }
    if (!$PythonPath) { $PythonPath = Read-Host 'Full path to Python 3.12 python.exe' }
    if (!$PythonPath -or !(Test-Path -LiteralPath $PythonPath)) { throw 'Install Python 3.12 and rerun setup.ps1 -PythonPath <path>.' }
    & $PythonPath -c 'import sys; sys.exit(sys.version_info[:2] != (3, 12))'
    if ($LASTEXITCODE) { throw 'Python 3.12 required. Run setup.ps1 -PythonPath <path to python.exe>.' }
    & $PythonPath -m venv $venv
    if ($LASTEXITCODE) { throw 'Could not create the local Python environment.' }
}
Write-Host 'Checking dependencies using your configured pip index...'
& $python -m pip --disable-pip-version-check --no-input install -q -r (Join-Path $PSScriptRoot 'requirements.txt')
if ($LASTEXITCODE) { throw 'Check your approved pip index, package access and network, then retry setup.' }
& $python -m pip check
if ($LASTEXITCODE) { throw 'Resolve dependency conflicts before continuing.' }
& $python -B (Join-Path $PSScriptRoot 'configure.py')
if ($LASTEXITCODE) { throw 'Setup incomplete. Run .\setup.ps1 again before starting a review.' }

param([string]$PythonPath)
$ErrorActionPreference = 'Stop'
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$local = if ($env:AI_COUNCIL_HOME) { $env:AI_COUNCIL_HOME } else { Join-Path $env:LOCALAPPDATA 'AI-Council' }
$repoVenvPython = Join-Path $repoRoot '.venv\Scripts\python.exe'
$venv = Join-Path $local 'venv'
$python = if (Test-Path -LiteralPath $repoVenvPython) { $repoVenvPython } else { Join-Path $venv 'Scripts\python.exe' }

Write-Host 'AI Council | Local setup (no model calls)' -ForegroundColor Cyan
Write-Host "Workspace and private data: $local"

if (!(Test-Path -LiteralPath $python)) {
    $prevErrorAction = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        if (!$PythonPath -and (Get-Command uv -ErrorAction SilentlyContinue)) {
            $PythonPath = (& uv python find --offline --system 3.12 2>$null | Select-Object -First 1)
            if ($LASTEXITCODE -ne 0 -or !$PythonPath) { $PythonPath = $null }
        }
        if (!$PythonPath -and (Get-Command py -ErrorAction SilentlyContinue)) {
            $PythonPath = (& py -3.12 -c 'import sys; print(sys.executable)' 2>$null | Select-Object -First 1)
            if ($LASTEXITCODE -ne 0 -or !$PythonPath) { $PythonPath = $null }
        }
        if (!$PythonPath -and (Get-Command python -ErrorAction SilentlyContinue)) {
            $PythonPath = (Get-Command python).Source
        }
    } finally {
        $ErrorActionPreference = $prevErrorAction
    }
    if (!$PythonPath) { $PythonPath = Read-Host 'Full path to Python 3.12+ python.exe' }
    if (!$PythonPath -or !(Test-Path -LiteralPath $PythonPath)) { throw 'Install Python 3.12+ and rerun launchers\setup.ps1 -PythonPath <path>.' }
    & $PythonPath -c 'import sys; sys.exit(sys.version_info < (3, 12))'
    if ($LASTEXITCODE) { throw 'Python 3.12+ required. Run launchers\setup.ps1 -PythonPath <path to python.exe>.' }
    & $PythonPath -m venv $venv
    if ($LASTEXITCODE) { throw 'Could not create the local Python environment.' }
    $python = Join-Path $venv 'Scripts\python.exe'
}

Write-Host 'Installing ai-council-cli[amp] using your configured pip index...'
Push-Location $repoRoot
try {
    & $python -m pip --disable-pip-version-check --no-input install -q -e ".[amp]"
    if ($LASTEXITCODE) { throw 'Check your approved pip index, package access and network, then retry setup.' }
} finally {
    Pop-Location
}

& $python -m pip check
if ($LASTEXITCODE) { throw 'Resolve dependency conflicts before continuing.' }

$currentOrigin = (& $python -B -c "from ai_council.workspace import current_origin; print(current_origin())").Trim()
$originPrompt = if ($currentOrigin) {
    "Amp workspace origin URL [$currentOrigin] (Enter to keep, or 'none' for standard API mode)"
} else {
    "Amp workspace origin URL (e.g. https://<workspace>.ampcode.app, or Enter for standard API mode)"
}
$originInput = (Read-Host $originPrompt).Trim()
if ($originInput -eq 'none') {
    $originFile = Join-Path $local 'workspace.txt'
    if (Test-Path -LiteralPath $originFile) { Remove-Item -LiteralPath $originFile -Force }
    & $python -B -m ai_council.cli setup --show
} elseif ($originInput) {
    & $python -B -m ai_council.cli setup --origin $originInput
    if ($LASTEXITCODE) { throw 'Invalid Amp workspace origin. Run launchers\setup.ps1 again.' }
    $checkModels = Read-Host 'Check available Amp models without inference? [y/N]'
    if ($checkModels -in 'y','yes') {
        & $python -B -m ai_council.cli setup --list-models
        if ($LASTEXITCODE) { throw 'Could not list Amp models. Verify amp login and retry setup.' }
    }
} else {
    & $python -B -m ai_council.cli setup --show
    if ($LASTEXITCODE) { throw 'Setup incomplete. Run launchers\setup.ps1 again before starting a review.' }
}

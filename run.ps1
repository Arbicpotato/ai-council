param(
    [string]$Repo,
    [string]$RunDirectory,
    [string]$Prompt,
    [string]$PromptFile,
    [string]$Config,
    [string[]]$Model,
    [Alias('Context')][string[]]$ContextFiles,
    [switch]$PrepareOnly,
    [switch]$Resume,
    [switch]$SkipIntake,
    [switch]$AcceptRecommendations,
    [ValidateSet('auto', 'low', 'medium', 'high')][string]$Reasoning,
    [string]$FollowUp,
    [switch]$View,
    [ValidateRange(1, 3)][int]$MaxIterations
)
$ErrorActionPreference = 'Stop'
$local = Join-Path $env:LOCALAPPDATA 'AI-Council'
$python = Join-Path $local 'venv\Scripts\python.exe'
function Get-CouncilOrigin {
    if (Test-Path -LiteralPath $python) {
        & $python -B (Join-Path $PSScriptRoot 'workspace.py')
        if ($LASTEXITCODE) { throw 'Cannot read workspace settings. Run setup.ps1.' }
    }
}
$origin = Get-CouncilOrigin
if (!$origin -or !(Test-Path -LiteralPath (Join-Path $local "$($origin.Substring(8))\models.json"))) {
    & (Join-Path $PSScriptRoot 'setup.ps1')
    $origin = Get-CouncilOrigin
    if (!$origin) { throw 'Select a workspace with setup.ps1.' }
}
$folder = Join-Path $local $origin.Substring(8)
Write-Host "AI Council | $origin" -ForegroundColor Cyan
if ($Resume -and !$RunDirectory) { throw 'Specify -RunDirectory with -Resume.' }
if (!$Resume -and !$Config -and !$PromptFile -and !$Prompt) {
    if ($FollowUp) { throw 'Use -Resume -RunDirectory <path> with -FollowUp.' }
    Write-Host 'Use only approved content. Do not enter personal data, secrets or credentials.'
    $Prompt = Read-Host 'What should the council review? (Enter for the documentation example)'
    if (!$Prompt) { $Prompt = (Get-Content -Raw -LiteralPath (Join-Path $PSScriptRoot 'council.example.json') | ConvertFrom-Json).prompt }
    $PSBoundParameters['Prompt'] = $Prompt
    if (!$PrepareOnly) {
        $choice = Read-Host "Send this task to $origin and use model credits? [y/N, Enter prepares only]"
        if ($choice -in 'y','yes') { $View = $true } else { $PrepareOnly = $true }
    }
}
if (!$Resume -and !$Config) {
    $Config = Join-Path $folder 'models.json'
    $PSBoundParameters['Config'] = $Config
}
if (!$PrepareOnly) {
    & $python -B (Join-Path $PSScriptRoot 'configure.py') --check
    if ($LASTEXITCODE) { throw 'Check your Amp CLI installation and workspace setup.' }
}
if (-not $RunDirectory) {
    $RunDirectory = Join-Path $folder ('runs\' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff'))
}
$arguments = @('-B', (Join-Path $PSScriptRoot 'council.py'), '--run-dir', $RunDirectory)
foreach ($entry in @(
    @('Repo', '--repo'), @('Prompt', '--prompt'), @('PromptFile', '--prompt-file'), @('Config', '--config'),
    @('Reasoning', '--reasoning'), @('FollowUp', '--follow-up'), @('MaxIterations', '--max-iterations')
)) {
    if ($PSBoundParameters.ContainsKey($entry[0])) {
        $arguments += @($entry[1], (Get-Variable -Name $entry[0] -ValueOnly))
    }
}
foreach ($selection in $Model) { $arguments += @('--model', $selection) }
foreach ($selection in $ContextFiles) { $arguments += @('--context', $selection) }
if ($Resume) { $arguments += '--resume' }
if ($PrepareOnly) { $arguments += '--prepare-only' }
if ($SkipIntake) { $arguments += '--skip-intake' }
if ($AcceptRecommendations) { $arguments += '--accept-recommendations' }
if ($View) { $arguments += '--view' }
# Windows PowerShell 5 strips embedded quotes in native array arguments. Quote
# each argument using Windows argv rules instead of altering the user's prompt.
$quoted = foreach ($argument in $arguments) {
    $escaped = [regex]::Replace([string]$argument, '(\\*)"', '$1$1\"')
    '"' + [regex]::Replace($escaped, '(\\+)$', '$1$1') + '"'
}
$start = New-Object System.Diagnostics.ProcessStartInfo
$start.FileName = $python
$start.WorkingDirectory = $PWD.ProviderPath
$start.UseShellExecute = $false
$start.Arguments = $quoted -join ' '
$process = [System.Diagnostics.Process]::Start($start)
try {
    $process.WaitForExit()
    $exitCode = $process.ExitCode
} finally {
    $process.Dispose()
}
if ($exitCode -ne 0) {
    throw "Council did not complete (exit $exitCode). Inspect the saved state; do not retry unknown operations."
}

param(
    [string]$Repo,
    [string]$RunDirectory,
    [string]$Prompt,
    [string]$PromptFile,
    [string]$Config,
    [string[]]$Model,
    [Alias('Context')][string[]]$ContextFiles,
    [ValidateSet('api', 'amp')][string]$Transport,
    [string]$BaseUrl,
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
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$local = if ($env:AI_COUNCIL_HOME) { $env:AI_COUNCIL_HOME } else { Join-Path $env:LOCALAPPDATA 'AI-Council' }
$repoVenvPython = Join-Path $repoRoot '.venv\Scripts\python.exe'
$venvPython = Join-Path $local 'venv\Scripts\python.exe'
$python = if (Test-Path -LiteralPath $repoVenvPython) { $repoVenvPython } else { $venvPython }

if (!(Test-Path -LiteralPath $python)) {
    & (Join-Path $PSScriptRoot 'setup.ps1')
    $python = if (Test-Path -LiteralPath $repoVenvPython) { $repoVenvPython } else { $venvPython }
    if (!(Test-Path -LiteralPath $python)) { throw 'Python environment missing. Run launchers\setup.ps1.' }
}

$origin = (& $python -B -c "from ai_council.workspace import current_origin; print(current_origin())").Trim()
$headerLabel = if ($origin) { $origin } else { 'api' }
Write-Host "AI Council | $headerLabel" -ForegroundColor Cyan

if ($Resume -and !$RunDirectory) { throw 'Specify -RunDirectory with -Resume.' }
if (!$Resume -and !$Config -and !$PromptFile -and !$Prompt) {
    if ($FollowUp) { throw 'Use -Resume -RunDirectory <path> with -FollowUp.' }
    Write-Host 'Use only approved content. Do not enter personal data, secrets or credentials.'
    $Prompt = Read-Host 'What should the council review? (Enter for the example task)'
    if (!$Prompt) {
        $examplePath = Join-Path $repoRoot 'examples\council.example.json'
        $Prompt = (Get-Content -Raw -LiteralPath $examplePath | ConvertFrom-Json).prompt
    }
    $PSBoundParameters['Prompt'] = $Prompt
    if (!$PrepareOnly) {
        $choice = Read-Host "Send this task to $headerLabel and use model credits? [y/N, Enter prepares only]"
        if ($choice -in 'y','yes') { $View = $true } else { $PrepareOnly = $true }
    }
}

if (!$Resume -and !$Config -and !$Transport -and !$BaseUrl -and $origin) {
    $Transport = 'amp'
    $PSBoundParameters['Transport'] = $Transport
}

$arguments = @('-B', '-m', 'ai_council.cli')
foreach ($entry in @(
    @('Repo', '--repo'), @('RunDirectory', '--run-dir'), @('Prompt', '--prompt'),
    @('PromptFile', '--prompt-file'), @('Config', '--config'), @('Reasoning', '--reasoning'),
    @('FollowUp', '--follow-up'), @('MaxIterations', '--max-iterations'),
    @('Transport', '--transport'), @('BaseUrl', '--base-url')
)) {
    if ($PSBoundParameters.ContainsKey($entry[0])) {
        $arguments += @($entry[1], $PSBoundParameters[$entry[0]])
    }
}
foreach ($selection in $Model) { $arguments += @('--model', $selection) }
foreach ($selection in $ContextFiles) { $arguments += @('--context', $selection) }
if ($Resume) { $arguments += '--resume' }
if ($PrepareOnly) { $arguments += '--prepare-only' }
if ($SkipIntake) { $arguments += '--skip-intake' }
if ($AcceptRecommendations) { $arguments += '--yes' }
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

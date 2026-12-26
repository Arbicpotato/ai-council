# Windows & Enterprise Setup Guide

AI Council runs cross-platform via `ai-council` on Linux, macOS, and Windows. For corporate Windows environments using PowerShell, an approved internal pip index, or an enterprise Amp workspace, the `launchers/` directory provides guided wrapper scripts.

## Prerequisites

- **Windows PowerShell 5.1** or **PowerShell 7+**
- **Python 3.12+** (discovered automatically via `uv`, the Windows `py` launcher, `python` on `PATH`, or `-PythonPath`)
- Access to your configured/approved pip package index (for example via `PIP_INDEX_URL`, `PIP_TRUSTED_HOST`, or `SSL_CERT_FILE`)
- **Optional (for Amp workspaces):** [Amp CLI](https://ampcode.com/manual) on `PATH` and an active `amp login` session

---

## Guided Quickstart (`launchers/`)

Double-click **`launchers/Start AI Council.cmd`** or run PowerShell from the repository root:

```powershell
.\launchers\setup.ps1
.\launchers\run.ps1
```

### What `setup.ps1` does

1. Locates Python 3.12+ (or uses `-PythonPath 'C:\path\to\python.exe'`) and creates an isolated virtual environment at `%LOCALAPPDATA%\AI-Council\venv` (or `$env:AI_COUNCIL_HOME\venv` if `AI_COUNCIL_HOME` is set; if a repo-local `.venv\Scripts\python.exe` already exists, it reuses it).
2. Installs the package with the optional Amp extra from your configured pip index:
   ```powershell
   pip install -e ".[amp]"
   ```
3. Runs `pip check` to confirm clean dependencies.
4. Prompts for your approved Amp workspace origin URL (e.g. `https://<workspace>.ampcode.app` or `https://ampcode.com`), or lets you press **Enter** to use standard HTTP API transport (`api`).
5. Saves `workspace.txt` under `%LOCALAPPDATA%\AI-Council` via `python -m ai_council.cli setup --origin ...` and optionally verifies model access with `python -m ai_council.cli setup --list-models` (without running inference).

> **Note:** `setup.ps1` and `run.ps1` never modify your system PowerShell execution policy and never run `amp login` or store credentials.

---

## Custom Pip Index & Corporate TLS

If your environment requires an internal PyPI mirror or custom root CA bundle, set standard pip/TLS environment variables before running `.\launchers\setup.ps1`:

```powershell
$env:PIP_INDEX_URL = 'https://artifacts.internal.example/repository/pypi-group/simple'
$env:SSL_CERT_FILE = 'C:\certs\corp-root-ca.pem'
.\launchers\setup.ps1
```

For `AmpTransport` (`amp`), `src/ai_council/transports/amp.py` forwards only an explicit OS and corporate TLS/proxy allowlist (`SSL_CERT_FILE`, `SSL_CERT_DIR`, `NODE_EXTRA_CA_CERTS`, `HTTPS_PROXY`, `HTTP_PROXY`, `NO_PROXY`) to child processes while stripping provider API keys and debug variables.

---

## Local Data, Workspaces & Synced Folders

By default on Windows, user data and run directories live under `%LOCALAPPDATA%\AI-Council` (outside the repository folder):

| Path | Contents |
|---|---|
| `%LOCALAPPDATA%\AI-Council\venv\` | Isolated Python virtual environment |
| `%LOCALAPPDATA%\AI-Council\workspace.txt` | Selected Amp workspace origin (when using `amp`) |
| `%LOCALAPPDATA%\AI-Council\<workspace>\runs\` | Saved runs, `report.html`, `report.md`, `index.html`, `decisions.md` |
| `%LOCALAPPDATA%\AI-Council\offline\runs\` | Saved runs when using standard `api` transport |

Override this location at any time with `AI_COUNCIL_HOME`:

```powershell
$env:AI_COUNCIL_HOME = 'C:\local\ai-council-data'
```

### Important: OneDrive, Junctions & Symlinks

Keep private `--repo` inputs and `--run-dir` destinations in an **unsynced local directory** (such as `C:\local\...` or `%LOCALAPPDATA%\...`). AI Council's path safety checks reject symbolic links, NTFS junctions, and Windows reparse points (which many cloud-synced folders use) to prevent directory traversal or symlink escapes.

---

## PowerShell Examples (`launchers/run.ps1`)

### Offline Source Snapshot Preview (`-PrepareOnly`)

```powershell
$run = Join-Path $env:LOCALAPPDATA 'AI-Council\preview-01'
.\launchers\run.ps1 `
    -Prompt 'Review this API handler and cite the relevant lines.' `
    -Repo 'C:\local\my-service' `
    -ContextFiles 'src/api.py', 'docs/api.md' `
    -PrepareOnly `
    -RunDirectory $run
```

### Live Run, Resume & Follow-Up

```powershell
# Run using standard API transport (e.g. OPENAI_API_KEY / ANTHROPIC_API_KEY set)
.\launchers\run.ps1 -Transport api -Prompt 'Compare Redis vs Postgres for job queues.' -View

# Resume an existing run or ask a follow-up question
.\launchers\run.ps1 -Resume -RunDirectory $run -View
.\launchers\run.ps1 -Resume -RunDirectory $run -FollowUp 'What should we benchmark first?'
```

### Custom Config with Role Model Overrides

```powershell
Copy-Item .\examples\council.example.json "$env:LOCALAPPDATA\AI-Council\task.local.json"
.\launchers\run.ps1 `
    -Config "$env:LOCALAPPDATA\AI-Council\task.local.json" `
    -Model 'critic=anthropic/claude-opus-4-6' `
    -PrepareOnly
```

### Rebuild the Decision Log

```powershell
& "$env:LOCALAPPDATA\AI-Council\venv\Scripts\python.exe" -m ai_council.cli view --open
```

---

## Recovery & Troubleshooting

- **Interrupted or timed-out call:** Inspect `state.json` and per-call `<op>.json` files in `--run-dir` before taking action. Operations marked `status: "unknown"` will not be retried automatically on `--resume` to avoid duplicate charges or inconsistent thread state.
- **Amp workspace mismatch:** A run started under one Amp origin cannot resume under another. Rerun `.\launchers\setup.ps1` with the original workspace URL.
- **Missing Amp CLI:** Check `Get-Command amp` and `amp login`, or pass `-Transport api` to run directly against standard provider APIs.

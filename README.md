# AI Council

Ask one engineering question and get three independent reviews, a recommendation and a record of where the reviewers disagreed. AI Council works well for comparing designs, reviewing selected code or drafting a plan. It does not edit your project, browse for evidence or run the proposed solution.

**Start here:** double-click **Start AI Council.cmd** on Windows. The overview below shows how a question becomes a report.

## Review at a glance

```mermaid
---
config:
  theme: base
  themeVariables:
    fontFamily: Segoe UI, Arial, sans-serif
    fontSize: 18px
    primaryTextColor: '#172b4d'
    lineColor: '#64748b'
    clusterBkg: '#f8fafc'
    clusterBorder: '#94a3b8'
  flowchart:
    curve: linear
    padding: 18
    nodeSpacing: 24
    rankSpacing: 34
    wrappingWidth: 280
---
flowchart TB
    question["Your question<br/>+ selected files (optional)"]:::local
    prepare["Prepare inputs<br/>Local Python + LangGraph"]:::local

    subgraph remote["AMP WORKSPACE · REMOTE AI"]
        direction TB
        analyst["Analyst<br/>Explore options"]:::reviewer
        critic["Critic<br/>Challenge assumptions"]:::reviewer
        practical["Practical<br/>Check feasibility"]:::reviewer
        coordinator["Coordinator<br/>Combine all three reviews"]:::coordinator
        analyst --> coordinator
        critic --> coordinator
        practical --> coordinator
    end

    question --> prepare
    prepare --> analyst
    prepare --> critic
    prepare --> practical
    coordinator --> checks["Check the responses<br/>Structure + supplied citations"]:::local
    checks --> report["Local report<br/>Answer, caveats + draft status"]:::report

    classDef local fill:#ffffff,stroke:#d4dce8,stroke-width:1.5px,color:#172b4d,rx:10,ry:10
    classDef reviewer fill:#eff6ff,stroke:#2563eb,stroke-width:1.5px,color:#172b4d,rx:10,ry:10
    classDef coordinator fill:#2563eb,stroke:#2563eb,stroke-width:1.5px,color:#ffffff,rx:10,ry:10
    classDef report fill:#ecfdf5,stroke:#0f766e,stroke-width:1.5px,color:#172b4d,rx:10,ry:10
    style remote fill:#f8fafc,stroke:#94a3b8,stroke-width:1px,rx:14,ry:14,color:#172b4d,font-weight:700
    linkStyle default stroke:#2563eb,stroke-width:1.5px
```

This overview omits optional intake, extra rounds and helpers. The Amp SDK connects to the remote models; preparation, checks and reports stay local. Checks can leave an unaccepted draft.

View this README on GitHub or in a Markdown preview with Mermaid support to see the diagram. Plain-text editors show its source.

## Your first review

You need Windows PowerShell 5.1 or PowerShell 7, Python 3.12 and access to your approved pip package index. Live reviews also require the [Amp CLI](https://ampcode.com/manual), a signed-in workspace and model access. No separate provider keys or hosted LangGraph account are required.

1. Open **Start AI Council.cmd** or run `.\run.ps1` from PowerShell in this folder. The first launch creates an isolated local Python environment and installs the [pinned dependencies](requirements.txt). It never changes system execution policy.
2. Enter the **base URL** of the Amp workspace you are authorised to use, such as `https://<workspace>.ampcode.app` or `https://ampcode.com`. Do not paste a thread URL or a token. If needed, sign in with `amp login` in the appropriate workspace before proceeding.
3. Choose whether to check the available models. **Y** runs `amp models --json` against the selected workspace without submitting a task. Press Enter to keep the displayed choices, or type **Y** at the change prompt to edit each `provider/model` ID. A listed model can still fail during a live call.
4. Enter a question or press Enter for an example. At the credit prompt, **Enter saves a local preview** without calling a model. **Y sends the task to Amp**, starts the review and opens the report when ready.
5. During a live review, answer any clarification questions and choose the review depth. Read the status, assumptions and disagreements before acting on the answer.

Rerun `.\setup.ps1` to switch workspaces or models. If Python detection fails, use `.\setup.ps1 -PythonPath 'C:\path\to\python.exe'`. Setup prefers an installed Python 3.12 found by `uv`, then the Windows Python launcher, then `python` on PATH. It does not install Python or sign you in.

## Preview first, then start when ready

These examples run in PowerShell from this folder. **Commands with an explicit task, config or resume run live unless you pass `-PrepareOnly`.** The confirmation question belongs to the guided launcher.

```powershell
$local = Join-Path $env:LOCALAPPDATA 'AI-Council'
$run = Join-Path $local ('preview-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
.\run.ps1 -Prompt 'Compare a tutorial and a reference guide for a small library.' -PrepareOnly -RunDirectory $run
Get-Content (Join-Path $run 'manifest.json')
```

Check the destination workspace, models, prompt and numbered context files. Preparation produces no answer. If something needs changing, prepare a new folder. To submit this exact snapshot and later ask a follow-up:

```powershell
.\run.ps1 -Resume -RunDirectory $run -View
.\run.ps1 -Resume -RunDirectory $run -FollowUp 'What should we try first?'
```

Each follow-up uses one coordinator call and starts no new review round. You can ask up to five per finished run. Start a new run for a different goal or new files.

## How the reviewers reach a decision

The coordinator first acknowledges the read-only rules without receiving task content. Intake then identifies missing information. It can ask five questions, followed by up to three more if you provide your own answers. Enter accepts a recommendation. `-SkipIntake` skips this step; `-AcceptRecommendations` records the answers as unconfirmed assumptions.

| Role | What it contributes |
|---|---|
| Analyst | Compares credible options and supporting evidence. |
| Critic | Challenges assumptions and looks for counterexamples. |
| Practical reviewer | Checks effort, dependencies, feasibility and next steps. |
| Coordinator | Weighs the reviews, records disagreements and writes the answer. |
| Devil's advocate | Challenges the draft before the last round at medium or high depth. |
| Explainer | Adds a plain-language summary, example and first step. |

**Why different names?** The names describe different jobs and instructions: compare options, challenge assumptions and check feasibility. The supplied defaults assign different models to the three reviewers and coordinator. You can configure each model and its instructions, or share a model across roles while keeping separate conversation threads. Different names or models do not guarantee a better answer.

**How cross-questioning works:** LangGraph runs the first three reviews independently, in parallel. Later rounds share the other reviewers' previous findings with author labels removed and the order varied. Each reviewer must assess every peer finding as support, challenge or uncertain and identify its weakest point, even when agreeing.

**What the coordinator does:** It weighs evidence rather than taking a majority vote. Its instructions require it to address objections, preserve unresolved uncertainty and ask concrete follow-up questions. Questions can name individual reviewers, but every continuing round re-runs all three with shared feedback. Selective re-review of just one specialist is not implemented.

| `-Reasoning` | Round budget | Planned calls after intake with default helpers | Use for |
|---|---:|---:|---|
| `low` | 1 | 5 | A quick comparison without peer debate |
| `medium` | 2 | 10 | Design or code review with critique |
| `high` | 3 | 14 | Decisions with several interacting constraints |

`-Reasoning` controls council rounds, not a model's internal reasoning effort. The coordinator's completion flag and host checks govern acceptance within that budget. Exhausting it without acceptance leaves a draft. Checks validate response structure, required critique and supplied citations; they cannot prove the answer correct.

`auto` lets intake recommend a level. Without intake the default is medium. Add one preflight call and up to two intake calls to the estimates. `-MaxIterations` caps rounds at 1, 2 or 3. The default limits are five minutes per call and twenty minutes for council rounds. Neither time nor call limits cap monetary cost.

## Use files, models and custom roles

Keep private inputs in an approved **local, unsynced** directory. The application itself can live in a synced folder. The input checks reject symbolic links, junctions and Windows reparse points, including many cloud-backed folders. Use exact relative paths with forward slashes. `-Repo` alone does not scan a repository.

```powershell
.\run.ps1 -Prompt 'Review this API and cite the relevant lines.' -Repo 'C:\local\example' -ContextFiles 'src/api.py','docs/api.md' -PrepareOnly
.\run.ps1 -PromptFile 'C:\local\task.md' -Reasoning low -SkipIntake -PrepareOnly
```

For a reusable task, copy [council.example.json](council.example.json) to an unsynced folder and edit the copy. An explicit `-Config` replaces your workspace model profile. `-Prompt` or `-PromptFile` replaces its prompt. `-Model` overrides named roles, and `-ContextFiles` replaces the file list.

```powershell
Copy-Item .\council.example.json "$env:LOCALAPPDATA\AI-Council\example.local.json"
.\run.ps1 -Config "$env:LOCALAPPDATA\AI-Council\example.local.json" -Model 'critic=anthropic/claude-opus-5-5' -PrepareOnly
```

Use `models` and `roles` for three specialists and one `coordinator`. For custom specialist names, supply the full model map and each specialist's instructions. Each of `intake`, `advocate` and `explainer` accepts `true`, `false` or an object with `model` and `instructions`. Turn off `auto` reasoning if you disable intake.

Prompt and configuration files must be UTF-8 and at most 256 KiB. Text limits in UTF-16 units: 20,000 for the task, 4,000 per role instruction, 60,000 per reviewer context pack and 140,000 per SDK prompt. Oversized prompts stop the run rather than silently dropping material.

## Where your data goes

Settings and the virtual environment live under `%LOCALAPPDATA%\AI-Council`, outside this folder. `workspace.txt` selects the active workspace. Each workspace has its own `models.json` and `runs` directory. All copies of this launcher under the same Windows account share those settings. A run cannot resume under another workspace.

| Output | What to inspect |
|---|---|
| `report.html` and `report.md` | Status, answer, disagreements, recommendations and thread links |
| `manifest.json`, `source` and numbered text packs | Frozen configuration, copies of selected files and citation lines |
| `state.json` and per-call JSON files | Progress, answers, conversation IDs and recovery details |
| `runs\index.html` and `runs\decisions.md` | Decisions across the default run directory. Custom locations stay separate. |

**Keep run folders private.** Even a preview can contain full source files. Live reviews send the task, selected text, answers and discussion to Amp. Never supply credentials, personal records or restricted business data. Filename checks cannot detect sensitive text. The host requests disabled tools and stops on exposed tools or tool use. This is not a sandbox: workspace-managed tools can still appear.

## Recovery and checks

| Situation | What to do |
|---|---|
| `complete` | Check the answer yourself. The host checks format, required critique and cited text. It cannot prove the conclusion. Prompt-only answers are marked `reasoned_only`. |
| `iteration_limit` | Treat the answer as a draft. Inspect the failed checks before starting a revised task. |
| `blocked`, timeout or interrupted call | Inspect the saved thread and operation status first. Remote work can finish after a local timeout. Do not discard IDs, edit saved evidence or retry an unknown operation. |
| Workspace mismatch | Run setup again with the original workspace. Never edit a manifest to bypass the check. |
| Missing CLI, unavailable model or package failure | Check `Get-Command amp`, your sign-in, model list and approved package index. Rerun setup. |
| Tool exposure | Stop and review the workspace tool configuration. Do not weaken the client checks. |

Use these commands to run the offline tests or rebuild the default decision log after a review:

```powershell
$python = "$env:LOCALAPPDATA\AI-Council\venv\Scripts\python.exe"
& $python -B -m unittest discover -q
& $python -B .\council_view.py --open
```

The tests simulate model replies. The SDK adapter uses pinned internals. Review it before upgrading dependencies. To update the overview, edit the Mermaid code block under **Review at a glance** and check it in a Mermaid-enabled Markdown preview. No separate diagram files or renderer installation are needed to view it in a supported preview.

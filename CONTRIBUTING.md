# Contributing to AI Council

Thank you for your interest in contributing to AI Council! We welcome bug fixes, cross-platform improvements, new `LLMTransport` adapters, tests, and documentation updates.

## Development Setup

AI Council requires **Python 3.12+** across Linux, macOS, and Windows.

Clone the repository and install it in editable mode with development dependencies:

```bash
git clone https://github.com/arora-raghav/ai-council.git
cd ai-council

# Using pip
python -m venv .venv
# Linux / macOS:
source .venv/bin/activate
# Windows PowerShell:
# .\.venv\Scripts\Activate.ps1

pip install -e ".[dev]"
```

Or using `uv`:

```bash
uv venv
uv pip install -e ".[dev]"
```

To also test the optional Amp workspace transport locally:

```bash
pip install -e ".[dev,amp]"
```

## Running Linters, Tests & Smoke Checks

Run `ruff` and `pytest` before opening a pull request:

```bash
ruff check src tests
pytest -v
```

You can also run the offline CLI smoke test with zero credentials or network calls:

```bash
python -c "import pathlib, subprocess, tempfile; tmp = tempfile.TemporaryDirectory(); run_dir = pathlib.Path(tmp.name) / 'smoke'; subprocess.run(['ai-council', '--prompt', 'Smoke test', '--prepare-only', '--run-dir', str(run_dir)], check=True); assert (run_dir / 'manifest.json').is_file() and (run_dir / '01-analyst.txt').is_file()"
```

## Core Architecture & Non-Negotiable Invariants

All contributions must preserve AI Council's safety and epistemic guarantees:

1. **Read-only, text-only model execution:** Reviewer, coordinator, intake, advocate, and explainer calls never receive tool schemas, shell access, filesystem write capabilities, or web browsing.
2. **UTF-16 budget caps:** Keep `MAX_PROMPT_UNITS = 20_000`, `MAX_ROLE_UNITS = 4_000`, `MAX_CONTEXT_PACK_UTF16_UNITS = 60_000`, and `MAX_SDK_PROMPT_UNITS = 140_000` enforced before model calls.
3. **Fail-closed `RunLedger`:** `src/ai_council/ledger.py` records `started` before every transport call and `unknown` on timeout/interruption/error so `--resume` never blindly retries potentially billed turns.
4. **No secret leakage:** Never log, persist to `manifest.json` / `state.json`, or echo API keys, authorization headers, or raw SDK/HTTP error bodies.
5. **Cross-platform path safety:** Changes touching `src/ai_council/source_pack.py`, `src/ai_council/config.py`, or `src/ai_council/workspace.py` must work inside OS-managed POSIX temp directories (e.g., `/var -> private/var` on macOS) while still rejecting repo-relative symlinks and Windows reparse points.
6. **Zero-JS static reports:** Keep `src/ai_council/view.py` strictly offline with `Content-Security-Policy: default-src 'none'; style-src 'unsafe-inline'` and untrusted-output escaping.

## Adding a New `LLMTransport` Provider

Transports live under `src/ai_council/transports/` and implement the narrow async `LLMTransport` protocol in `src/ai_council/transports/base.py`:

```python
@runtime_checkable
class LLMTransport(Protocol):
    async def invoke(self, request: TransportRequest) -> TransportResponse: ...
```

When adding a new transport or provider route:

1. **Extend `ApiTransport` or add a new module:**
   - If the provider uses standard OpenAI-compatible or Anthropic HTTP semantics, prefer adding a route in `src/ai_council/transports/api.py` (`_resolve_route`).
   - For a distinct protocol/SDK, add `src/ai_council/transports/<provider>.py` implementing `LLMTransport`, and keep any heavy or vendor-specific SDK as an optional extra in `pyproject.toml` (never a mandatory core dependency).
2. **Enforce preflight & read-only guarantees:**
   - Call `check_prompt_budget(request.prompt)` before opening any network connection or subprocess.
   - Disable tool calling / function calling in request payloads and reject responses that emit tool calls.
   - Respect `request.timeout_seconds` and raise `TransportTimeoutError` or `TransportError` with sanitized, non-secret messages.
3. **Wire configuration & factory:**
   - Register the transport mode in `TRANSPORT_MODES` (`src/ai_council/config.py`) and `build_transport` (`src/ai_council/transports/__init__.py`).
4. **Add offline unit tests:**
   - Add tests under `tests/` mocking network/subprocess boundaries, verifying multi-turn `request.history` handling, timeout behavior, tool-call rejection, and zero secret leakage.

## Pull Request Checklist

- Add or update unit tests in `tests/` for behavioral changes.
- Verify `ruff check src tests` and `pytest -v` pass cleanly.
- Update `README.md` or `docs/` if CLI flags, config keys, or workflows change.
- Keep pull requests focused and review the checklist in `.github/pull_request_template.md`.

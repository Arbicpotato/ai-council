## Summary

<!-- Briefly describe what this PR changes and why. -->

## Type of change

- [ ] Bug fix
- [ ] New feature or transport provider
- [ ] Refactor / performance improvement
- [ ] Documentation / tests / CI

## Safety & Invariant Checklist

- [ ] `ruff check src tests` passes with zero warnings or errors
- [ ] `pytest -v` passes across all test modules
- [ ] Offline smoke test (`ai-council --prompt "Smoke test" --prepare-only --run-dir ...`) passes with no credentials
- [ ] Read-only, text-only model execution is preserved (no tool schemas, no repo edits, no web browsing)
- [ ] Fail-closed `RunLedger` / `state.json` semantics and UTF-16 budget caps are preserved
- [ ] No API keys, credentials, or raw SDK/HTTP stderr diagnostics are logged, persisted, or echoed
- [ ] Cross-platform path safety (`source_pack.py` / `workspace.py`) works on Linux, macOS, and Windows

"""Fail-closed ledger and transport contract tests."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from ai_council.config import ConfigurationError, validate_configuration
from ai_council.ledger import RunLedger, save_json
from ai_council.source_pack import SourcePackError
from ai_council.transports import (
    MAX_SDK_PROMPT_UNITS,
    LLMTransport,
    PromptBudgetError,
    TransportError,
    TransportRequest,
    TransportResponse,
    TransportTimeoutError,
    check_prompt_budget,
)


def _sample_configuration(**overrides: object) -> dict:
    payload: dict = {
        "prompt": "Compare two caching approaches for a read-heavy service.",
        "models": {
            "analyst": "anthropic/claude-sonnet-4-6",
            "critic": "google/gemini-2.5-pro",
            "practical": "anthropic/claude-opus-4-6",
            "coordinator": "openai/gpt-5",
        },
        "context_files": [],
    }
    payload.update(overrides)
    return validate_configuration(payload)


def _sample_manifest(configuration: dict, *, origin: str = "") -> dict:
    digest = hashlib.sha256(b"amp-explicit-text-context-v1\0").hexdigest()
    manifest = {
        "snapshot_sha256": digest,
        "source_root": "source",
        "files": {},
        "packs": {
            "analyst": "01-analyst.txt",
            "critic": "02-critic.txt",
            "practical": "03-practical.txt",
        },
        "snapshot_format": "explicit-text-context-v1",
        "context_files": [],
        "council_config": configuration,
    }
    if origin:
        manifest["amp_url"] = origin
    return manifest


def test_transport_protocol_and_exception_hierarchy() -> None:
    assert MAX_SDK_PROMPT_UNITS == 140_000
    assert issubclass(TransportError, RuntimeError)
    assert issubclass(TransportTimeoutError, TimeoutError)
    assert issubclass(PromptBudgetError, ValueError)

    class DummyTransport:
        async def invoke(self, request: TransportRequest) -> TransportResponse:
            return TransportResponse(thread_id="T-1", model=request.model, text="{}")

    transport = DummyTransport()
    assert isinstance(transport, LLMTransport)

    req = TransportRequest(prompt="hello", model="openai/gpt-5")
    assert req.system_role == ""
    assert req.history == ()
    assert req.thread_id is None
    assert req.timeout_seconds == 300.0
    assert req.base_url is None

    resp = TransportResponse(thread_id="T-1", model="openai/gpt-5", text="{}")
    assert resp.usage == {}
    assert resp.duration_ms == 0
    assert resp.history == []


def test_check_prompt_budget_enforces_utf16_units_and_non_empty() -> None:
    for bad in ("", "   \n\t", None, 123):
        with pytest.raises(ValueError, match="non-empty"):
            check_prompt_budget(bad)  # type: ignore[arg-type]

    # Exact 140,000 ASCII units passes; 140,001 fails.
    check_prompt_budget("a" * 140_000)
    with pytest.raises(PromptBudgetError, match="140000 UTF-16"):
        check_prompt_budget("a" * 140_001)

    # Non-BMP characters count as 2 UTF-16 code units each.
    check_prompt_budget("\U0001f9ea" * 70_000)
    with pytest.raises(PromptBudgetError, match="140000 UTF-16"):
        check_prompt_budget("\U0001f9ea" * 70_001)


def test_interrupted_operation_marks_unknown_and_blocks_resume(tmp_path: Path) -> None:
    config = _sample_configuration(transport="api")
    manifest = _sample_manifest(config)

    ledger = RunLedger.create(tmp_path, manifest=manifest, configuration=config, max_iterations=2)
    ledger.begin_operation("brief", role="coordinator")
    ledger.fail_operation("brief", TimeoutError("timed out with SECRET_TOKEN=abc"))
    ledger.release_lock()

    saved = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    op = saved["operations"]["brief"]
    assert op["status"] == "unknown"
    assert op["error_type"] == "TimeoutError"
    assert "error_detail" not in op
    assert "SECRET_TOKEN" not in json.dumps(saved)

    with pytest.raises(ValueError, match="Reconcile"):
        RunLedger.resume(tmp_path, manifest=manifest, configuration=config, max_iterations=2)

    # A failed resume must not leave a stale lock behind.
    assert not (tmp_path / "run.lock").exists()


def test_fail_operation_records_safe_transport_error_detail_only(tmp_path: Path) -> None:
    config = _sample_configuration(transport="api")
    manifest = _sample_manifest(config)

    with RunLedger.create(tmp_path, manifest=manifest, configuration=config, max_iterations=2) as ledger:
        ledger.begin_operation("iteration-1-analyst", role="analyst")
        ledger.fail_operation(
            "iteration-1-analyst",
            PromptBudgetError("prompt exceeds 140000 UTF-16 code units; reduce the source/peer payload"),
        )

    saved = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    op = saved["operations"]["iteration-1-analyst"]
    assert op["status"] == "unknown"
    assert op["error_type"] == "PromptBudgetError"
    assert "140000 UTF-16" in op["error_detail"]


def test_complete_operation_persists_conversations_history_across_resume(tmp_path: Path) -> None:
    config = _sample_configuration(transport="api")
    manifest = _sample_manifest(config)

    with RunLedger.create(tmp_path, manifest=manifest, configuration=config, max_iterations=2) as ledger:
        ledger.begin_operation("brief", role="coordinator")
        ledger.record_thread("coordinator", "api-coordinator-1")
        turns_1 = [
            {"role": "user", "content": "Brief prompt"},
            {"role": "assistant", "content": '{"ready": true}'},
        ]
        ledger.complete_operation(
            "brief",
            model="openai/gpt-5",
            reply={"ready": True},
            usage={"input_tokens": 10, "output_tokens": 5},
            history=turns_1,
        )
        assert ledger.conversation_history("coordinator") == turns_1

        # Mutating returned history must not mutate ledger state.
        returned = ledger.conversation_history("coordinator")
        returned.append({"role": "user", "content": "mutated"})
        assert ledger.conversation_history("coordinator") == turns_1

    # Resume and run a second turn; verify history survives and updates when non-empty.
    with RunLedger.resume(tmp_path, manifest=manifest, configuration=config, max_iterations=2) as ledger:
        assert ledger.conversation_history("coordinator") == turns_1
        ledger.begin_operation("iteration-1-coordinator", role="coordinator")
        turns_2 = turns_1 + [
            {"role": "user", "content": "Synthesize"},
            {"role": "assistant", "content": '{"summary": "done"}'},
        ]
        ledger.complete_operation(
            "iteration-1-coordinator",
            model="openai/gpt-5",
            reply={"summary": "done"},
            usage={"input_tokens": 20, "output_tokens": 10},
            history=turns_2,
        )
        assert ledger.conversation_history("coordinator") == turns_2

        # Empty history on a subsequent turn must not clobber existing history.
        ledger.begin_operation("follow-up-1", role="coordinator")
        ledger.complete_operation(
            "follow-up-1",
            model="openai/gpt-5",
            reply={"answer": "ok"},
            usage={},
            history=[],
        )
        assert ledger.conversation_history("coordinator") == turns_2

        # If a later turn fails, completed conversation history is preserved.
        ledger.begin_operation("follow-up-2", role="coordinator")
        ledger.fail_operation("follow-up-2", TransportTimeoutError("request timed out"))
        assert ledger.conversation_history("coordinator") == turns_2


def test_lock_exclusivity_and_atomic_save_json(tmp_path: Path) -> None:
    config = _sample_configuration(transport="api")
    manifest = _sample_manifest(config)

    ledger = RunLedger.create(tmp_path, manifest=manifest, configuration=config, max_iterations=2)
    assert (tmp_path / "run.lock").exists()
    with pytest.raises(FileExistsError):
        RunLedger.create(tmp_path, manifest=manifest, configuration=config, max_iterations=2)
    ledger.release_lock()
    assert not (tmp_path / "run.lock").exists()

    target = tmp_path / "custom.json"
    save_json(target, {"ok": True})
    assert json.loads(target.read_text(encoding="utf-8")) == {"ok": True}
    assert not (tmp_path / "custom.json.tmp").exists()


def test_record_thread_rejects_identity_change_and_cross_role_sharing(tmp_path: Path) -> None:
    config = _sample_configuration(transport="api")
    manifest = _sample_manifest(config)

    with RunLedger.create(tmp_path, manifest=manifest, configuration=config, max_iterations=2) as ledger:
        ledger.record_thread("analyst", "T-analyst")
        # Idempotent re-recording of same thread_id is allowed.
        ledger.record_thread("analyst", "T-analyst")

        with pytest.raises(ValueError, match="changed thread identity"):
            ledger.record_thread("analyst", "T-other")

        with pytest.raises(ValueError, match="share a thread"):
            ledger.record_thread("critic", "T-analyst")


def test_enforce_call_limit_and_no_overwrite_started_operation(tmp_path: Path) -> None:
    config = _sample_configuration(transport="api")
    manifest = _sample_manifest(config)

    with RunLedger.create(tmp_path, manifest=manifest, configuration=config, max_iterations=2) as ledger:
        ledger.enforce_call_limit("brief", limit=1)
        ledger.begin_operation("brief", role="coordinator")
        with pytest.raises(ValueError, match="Unknown operation outcome"):
            ledger.begin_operation("brief", role="coordinator")

        ledger.complete_operation("brief", model="openai/gpt-5", reply={"ready": True}, usage={})
        with pytest.raises(ValueError, match="already recorded"):
            ledger.begin_operation("brief", role="coordinator")

        with pytest.raises(ValueError, match="Hard call limit"):
            ledger.enforce_call_limit("iteration-1-analyst", limit=1)

        # Follow-ups have their own limit and are not blocked by council call cap.
        ledger.enforce_call_limit("follow-up-1", limit=1)


def test_resume_validation_checks_config_snapshot_models_iterations_origin_and_explainer(tmp_path: Path) -> None:
    config = _sample_configuration(transport="amp")
    origin = "https://example.ampcode.app"
    manifest = _sample_manifest(config, origin=origin)

    with pytest.raises(ValueError, match="No saved state"):
        RunLedger.resume(tmp_path, manifest=manifest, configuration=config, max_iterations=2, origin=origin)

    with RunLedger.create(
        tmp_path, manifest=manifest, configuration=config, max_iterations=2, origin=origin
    ) as ledger:
        ledger.begin_operation("brief", role="coordinator")
        ledger.complete_operation("brief", model="openai/gpt-5", reply={"ready": True}, usage={})
        # Explainer failure is tolerated on resume (reported, never retried).
        ledger.begin_operation("explainer", role="explainer")
        ledger.fail_operation("explainer", TransportError("explainer failed"))

    # Cannot overwrite an existing run with create()
    with pytest.raises(ValueError, match="requires --resume"):
        RunLedger.create(tmp_path, manifest=manifest, configuration=config, max_iterations=2, origin=origin)

    # Mismatched origin rejected
    with pytest.raises(ConfigurationError, match="origin"):
        RunLedger.resume(
            tmp_path,
            manifest=manifest,
            configuration=config,
            max_iterations=2,
            origin="https://other.ampcode.app",
        )

    # Changed configuration rejected
    other_config = _sample_configuration(transport="amp", prompt="Different task")
    with pytest.raises(ConfigurationError, match="configuration changed"):
        RunLedger.resume(
            tmp_path, manifest=manifest, configuration=other_config, max_iterations=2, origin=origin
        )

    # Changed snapshot rejected
    other_manifest = dict(manifest, snapshot_sha256="0" * 64)
    with pytest.raises(ValueError, match="Snapshot or models changed"):
        RunLedger.resume(
            tmp_path, manifest=other_manifest, configuration=config, max_iterations=2, origin=origin
        )

    # Changed max_iterations rejected
    with pytest.raises(ValueError, match="iteration limit"):
        RunLedger.resume(
            tmp_path, manifest=manifest, configuration=config, max_iterations=3, origin=origin
        )

    # Valid resume succeeds even with failed explainer
    with RunLedger.resume(
        tmp_path, manifest=manifest, configuration=config, max_iterations=2, origin=origin
    ) as resumed:
        assert resumed.state["operations"]["brief"]["status"] == "done"
        assert resumed.completed_reply("brief") == {"ready": True}
        assert resumed.completed_reply("missing") is None
        with pytest.raises(ValueError, match="not retrying explainer"):
            resumed.completed_reply("explainer")


def test_symlinked_run_dir_is_rejected(tmp_path: Path) -> None:
    real_dir = tmp_path / "real_run"
    real_dir.mkdir()
    linked_dir = tmp_path / "linked_run"
    try:
        linked_dir.symlink_to(real_dir, target_is_directory=True)
    except OSError as exc:
        if os.name == "nt":
            pytest.skip(f"OS symlink creation is unavailable on this Windows host: {exc}")
        raise

    config = _sample_configuration(transport="api")
    manifest = _sample_manifest(config)

    with pytest.raises(SourcePackError, match="Symbolic links"):
        RunLedger.create(linked_dir, manifest=manifest, configuration=config, max_iterations=2)

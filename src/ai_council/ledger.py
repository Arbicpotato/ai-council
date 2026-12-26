"""Fail-closed durable run ledger: exclusive process lock, atomic state, and operation tracking."""

from __future__ import annotations

import copy
import json
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Self

from .config import DEFAULT_CONFIGURATION, ConfigurationError
from .source_pack import _absolute_path
from .transports.base import PromptBudgetError, TransportError, TransportTimeoutError


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def save_json(path: Path, value: dict) -> None:
    """Atomically write ``value`` as UTF-8 JSON to ``path`` via a sibling temp file."""
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False), encoding="utf-8")
    temporary.replace(path)


def _local_file(root: Path, relative: str, suffix: str | None) -> Path:
    if not isinstance(relative, str) or "\\" in relative or ":" in relative:
        raise ValueError("Expected a snapshot-relative source/pack path")
    path = _absolute_path(root / relative)
    if not path.is_relative_to(_absolute_path(root)) or (suffix is not None and path.suffix != suffix):
        raise ValueError("Source/pack path escaped its allowed directory")
    return path


def _acquire_lock(run_dir: Path) -> Path:
    lock_path = _absolute_path(run_dir / "run.lock")
    descriptor = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    try:
        os.write(descriptor, str(os.getpid()).encode("ascii"))
    finally:
        os.close(descriptor)
    return lock_path


def _check_origin(configuration: dict, current_origin: str, saved_origin: str | None = None) -> None:
    transport = configuration.get("transport")
    if transport == "amp":
        if not current_origin or (saved_origin is not None and saved_origin != current_origin):
            raise ConfigurationError(
                "Run Amp origin is missing or different; select the original workspace or start a new run"
            )
    elif saved_origin and current_origin != saved_origin:
        raise ConfigurationError(
            "Run Amp origin is missing or different; select the original workspace or start a new run"
        )


class RunLedger:
    """Manages ``run.lock``, ``state.json``, thread uniqueness, and fail-closed operations."""

    def __init__(self, run_dir: Path, state_path: Path, lock_path: Path, state: dict) -> None:
        self.run_dir = run_dir
        self.state_path = state_path
        self.lock_path = lock_path
        self.state = state

    def __enter__(self) -> Self:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.release_lock()

    @classmethod
    def create(
        cls,
        run_dir: Path,
        manifest: dict,
        configuration: dict,
        max_iterations: int,
        *,
        origin: str = "",
    ) -> RunLedger:
        """Create a new run ledger with an exclusive ``run.lock`` and initial ``state.json``."""
        resolved_dir = _absolute_path(run_dir)
        resolved_dir.mkdir(parents=True, exist_ok=True)
        state_path = _local_file(resolved_dir, "state.json", ".json")
        lock_path = _acquire_lock(resolved_dir)
        try:
            if state_path.exists():
                raise ValueError("Existing run requires --resume; never overwrite thread identities")
            resolved_origin = origin or manifest.get("amp_url", "")
            _check_origin(configuration, resolved_origin)
            state = {
                "run_id": str(uuid.uuid4()),
                "snapshot_sha256": manifest["snapshot_sha256"],
                "amp_url": resolved_origin,
                "configuration": copy.deepcopy(configuration),
                "models": dict(configuration["models"]),
                "threads": {},
                "operations": {},
                "iterations": [],
                "max_iterations": max_iterations,
                "status": "running",
                "started_at": _now(),
                "conversations": {},
            }
            save_json(state_path, state)
            return cls(run_dir=resolved_dir, state_path=state_path, lock_path=lock_path, state=state)
        except BaseException:
            lock_path.unlink(missing_ok=True)
            raise

    @classmethod
    def resume(
        cls,
        run_dir: Path,
        manifest: dict,
        configuration: dict,
        max_iterations: int,
        *,
        origin: str = "",
    ) -> RunLedger:
        """Acquire ``run.lock`` and validate saved ``state.json`` before allowing resumption."""
        resolved_dir = _absolute_path(run_dir)
        if not resolved_dir.exists():
            raise ValueError("No saved state to resume")
        state_path = _local_file(resolved_dir, "state.json", ".json")
        lock_path = _acquire_lock(resolved_dir)
        try:
            if not state_path.exists():
                raise ValueError("No saved state to resume")
            saved = json.loads(state_path.read_text(encoding="utf-8"))
            resolved_origin = origin or manifest.get("amp_url", "")
            _check_origin(configuration, resolved_origin, saved.get("amp_url", ""))
            if saved.get("configuration", DEFAULT_CONFIGURATION) != configuration:
                raise ConfigurationError(
                    "Run configuration changed; start a new run for a different task or models"
                )
            if (
                saved.get("snapshot_sha256") != manifest["snapshot_sha256"]
                or saved.get("models") != configuration["models"]
            ):
                raise ValueError("Snapshot or models changed; cannot resume this run")
            if saved.get("max_iterations") != max_iterations:
                raise ValueError("Resume with the original iteration limit")
            uncertain = [
                name
                for name, operation in saved.get("operations", {}).items()
                if operation.get("status") != "done" and name != "explainer"
            ]
            if uncertain:
                raise ValueError(
                    "Reconcile interrupted/failed operations before resuming: " + ", ".join(uncertain)
                )
            saved.setdefault("conversations", {})
            return cls(run_dir=resolved_dir, state_path=state_path, lock_path=lock_path, state=saved)
        except BaseException:
            lock_path.unlink(missing_ok=True)
            raise

    def save(self) -> None:
        """Persist current ``state`` atomically to ``state.json``."""
        save_json(self.state_path, self.state)

    def save_response(self, name: str, response: dict) -> None:
        """Atomically persist a raw completed operation response to ``<name>.json``."""
        target = _local_file(self.run_dir, f"{name}.json", ".json")
        save_json(target, response)

    def record_thread(self, role: str, thread_id: str) -> None:
        """Bind a unique ``thread_id`` to ``role`` and persist immediately."""
        existing = self.state["threads"].get(role)
        if existing and existing != thread_id:
            raise ValueError("Role changed thread identity")
        if thread_id in (v for k, v in self.state["threads"].items() if k != role):
            raise ValueError("Different roles cannot share a thread")
        if existing != thread_id:
            self.state["threads"][role] = thread_id
            self.save()

    def completed_reply(self, name: str) -> dict | None:
        """Return cached reply for a completed operation, raise on unknown outcome, or None if unseen."""
        if name not in self.state["operations"]:
            return None
        operation = self.state["operations"][name]
        if operation.get("status") != "done":
            raise ValueError("Unknown operation outcome; not retrying " + name)
        return operation["reply"]

    def enforce_call_limit(self, name: str, limit: int) -> None:
        """Enforce the per-run council call cap (follow-ups have their own cap)."""
        council_calls = sum(not key.startswith("follow-up-") for key in self.state["operations"])
        if not name.startswith("follow-up-") and council_calls >= limit:
            raise ValueError("Hard call limit reached")

    def begin_operation(self, name: str, role: str) -> None:
        """Record an operation as ``started`` before invoking the transport."""
        if name in self.state["operations"]:
            operation = self.state["operations"][name]
            if operation.get("status") != "done":
                raise ValueError("Unknown operation outcome; not retrying " + name)
            raise ValueError("Operation already recorded: " + name)
        self.state["operations"][name] = {"role": role, "status": "started"}
        self.save()

    def complete_operation(
        self,
        name: str,
        model: str,
        reply: dict,
        usage: dict | None = None,
        history: list[dict] | None = None,
    ) -> None:
        """Mark an operation ``done`` and persist non-empty ``conversations[role]`` history."""
        if name not in self.state["operations"]:
            raise ValueError(f"Operation {name!r} was not started")
        operation = self.state["operations"][name]
        operation.update(
            status="done",
            reply=reply,
            usage=dict(usage) if usage else {},
            model=model,
        )
        if history:
            role = operation["role"]
            self.state.setdefault("conversations", {})[role] = [dict(turn) for turn in history]
        self.save()

    def fail_operation(self, name: str, exc: BaseException) -> None:
        """Mark an operation ``unknown``, storing ``error_detail`` only for safe transport exceptions."""
        if name not in self.state["operations"]:
            raise ValueError(f"Operation {name!r} was not started")
        operation = self.state["operations"][name]
        operation.update(status="unknown", error_type=type(exc).__name__)
        if isinstance(exc, (TransportError, TransportTimeoutError, PromptBudgetError)):
            operation["error_detail"] = str(exc)
        self.save()

    def conversation_history(self, role: str) -> list[dict]:
        """Return a copy of the saved conversation turns for ``role``."""
        return [dict(turn) for turn in self.state.get("conversations", {}).get(role, [])]

    def mark_blocked(self, reason: str) -> None:
        """Mark an unfinished run as ``blocked`` and persist state."""
        self.state["status"] = "blocked"
        self.state["blocked_reason"] = reason
        self.save()

    def mark_complete(self) -> None:
        """Mark a run as ``complete`` with a UTC timestamp and persist state."""
        self.state["status"] = "complete"
        self.state["finished_at"] = _now()
        self.save()

    def release_lock(self) -> None:
        """Remove ``run.lock`` if present."""
        self.lock_path.unlink(missing_ok=True)

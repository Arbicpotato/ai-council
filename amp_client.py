"""Fail-closed, text-only Amp SDK calls. Never prints prompts or SDK diagnostics.

The installed SDK lacks no-IDE and subprocess hooks, inherits environment values
over its options, and does not kill its child on async-generator ``aclose``. A
version-pinned, invocation-local adapter below supplies these missing safeguards
without modifying the installed SDK or process-global state. No live inference
is performed on import. Authentication remains the installed CLI's responsibility.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import tempfile
import time
from types import FunctionType, SimpleNamespace

import amp_sdk
from amp_sdk import AmpOptions, core as _sdk_core, create_user_message

from workspace import AMP_URL as _AMP_URL

_SDK_VERSION = "0.1.20261125194018"
_THREAD_ID = re.compile(r"T-[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\Z")
_ENV = {
    "AMP_URL": _AMP_URL,
    "AMP_SKIP_UPDATE_CHECK": "1",
    "AMP_REMOTE_CONTROL_TERMINAL": "0",
}
# Only operating-system and approved corporate TLS/proxy plumbing is inherited,
# not API keys, debug switches, arbitrary AMP_* settings or provider credentials.
# Networking values are forwarded verbatim without inspection or logging.
_OS_ENV_NAMES = (
    "PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "USERPROFILE",
    "HOMEDRIVE", "HOMEPATH", "LOCALAPPDATA", "APPDATA", "TEMP", "TMP",
    "HOME", "LANG", "LC_ALL", "SSL_CERT_FILE", "SSL_CERT_DIR",
    "NODE_EXTRA_CA_CERTS", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY",
    "https_proxy", "http_proxy", "no_proxy",
)


class AmpCallError(RuntimeError):
    """A safe-to-display call failure; raw CLI/SDK errors are deliberately omitted."""


class AmpCallTimeoutError(TimeoutError):
    """The call timed out; local stream/process cleanup has been attempted."""


class AmpPromptBudgetError(ValueError):
    """A safe-to-display preflight rejection, before any SDK call."""


def _settings() -> dict:
    return {
        "amp.url": _AMP_URL,
        "amp.tools.enable": [],
        "amp.tools.disable": ["*"],
        "amp.mcpServers": {},
        "amp.mcpPermissions": [
            {"matches": {"command": "*"}, "action": "reject"},
            {"matches": {"url": "*"}, "action": "reject"},
        ],
        "amp.permissions": [{"tool": "*", "action": "reject"}],
        "amp.dangerouslyAllowAll": False,
        "amp.updates.mode": "disabled",
        "amp.runner.autoUpdate.enabled": False,
        "amp.notifications.enabled": False,
        "amp.notifications.system.enabled": False,
        "amp.remoteThreadCreation.enabled": False,
        "amp.runner.env.enabled": False,
    }


def _child_environment(_options: AmpOptions | None) -> dict[str, str]:
    return {**{key: os.environ[key] for key in _OS_ENV_NAMES if key in os.environ}, **_ENV}


def _cli_command() -> list[str]:
    if not _AMP_URL:
        raise AmpCallError("No valid Amp workspace. Run setup.ps1 first.")
    return [str(find_cli())]


def find_cli() -> Path:
    # Do not consult AMP_CLI_PATH, managed downloads, settings or credential files.
    executable = shutil.which("amp")
    if not executable:
        raise AmpCallError("The existing Amp CLI is not available on PATH")
    path = Path(executable)
    if os.name == "nt" and path.suffix.lower() in {".cmd", ".ps1", ".bat"}:
        # The npm Windows shim is not an executable accepted by asyncio, and
        # launching it through a shell would leave an extra parent process.
        path = path.parent / "node_modules" / "@ampcode" / "cli" / "bin" / "amp.exe"
        if not path.is_file():
            raise AmpCallError("Cannot resolve the existing Amp Windows native executable")
    return path


async def _stop_process(proc) -> None:
    if proc.returncode is not None:
        return
    try:
        if os.name == "nt":
            # Terminate the known child tree, never a name-based/global process kill.
            system_root = os.environ.get("SYSTEMROOT", r"C:\Windows")
            killer = await asyncio.create_subprocess_exec(
                str(Path(system_root) / "System32" / "taskkill.exe"),
                "/PID", str(proc.pid), "/T", "/F",
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                env=_child_environment(None),
            )
            try:
                exit_code = await asyncio.wait_for(killer.wait(), 5)
            except BaseException:
                if killer.returncode is None:
                    killer.kill()
                await killer.wait()
                raise
            if exit_code and proc.returncode is None:
                raise AmpCallError("Amp child-tree termination could not be confirmed")
        else:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    finally:
        # Even if the platform's tree-kill utility is unavailable, do not leave
        # the directly owned native CLI generating. Still report the tree error.
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        await asyncio.wait_for(proc.wait(), 5)


async def _sdk_stream(prompt, options: AmpOptions) -> AsyncIterator:
    """Keep SDK parsing/options, isolating all launch changes to this invocation.

    Private integration is intentionally version-pinned. The copied function has
    its own globals mapping; concurrent council calls do not monkey-patch asyncio,
    os.environ, SDK functions or each other's subprocesses. Stderr/logs go to the
    null device, not a diagnostic buffer that might escape through an exception.
    """
    if amp_sdk.__version__ != _SDK_VERSION:
        raise AmpCallError("Amp SDK version changed; review the safety adapter before use")
    proc = None
    tasks = []

    async def launch(*args, **kwargs):
        nonlocal proc
        args = (*args, "--no-ide", "--no-notifications",
                "--no-remote-control-terminal", "--executor", "local")
        kwargs["stderr"] = asyncio.subprocess.DEVNULL
        # Streaming input echoes a whole source prompt on one JSON line.
        # asyncio's 64 KiB default rejects valid council prompts before output.
        kwargs["limit"] = 2 * 1024 * 1024
        if os.name != "nt":
            kwargs["start_new_session"] = True
        # Cancellation during Windows process creation must not discard the only
        # process handle. Acquire it before propagating cancellation to the SDK.
        spawning = asyncio.create_task(asyncio.create_subprocess_exec(*args, **kwargs))
        try:
            proc = await asyncio.shield(spawning)
        except asyncio.CancelledError:
            proc = await spawning
            await _stop_process(proc)
            raise
        return proc

    def create_task(coro):
        task = asyncio.create_task(coro)
        tasks.append(task)
        return task

    globals_copy = dict(_sdk_core.execute.__globals__)
    globals_copy.update(
        asyncio=SimpleNamespace(
            create_subprocess_exec=launch, create_task=create_task,
            subprocess=asyncio.subprocess, CancelledError=asyncio.CancelledError,
        ),
        # execute() also consults its own os.environ for AMP_DEBUG. Give only this
        # copied function an empty view so ambient debugging cannot print data.
        os=SimpleNamespace(environ={}, getcwd=os.getcwd),
        _find_amp_cli=_cli_command,
        _build_environment_variables=_child_environment,
        _kill_process=_stop_process,
    )
    adapted = FunctionType(_sdk_core.execute.__code__, globals_copy)
    stream = adapted(prompt, options)
    try:
        async for message in stream:
            yield message
    finally:
        try:
            await stream.aclose()
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            try:
                if proc is not None:
                    await _stop_process(proc)
            finally:
                if tasks:
                    await asyncio.gather(*tasks, return_exceptions=True)


def _same_model(requested: str, actual: str) -> bool:
    if requested == actual:
        return True
    if "/" in requested and "/" not in actual:
        return requested.split("/", 1)[1] == actual
    if "/" in actual and "/" not in requested:
        return actual.split("/", 1)[1] == requested
    return False


async def _export_thread_model(
    *, thread_id: str, cwd: Path, settings_file: Path, timeout_seconds: float,
) -> str:
    """Verify only export.id and export.meta.threadModel.model, never messages.

    ``threads export`` is read-only and performs no inference. Its stdout stays
    in memory, is never logged or persisted, and is not a model self-report.
    ``agentMode`` and the requested model are deliberately not fallback sources.
    This extra verification runs even when the assistant supplies a model.
    """
    if not _THREAD_ID.fullmatch(thread_id):
        raise AmpCallError("Invalid thread identity for model verification")
    if timeout_seconds <= 0:
        raise AmpCallTimeoutError("No time remains for thread model verification")
    proc = None
    communication = None
    try:
        async with asyncio.timeout(min(timeout_seconds, 30.0)):
            kwargs = {
                "stdin": asyncio.subprocess.DEVNULL,
                "stdout": asyncio.subprocess.PIPE,
                "stderr": asyncio.subprocess.DEVNULL,
                "cwd": str(cwd), "env": _child_environment(None),
            }
            if os.name != "nt":
                kwargs["start_new_session"] = True
            spawning = asyncio.create_task(asyncio.create_subprocess_exec(
                *_cli_command(), "threads", "export", thread_id,
                "--settings-file", str(settings_file), "--no-ide",
                "--no-notifications", "--no-remote-control-terminal",
                "--log-level", "error", "--log-file", os.devnull,
                **kwargs,
            ))
            try:
                proc = await asyncio.shield(spawning)
            except asyncio.CancelledError:
                # Acquire the handle before cleanup, even if startup races the deadline.
                proc = await spawning
                raise
            communication = asyncio.create_task(proc.communicate())
            # Keep draining stdout during cancellation so bounded process-tree
            # termination cannot deadlock on a full, unconsumed export pipe.
            output, _ = await asyncio.shield(communication)
        if proc.returncode != 0:
            raise AmpCallError("Thread model export failed; raw diagnostics suppressed")
        try:
            data = json.loads(output)
        except (ValueError, UnicodeError):
            raise AmpCallError("Thread model export returned invalid JSON") from None
        if not isinstance(data, dict) or data.get("id") != thread_id:
            raise AmpCallError("Thread model export identity does not match initialized thread")
        meta = data.get("meta")
        thread_model = meta.get("threadModel") if isinstance(meta, dict) else None
        verified = thread_model.get("model") if isinstance(thread_model, dict) else None
        if not isinstance(verified, str) or not verified or any(c.isspace() for c in verified):
            raise AmpCallError("Missing verified model in thread export metadata")
        return verified
    finally:
        try:
            if proc is not None:
                await _stop_process(proc)
        finally:
            if communication is not None:
                try:
                    await asyncio.wait_for(asyncio.shield(communication), 5)
                except BaseException:
                    communication.cancel()
                    await asyncio.gather(communication, return_exceptions=True)
                    raise AmpCallError("Thread model export cleanup failed") from None


async def call_amp(
    *, prompt: str, model: str, thread_id: str | None, cwd: Path,
    timeout_seconds: float, on_thread: Callable[[str], None] | None = None,
    request_id: str | None = None,
) -> dict:
    """Run exactly one text-only turn, or fail without retrying.

    ``on_thread`` runs synchronously immediately after a valid init identity is
    observed, even if tool/model/continuation checks subsequently fail. Persist
    that ID before resuming; never interpret a failure as permission to retry.
    ``request_id`` is passed using SDK streaming input for server deduplication.
    Actual model identity is cross-checked against read-only thread export
    metadata (``meta.threadModel.model``). That field supplies the response model
    when the CLI omits the optional assistant model; no requested-model fallback
    is permitted. Export verification shares the call deadline, capped at 30s.
    Duration is measured locally, including startup and cleanup. Cancellation
    waits for process creation to finish and for termination (normally at most
    two five-second waits), so it may exceed the execution deadline. No remote
    cancellation guarantee is possible if the CLI/server loses connectivity.
    """
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("prompt must be a non-empty string")
    # JavaScript counts non-BMP characters as two UTF-16 code units.
    # Stay below Amp's truncation cap before any settings or stream is created.
    if len(prompt) + sum(ord(char) > 0xFFFF for char in prompt) > 140_000:
        raise AmpPromptBudgetError("prompt exceeds 140000 UTF-16 code units; reduce the source/peer payload")
    if not isinstance(model, str) or not model or any(c.isspace() for c in model):
        raise ValueError("model must be an explicit model identifier")
    if thread_id is None and (model.count("/") != 1 or not all(model.split("/"))):
        raise ValueError("New threads require a provider/model identifier")
    if thread_id is not None and (
        not isinstance(thread_id, str) or not _THREAD_ID.fullmatch(thread_id)
    ):
        raise ValueError("thread_id must be an actual T-UUID, never a latest-thread selector")
    if not isinstance(timeout_seconds, (int, float)) or (
        not math.isfinite(timeout_seconds) or timeout_seconds <= 0
    ):
        raise ValueError("timeout_seconds must be finite and positive")
    if request_id is not None and (
        not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 256
    ):
        raise ValueError("request_id must be a non-empty string of at most 256 characters")
    cwd = Path(cwd).resolve(strict=True)
    if not cwd.is_dir():
        raise ValueError("cwd must be an existing directory")

    started = time.perf_counter()
    settings_path = None
    actual_id = None
    actual_model = None
    stream_models = set()
    saw_assistant = False
    result = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=cwd,
            prefix="amp-council-", suffix=".settings.json", delete=False,
        ) as settings_file:
            settings_path = Path(settings_file.name)
            json.dump(_settings(), settings_file)

        options = AmpOptions(
            cwd=str(cwd), model=model if thread_id is None else None,
            continue_thread=thread_id, executor="local", visibility="private",
            no_archive_after_execute=True, settings_file=str(settings_path),
            env=dict(_ENV), thinking=False, log_level="error", log_file=os.devnull,
        )

        async def input_messages():
            yield create_user_message(prompt, request_id=request_id)

        stream = _sdk_stream(input_messages() if request_id else prompt, options)
        try:
            async with asyncio.timeout(timeout_seconds):
                async for event in stream:
                    if event.type == "system" and event.subtype == "init":
                        if actual_id is not None:
                            raise AmpCallError("Duplicate system/init received")
                        identity = event.session_id
                        if not isinstance(identity, str) or not _THREAD_ID.fullmatch(identity):
                            raise AmpCallError("Invalid thread identity in system/init")
                        actual_id = identity
                        if on_thread is not None:
                            try:
                                on_thread(actual_id)
                            except Exception:
                                raise AmpCallError("on_thread callback failed") from None
                        if thread_id is not None and actual_id != thread_id:
                            raise AmpCallError("Continuation thread identity does not match requested thread")
                        if event.tools != []:
                            raise AmpCallError("Safety violation: system/init exposes tools; refusing to continue")
                        if event.mcp_servers != []:
                            raise AmpCallError("Safety violation: system/init exposes MCP servers; refusing to continue")
                    else:
                        if actual_id is None:
                            raise AmpCallError("Missing system/init before turn output")
                        if event.session_id != actual_id:
                            raise AmpCallError("Stream thread identity changed after system/init")
                        if result is not None:
                            raise AmpCallError("Unexpected output after terminal result")

                    payload = getattr(event, "message", None)
                    if getattr(event, "parent_tool_use_id", None) is not None or (
                        payload is not None and getattr(payload, "stop_reason", None) == "tool_use"
                    ):
                        raise AmpCallError("Safety violation: tool use was emitted")
                    for block in getattr(payload, "content", []):
                        if block.type in {"tool_use", "tool_result"}:
                            raise AmpCallError("Safety violation: tool content was emitted")
                    if getattr(event, "permission_denials", None):
                        raise AmpCallError("Amp reported permission denials")
                    if event.type == "assistant":
                        saw_assistant = True
                        returned_model = event.message.model
                        # None is allowed by the SDK schema and current CLI.
                        # A supplied but invalid/mismatching model still fails.
                        if returned_model is not None:
                            if not isinstance(returned_model, str) or not returned_model:
                                raise AmpCallError("Invalid model in assistant output")
                            if not _same_model(model, returned_model):
                                raise AmpCallError("Returned assistant model does not match requested model")
                            actual_model = returned_model
                            stream_models.add(returned_model)
                    elif event.type == "result":
                        if event.is_error or event.subtype != "success":
                            raise AmpCallError("Amp SDK returned an error result")
                        result = event
        finally:
            try:
                await stream.aclose()
            except asyncio.CancelledError:
                raise
            except Exception:
                raise AmpCallError("Amp stream cleanup failed; process termination is unconfirmed") from None

        if actual_id is None:
            raise AmpCallError("Missing system/init in Amp stream")
        if result is None:
            raise AmpCallError("Missing terminal result in Amp stream")
        if not saw_assistant:
            raise AmpCallError("Missing assistant output in Amp stream")
        verified_model = await _export_thread_model(
            thread_id=actual_id, cwd=cwd, settings_file=settings_path,
            timeout_seconds=timeout_seconds - (time.perf_counter() - started),
        )
        if not _same_model(model, verified_model):
            raise AmpCallError("Verified thread export model does not match requested model")
        if any(not _same_model(seen, verified_model) for seen in stream_models):
            raise AmpCallError("Assistant model does not match verified thread export model")
        if actual_model is None:
            actual_model = verified_model
        response = {
            "thread_id": actual_id, "model": actual_model, "text": result.result,
            "usage": result.usage.model_dump(exclude_none=True) if result.usage else {},
        }
    except TimeoutError:
        raise AmpCallTimeoutError("Amp call timed out; no retry was attempted") from None
    except (AmpCallError, asyncio.CancelledError):
        raise
    except Exception:
        raise AmpCallError("Amp SDK execution failed; raw diagnostics suppressed; no retry attempted") from None
    finally:
        if settings_path is not None:
            settings_path.unlink(missing_ok=True)

    response["duration_ms"] = round((time.perf_counter() - started) * 1000)
    return response

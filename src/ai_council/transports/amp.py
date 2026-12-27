"""Optional, fail-closed Amp SDK transport with lazy import and subprocess isolation."""

from __future__ import annotations

import asyncio
import json
import math
import os
import re
import shutil
import signal
import tempfile
import time
from collections.abc import AsyncIterator
from pathlib import Path
from types import FunctionType, SimpleNamespace

from ..config import ConfigurationError
from ..workspace import current_origin, validate_origin
from .base import (
    PromptBudgetError,
    TransportError,
    TransportRequest,
    TransportResponse,
    TransportTimeoutError,
    check_prompt_budget,
)

_SDK_VERSION = "0.1.20261125194018"
_THREAD_ID = re.compile(r"T-[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\Z")

# Only operating-system and approved corporate TLS/proxy plumbing is inherited,
# not API keys, debug switches, arbitrary AMP_* settings or provider credentials.
_OS_ENV_NAMES = (
    "PATH",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "PATHEXT",
    "USERPROFILE",
    "HOMEDRIVE",
    "HOMEPATH",
    "LOCALAPPDATA",
    "APPDATA",
    "TEMP",
    "TMP",
    "HOME",
    "LANG",
    "LC_ALL",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "NODE_EXTRA_CA_CERTS",
    "HTTPS_PROXY",
    "HTTP_PROXY",
    "NO_PROXY",
    "https_proxy",
    "http_proxy",
    "no_proxy",
)
_OS_ENV_ALLOWLIST = frozenset(_OS_ENV_NAMES)
_OS_ENV_ALLOWLIST_UPPER = frozenset(name.upper() for name in _OS_ENV_NAMES)


class AmpCallError(TransportError):
    """A safe-to-display Amp call failure; raw CLI/SDK diagnostics are omitted."""


class AmpCallTimeoutError(TransportTimeoutError):
    """The Amp call timed out; local stream/process cleanup has been attempted."""


AmpPromptBudgetError = PromptBudgetError


def _load_sdk():
    """Lazily import ``amp_sdk`` or raise ``ConfigurationError`` with install instructions."""
    try:
        import amp_sdk
        from amp_sdk import AmpOptions, create_user_message
        from amp_sdk import core as sdk_core
    except ImportError as exc:
        raise ConfigurationError(
            "Amp transport requires the optional 'amp' extra: pip install 'ai-council-cli[amp]'"
        ) from exc
    return amp_sdk, AmpOptions, sdk_core, create_user_message


def _env(origin: str) -> dict[str, str]:
    return {
        "AMP_URL": origin,
        "AMP_SKIP_UPDATE_CHECK": "1",
        "AMP_REMOTE_CONTROL_TERMINAL": "0",
    }


def _settings(origin: str) -> dict:
    return {
        "amp.url": origin,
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


def _child_environment(origin: str, _options: object = None) -> dict[str, str]:
    if os.name == "nt":
        inherited = {key: value for key, value in os.environ.items() if key.upper() in _OS_ENV_ALLOWLIST_UPPER}
    else:
        inherited = {key: value for key, value in os.environ.items() if key in _OS_ENV_ALLOWLIST}
    return {**inherited, **_env(origin)}


def find_cli() -> Path:
    """Locate the existing ``amp`` CLI executable on ``PATH`` without managed downloads."""
    executable = shutil.which("amp")
    if not executable:
        raise AmpCallError("The existing Amp CLI is not available on PATH")
    path = Path(executable)
    if os.name == "nt" and path.suffix.lower() in {".cmd", ".ps1", ".bat"}:
        path = path.parent / "node_modules" / "@ampcode" / "cli" / "bin" / "amp.exe"
        if not path.is_file():
            raise AmpCallError("Cannot resolve the existing Amp Windows native executable")
    return path


def _cli_command(origin: str) -> list[str]:
    if not origin:
        raise AmpCallError("No valid Amp workspace origin configured; run setup first.")
    return [str(find_cli())]


async def _stop_process(proc) -> None:
    if proc.returncode is not None:
        return
    try:
        if os.name == "nt":
            system_root = os.environ.get("SYSTEMROOT", r"C:\Windows")
            killer = await asyncio.create_subprocess_exec(
                str(Path(system_root) / "System32" / "taskkill.exe"),
                "/PID",
                str(proc.pid),
                "/T",
                "/F",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                env=_child_environment(""),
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
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        await asyncio.wait_for(proc.wait(), 5)


async def _sdk_stream(
    prompt,
    options,
    *,
    origin: str,
    sdk_module=None,
    sdk_core=None,
) -> AsyncIterator:
    """Keep SDK parsing/options while isolating all launch behavior to this invocation."""
    if sdk_module is None or sdk_core is None:
        sdk_module, _amp_options, sdk_core, _create_user_message = _load_sdk()
    if sdk_module.__version__ != _SDK_VERSION:
        raise AmpCallError("Amp SDK version changed; review the safety adapter before use")
    proc = None
    tasks: list[asyncio.Task] = []

    async def launch(*args, **kwargs):
        nonlocal proc
        args = (
            *args,
            "--no-ide",
            "--no-notifications",
            "--no-remote-control-terminal",
            "--executor",
            "local",
        )
        kwargs["stderr"] = asyncio.subprocess.DEVNULL
        kwargs["limit"] = 2 * 1024 * 1024
        if os.name != "nt":
            kwargs["start_new_session"] = True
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

    globals_copy = dict(sdk_core.execute.__globals__)
    globals_copy.update(
        asyncio=SimpleNamespace(
            create_subprocess_exec=launch,
            create_task=create_task,
            subprocess=asyncio.subprocess,
            CancelledError=asyncio.CancelledError,
        ),
        os=SimpleNamespace(environ={}, getcwd=os.getcwd),
        _find_amp_cli=lambda: _cli_command(origin),
        _build_environment_variables=lambda opt: _child_environment(origin, opt),
        _kill_process=_stop_process,
    )
    adapted = FunctionType(sdk_core.execute.__code__, globals_copy)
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
    *,
    thread_id: str,
    cwd: Path,
    settings_file: Path,
    timeout_seconds: float,
    origin: str,
) -> str:
    """Verify ``export.id`` and ``export.meta.threadModel.model`` via read-only CLI export."""
    if not _THREAD_ID.fullmatch(thread_id):
        raise AmpCallError("Invalid thread identity for model verification")
    if timeout_seconds <= 0:
        raise AmpCallTimeoutError("No time remains for thread model verification")
    proc = None
    communication = None
    try:
        async with asyncio.timeout(min(timeout_seconds, 30.0)):
            kwargs: dict = {
                "stdin": asyncio.subprocess.DEVNULL,
                "stdout": asyncio.subprocess.PIPE,
                "stderr": asyncio.subprocess.DEVNULL,
                "cwd": str(cwd),
                "env": _child_environment(origin),
            }
            if os.name != "nt":
                kwargs["start_new_session"] = True
            spawning = asyncio.create_task(
                asyncio.create_subprocess_exec(
                    *_cli_command(origin),
                    "threads",
                    "export",
                    thread_id,
                    "--settings-file",
                    str(settings_file),
                    "--no-ide",
                    "--no-notifications",
                    "--no-remote-control-terminal",
                    "--log-level",
                    "error",
                    "--log-file",
                    os.devnull,
                    **kwargs,
                )
            )
            try:
                proc = await asyncio.shield(spawning)
            except asyncio.CancelledError:
                proc = await spawning
                raise
            communication = asyncio.create_task(proc.communicate())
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
                except BaseException:  # noqa: BLE001
                    communication.cancel()
                    await asyncio.gather(communication, return_exceptions=True)
                    raise AmpCallError("Thread model export cleanup failed") from None


class AmpTransport:
    """Isolated, fail-closed Amp SDK transport for ``LLMTransport``."""

    def __init__(self, origin: str = "") -> None:
        self.origin = validate_origin(origin) if origin else current_origin()

    async def invoke(self, request: TransportRequest) -> TransportResponse:
        """Run one text-only turn via the optional ``amp_sdk`` package."""
        check_prompt_budget(request.prompt)
        effective_prompt = (
            f"{request.system_role}\n\n{request.prompt}"
            if (request.system_role and request.thread_id is None)
            else request.prompt
        )
        if effective_prompt != request.prompt:
            check_prompt_budget(effective_prompt)

        if not isinstance(request.model, str) or not request.model or any(c.isspace() for c in request.model):
            raise ValueError("model must be an explicit model identifier")
        if request.thread_id is None and (request.model.count("/") != 1 or not all(request.model.split("/"))):
            raise ValueError("New threads require a provider/model identifier")
        if request.thread_id is not None and (
            not isinstance(request.thread_id, str) or not _THREAD_ID.fullmatch(request.thread_id)
        ):
            raise ValueError("thread_id must be an actual T-UUID, never a latest-thread selector")
        if not isinstance(request.timeout_seconds, (int, float)) or (
            not math.isfinite(request.timeout_seconds) or request.timeout_seconds <= 0
        ):
            raise ValueError("timeout_seconds must be finite and positive")
        if request.request_id is not None and (
            not isinstance(request.request_id, str)
            or not request.request_id.strip()
            or len(request.request_id) > 256
        ):
            raise ValueError("request_id must be a non-empty string of at most 256 characters")

        cwd = Path(request.cwd if request.cwd is not None else Path.cwd()).resolve(strict=True)
        if not cwd.is_dir():
            raise ValueError("cwd must be an existing directory")

        sdk_module, AmpOptions, sdk_core, create_user_message = _load_sdk()

        started = time.perf_counter()
        settings_path: Path | None = None
        actual_id: str | None = None
        actual_model: str | None = None
        stream_models: set[str] = set()
        saw_assistant = False
        result = None

        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=cwd,
                prefix="amp-council-",
                suffix=".settings.json",
                delete=False,
            ) as settings_file:
                settings_path = Path(settings_file.name)
                json.dump(_settings(self.origin), settings_file)

            options = AmpOptions(
                cwd=str(cwd),
                model=request.model if request.thread_id is None else None,
                continue_thread=request.thread_id,
                executor="local",
                visibility="private",
                no_archive_after_execute=True,
                settings_file=str(settings_path),
                env=dict(_env(self.origin)),
                thinking=False,
                log_level="error",
                log_file=os.devnull,
            )

            async def input_messages():
                yield create_user_message(effective_prompt, request_id=request.request_id)

            stream = _sdk_stream(
                input_messages() if request.request_id else effective_prompt,
                options,
                origin=self.origin,
                sdk_module=sdk_module,
                sdk_core=sdk_core,
            )
            try:
                async with asyncio.timeout(request.timeout_seconds):
                    async for event in stream:
                        if event.type == "system" and event.subtype == "init":
                            if actual_id is not None:
                                raise AmpCallError("Duplicate system/init received")
                            identity = event.session_id
                            if not isinstance(identity, str) or not _THREAD_ID.fullmatch(identity):
                                raise AmpCallError("Invalid thread identity in system/init")
                            actual_id = identity
                            if request.on_thread is not None:
                                try:
                                    request.on_thread(actual_id)
                                except Exception:  # noqa: BLE001
                                    raise AmpCallError("on_thread callback failed") from None
                            if request.thread_id is not None and actual_id != request.thread_id:
                                raise AmpCallError("Continuation thread identity does not match requested thread")
                            if event.tools != []:
                                raise AmpCallError(
                                    "Safety violation: system/init exposes tools; refusing to continue"
                                )
                            if event.mcp_servers != []:
                                raise AmpCallError(
                                    "Safety violation: system/init exposes MCP servers; refusing to continue"
                                )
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
                        for block in getattr(payload, "content", None) or ():
                            if block.type in {"tool_use", "tool_result"}:
                                raise AmpCallError("Safety violation: tool content was emitted")
                        if getattr(event, "permission_denials", None):
                            raise AmpCallError("Amp reported permission denials")
                        if event.type == "assistant":
                            saw_assistant = True
                            returned_model = event.message.model
                            if returned_model is not None:
                                if not isinstance(returned_model, str) or not returned_model:
                                    raise AmpCallError("Invalid model in assistant output")
                                if not _same_model(request.model, returned_model):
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
                except Exception:  # noqa: BLE001
                    raise AmpCallError(
                        "Amp stream cleanup failed; process termination is unconfirmed"
                    ) from None

            if actual_id is None:
                raise AmpCallError("Missing system/init in Amp stream")
            if result is None:
                raise AmpCallError("Missing terminal result in Amp stream")
            if not saw_assistant:
                raise AmpCallError("Missing assistant output in Amp stream")

            verified_model = await _export_thread_model(
                thread_id=actual_id,
                cwd=cwd,
                settings_file=settings_path,
                timeout_seconds=request.timeout_seconds - (time.perf_counter() - started),
                origin=self.origin,
            )
            if not _same_model(request.model, verified_model):
                raise AmpCallError("Verified thread export model does not match requested model")
            if any(not _same_model(seen, verified_model) for seen in stream_models):
                raise AmpCallError("Assistant model does not match verified thread export model")
            if actual_model is None:
                actual_model = verified_model

            usage = result.usage.model_dump(exclude_none=True) if result.usage else {}
            updated_history = [dict(turn) for turn in request.history]
            updated_history.append({"role": "user", "content": request.prompt})
            updated_history.append({"role": "assistant", "content": result.result})
            duration_ms = round((time.perf_counter() - started) * 1000)
            return TransportResponse(
                thread_id=actual_id,
                model=actual_model,
                text=result.result,
                usage=usage,
                duration_ms=duration_ms,
                history=updated_history,
            )
        except TimeoutError:
            raise AmpCallTimeoutError("Amp call timed out; no retry was attempted") from None
        except (AmpCallError, asyncio.CancelledError):
            raise
        except Exception:  # noqa: BLE001
            raise AmpCallError("Amp SDK execution failed; raw diagnostics suppressed; no retry attempted") from None
        finally:
            if settings_path is not None:
                settings_path.unlink(missing_ok=True)

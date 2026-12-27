"""Tests for optional Amp SDK transport using synthetic SDK stubs only."""

from __future__ import annotations

import asyncio
import builtins
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass
from pathlib import Path
from types import FunctionType, ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from ai_council.config import ConfigurationError
from ai_council.transports import (
    AmpTransport,
    LLMTransport,
    PromptBudgetError,
    TransportError,
    TransportRequest,
    TransportTimeoutError,
)
from ai_council.transports.amp import (
    AmpCallError,
    AmpCallTimeoutError,
    _child_environment,
    _stop_process,
)

TID = "T-00000000-0000-4000-8000-000000000001"
OTHER_TID = "T-00000000-0000-4000-8000-000000000002"
ORIGIN = "https://ampcode.com"
MODEL = "synthetic/test-model"


async def _synthetic_execute(prompt, options):
    cmd = _find_amp_cli()  # noqa: F821
    args = [
        *cmd,
        "--execute",
        "--stream-json",
        "--no-archive-after-execute",
        "--executor",
        options.executor or "default",
        "--visibility",
        options.visibility or "default",
    ]
    if options.model:
        args.extend(["--model", options.model])
    if not isinstance(prompt, str):
        args.append("--stream-json-input")
    env = _build_environment_variables(options)  # noqa: F821
    if os.environ.get("AMP_DEBUG"):
        env["AMP_DEBUG"] = os.environ["AMP_DEBUG"]
    proc = await asyncio.create_subprocess_exec(
        *args,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )
    try:
        if not isinstance(prompt, str):
            async for item in prompt:
                payload = {"request_id": item.request_id, "text": item.message.content[0].text}
                proc.stdin.write((json.dumps(payload) + "\n").encode("utf-8"))
                await proc.stdin.drain()
        while True:
            line = await proc.stdout.readline()
            if not line:
                break
            raw = json.loads(line.decode("utf-8"))
            if raw.get("type") == "system" or "tools" in raw:
                yield SystemMessage(**raw)  # noqa: F821
            elif "result" in raw:
                yield ResultMessage(**raw)  # noqa: F821
            elif raw.get("message", {}).get("role") == "user":
                yield UserMessage(**raw)  # noqa: F821
            else:
                yield AssistantMessage(**raw)  # noqa: F821
    finally:
        await _kill_process(proc)  # noqa: F821


def _make_fake_amp_sdk():
    """Create a synthetic amp_sdk module tree matching amp_sdk 0.1.20261125194018."""

    @dataclass
    class _Usage:
        input_tokens: int = 0
        output_tokens: int = 0

        def model_dump(self, exclude_none: bool = True) -> dict:
            data = {"input_tokens": self.input_tokens, "output_tokens": self.output_tokens}
            return {k: v for k, v in data.items() if not exclude_none or v is not None}

    class _BaseModel:
        def __init__(self, **kwargs):
            for key, value in kwargs.items():
                setattr(self, key, value)
            self._raw = kwargs

        def model_dump_json(self) -> str:
            return json.dumps(self._raw)

    class SystemMessage(_BaseModel):
        type = "system"
        subtype = "init"

    class AssistantMessage(_BaseModel):
        type = "assistant"

        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            msg = kwargs.get("message", {})
            if isinstance(msg, dict):
                content = [
                    SimpleNamespace(**block) if isinstance(block, dict) else block
                    for block in msg.get("content", [])
                ]
                self.message = SimpleNamespace(
                    model=msg.get("model"),
                    content=content,
                    stop_reason=msg.get("stop_reason"),
                )

    class UserMessage(_BaseModel):
        type = "user"

        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            msg = kwargs.get("message", {})
            if isinstance(msg, dict):
                content = [
                    SimpleNamespace(**block) if isinstance(block, dict) else block
                    for block in msg.get("content", [])
                ]
                self.message = SimpleNamespace(
                    role=msg.get("role", "user"),
                    content=content,
                )

    class ResultMessage(_BaseModel):
        type = "result"
        subtype = "success"
        is_error = False

        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            usage = kwargs.get("usage")
            self.usage = _Usage(**usage) if isinstance(usage, dict) else usage

    class ErrorResultMessage(_BaseModel):
        type = "result"
        subtype = "error_during_execution"
        is_error = True

    class ProcessError(RuntimeError):
        def __init__(self, message: str, exit_code: int, stderr: str = ""):
            super().__init__(message)
            self.exit_code = exit_code
            self.stderr = stderr

    class AmpOptions:
        def __init__(
            self,
            *,
            cwd=None,
            model=None,
            mode=None,
            continue_thread=None,
            executor=None,
            visibility=None,
            no_archive_after_execute=False,
            settings_file=None,
            env=None,
            thinking=False,
            dangerously_allow_all=False,
            permissions=None,
            mcp_config=None,
            log_level=None,
            log_file=None,
        ):
            self.cwd = cwd
            self.model = model
            self.mode = mode
            self.continue_thread = continue_thread
            self.executor = executor
            self.visibility = visibility
            self.no_archive_after_execute = no_archive_after_execute
            self.settings_file = settings_file
            self.env = env
            self.thinking = thinking
            self.dangerously_allow_all = dangerously_allow_all
            self.permissions = permissions
            self.mcp_config = mcp_config
            self.log_level = log_level
            self.log_file = log_file

    def create_user_message(prompt: str, request_id: str | None = None):
        return SimpleNamespace(
            request_id=request_id,
            message=SimpleNamespace(content=[SimpleNamespace(type="text", text=prompt)]),
        )

    def _find_amp_cli():
        return ["amp"]

    def _build_environment_variables(_options):
        return {}

    async def _kill_process(proc):
        if proc.returncode is None:
            proc.kill()

    sdk_mod = ModuleType("amp_sdk")
    sdk_mod.__version__ = "0.1.20261125194018"
    sdk_mod.AmpOptions = AmpOptions
    sdk_mod.SystemMessage = SystemMessage
    sdk_mod.AssistantMessage = AssistantMessage
    sdk_mod.UserMessage = UserMessage
    sdk_mod.ResultMessage = ResultMessage
    sdk_mod.ErrorResultMessage = ErrorResultMessage
    sdk_mod.ProcessError = ProcessError
    sdk_mod.create_user_message = create_user_message

    core_mod = ModuleType("amp_sdk.core")
    core_mod.asyncio = asyncio
    core_mod.os = os
    core_mod.json = json
    core_mod._find_amp_cli = _find_amp_cli
    core_mod._build_environment_variables = _build_environment_variables
    core_mod._kill_process = _kill_process
    core_mod.SystemMessage = SystemMessage
    core_mod.AssistantMessage = AssistantMessage
    core_mod.UserMessage = UserMessage
    core_mod.ResultMessage = ResultMessage
    core_mod.execute = FunctionType(_synthetic_execute.__code__, core_mod.__dict__)
    sdk_mod.core = core_mod

    return sdk_mod, core_mod


FAKE_SDK, FAKE_CORE = _make_fake_amp_sdk()


def init(**changes):
    values = {"session_id": TID, "cwd": str(Path.cwd()), "tools": [], "mcp_servers": []}
    values.update(changes)
    return FAKE_SDK.SystemMessage(**values)


def assistant(**changes):
    values = {
        "session_id": TID,
        "message": {"model": MODEL, "content": [{"type": "text", "text": "synthetic answer"}]},
    }
    values.update(changes)
    return FAKE_SDK.AssistantMessage(**values)


def result(**changes):
    values = {
        "session_id": TID,
        "result": "synthetic answer",
        "duration_ms": 7,
        "num_turns": 1,
        "usage": {"input_tokens": 12, "output_tokens": 3},
    }
    values.update(changes)
    return FAKE_SDK.ResultMessage(**values)


class MissingAmpExtraTests(unittest.IsolatedAsyncioTestCase):
    async def test_import_does_not_import_amp_sdk_and_missing_extra_raises_config_error(self) -> None:
        self.assertNotIn("amp_sdk", sys.modules)
        self.assertTrue(issubclass(AmpCallTimeoutError, TransportTimeoutError))
        transport = AmpTransport(origin=ORIGIN)
        self.assertIsInstance(transport, LLMTransport)

        real_import = builtins.__import__

        def block_amp_sdk(name, *args, **kwargs):
            if name == "amp_sdk" or name.startswith("amp_sdk."):
                raise ModuleNotFoundError("No module named 'amp_sdk'")
            return real_import(name, *args, **kwargs)

        with (
            tempfile.TemporaryDirectory(prefix="amp-missing-test-") as tmp,
            patch.dict(sys.modules, {"amp_sdk": None, "amp_sdk.core": None}),
            patch("builtins.__import__", side_effect=block_amp_sdk),
            self.assertRaisesRegex(ConfigurationError, r"pip install 'ai-council-cli\[amp\]'"),
        ):
            await transport.invoke(TransportRequest(prompt="hello", model=MODEL, cwd=Path(tmp)))


class AmpTransportTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.sdk_patch = patch.dict(
            sys.modules,
            {"amp_sdk": FAKE_SDK, "amp_sdk.core": FAKE_CORE},
        )
        self.sdk_patch.start()
        self.addCleanup(self.sdk_patch.stop)

        self.temp = tempfile.TemporaryDirectory(prefix="amp-transport-test-")
        self.cwd = Path(self.temp.name).resolve()
        self.addCleanup(self.temp.cleanup)
        self.transport = AmpTransport(origin=ORIGIN)

        self.options = []
        self.inputs = []
        self.closed = False
        self.cancelled = False
        self.visited = []
        self.stream_factory = None
        self.events = [init(), assistant(), result()]

        async def fake_stream(prompt, options, **_kwargs):
            self.options.append(options)
            self.inputs.append(prompt)
            inner = None
            try:
                if self.stream_factory is not None:
                    inner = self.stream_factory()
                    async for event in inner:
                        yield event
                else:
                    for event in self.events:
                        self.visited.append(event)
                        if isinstance(event, Exception):
                            raise event
                        yield event
            except asyncio.CancelledError:
                self.cancelled = True
                raise
            finally:
                self.closed = True
                if inner is not None:
                    await inner.aclose()

        self.exporter = self.enterContext(
            patch("ai_council.transports.amp._export_thread_model", new=AsyncMock(return_value=MODEL))
        )
        self.sdk = self.enterContext(
            patch("ai_council.transports.amp._sdk_stream", side_effect=fake_stream)
        )
        self.no_process = self.enterContext(
            patch(
                "ai_council.transports.amp.asyncio.create_subprocess_exec",
                side_effect=AssertionError("Tests must not launch an actual subprocess"),
            )
        )

    async def invoke(self, **changes):
        params = {
            "prompt": "Synthetic code-only prompt",
            "model": MODEL,
            "thread_id": None,
            "cwd": self.cwd,
            "timeout_seconds": 1.0,
        }
        params.update(changes)
        return await self.transport.invoke(TransportRequest(**params))

    async def test_zero_tools_success_and_safe_options(self) -> None:
        observed: list[str] = []

        async def inspect_stream():
            options = self.options[-1]
            settings_path = Path(options.settings_file)
            self.assertEqual(settings_path.parent, self.cwd)
            settings = json.loads(settings_path.read_text(encoding="utf-8"))
            self.assertEqual(settings["amp.url"], ORIGIN)
            self.assertEqual(settings["amp.tools.enable"], [])
            self.assertEqual(settings["amp.tools.disable"], ["*"])
            self.assertEqual(settings["amp.mcpServers"], {})
            self.assertEqual(settings["amp.permissions"], [{"tool": "*", "action": "reject"}])
            self.assertFalse(settings["amp.dangerouslyAllowAll"])
            for event in self.events:
                yield event

        self.stream_factory = inspect_stream
        response = await self.invoke(on_thread=observed.append)
        self.assertEqual(observed, [TID])
        self.assertEqual(response.thread_id, TID)
        self.assertEqual(response.model, MODEL)
        self.assertEqual(response.text, "synthetic answer")
        self.assertEqual(response.usage["input_tokens"], 12)
        self.assertGreaterEqual(response.duration_ms, 0)
        self.assertEqual(
            response.history,
            [
                {"role": "user", "content": "Synthetic code-only prompt"},
                {"role": "assistant", "content": "synthetic answer"},
            ],
        )
        options = self.options[0]
        self.assertEqual(options.executor, "local")
        self.assertEqual(options.visibility, "private")
        self.assertTrue(options.no_archive_after_execute)
        self.assertFalse(options.thinking)
        self.assertEqual(options.log_file, os.devnull)
        self.assertTrue(self.closed)
        self.assertFalse(Path(options.settings_file).exists())

    async def test_continuation_uses_exact_thread_not_model_switch(self) -> None:
        response = await self.invoke(thread_id=TID)
        self.assertEqual(response.thread_id, TID)
        self.assertEqual(self.options[0].continue_thread, TID)
        self.assertIsNone(self.options[0].model)
        self.sdk.assert_called_once()

    async def test_continuation_mismatch_records_actual_then_fails_without_retry(self) -> None:
        self.events = [init(session_id=OTHER_TID), assistant()]
        observed: list[str] = []
        with self.assertRaisesRegex(AmpCallError, "Continuation thread identity"):
            await self.invoke(thread_id=TID, on_thread=observed.append)
        self.assertEqual(observed, [OTHER_TID])
        self.assertTrue(self.closed)
        self.sdk.assert_called_once()

    async def test_tool_and_mcp_exposure_and_tool_use_rejected(self) -> None:
        self.events = [init(tools=["server_tool"]), assistant()]
        with self.assertRaisesRegex(AmpCallError, "exposes tools"):
            await self.invoke()

        self.events = [init(mcp_servers=[{"name": "synthetic-server", "status": "denied"}])]
        with self.assertRaisesRegex(AmpCallError, "exposes MCP servers"):
            await self.invoke()

        self.events = [
            init(),
            assistant(
                message={
                    "model": MODEL,
                    "content": [{"type": "tool_use", "id": "t1", "name": "f", "input": {}}],
                }
            ),
        ]
        with self.assertRaisesRegex(TransportError, "tool content"):
            await self.invoke()

        self.events = [init(), assistant(parent_tool_use_id="fake-parent")]
        with self.assertRaisesRegex(TransportError, "tool use"):
            await self.invoke()

    async def test_error_result_and_sdk_failure_suppress_diagnostics(self) -> None:
        self.events = [
            init(),
            FAKE_SDK.ErrorResultMessage(
                session_id=TID, error="synthetic private error payload", duration_ms=1, num_turns=1
            ),
        ]
        with self.assertRaisesRegex(AmpCallError, "error result") as ctx:
            await self.invoke()
        self.assertNotIn("synthetic private error payload", str(ctx.exception))

        self.events = [
            init(),
            FAKE_SDK.ProcessError("synthetic raw exception", 1, stderr="synthetic raw stderr"),
        ]
        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            redirect_stdout(stdout),
            redirect_stderr(stderr),
            self.assertRaisesRegex(AmpCallError, "raw diagnostics suppressed") as ctx2,
        ):
            await self.invoke()
        self.assertNotIn("synthetic raw exception", str(ctx2.exception))
        self.assertNotIn("synthetic raw stderr", str(ctx2.exception))
        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(stderr.getvalue(), "")

    async def test_timeout_and_external_cancellation_cleanup(self) -> None:
        observed: list[str] = []

        async def stall():
            yield init()
            await asyncio.Event().wait()

        self.stream_factory = stall
        with self.assertRaisesRegex(TransportTimeoutError, "timed out"):
            await self.invoke(timeout_seconds=0.02, on_thread=observed.append)
        self.assertEqual(observed, [TID])
        self.assertTrue(self.cancelled)
        self.assertTrue(self.closed)
        self.assertEqual(list(self.cwd.iterdir()), [])

        ready = asyncio.Event()
        self.cancelled = False
        self.closed = False

        async def stall_cancel():
            yield init()
            ready.set()
            await asyncio.Event().wait()

        self.stream_factory = stall_cancel
        task = asyncio.create_task(self.invoke())
        await ready.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(self.closed)
        self.assertTrue(self.cancelled)

    async def test_oversized_and_invalid_inputs_rejected_before_sdk(self) -> None:
        with self.assertRaises(PromptBudgetError):
            await self.invoke(prompt="x" * 140_001)
        for bad in [
            {"thread_id": "last"},
            {"timeout_seconds": 0},
            {"prompt": " "},
            {"model": "no-slash"},
            {"model": "openrouter/anthropic/claude-sonnet-4-6"},
        ]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                await self.invoke(**bad)
        self.sdk.assert_not_called()
        self.assertEqual(list(self.cwd.iterdir()), [])

    async def test_none_payload_content_does_not_crash(self) -> None:
        self.events = [
            init(),
            FAKE_SDK.AssistantMessage(
                session_id=TID,
                message=SimpleNamespace(model=MODEL, content=None, stop_reason=None),
            ),
            result(),
        ]
        response = await self.invoke()
        self.assertEqual(response.text, "synthetic answer")

    async def test_request_id_uses_sdk_streaming_input(self) -> None:
        await self.invoke(request_id="synthetic-request-1")
        messages = [message async for message in self.inputs[0]]
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0].request_id, "synthetic-request-1")


class AmpAdapterIsolationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.sdk_patch = patch.dict(
            sys.modules,
            {"amp_sdk": FAKE_SDK, "amp_sdk.core": FAKE_CORE},
        )
        self.sdk_patch.start()
        self.addCleanup(self.sdk_patch.stop)

        self.temp = tempfile.TemporaryDirectory(prefix="amp-adapter-test-")
        self.cwd = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)
        self.transport = AmpTransport(origin=ORIGIN)

        self.proc = Mock(returncode=None, pid=999999)
        self.proc.stdin = Mock()
        self.proc.stdin.drain = AsyncMock()
        self.proc.stdin.wait_closed = AsyncMock()
        self.proc.stderr = None
        self.proc.stdout = Mock()
        self.proc.stdout.readline = AsyncMock(
            side_effect=[
                (init().model_dump_json() + "\n").encode(),
                (assistant().model_dump_json() + "\n").encode(),
                (result().model_dump_json() + "\n").encode(),
                b"",
            ]
        )

        async def wait():
            self.proc.returncode = 0
            return 0

        async def stop(proc):
            proc.returncode = -1

        self.proc.wait = AsyncMock(side_effect=wait)
        self.launch = self.enterContext(
            patch("ai_council.transports.amp.asyncio.create_subprocess_exec", new=AsyncMock(return_value=self.proc))
        )
        self.stop = self.enterContext(
            patch("ai_council.transports.amp._stop_process", new=AsyncMock(side_effect=stop))
        )
        self.enterContext(patch("ai_council.transports.amp.find_cli", return_value=Path("synthetic-amp")))
        self.enterContext(
            patch("ai_council.transports.amp._export_thread_model", new=AsyncMock(return_value=MODEL))
        )

    async def test_launch_isolates_globals_and_scrubs_env(self) -> None:
        original_asyncio = FAKE_CORE.execute.__globals__["asyncio"]
        with patch.dict(
            os.environ,
            {
                "AMP_URL": "https://invalid.example",
                "AMP_DEBUG": "1",
                "AMP_API_KEY": "synthetic-secret",
                "HTTPS_PROXY": "http://synthetic-proxy.invalid:8080",
            },
            clear=True,
        ):
            res = await self.transport.invoke(
                TransportRequest(prompt="hi", model=MODEL, cwd=self.cwd, timeout_seconds=1.0)
            )
        self.assertEqual(res.thread_id, TID)
        args, kwargs = self.launch.call_args
        for flag in ["--no-ide", "--no-notifications", "--no-remote-control-terminal"]:
            self.assertIn(flag, args)
        self.assertEqual(kwargs["stderr"], asyncio.subprocess.DEVNULL)
        self.assertEqual(
            kwargs["env"],
            {
                "HTTPS_PROXY": "http://synthetic-proxy.invalid:8080",
                "AMP_URL": ORIGIN,
                "AMP_SKIP_UPDATE_CHECK": "1",
                "AMP_REMOTE_CONTROL_TERMINAL": "0",
            },
        )
        self.assertIs(FAKE_CORE.execute.__globals__["asyncio"], original_asyncio)

    async def test_unreviewed_sdk_version_fails_before_process_creation(self) -> None:
        with (
            patch.object(FAKE_SDK, "__version__", "synthetic-future-version"),
            self.assertRaisesRegex(AmpCallError, "SDK version changed"),
        ):
            await self.transport.invoke(
                TransportRequest(prompt="hi", model=MODEL, cwd=self.cwd, timeout_seconds=1.0)
            )
        self.launch.assert_not_awaited()

    async def test_already_exited_process_does_not_kill(self) -> None:
        proc = Mock(returncode=0, pid=999999)
        await _stop_process(proc)
        proc.kill.assert_not_called()

    def test_child_environment_does_not_duplicate_case_insensitive_proxy_vars(self) -> None:
        class _CaseInsensitiveEnv(dict):
            def __contains__(self, key: object) -> bool:
                return isinstance(key, str) and any(k.upper() == key.upper() for k in self)

            def __getitem__(self, key: str) -> str:
                for k, v in self.items():
                    if k.upper() == key.upper():
                        return v
                raise KeyError(key)

        win_env = _CaseInsensitiveEnv(
            {
                "AMP_API_KEY": "synthetic-secret",
                "HTTPS_PROXY": "http://synthetic-proxy.invalid:8080",
                "SystemRoot": r"C:\Windows",
            }
        )
        with patch("ai_council.transports.amp.os", SimpleNamespace(name="nt", environ=win_env)):
            self.assertEqual(
                _child_environment(ORIGIN),
                {
                    "HTTPS_PROXY": "http://synthetic-proxy.invalid:8080",
                    "SystemRoot": r"C:\Windows",
                    "AMP_URL": ORIGIN,
                    "AMP_SKIP_UPDATE_CHECK": "1",
                    "AMP_REMOTE_CONTROL_TERMINAL": "0",
                },
            )

        posix_env = {"https_proxy": "http://lower.invalid:8080", "AMP_API_KEY": "synthetic-secret"}
        with patch("ai_council.transports.amp.os", SimpleNamespace(name="posix", environ=posix_env)):
            self.assertEqual(
                _child_environment(ORIGIN),
                {
                    "https_proxy": "http://lower.invalid:8080",
                    "AMP_URL": ORIGIN,
                    "AMP_SKIP_UPDATE_CHECK": "1",
                    "AMP_REMOTE_CONTROL_TERMINAL": "0",
                },
            )


class AmpExportVerificationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.sdk_patch = patch.dict(
            sys.modules,
            {"amp_sdk": FAKE_SDK, "amp_sdk.core": FAKE_CORE},
        )
        self.sdk_patch.start()
        self.addCleanup(self.sdk_patch.stop)

        self.temp = tempfile.TemporaryDirectory(prefix="amp-export-test-")
        self.cwd = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)
        self.transport = AmpTransport(origin=ORIGIN)

        self.events = [init(), assistant(message={"content": []}), result()]
        self.export_data = {
            "id": TID,
            "meta": {"threadModel": {"model": MODEL, "reasoningEffort": "low"}},
            "agentMode": "not-model-evidence",
        }
        self.proc = Mock(returncode=None, pid=999999)
        self.stopped = asyncio.Event()

        async def fake_stream(_prompt, _options, **_kwargs):
            for event in self.events:
                yield event

        async def communicate():
            self.proc.returncode = 0
            return json.dumps(self.export_data).encode(), None

        async def stop(proc):
            if proc.returncode is None:
                proc.returncode = -1
            self.stopped.set()

        self.proc.communicate = AsyncMock(side_effect=communicate)
        self.enterContext(patch("ai_council.transports.amp._sdk_stream", side_effect=fake_stream))
        self.enterContext(patch("ai_council.transports.amp.find_cli", return_value=Path("synthetic-amp")))
        self.launch = self.enterContext(
            patch("ai_council.transports.amp.asyncio.create_subprocess_exec", new=AsyncMock(return_value=self.proc))
        )
        self.enterContext(patch("ai_council.transports.amp._stop_process", new=AsyncMock(side_effect=stop)))

    async def test_export_verifies_identity_and_model(self) -> None:
        res = await self.transport.invoke(
            TransportRequest(prompt="hi", model=MODEL, thread_id=TID, cwd=self.cwd, timeout_seconds=1.0)
        )
        self.assertEqual(res.model, MODEL)
        args, _ = self.launch.call_args
        self.assertEqual(args[:4], ("synthetic-amp", "threads", "export", TID))

        self.export_data["meta"]["threadModel"]["model"] = "synthetic/wrong-model"
        with self.assertRaisesRegex(AmpCallError, "export model does not match"):
            await self.transport.invoke(
                TransportRequest(prompt="hi", model=MODEL, thread_id=TID, cwd=self.cwd, timeout_seconds=1.0)
            )

        self.export_data = {"id": OTHER_TID, "meta": {"threadModel": {"model": MODEL}}}
        with self.assertRaisesRegex(AmpCallError, "export identity does not match"):
            await self.transport.invoke(
                TransportRequest(prompt="hi", model=MODEL, thread_id=TID, cwd=self.cwd, timeout_seconds=1.0)
            )


if __name__ == "__main__":
    unittest.main()

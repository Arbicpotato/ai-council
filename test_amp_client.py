"""Synthetic SDK streams only: these tests cannot start Amp or paid inference."""

import asyncio
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

from amp_sdk import (
    AssistantMessage, ErrorResultMessage, ProcessError, ResultMessage,
    SystemMessage, UserMessage,
)

import amp_client
from amp_client import AmpCallError, AmpCallTimeoutError, call_amp
from workspace import AMP_URL


ROOT = Path(__file__).resolve().parent
TID = "T-00000000-0000-4000-8000-000000000001"
OTHER_TID = "T-00000000-0000-4000-8000-000000000002"
MODEL = "synthetic/test-model"


def init(**changes):
    values = dict(session_id=TID, cwd=str(ROOT), tools=[], mcp_servers=[])
    values.update(changes)
    return SystemMessage(**values)


def assistant(**changes):
    values = dict(session_id=TID, message={
        "model": MODEL, "content": [{"type": "text", "text": "synthetic answer"}],
    })
    values.update(changes)
    return AssistantMessage(**values)


def result(**changes):
    values = dict(session_id=TID, result="synthetic answer", duration_ms=7,
                  num_turns=1, usage={"input_tokens": 12, "output_tokens": 3})
    values.update(changes)
    return ResultMessage(**values)


class CallAmpTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="amp-client-test-")
        self.cwd = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)
        self.options = []
        self.inputs = []
        self.closed = False
        self.cancelled = False
        self.visited = []
        self.stream_factory = None
        self.events = [init(), assistant(), result()]

        async def fake_stream(prompt, options):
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

        self.real_export_model = amp_client._export_thread_model
        self.exporter = self.enterContext(patch(
            "amp_client._export_thread_model", new=AsyncMock(return_value=MODEL),
        ))
        self.sdk = self.enterContext(patch("amp_client._sdk_stream", side_effect=fake_stream))
        # A second independent guard prevents accidental real subprocess startup.
        self.no_process = self.enterContext(patch(
            "amp_client.asyncio.create_subprocess_exec",
            side_effect=AssertionError("Tests must not launch an actual subprocess"),
        ))

    async def call(self, **changes):
        args = dict(prompt="Synthetic code-only prompt", model=MODEL, thread_id=None,
                    cwd=self.cwd, timeout_seconds=1)
        args.update(changes)
        return await call_amp(**args)

    async def test_zero_tools_success_and_safe_options(self):
        observed = []

        async def inspect_stream():
            options = self.options[-1]
            settings_path = Path(options.settings_file)
            self.assertEqual(settings_path.parent, self.cwd)
            settings = json.loads(settings_path.read_text(encoding="utf-8"))
            self.assertEqual(settings["amp.url"], AMP_URL)
            self.assertEqual(settings["amp.tools.enable"], [])
            self.assertEqual(settings["amp.tools.disable"], ["*"])
            self.assertEqual(settings["amp.mcpServers"], {})
            self.assertEqual(settings["amp.mcpPermissions"], [
                {"matches": {"command": "*"}, "action": "reject"},
                {"matches": {"url": "*"}, "action": "reject"},
            ])
            self.assertEqual(settings["amp.permissions"], [{"tool": "*", "action": "reject"}])
            self.assertFalse(settings["amp.dangerouslyAllowAll"])
            self.assertFalse(settings["amp.notifications.enabled"])
            self.assertFalse(settings["amp.notifications.system.enabled"])
            self.assertEqual(settings["amp.updates.mode"], "disabled")
            for event in self.events:
                yield event

        self.stream_factory = inspect_stream
        response = await self.call(on_thread=observed.append)
        self.assertEqual(observed, [TID])
        self.assertEqual(set(response), {"thread_id", "model", "text", "usage", "duration_ms"})
        self.assertEqual(response["thread_id"], TID)
        self.assertEqual(response["model"], MODEL)
        self.assertEqual(response["text"], "synthetic answer")
        self.assertEqual(response["usage"]["input_tokens"], 12)
        self.assertIsInstance(response["duration_ms"], int)
        self.assertGreaterEqual(response["duration_ms"], 0)
        options = self.options[0]
        self.assertEqual(options.cwd, str(self.cwd))
        self.assertEqual(options.model, MODEL)
        self.assertIsNone(options.mode)
        self.assertIsNone(options.continue_thread)
        self.assertEqual(options.visibility, "private")
        self.assertEqual(options.executor, "local")
        self.assertTrue(options.no_archive_after_execute)
        self.assertFalse(options.dangerously_allow_all)
        self.assertFalse(options.thinking)
        self.assertIsNone(options.permissions)  # prevents SDK temp overlays outside cwd
        self.assertIsNone(options.mcp_config)
        self.assertEqual(options.env, {
            "AMP_URL": AMP_URL, "AMP_SKIP_UPDATE_CHECK": "1",
            "AMP_REMOTE_CONTROL_TERMINAL": "0",
        })
        self.assertEqual(options.log_file, os.devnull)
        self.assertTrue(self.closed)
        self.assertFalse(Path(options.settings_file).exists())
        self.no_process.assert_not_called()

    async def test_continuation_uses_exact_thread_not_model_switch(self):
        response = await self.call(thread_id=TID)
        self.assertEqual(response["thread_id"], TID)
        self.assertEqual(self.options[0].continue_thread, TID)
        self.assertIsNone(self.options[0].model)
        self.sdk.assert_called_once()

    async def test_continuation_mismatch_records_actual_then_fails_without_retry(self):
        self.events = [init(session_id=OTHER_TID), assistant()]
        observed = []
        with self.assertRaisesRegex(AmpCallError, "Continuation thread identity"):
            await self.call(thread_id=TID, on_thread=observed.append)
        self.assertEqual(observed, [OTHER_TID])
        self.assertEqual(len(self.visited), 1)
        self.assertTrue(self.closed)
        self.sdk.assert_called_once()

    async def test_callback_is_prompt_and_survives_later_sdk_failure(self):
        observed = []

        async def fail_later():
            yield init()
            self.assertEqual(observed, [TID])
            raise ProcessError("synthetic private diagnostic", 1, stderr="synthetic stderr")

        self.stream_factory = fail_later
        with self.assertRaisesRegex(AmpCallError, "raw diagnostics suppressed") as ctx:
            await self.call(on_thread=observed.append)
        self.assertNotIn("synthetic private diagnostic", str(ctx.exception))
        self.assertNotIn("synthetic stderr", str(ctx.exception))
        self.assertTrue(self.closed)

    async def test_callback_failure_is_sanitized_and_closes_stream(self):
        with self.assertRaisesRegex(AmpCallError, "on_thread callback failed") as ctx:
            await self.call(on_thread=Mock(side_effect=ValueError("synthetic callback payload")))
        self.assertNotIn("synthetic callback payload", str(ctx.exception))
        self.assertTrue(self.closed)

    async def test_provider_prefix_may_be_omitted_in_actual_model(self):
        self.events[1] = assistant(message={"model": "test-model", "content": []})
        response = await self.call()
        self.assertEqual(response["model"], "test-model")

    async def test_provider_prefix_may_be_added_in_actual_model_on_resume(self):
        response = await self.call(thread_id=TID, model="test-model")
        self.assertEqual(response["model"], MODEL)

    async def test_model_mismatch_rejected_without_aliasing(self):
        for actual in ["synthetic/other-model", "other/test-model", "test-model-latest", "TEST-MODEL"]:
            with self.subTest(actual=actual):
                self.events = [init(), assistant(message={"model": actual, "content": []}), result()]
                with self.assertRaisesRegex(AmpCallError, "model does not match"):
                    await self.call()
                self.assertTrue(self.closed)

    async def test_every_assistant_model_is_checked(self):
        self.events = [init(), assistant(), assistant(message={"model": "other/model", "content": []})]
        with self.assertRaisesRegex(AmpCallError, "model does not match"):
            await self.call()

    async def test_server_tools_fail_closed_after_recording_identity(self):
        self.events = [init(tools=["server_tool"]), assistant()]
        observed = []
        with self.assertRaisesRegex(AmpCallError, "exposes tools"):
            await self.call(on_thread=observed.append)
        self.assertEqual(observed, [TID])
        self.assertEqual(len(self.visited), 1)
        self.assertTrue(self.closed)

    async def test_even_denied_mcp_server_is_not_zero_servers(self):
        self.events = [init(mcp_servers=[{"name": "synthetic-server", "status": "denied"}])]
        with self.assertRaisesRegex(AmpCallError, "exposes MCP servers"):
            await self.call()

    async def test_tool_use_and_tool_result_content_rejected(self):
        tool_event = assistant(message={"model": MODEL, "content": [{
            "type": "tool_use", "id": "fake-use", "name": "fake-tool", "input": {},
        }]})
        tool_result = UserMessage(session_id=TID, message={"role": "user", "content": [{
            "type": "tool_result", "tool_use_id": "fake-use", "content": "synthetic",
        }]})
        for event in [tool_event, tool_result]:
            with self.subTest(event_type=event.type):
                self.events = [init(), event]
                with self.assertRaisesRegex(AmpCallError, "tool content"):
                    await self.call()
                self.assertTrue(self.closed)

    async def test_tool_stop_reason_and_parent_reference_rejected(self):
        for event in [
            assistant(message={"model": MODEL, "content": [], "stop_reason": "tool_use"}),
            assistant(parent_tool_use_id="fake-parent"),
        ]:
            self.events = [init(), event]
            with self.assertRaisesRegex(AmpCallError, "tool use"):
                await self.call()

    async def test_error_result_is_clear_and_does_not_echo_payload(self):
        self.events = [init(), ErrorResultMessage(
            session_id=TID, error="synthetic private error payload", duration_ms=1, num_turns=1,
        )]
        with self.assertRaisesRegex(AmpCallError, "error result") as ctx:
            await self.call()
        self.assertNotIn("synthetic private error payload", str(ctx.exception))
        self.sdk.assert_called_once()
        self.assertTrue(self.closed)

    async def test_permission_denials_fail_even_on_success(self):
        self.events[-1] = result(permission_denials=["synthetic denied tool"])
        with self.assertRaisesRegex(AmpCallError, "permission denials") as ctx:
            await self.call()
        self.assertNotIn("synthetic denied tool", str(ctx.exception))

    async def test_missing_result(self):
        self.events = [init(), assistant()]
        with self.assertRaisesRegex(AmpCallError, "Missing terminal result"):
            await self.call()

    async def test_missing_init(self):
        for events in [[], [assistant(), result()]]:
            with self.subTest(count=len(events)):
                self.events = events
                with self.assertRaisesRegex(AmpCallError, "Missing system/init"):
                    await self.call()

    async def test_missing_assistant_output(self):
        self.events = [init(), result()]
        with self.assertRaisesRegex(AmpCallError, "Missing assistant output"):
            await self.call()
        self.exporter.assert_not_awaited()

    async def test_missing_stream_model_and_unverifiable_export_fails(self):
        self.events = [init(), assistant(message={"content": []}), result()]
        self.exporter.side_effect = AmpCallError("Missing verified model in thread export metadata")
        with self.assertRaisesRegex(AmpCallError, "Missing verified model"):
            await self.call()

    async def test_omitted_stream_model_with_verified_export_succeeds(self):
        self.events = [init(), assistant(message={"content": []}), result()]
        export = Mock(returncode=0)
        export.communicate = AsyncMock(return_value=(json.dumps({
            "id": TID, "meta": {"threadModel": {"model": MODEL, "reasoningEffort": "low"}},
        }).encode(), b""))
        with patch("amp_client.asyncio.create_subprocess_exec", new=AsyncMock(return_value=export)), \
                patch("amp_client._cli_command", return_value=["synthetic-amp.exe"]), \
                patch("amp_client._export_thread_model", new=self.real_export_model):
            response = await self.call()
        self.assertEqual(response["model"], MODEL)

    async def test_verified_metadata_mismatch_fails_even_with_matching_stream_model(self):
        self.exporter.return_value = "synthetic/wrong-model"
        with self.assertRaisesRegex(AmpCallError, "export model does not match"):
            await self.call()
        self.exporter.assert_awaited_once()

    async def test_invalid_init_identity_never_reaches_callback(self):
        self.events = [init(session_id="fake-session")]
        callback = Mock()
        with self.assertRaisesRegex(AmpCallError, "Invalid thread identity"):
            await self.call(on_thread=callback)
        callback.assert_not_called()

    async def test_later_identity_change_is_rejected(self):
        self.events = [init(), assistant(session_id=OTHER_TID)]
        with self.assertRaisesRegex(AmpCallError, "identity changed"):
            await self.call()

    async def test_duplicate_init_or_terminal_output_is_rejected(self):
        for events in [[init(), init()], [init(), assistant(), result(), result()]]:
            self.events = events
            with self.assertRaisesRegex(AmpCallError, "Duplicate|after terminal"):
                await self.call()

    async def test_missing_usage_returns_dict(self):
        self.events[-1] = result(usage=None)
        self.assertEqual((await self.call())["usage"], {})

    async def test_request_id_uses_sdk_streaming_input(self):
        await self.call(request_id="synthetic-request-1")
        messages = [message async for message in self.inputs[0]]
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0].request_id, "synthetic-request-1")
        self.assertEqual(messages[0].message.content[0].text, "Synthetic code-only prompt")

    async def test_timeout_cancels_and_closes_stream_preserving_init_id(self):
        observed = []

        async def stall():
            yield init()
            await asyncio.Event().wait()

        self.stream_factory = stall
        with self.assertRaisesRegex(AmpCallTimeoutError, "timed out"):
            await self.call(timeout_seconds=0.02, on_thread=observed.append)
        self.assertEqual(observed, [TID])
        self.assertTrue(self.cancelled)
        self.assertTrue(self.closed)
        self.sdk.assert_called_once()
        self.assertEqual(list(self.cwd.iterdir()), [])

    async def test_external_cancellation_is_not_swallowed(self):
        ready = asyncio.Event()

        async def stall():
            yield init()
            ready.set()
            await asyncio.Event().wait()

        self.stream_factory = stall
        task = asyncio.create_task(self.call())
        await ready.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(self.closed)
        self.assertTrue(self.cancelled)
        self.assertEqual(list(self.cwd.iterdir()), [])

    async def test_cleanup_failure_does_not_expose_raw_error(self):
        async def bad_cleanup():
            try:
                yield init(tools=["synthetic-tool"])
            finally:
                raise RuntimeError("synthetic cleanup detail")

        self.stream_factory = bad_cleanup
        with self.assertRaisesRegex(AmpCallError, "cleanup failed") as ctx:
            await self.call()
        self.assertNotIn("synthetic cleanup detail", str(ctx.exception))

    async def test_no_prompt_or_sdk_diagnostic_logging(self):
        self.events = [init(), ProcessError("synthetic raw exception", 1, stderr="synthetic raw stderr")]
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            with self.assertRaises(AmpCallError):
                await self.call()
        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(stderr.getvalue(), "")

    async def test_oversized_prompts_rejected_before_sdk(self):
        for case, prompt in [
            ("ascii", "x" * 140001),
            ("non_bmp", "\U0001f600" * 70001),
            ("mixed", "\U0001f600" * 70000 + "x"),
        ]:
            with self.subTest(case=case):
                with self.assertRaisesRegex(ValueError, "140000 UTF-16 code units.*reduce the source/peer payload"):
                    await self.call(prompt=prompt)
        self.sdk.assert_not_called()
        self.assertEqual(list(self.cwd.iterdir()), [])

    async def test_prompts_at_utf16_limit_are_accepted(self):
        for case, prompt in [
            ("ascii", "x" * 140000),
            ("non_bmp", "\U0001f600" * 70000),
            ("mixed", "x" * 139998 + "\U0001f600"),
        ]:
            with self.subTest(case=case):
                response = await self.call(prompt=prompt)
                self.assertEqual(response["text"], "synthetic answer")
                self.assertEqual(self.inputs[-1], prompt)
                self.assertTrue(self.closed)
                self.assertEqual(list(self.cwd.iterdir()), [])

    async def test_invalid_inputs_do_not_start_sdk(self):
        for change in [
            {"thread_id": "last"}, {"thread_id": True}, {"thread_id": ""},
            {"timeout_seconds": 0}, {"timeout_seconds": -1}, {"timeout_seconds": float("inf")},
            {"timeout_seconds": float("nan")}, {"prompt": " "}, {"model": "mode-not-model"},
            {"request_id": ""}, {"request_id": " "}, {"request_id": "x" * 257},
        ]:
            with self.subTest(change=change):
                with self.assertRaises(ValueError):
                    await self.call(**change)
        self.sdk.assert_not_called()
        self.assertEqual(list(self.cwd.iterdir()), [])


class SDKAdapterTests(unittest.IsolatedAsyncioTestCase):
    """Exercise the real installed SDK with a fake process, never Amp itself."""

    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="amp-adapter-test-")
        self.cwd = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)
        self.proc = Mock(returncode=None, pid=999999)
        self.proc.stdin = Mock()
        self.proc.stdin.drain = AsyncMock()
        self.proc.stdin.wait_closed = AsyncMock()
        self.proc.stderr = None
        self.proc.stdout.readline = AsyncMock(side_effect=[
            (init().model_dump_json() + "\n").encode(),
            (assistant().model_dump_json() + "\n").encode(),
            (result().model_dump_json() + "\n").encode(), b"",
        ])

        async def wait():
            self.proc.returncode = 0
            return 0

        async def stop(proc):
            proc.returncode = -1

        self.proc.wait = AsyncMock(side_effect=wait)
        self.launch = self.enterContext(patch(
            "amp_client.asyncio.create_subprocess_exec", new=AsyncMock(return_value=self.proc),
        ))
        self.stop = self.enterContext(patch("amp_client._stop_process", new=AsyncMock(side_effect=stop)))
        self.enterContext(patch("amp_client._cli_command", return_value=["synthetic-amp.exe"]))
        self.enterContext(patch("amp_client._export_thread_model", new=AsyncMock(return_value=MODEL)))

    async def call(self, **changes):
        args = dict(prompt="Synthetic input only", model=MODEL, thread_id=None,
                    cwd=self.cwd, timeout_seconds=1)
        args.update(changes)
        return await call_amp(**args)

    async def test_launch_adds_no_ide_and_discards_stderr_without_global_sdk_mutation(self):
        original_globals = amp_client._sdk_core.execute.__globals__
        original_asyncio = original_globals["asyncio"]
        response = await self.call()
        self.assertEqual(response["thread_id"], TID)
        args, kwargs = self.launch.call_args
        for flag in ["--no-ide", "--no-notifications", "--no-remote-control-terminal",
                     "--execute", "--stream-json", "--no-archive-after-execute"]:
            self.assertIn(flag, args)
        self.assertEqual(args[args.index("--executor") + 1], "local")
        self.assertEqual(args[args.index("--visibility") + 1], "private")
        self.assertEqual(args[args.index("--model") + 1], MODEL)
        self.assertNotIn("--dangerously-allow-all", args)
        self.assertEqual(kwargs["stderr"], asyncio.subprocess.DEVNULL)
        self.assertEqual(kwargs["env"]["AMP_URL"], AMP_URL)
        self.assertIs(original_globals["asyncio"], original_asyncio)
        self.assertEqual(list(self.cwd.iterdir()), [])

    async def test_streaming_request_id_reaches_sdk_stdin(self):
        await self.call(request_id="synthetic-sdk-request")
        args = self.launch.call_args.args
        self.assertIn("--stream-json-input", args)
        sent = json.loads(self.proc.stdin.write.call_args.args[0])
        self.assertEqual(sent["request_id"], "synthetic-sdk-request")

    async def test_large_echoed_prompt_survives_real_sdk_line_reader(self):
        prompt = "x" * 140000

        async def spawn(*args, **kwargs):
            reader = asyncio.StreamReader(limit=kwargs.get("limit", 65536))
            echoed = UserMessage(session_id=TID, message={
                "content": [{"type": "text", "text": prompt}],
            })
            for event in [init(), echoed, assistant(), result()]:
                reader.feed_data((event.model_dump_json() + "\n").encode())
            reader.feed_eof()
            self.proc.stdout = reader
            return self.proc

        self.launch.side_effect = spawn
        response = await self.call(prompt=prompt, request_id="synthetic-large-prompt")
        self.assertEqual(response["text"], "synthetic answer")
        self.assertEqual(response["thread_id"], TID)

    async def test_exposed_tools_terminate_fake_process_on_early_close(self):
        self.proc.stdout.readline.side_effect = [(init(tools=["synthetic-server-tool"]).model_dump_json() + "\n").encode()]
        with self.assertRaisesRegex(AmpCallError, "exposes tools"):
            await self.call()
        self.stop.assert_awaited_with(self.proc)
        self.assertIsNotNone(self.proc.returncode)
        self.assertEqual(list(self.cwd.iterdir()), [])

    async def test_timeout_terminates_fake_process(self):
        async def stall():
            await asyncio.Event().wait()

        self.proc.stdout.readline = AsyncMock(side_effect=stall)
        with self.assertRaises(AmpCallTimeoutError):
            await self.call(timeout_seconds=0.02)
        self.stop.assert_awaited_with(self.proc)
        self.assertIsNotNone(self.proc.returncode)

    async def test_unsafe_environment_values_cannot_override_approved_settings(self):
        # Synthetic values only. This does not inspect any existing secret values.
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch("amp_client.os.environ", {
            "AMP_URL": "https://invalid.example", "AMP_DEBUG": "1",
            "AMP_API_KEY": "synthetic-not-a-real-key", "UNRELATED_SECRET": "synthetic-only",
        }), redirect_stdout(stdout), redirect_stderr(stderr):
            await self.call()
        env = self.launch.call_args.kwargs["env"]
        self.assertEqual(env, {
            "AMP_URL": AMP_URL, "AMP_SKIP_UPDATE_CHECK": "1",
            "AMP_REMOTE_CONTROL_TERMINAL": "0",
        })
        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(stderr.getvalue(), "")

    async def test_corporate_network_plumbing_is_preserved_without_logging_or_credential_copy(self):
        networking = {
            "NODE_EXTRA_CA_CERTS": "synthetic-ca.pem",
            "HTTPS_PROXY": "http://synthetic-proxy.invalid:8080",
            "HTTP_PROXY": "http://synthetic-proxy.invalid:8081",
            "NO_PROXY": "synthetic-direct.invalid",
            "https_proxy": "http://synthetic-lowercase.invalid:8080",
            "http_proxy": "http://synthetic-lowercase.invalid:8081",
            "no_proxy": "synthetic-lowercase-direct.invalid",
        }
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch("amp_client.os.environ", {
            **networking, "AMP_URL": "https://invalid.example",
            "AMP_SKIP_UPDATE_CHECK": "0", "AMP_REMOTE_CONTROL_TERMINAL": "1",
            "AMP_API_KEY": "synthetic-not-a-real-key",
            "MODEL_API_KEY": "synthetic-not-a-real-key", "AMP_DEBUG": "1",
        }), redirect_stdout(stdout), redirect_stderr(stderr):
            await self.call()
        self.assertEqual(self.launch.call_args.kwargs["env"], {
            **networking, "AMP_URL": AMP_URL,
            "AMP_SKIP_UPDATE_CHECK": "1", "AMP_REMOTE_CONTROL_TERMINAL": "0",
        })
        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(stderr.getvalue(), "")

    async def test_timeout_during_spawn_still_acquires_and_stops_process(self):
        async def delayed_spawn(*_args, **_kwargs):
            # A synthetic scheduler delay, not a real child or model call.
            await asyncio.sleep(0.04)
            return self.proc

        self.launch.side_effect = delayed_spawn
        with self.assertRaises(AmpCallTimeoutError):
            await self.call(timeout_seconds=0.01)
        self.stop.assert_awaited_with(self.proc)
        self.assertIsNotNone(self.proc.returncode)

    async def test_unreviewed_sdk_version_fails_before_process_creation(self):
        with patch("amp_client.amp_sdk.__version__", "synthetic-future-version"):
            with self.assertRaisesRegex(AmpCallError, "SDK version changed"):
                await self.call()
        self.launch.assert_not_awaited()


class ExportVerificationTests(unittest.IsolatedAsyncioTestCase):
    """Public-call regressions with real export verification and fake CLI IO."""

    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="amp-export-test-")
        self.cwd = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)
        self.events = [init(), assistant(message={"content": []}), result()]
        self.export_data = {
            "id": TID, "meta": {"threadModel": {"model": MODEL, "reasoningEffort": "low"}},
            "agentMode": "not-model-evidence", "messages": ["synthetic private export body"],
        }
        self.proc = Mock(returncode=None, pid=999999)
        self.stopped = asyncio.Event()
        self.closed = False
        self.options = None

        async def fake_stream(_prompt, options):
            self.options = options
            try:
                for event in self.events:
                    yield event
            finally:
                self.closed = True

        async def communicate():
            self.proc.returncode = 0
            return json.dumps(self.export_data).encode(), None

        async def stop(proc):
            if proc.returncode is None:
                proc.returncode = -1
            self.stopped.set()

        self.proc.communicate = AsyncMock(side_effect=communicate)
        self.enterContext(patch("amp_client._sdk_stream", side_effect=fake_stream))
        self.enterContext(patch("amp_client._cli_command", return_value=["synthetic-native-amp.exe"]))
        self.launch = self.enterContext(patch(
            "amp_client.asyncio.create_subprocess_exec", new=AsyncMock(return_value=self.proc),
        ))
        self.stop = self.enterContext(patch("amp_client._stop_process", new=AsyncMock(side_effect=stop)))

    async def call(self, **changes):
        args = dict(prompt="Synthetic input", model=MODEL, thread_id=TID,
                    cwd=self.cwd, timeout_seconds=1)
        args.update(changes)
        return await call_amp(**args)

    async def test_export_uses_known_identity_same_settings_safe_env_and_read_only_command(self):
        observed = []
        response = await self.call(on_thread=observed.append)
        self.assertEqual(response["model"], MODEL)
        self.assertEqual(observed, [TID])
        self.assertEqual(set(response), {"thread_id", "model", "text", "usage", "duration_ms"})
        args, kwargs = self.launch.call_args
        self.assertEqual(args[:4], ("synthetic-native-amp.exe", "threads", "export", TID))
        self.assertEqual(args[args.index("--settings-file") + 1], self.options.settings_file)
        for flag in ["--no-ide", "--no-notifications", "--no-remote-control-terminal"]:
            self.assertIn(flag, args)
        self.assertNotIn("raw", args)
        self.assertNotIn("--execute", args)
        self.assertEqual(kwargs["stdin"], asyncio.subprocess.DEVNULL)
        self.assertEqual(kwargs["stderr"], asyncio.subprocess.DEVNULL)
        self.assertEqual(kwargs["cwd"], str(self.cwd))
        self.assertEqual(kwargs["env"]["AMP_URL"], AMP_URL)
        self.assertEqual(kwargs["env"]["AMP_SKIP_UPDATE_CHECK"], "1")
        self.launch.assert_awaited_once()
        self.assertTrue(self.closed)
        self.assertEqual(list(self.cwd.iterdir()), [])

    async def test_absent_or_malformed_export_model_never_uses_agent_mode_or_request(self):
        for meta in [None, {}, {"threadModel": MODEL}, {"threadModel": {}},
                     {"threadModel": {"model": None}}, {"threadModel": {"model": ""}},
                     {"threadModel": {"model": 123}}, {"threadModel": {"model": " "}}]:
            with self.subTest(meta=meta):
                self.export_data = {"id": TID, "meta": meta, "agentMode": MODEL}
                with self.assertRaisesRegex(AmpCallError, "Missing verified model"):
                    await self.call()

    async def test_wrong_export_model_fails_with_or_without_stream_model(self):
        self.export_data["meta"]["threadModel"]["model"] = "synthetic/wrong-model"
        for stream_assistant in [assistant(), assistant(message={"content": []})]:
            self.events = [init(), stream_assistant, result()]
            with self.assertRaisesRegex(AmpCallError, "export model does not match"):
                await self.call()

    async def test_every_supplied_stream_model_is_compared_to_verified_metadata(self):
        self.events = [init(),
                       assistant(message={"model": "first/test-model", "content": []}),
                       assistant(message={"model": MODEL, "content": []}), result()]
        with self.assertRaisesRegex(AmpCallError, "does not match verified thread export model"):
            await self.call(model="test-model")

    async def test_wrong_export_identity_fails_before_model_acceptance(self):
        self.export_data["id"] = OTHER_TID
        with self.assertRaisesRegex(AmpCallError, "export identity does not match"):
            await self.call()

    async def test_nonzero_exit_and_invalid_json_are_sanitized(self):
        stdout, stderr = io.StringIO(), io.StringIO()

        async def bad_exit():
            self.proc.returncode = 1
            return b"synthetic private CLI output", None

        self.proc.communicate.side_effect = bad_exit
        with redirect_stdout(stdout), redirect_stderr(stderr):
            with self.assertRaisesRegex(AmpCallError, "Thread model export failed"):
                await self.call()
        self.proc.returncode = 0
        self.proc.communicate.side_effect = None
        self.proc.communicate.return_value = (b"synthetic invalid JSON", None)
        with self.assertRaisesRegex(AmpCallError, "invalid JSON") as ctx:
            await self.call()
        self.assertNotIn("synthetic invalid JSON", str(ctx.exception))
        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(stderr.getvalue(), "")

    async def test_export_timeout_stops_process_and_preserves_callback(self):
        async def stall():
            await self.stopped.wait()
            return b"", None

        self.proc.communicate.side_effect = stall
        observed = []
        with self.assertRaises(AmpCallTimeoutError):
            await self.call(timeout_seconds=0.02, on_thread=observed.append)
        self.assertEqual(observed, [TID])
        self.assertTrue(self.stopped.is_set())
        self.assertIsNotNone(self.proc.returncode)
        self.launch.assert_awaited_once()
        self.assertEqual(list(self.cwd.iterdir()), [])

    async def test_cancellation_during_export_is_preserved_and_cleans_up(self):
        reading = asyncio.Event()

        async def stall():
            reading.set()
            await self.stopped.wait()
            return b"", None

        self.proc.communicate.side_effect = stall
        task = asyncio.create_task(self.call())
        await reading.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(self.stopped.is_set())
        self.assertEqual(list(self.cwd.iterdir()), [])

    async def test_export_startup_timeout_keeps_handle_for_cleanup(self):
        async def delayed_spawn(*_args, **_kwargs):
            await asyncio.sleep(0.04)
            return self.proc

        self.launch.side_effect = delayed_spawn
        with self.assertRaises(AmpCallTimeoutError):
            await self.call(timeout_seconds=0.01)
        self.assertTrue(self.stopped.is_set())
        self.proc.communicate.assert_not_awaited()

    async def test_export_receives_only_remaining_call_deadline(self):
        real_export = amp_client._export_thread_model

        async def verify_remaining(**kwargs):
            self.assertGreater(kwargs["timeout_seconds"], 0)
            self.assertLess(kwargs["timeout_seconds"], 1)
            self.assertTrue(Path(kwargs["settings_file"]).is_file())
            return await real_export(**kwargs)

        with patch("amp_client._export_thread_model", side_effect=verify_remaining):
            await self.call()


@unittest.skipUnless(os.name == "nt", "Windows process-tree behavior")
class ProcessCleanupTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.proc = Mock(returncode=None, pid=999999)

        def kill():
            self.proc.returncode = -1

        self.proc.kill.side_effect = kill
        self.proc.wait = AsyncMock(return_value=-1)

    async def test_windows_termination_targets_only_owned_pid_and_tree(self):
        killer = Mock(returncode=0)
        killer.wait = AsyncMock(return_value=0)
        with patch("amp_client.asyncio.create_subprocess_exec", new=AsyncMock(return_value=killer)) as launch:
            await amp_client._stop_process(self.proc)
        args, kwargs = launch.call_args
        self.assertEqual(Path(args[0]).name.lower(), "taskkill.exe")
        self.assertEqual(args[1:], ("/PID", "999999", "/T", "/F"))
        self.assertEqual(kwargs["stderr"], asyncio.subprocess.DEVNULL)
        self.assertEqual(kwargs["stdout"], asyncio.subprocess.DEVNULL)
        self.proc.wait.assert_awaited_once()

    async def test_unavailable_tree_killer_still_kills_direct_child_and_reports_failure(self):
        with patch("amp_client.asyncio.create_subprocess_exec", new=AsyncMock(side_effect=FileNotFoundError)):
            with self.assertRaises(FileNotFoundError):
                await amp_client._stop_process(self.proc)
        self.proc.kill.assert_called_once()
        self.proc.wait.assert_awaited_once()

    async def test_already_exited_process_does_not_launch_tree_killer(self):
        self.proc.returncode = 0
        with patch("amp_client.asyncio.create_subprocess_exec", new=AsyncMock()) as launch:
            await amp_client._stop_process(self.proc)
        launch.assert_not_awaited()
        self.proc.kill.assert_not_called()


if __name__ == "__main__":
    unittest.main()

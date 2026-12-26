"""Cross-platform workspace resolution tests."""

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ai_council import workspace


def _clean_env(**updates: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in {"AI_COUNCIL_HOME", "LOCALAPPDATA", "XDG_DATA_HOME"}}
    env.update(updates)
    return env


class WorkspaceTests(unittest.TestCase):
    def test_ai_council_home_env_overrides_os_default(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, {"AI_COUNCIL_HOME": tmp}, clear=False),
        ):
            self.assertEqual(workspace.get_home(), Path(tmp))

    def test_empty_ai_council_home_falls_back_to_os_default(self):
        with (
            patch.dict(os.environ, _clean_env(AI_COUNCIL_HOME=""), clear=True),
            patch.object(workspace.sys, "platform", "linux"),
        ):
            self.assertEqual(
                workspace.get_home(),
                Path.home() / ".local" / "share" / "ai-council",
            )

    def test_macos_and_linux_default_homes(self):
        with patch.dict(os.environ, _clean_env(), clear=True):
            with patch.object(workspace.sys, "platform", "darwin"):
                self.assertEqual(
                    workspace.get_home(),
                    Path.home() / "Library" / "Application Support" / "ai-council",
                )
            with patch.object(workspace.sys, "platform", "linux"):
                self.assertEqual(
                    workspace.get_home(),
                    Path.home() / ".local" / "share" / "ai-council",
                )

    def test_linux_platform_ignores_os_name_nt(self):
        with (
            patch.object(workspace, "os", SimpleNamespace(environ={}, name="nt")),
            patch.object(workspace.sys, "platform", "linux"),
        ):
            self.assertEqual(
                workspace.get_home(),
                Path.home() / ".local" / "share" / "ai-council",
            )

    def test_linux_respects_xdg_data_home(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, _clean_env(XDG_DATA_HOME=tmp), clear=True),
            patch.object(workspace.sys, "platform", "linux"),
        ):
            self.assertEqual(workspace.get_home(), Path(tmp) / "ai-council")

    def test_windows_default_and_localappdata_homes(self):
        with (
            patch.dict(os.environ, _clean_env(), clear=True),
            patch.object(workspace.sys, "platform", "win32"),
        ):
            self.assertEqual(
                workspace.get_home(),
                Path.home() / "AppData" / "Local" / "AI-Council",
            )
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, _clean_env(LOCALAPPDATA=tmp), clear=True),
            patch.object(workspace.sys, "platform", "win32"),
        ):
            self.assertEqual(workspace.get_home(), Path(tmp) / "AI-Council")

    def test_validate_origin_accepts_amp_origins_only(self):
        self.assertEqual(workspace.validate_origin("https://Team-1.ampcode.app/"), "https://team-1.ampcode.app")
        self.assertEqual(workspace.validate_origin("https://ampcode.com"), "https://ampcode.com")
        for url in (
            "http://ampcode.com",
            "https://ampcode.com.invalid",
            "https://a.ampcode.app/path",
            "https://user@ampcode.com",
            "https://ampcode.com?token=value",
            "",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                workspace.validate_origin(url)

    def test_current_origin_and_get_runs_dir(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, {"AI_COUNCIL_HOME": tmp}, clear=False),
        ):
            self.assertEqual(workspace.current_origin(), "")
            self.assertEqual(workspace.get_runs_dir(), Path(tmp) / "offline" / "runs")
            self.assertEqual(
                workspace.get_runs_dir("https://Demo.ampcode.app/"),
                Path(tmp) / "demo.ampcode.app" / "runs",
            )

            (Path(tmp) / "workspace.txt").write_text("https://Team-1.ampcode.app/\n", encoding="utf-8")
            self.assertEqual(workspace.current_origin(), "https://team-1.ampcode.app")
            self.assertEqual(workspace.get_runs_dir(), Path(tmp) / "team-1.ampcode.app" / "runs")

            (Path(tmp) / "workspace.txt").write_text("http://invalid.example\n", encoding="utf-8")
            self.assertEqual(workspace.current_origin(), "")
            self.assertEqual(workspace.get_runs_dir(), Path(tmp) / "offline" / "runs")

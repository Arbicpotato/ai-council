"""Validation tests for shipped example configurations."""

from __future__ import annotations

import unittest
from pathlib import Path

from ai_council.config import resolve_configuration

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLE_CONFIG = REPO_ROOT / "examples" / "council.example.json"


class ExampleConfigTests(unittest.TestCase):
    def test_example_config_resolves_with_public_models_and_api_transport(self) -> None:
        resolved = resolve_configuration(config_path=EXAMPLE_CONFIG)

        self.assertEqual(resolved["transport"], "api")
        self.assertEqual(
            resolved["models"],
            {
                "analyst": "anthropic/claude-sonnet-4-6",
                "critic": "google/gemini-2.5-pro",
                "practical": "anthropic/claude-opus-4-6",
                "coordinator": "openai/gpt-5",
            },
        )
        self.assertIn("intake", resolved)
        self.assertIn("advocate", resolved)
        self.assertIn("explainer", resolved)
        self.assertEqual(resolved["reasoning"], "auto")
        self.assertTrue(resolved["prompt"].strip())

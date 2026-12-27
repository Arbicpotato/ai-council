"""Packaging metadata and version consistency tests."""

from __future__ import annotations

import tomllib
import unittest
from pathlib import Path

import ai_council

REPO_ROOT = Path(__file__).resolve().parent.parent


class PackagingTests(unittest.TestCase):
    def test_pyproject_metadata_and_version_match_package(self) -> None:
        data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        project = data["project"]
        self.assertEqual(project["name"], "ai-council-cli")
        self.assertEqual(project["version"], ai_council.__version__)
        self.assertEqual(project["version"], "0.2.1")
        self.assertEqual(project["scripts"]["ai-council"], "ai_council.cli:main")
        self.assertEqual(project["scripts"]["ai-council-cli"], "ai_council.cli:main")
        self.assertIn("Repository", project["urls"])
        self.assertTrue(project["classifiers"])

    def test_readme_does_not_instruct_bare_pip_or_uvx_ai_council(self) -> None:
        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("pip install ai-council-cli", readme)
        self.assertIn("uvx ai-council-cli", readme)
        self.assertNotIn("pip install ai-council\n", readme)
        self.assertNotIn('pip install "ai-council[amp]"', readme)
        self.assertNotIn("uvx ai-council ", readme)

    def test_publish_workflow_uses_trusted_publishing_and_smoke_checks(self) -> None:
        workflow = (REPO_ROOT / ".github" / "workflows" / "publish.yml").read_text(encoding="utf-8")
        self.assertIn("id-token: write", workflow)
        self.assertIn("pypa/gh-action-pypi-publish@release/v1", workflow)
        self.assertIn("name: pypi", workflow)
        self.assertIn("twine check dist/*", workflow)
        self.assertIn("ai-council --version", workflow)
        self.assertIn("ai-council-cli --version", workflow)

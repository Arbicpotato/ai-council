"""Public configuration contracts using synthetic text and temporary files.

These tests do not import the council, start Amp, read credentials or call models.
"""

import copy
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ai_council.config import (
    DEFAULT_CONFIGURATION,
    DEFAULT_GENERAL_MODELS,
    REASONING_LEVELS,
    ConfigurationError,
    resolve_configuration,
    validate_configuration,
)

MODEL = "synthetic/test-model"
GENERAL_MODELS = {
    "analyst": "anthropic/claude-sonnet-4-6",
    "critic": "google/gemini-2.5-pro",
    "practical": "anthropic/claude-opus-4-6",
    "coordinator": "openai/gpt-5",
}


def custom_configuration():
    return {
        "prompt": "Compare two synthetic caching designs.",
        "models": {role: MODEL for role in ("researcher", "skeptic", "builder", "coordinator")},
        "roles": {
            "researcher": "Compare the alternatives and cite supplied evidence.",
            "skeptic": "Challenge assumptions and identify counterexamples.",
            "builder": "Assess implementation effort and practical next steps.",
        },
        "context_files": ["design.md"],
    }


class ConfigurationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="council-config-test-")
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)

    def config_file(self, value, *, bom=False):
        path = self.directory / "council.json"
        path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8-sig" if bom else "utf-8")
        return path

    def test_helper_defaults_are_valid_but_new_tasks_require_a_prompt(self):
        self.assertEqual(REASONING_LEVELS, ("low", "medium", "high"))
        value = validate_configuration(DEFAULT_CONFIGURATION)
        self.assertEqual(set(value), {"mode", "prompt", "models", "roles", "context_files"})
        self.assertEqual(value["mode"], "general")
        self.assertEqual(value["models"], GENERAL_MODELS)
        self.assertEqual(value, DEFAULT_CONFIGURATION)
        self.assertTrue(value["prompt"].strip())
        self.assertEqual(set(value["roles"]), set(GENERAL_MODELS))
        self.assertTrue(all(text.strip() for text in value["roles"].values()))
        self.assertEqual(value["context_files"], [])
        self.assertIsInstance(ConfigurationError("synthetic"), ValueError)
        with self.assertRaisesRegex(ConfigurationError, "prompt"):
            resolve_configuration()
        with self.assertRaisesRegex(ConfigurationError, "mode must be general"):
            validate_configuration({**value, "mode": "unknown"})

    def test_custom_prompt_selects_general_defaults(self):
        value = resolve_configuration(prompt="Compare synthetic alternatives.")
        self.assertEqual(value["mode"], "general")
        self.assertEqual(value["models"], GENERAL_MODELS)
        self.assertEqual(DEFAULT_GENERAL_MODELS, GENERAL_MODELS)
        self.assertEqual(set(value["roles"]), set(GENERAL_MODELS))
        self.assertEqual(value["prompt"], "Compare synthetic alternatives.")

    def test_independent_configurations_and_resolved_roundtrip(self):
        original = custom_configuration()
        untouched = copy.deepcopy(original)
        first = validate_configuration(original)
        second = validate_configuration(original)
        third = validate_configuration(first)
        first["models"]["builder"] = "synthetic/changed"
        first["roles"]["researcher"] = "Changed instructions."
        first["context_files"].append("other.md")
        self.assertEqual(original, untouched)
        self.assertEqual(second, third)
        self.assertEqual(second["models"]["builder"], MODEL)
        self.assertEqual(second["context_files"], ["design.md"])

    def test_mutating_public_defaults_does_not_change_resolution(self):
        saved = copy.deepcopy(DEFAULT_CONFIGURATION)
        saved_general = copy.deepcopy(DEFAULT_GENERAL_MODELS)
        try:
            DEFAULT_CONFIGURATION["models"]["analyst"] = "synthetic/mutated"
            DEFAULT_CONFIGURATION["roles"]["analyst"] = "Mutated instructions."
            DEFAULT_CONFIGURATION["context_files"].append("mutated.md")
            DEFAULT_CONFIGURATION["prompt"] = "Mutated task."
            DEFAULT_GENERAL_MODELS["analyst"] = "synthetic/mutated"
            self.assertEqual(resolve_configuration(prompt=saved["prompt"]), saved)
            self.assertEqual(resolve_configuration(prompt="Synthetic task.")["models"], saved_general)
        finally:
            DEFAULT_CONFIGURATION.clear()
            DEFAULT_CONFIGURATION.update(saved)
            DEFAULT_GENERAL_MODELS.clear()
            DEFAULT_GENERAL_MODELS.update(saved_general)

    def test_models_only_config_requires_cli_prompt_and_supports_partial_overrides(self):
        path = self.config_file({"models": {"analyst": MODEL, "critic": "synthetic/from-config"}})
        with self.assertRaisesRegex(ConfigurationError, "prompt"):
            resolve_configuration(path)
        value = resolve_configuration(path, prompt="Compare.", model_overrides=["analyst=synthetic/from-cli"])
        self.assertEqual(value["mode"], "general")
        self.assertEqual(value["models"], {
            **GENERAL_MODELS, "analyst": "synthetic/from-cli", "critic": "synthetic/from-config",
        })

    def test_custom_role_ids_require_a_prompt(self):
        value = custom_configuration()
        value.pop("prompt")
        value["context_files"] = []
        for call in (
            lambda: validate_configuration(value),
            lambda: resolve_configuration(self.config_file(value)),
        ):
            with self.assertRaisesRegex(ConfigurationError, "prompt"):
                call()
        path = self.config_file(value)
        self.assertEqual(resolve_configuration(path, prompt="Synthetic task.")["mode"], "general")

    def test_config_and_cli_precedence_with_partial_general_overrides(self):
        path = self.config_file({
            "prompt": "Synthetic config task.",
            "models": {"analyst": "synthetic/from-config", "critic": "synthetic/config-critic"},
            "roles": {"critic": "Challenge the synthetic design assumptions."},
            "context_files": ["config.md"],
        }, bom=True)
        value = resolve_configuration(
            path, prompt="Synthetic CLI task.", model_overrides=["analyst=synthetic/from-cli"],
            context_files=["cli.md"],
        )
        self.assertEqual(value["prompt"], "Synthetic CLI task.")
        self.assertEqual(value["models"]["analyst"], "synthetic/from-cli")
        self.assertEqual(value["models"]["critic"], "synthetic/config-critic")
        self.assertEqual(value["models"]["practical"], GENERAL_MODELS["practical"])
        self.assertEqual(value["roles"]["critic"], "Challenge the synthetic design assumptions.")
        self.assertEqual(value["context_files"], ["cli.md"])
        self.assertEqual(resolve_configuration(path, context_files=[])["context_files"], [])

    def test_cli_prompt_enables_configured_general_roles_and_context(self):
        path = self.config_file({"models": {"analyst": MODEL}, "context_files": ["design.md"]})
        value = resolve_configuration(path, prompt="Synthetic task.")
        self.assertEqual(value["models"]["analyst"], MODEL)
        self.assertEqual(value["context_files"], ["design.md"])

    def test_unicode_bom_prompt_file_overrides_config(self):
        prompt_path = self.directory / "task.txt"
        task = "Compare café designs \U0001f9ea.\r\nExplain tradeoffs in 日本語."
        prompt_path.write_bytes(b"\xef\xbb\xbf" + task.encode("utf-8"))
        path = self.config_file({"prompt": "Config task."})
        value = resolve_configuration(path, prompt_file=prompt_path)
        self.assertEqual(value["prompt"], task)
        self.assertEqual(value["mode"], "general")

    def test_prompt_and_prompt_file_are_mutually_exclusive_before_reads(self):
        with (
            patch.object(Path, "open", side_effect=AssertionError("must not read")),
            self.assertRaisesRegex(ConfigurationError, "mutually exclusive"),
        ):
            resolve_configuration(prompt="Synthetic.", prompt_file=self.directory / "missing.txt")

    def test_same_model_for_different_custom_roles_is_allowed(self):
        value = validate_configuration(custom_configuration())
        self.assertEqual(len(value["models"]), 4)
        self.assertEqual(set(value["models"].values()), {MODEL})
        self.assertEqual(list(value["models"]), ["researcher", "skeptic", "builder", "coordinator"])
        self.assertEqual(set(value["roles"]), set(value["models"]))
        self.assertTrue(value["roles"]["coordinator"].strip())

    def test_custom_coordinator_instructions_and_cli_models(self):
        original = custom_configuration()
        original["roles"]["coordinator"] = "Synthesize the synthetic design comparison."
        value = resolve_configuration(
            self.config_file(original), model_overrides=["builder=synthetic/other-model"],
        )
        self.assertEqual(value["models"]["builder"], "synthetic/other-model")
        self.assertEqual(value["roles"]["coordinator"], original["roles"]["coordinator"])

    def test_custom_roles_require_full_models_and_each_specialist_instruction(self):
        cases = []
        missing_model = custom_configuration()
        del missing_model["models"]["builder"]
        cases.append((missing_model, "full models"))
        missing_coordinator = custom_configuration()
        missing_coordinator["models"]["fourth_specialist"] = missing_coordinator["models"].pop("coordinator")
        cases.append((missing_coordinator, "coordinator"))
        missing_instructions = custom_configuration()
        del missing_instructions["roles"]["skeptic"]
        cases.append((missing_instructions, "every specialist"))
        extra_instruction = custom_configuration()
        extra_instruction["roles"]["extra"] = "Extra synthetic role."
        cases.append((extra_instruction, "outside models"))
        extra_model = custom_configuration()
        extra_model["models"]["extra"] = MODEL
        cases.append((extra_model, "exactly three"))
        for value, message in cases:
            with self.subTest(message=message), self.assertRaisesRegex(ConfigurationError, message):
                validate_configuration(value)

    def test_invalid_role_identifiers_and_reserved_graph_names(self):
        for role in ("", "Upper", "two-words", "has space", "1first", "a" * 33,
                     "brief", "start", "end", "__start__", "__end__",
                     "transport", "base_url", "é", 1):
            with self.subTest(role=role), self.assertRaisesRegex(ConfigurationError, "invalid role ID"):
                validate_configuration({"prompt": "Compare.", "models": {role: MODEL}})

    def test_state_channel_names_are_reserved_in_both_role_maps(self):
        for role in ("iteration", "previous", "feedback", "analyses", "failures"):
            for field, entry in (("models", MODEL), ("roles", "Synthetic role instructions.")):
                with (
                    self.subTest(role=role, field=field),
                    self.assertRaisesRegex(ConfigurationError, "graph state-channel names"),
                ):
                    validate_configuration({"prompt": "Synthetic task.", field: {role: entry}})

    def test_role_identifier_boundaries(self):
        value = custom_configuration()
        for key in ("models", "roles"):
            value[key]["a" * 32] = value[key].pop("researcher")
        self.assertIn("a" * 32, validate_configuration(value)["roles"])

    def test_invalid_model_strings_and_types(self):
        for model in ("", "claude", "anthropic/", "/model", "openai/a//b", "openai/a/",
                      "openai/a:", "openai/:a", "openai/a:/b", "openai/../b",
                      "a/b;echo", "a/$(cmd)", "https://example.com/model",
                      "https://example.invalid/model", "https/model", "a/b?key=synthetic",
                      "a/b\n", " a/b", "a/b c", "a/sk-synthetic", "a/api_key-synthetic",
                      "a/token@synthetic", None, 12, False, [], {}):
            with self.subTest(model=model), self.assertRaisesRegex(ConfigurationError, "provider/model"):
                validate_configuration({"prompt": "Compare.", "models": {"analyst": model}})

    def test_openrouter_and_tagged_ollama_models_are_accepted(self):
        accepted = (
            "openrouter/anthropic/claude-sonnet-4-6",
            "ollama/qwen2.5-coder:32b",
            "openrouter/meta-llama/llama-3.3-70b-instruct:free",
        )
        for model in accepted:
            with self.subTest(model=model):
                resolved = validate_configuration({"prompt": "Compare.", "models": {"analyst": model}})
                self.assertEqual(resolved["models"]["analyst"], model)
                overridden = resolve_configuration(
                    prompt="Compare.",
                    model_overrides=[f"analyst={model}"],
                )
                self.assertEqual(overridden["models"]["analyst"], model)

    def test_malformed_field_types(self):
        for key, invalid_values in {
            "prompt": [None, False, 1, [], {}],
            "models": [None, "text", [], 1, False],
            "roles": [None, "text", [], 1, False],
            "context_files": [None, "design.md", {}, [1], [None], [""], ["   "]],
        }.items():
            for invalid in invalid_values:
                with self.subTest(key=key, invalid=invalid), self.assertRaises(ConfigurationError):
                    validate_configuration({"prompt": "Compare.", key: invalid})
        for value in (None, [], "text", 1):
            with self.assertRaisesRegex(ConfigurationError, "JSON object"):
                validate_configuration(value)

    def test_unknown_keys_are_rejected_without_echoing_them(self):
        marker = "SYNTHETIC_PRIVATE_MARKER"
        for call in (
            lambda: validate_configuration({marker: "synthetic"}),
            lambda: resolve_configuration(self.config_file({marker: "synthetic"})),
            lambda: resolve_configuration(self.config_file({"mode": "general"})),
        ):
            with self.assertRaisesRegex(ConfigurationError, "unknown keys") as raised:
                call()
            self.assertNotIn(marker, str(raised.exception))

    def test_invalid_cli_overrides_are_clear_and_do_not_echo_values(self):
        for overrides, diagnostic in (
            (["unknown=synthetic/test"], "unknown role"),
            (["analyst=synthetic/a", "analyst=synthetic/b"], "Duplicate"),
            (["analyst"], "role=provider/model"),
            (["analyst=a/b=c"], "role=provider/model"),
            ([None], "role=provider/model"),
            ("analyst=synthetic/a", "must be a list"),
            (["analyst=synthetic/SYNTHETIC_PRIVATE_MARKER;echo"], "provider/model"),
        ):
            with self.subTest(diagnostic=diagnostic):
                with self.assertRaisesRegex(ConfigurationError, diagnostic) as raised:
                    resolve_configuration(prompt="Compare.", model_overrides=overrides)
                self.assertNotIn("SYNTHETIC_PRIVATE_MARKER", str(raised.exception))

    def test_empty_prompts_instructions_and_utf16_limits(self):
        for prompt in ("", " \r\n\t"):
            with self.assertRaisesRegex(ConfigurationError, "nonempty"):
                resolve_configuration(prompt=prompt)
        self.assertEqual(len(resolve_configuration(prompt="\U0001f9ea" * 10_000)["prompt"]), 10_000)
        for prompt in ("x" * 20_001, "\U0001f9ea" * 10_001):
            with self.assertRaisesRegex(ConfigurationError, "20000 UTF-16"):
                resolve_configuration(prompt=prompt)
        value = validate_configuration({"prompt": "Compare.", "roles": {"analyst": "\U0001f9ea" * 2_000}})
        self.assertEqual(len(value["roles"]["analyst"]), 2_000)
        for instructions in ("", "   ", 12, "\U0001f9ea" * 2_001, "x" * 4_001):
            with self.assertRaises(ConfigurationError):
                validate_configuration({"prompt": "Compare.", "roles": {"analyst": instructions}})

    def test_control_characters_and_unpaired_surrogates_are_rejected(self):
        for prompt in ("Synthetic\0task", "Synthetic\ud800task"):
            with self.assertRaises(ConfigurationError):
                resolve_configuration(prompt=prompt)

    def test_context_without_custom_prompt_is_rejected_and_no_context_is_read(self):
        with self.assertRaisesRegex(ConfigurationError, "prompt"):
            resolve_configuration(context_files=["design.md"])
        with patch.object(Path, "open", side_effect=AssertionError("must not read context")):
            value = resolve_configuration(prompt="Synthetic.", context_files=["not-present.md"])
        self.assertEqual(value["context_files"], ["not-present.md"])

    def test_bad_json_invalid_utf8_and_duplicate_keys_have_safe_diagnostics(self):
        path = self.directory / "invalid.json"
        for raw, diagnostic in (
            (b'{"prompt":"SYNTHETIC_PRIVATE_MARKER",', "valid JSON"),
            (b'{"prompt":"\xff"}', "UTF-8"),
            (b'[]', "JSON object"),
            (b'{"prompt":"Synthetic.","prompt":"Other."}', "duplicate JSON keys"),
            (b'{"models":{"analyst":"synthetic/a","analyst":"synthetic/b"}}', "duplicate JSON keys"),
            (b'{"prompt":' + b'1' * 5_000 + b'}', "valid JSON"),
        ):
            path.write_bytes(raw)
            with self.subTest(diagnostic=diagnostic):
                with self.assertRaisesRegex(ConfigurationError, diagnostic) as raised:
                    resolve_configuration(path)
                self.assertNotIn("SYNTHETIC_PRIVATE_MARKER", str(raised.exception))

    def test_malformed_config_types_are_not_hidden_by_cli(self):
        path = self.config_file({"prompt": ["invalid"], "context_files": "invalid"})
        with self.assertRaisesRegex(ConfigurationError, "nonempty string"):
            resolve_configuration(path, prompt="Replacement.", context_files=[])

    def test_oversize_files_are_rejected_before_open(self):
        path = self.directory / "oversize.txt"
        path.write_bytes(b"x" * (256 * 1024 + 1))
        with patch.object(Path, "open", side_effect=AssertionError("must not open oversize files")):
            for arguments in ({"config_path": path}, {"prompt_file": path}):
                with (
                    self.subTest(arguments=list(arguments)),
                    self.assertRaisesRegex(ConfigurationError, "256 KiB"),
                ):
                    resolve_configuration(**arguments)

    def test_secret_named_files_are_rejected_before_open(self):
        with patch.object(Path, "open", side_effect=AssertionError("must not open secret-named files")):
            for filename in (".env", ".env.local", "credentials.json", "secrets.txt", "id_rsa", "server.key"):
                for key in ("config_path", "prompt_file"):
                    with (
                        self.subTest(filename=filename, key=key),
                        self.assertRaisesRegex(ConfigurationError, "secret-named"),
                    ):
                        resolve_configuration(**{key: self.directory / filename})
                with self.assertRaisesRegex(ConfigurationError, "secret-named"):
                    resolve_configuration(prompt="Synthetic task.", context_files=[filename])

    def test_missing_file_and_directory_errors_are_safe(self):
        missing = self.directory / "SYNTHETIC_PRIVATE_MARKER.txt"
        with self.assertRaisesRegex(ConfigurationError, "accessible regular UTF-8") as raised:
            resolve_configuration(prompt_file=missing)
        self.assertNotIn(missing.name, str(raised.exception))
        with self.assertRaisesRegex(ConfigurationError, "regular, non-symlink"):
            resolve_configuration(prompt_file=self.directory)

    def test_symlinks_and_windows_reparse_points_are_rejected_before_open(self):
        for info in (
            SimpleNamespace(st_mode=stat.S_IFLNK, st_file_attributes=0),
            SimpleNamespace(st_mode=stat.S_IFREG, st_file_attributes=0x400),
        ):
            with (
                patch.object(Path, "lstat", return_value=info),
                patch.object(Path, "open", side_effect=AssertionError("must not open links")),
                self.assertRaisesRegex(ConfigurationError, "symbolic links or reparse points"),
            ):
                resolve_configuration(prompt_file=self.directory / "linked.txt")

    def test_real_symlinked_prompt_or_parent_inside_tempdir_is_rejected(self):
        real_file = self.directory / "real.txt"
        real_file.write_text("Synthetic task.", encoding="utf-8")
        linked_file = self.directory / "link.txt"
        try:
            linked_file.symlink_to(real_file)
        except OSError as exc:
            if os.name == "nt":
                self.skipTest(f"OS symlink creation is unavailable on this Windows host: {exc}")
            raise
        with self.assertRaisesRegex(ConfigurationError, "symbolic links or reparse points"):
            resolve_configuration(prompt_file=linked_file)

        real_dir = self.directory / "real_dir"
        real_dir.mkdir()
        (real_dir / "task.txt").write_text("Synthetic task.", encoding="utf-8")
        linked_dir = self.directory / "linked_dir"
        try:
            linked_dir.symlink_to(real_dir, target_is_directory=True)
        except OSError as exc:
            if os.name == "nt":
                self.skipTest(f"OS symlink creation is unavailable on this Windows host: {exc}")
            raise
        with self.assertRaisesRegex(ConfigurationError, "symbolic links or reparse points"):
            resolve_configuration(prompt_file=linked_dir / "task.txt")

    def test_intake_is_absent_unless_enabled_and_survives_a_resolved_roundtrip(self):
        prompt = "Compare synthetic alternatives."
        plain = validate_configuration({"prompt": prompt})
        self.assertNotIn("intake", plain)
        self.assertEqual(plain, validate_configuration({"prompt": prompt, "intake": False}))
        self.assertEqual(plain, validate_configuration(dict(plain, intake=False)))
        default = validate_configuration({"prompt": prompt, "intake": True})
        self.assertEqual("anthropic/claude-opus-4-6", default["intake"]["model"])
        self.assertTrue(default["intake"]["instructions"].strip())
        self.assertEqual(default, validate_configuration(default))
        custom = validate_configuration({"prompt": prompt, "intake": {"model": MODEL}})
        self.assertEqual({"model": MODEL, "instructions": default["intake"]["instructions"]},
                         custom["intake"])
        worded = validate_configuration({"prompt": prompt, "intake": {"instructions": " Ask about scope. "}})
        self.assertEqual({"model": "anthropic/claude-opus-4-6", "instructions": "Ask about scope."},
                         worded["intake"])
        self.assertEqual(dict(plain, intake=default["intake"]), default,
                         "Enabling the intake must not change the council's own roles or models")

    def test_invalid_intake_entries_are_rejected(self):
        prompt = "Compare synthetic alternatives."
        for intake, diagnostic in (
            ("yes", "true, false or an object"), (None, "true, false or an object"),
            ({"SYNTHETIC_PRIVATE_MARKER": 1}, "unknown keys"),
            ({"model": "not a model"}, "provider/model"),
            ({"instructions": " "}, "nonempty"), ({"instructions": "x" * 4001}, "4000"),
        ):
            with self.subTest(intake=diagnostic):
                with self.assertRaisesRegex(ConfigurationError, diagnostic) as raised:
                    validate_configuration({"prompt": prompt, "intake": intake})
                self.assertNotIn("SYNTHETIC_PRIVATE_MARKER", str(raised.exception))
                with self.assertRaisesRegex(ConfigurationError, diagnostic):
                    resolve_configuration(self.config_file({"intake": intake}), prompt=prompt, intake=False)
        with self.assertRaisesRegex(ConfigurationError, "prompt"):
            validate_configuration({"intake": True})
        for field in ("models", "roles"):
            with self.assertRaisesRegex(ConfigurationError, "invalid role ID"):
                validate_configuration({"prompt": prompt, field: {"intake": MODEL}})

    def test_cli_intake_default_yields_to_the_config_file_and_model_override_targets_it(self):
        prompt = "Compare synthetic alternatives."
        self.assertNotIn("intake", resolve_configuration(prompt=prompt))
        self.assertIn("intake", resolve_configuration(prompt=prompt, intake=True))
        self.assertNotIn("intake", resolve_configuration(prompt=prompt, intake=False))
        with self.assertRaisesRegex(ConfigurationError, "prompt"):
            resolve_configuration(intake=True)
        declined = self.config_file({"prompt": prompt, "intake": False})
        self.assertNotIn("intake", resolve_configuration(declined, intake=True))
        chosen = self.config_file({"prompt": prompt, "intake": {"model": MODEL}})
        self.assertEqual(MODEL, resolve_configuration(chosen)["intake"]["model"])
        self.assertEqual(MODEL, resolve_configuration(chosen, intake=True)["intake"]["model"])
        self.assertNotIn("intake", resolve_configuration(chosen, intake=False))
        value = resolve_configuration(chosen, model_overrides=["intake=synthetic/asker", "critic=synthetic/c"])
        self.assertEqual("synthetic/asker", value["intake"]["model"])
        self.assertEqual({**GENERAL_MODELS, "critic": "synthetic/c"}, value["models"])
        for overrides, diagnostic, arguments in (
            (["intake=synthetic/a"], "intake is disabled", {"intake": False}),
            (["intake=synthetic/a"], "intake is disabled", {}),
            (["intake=synthetic/a", "intake=synthetic/b"], "Duplicate", {"intake": True}),
            (["intake=not a model"], "provider/model", {"intake": True}),
        ):
            with (
                self.subTest(diagnostic=diagnostic, arguments=arguments),
                self.assertRaisesRegex(ConfigurationError, diagnostic),
            ):
                resolve_configuration(prompt=prompt, model_overrides=overrides, **arguments)

    def test_reasoning_level_and_helpers_are_absent_unless_set_and_validated_together(self):
        prompt = "Compare synthetic alternatives."
        plain = validate_configuration({"prompt": prompt})
        for name in ("reasoning", "advocate", "explainer"):
            self.assertNotIn(name, plain, "A run saved before levels existed keeps its identity")
        leveled = validate_configuration({"prompt": prompt, "reasoning": "medium", "advocate": True,
                                          "explainer": {"model": MODEL}})
        self.assertEqual("medium", leveled["reasoning"])
        self.assertEqual("openai/gpt-5", leveled["advocate"]["model"])
        self.assertEqual(MODEL, leveled["explainer"]["model"])
        self.assertTrue(leveled["explainer"]["instructions"].strip())
        self.assertEqual(leveled, validate_configuration(leveled))
        self.assertEqual(plain["models"], leveled["models"], "Helpers never change the council's own models")
        self.assertEqual("auto", validate_configuration(
            {"prompt": prompt, "reasoning": "auto", "intake": True})["reasoning"])
        for value, diagnostic in (
            ({"prompt": prompt, "reasoning": "extreme"}, "auto, low, medium or high"),
            ({"prompt": prompt, "reasoning": 2}, "auto, low, medium or high"),
            ({"prompt": prompt, "reasoning": "auto"}, "needs the intake"),
            ({"prompt": prompt, "advocate": True}, "advocate needs a reasoning level"),
            ({"prompt": prompt, "explainer": True}, "explainer needs a reasoning level"),
            ({"prompt": prompt, "reasoning": "low", "advocate": "yes"}, "true, false or an object"),
            ({"reasoning": "low"}, "prompt"),
        ):
            with (
                self.subTest(diagnostic=diagnostic),
                self.assertRaisesRegex(ConfigurationError, diagnostic),
            ):
                validate_configuration(value)
        for helper in ("advocate", "explainer"):
            with self.assertRaisesRegex(ConfigurationError, "invalid role ID"):
                validate_configuration({"prompt": prompt, "models": {helper: MODEL}})

    def test_new_runs_default_to_levels_and_helpers_only_for_custom_prompts(self):
        prompt = "Compare synthetic alternatives."
        self.assertEqual(resolve_configuration(prompt=prompt), validate_configuration({"prompt": prompt}),
                         "Callers that do not ask for run defaults get the configuration as written")
        asked = resolve_configuration(prompt=prompt, intake=True, run_defaults=True)
        self.assertEqual("auto", asked["reasoning"])
        self.assertEqual({"intake", "advocate", "explainer"},
                         {name for name in ("intake", "advocate", "explainer") if name in asked})
        unasked = resolve_configuration(prompt=prompt, intake=False, run_defaults=True)
        self.assertEqual("medium", unasked["reasoning"], "Without the intake nobody can recommend a level")
        self.assertEqual("high", resolve_configuration(
            prompt=prompt, intake=False, reasoning="high", run_defaults=True)["reasoning"])
        with self.assertRaisesRegex(ConfigurationError, "prompt"):
            resolve_configuration(run_defaults=True)
        declined = self.config_file({"prompt": prompt, "advocate": False, "reasoning": "low",
                                     "explainer": {"model": MODEL}})
        value = resolve_configuration(declined, intake=True, run_defaults=True)
        self.assertNotIn("advocate", value)
        self.assertEqual("low", value["reasoning"])
        self.assertEqual(MODEL, value["explainer"]["model"])
        self.assertEqual("medium", resolve_configuration(
            declined, intake=True, reasoning="medium", run_defaults=True)["reasoning"],
            "The command line wins over the file")
        value = resolve_configuration(prompt=prompt, intake=True, run_defaults=True,
                                      model_overrides=["advocate=synthetic/a", "explainer=synthetic/e"])
        self.assertEqual(["synthetic/a", "synthetic/e"],
                         [value[name]["model"] for name in ("advocate", "explainer")])
        self.assertEqual(GENERAL_MODELS, value["models"])
        with self.assertRaisesRegex(ConfigurationError, "advocate is disabled"):
            resolve_configuration(declined, run_defaults=True, model_overrides=["advocate=synthetic/a"])
        with self.assertRaisesRegex(ConfigurationError, "needs the intake"):
            resolve_configuration(prompt=prompt, intake=False, reasoning="auto", run_defaults=True)

    def test_transport_validation_and_resolution(self):
        prompt = "Compare synthetic alternatives."
        plain = validate_configuration({"prompt": prompt})
        self.assertNotIn("transport", plain)
        for mode in ("api", "amp"):
            resolved = validate_configuration({"prompt": prompt, "transport": mode})
            self.assertEqual(resolved["transport"], mode)
            self.assertEqual(validate_configuration(resolved), resolved)
        for bad in ("http", "API", "", None, 123, ["api"], "SYNTHETIC_PRIVATE_MARKER"):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(ConfigurationError, "api or amp") as raised:
                    validate_configuration({"prompt": prompt, "transport": bad})
                self.assertNotIn("SYNTHETIC_PRIVATE_MARKER", str(raised.exception))

        cfg = self.config_file({"prompt": prompt, "transport": "amp"})
        self.assertEqual(resolve_configuration(cfg)["transport"], "amp")
        self.assertEqual(resolve_configuration(cfg, transport="api")["transport"], "api")
        bad_cfg = self.config_file({"prompt": prompt, "transport": "invalid"})
        with self.assertRaisesRegex(ConfigurationError, "api or amp"):
            resolve_configuration(bad_cfg, transport="api")

    def test_base_url_validation_and_resolution(self):
        prompt = "Compare synthetic alternatives."
        for raw, expected in (
            ("http://localhost:11434/v1", "http://localhost:11434/v1"),
            ("https://openrouter.ai/api/v1/", "https://openrouter.ai/api/v1"),
            ("HTTPS://api.example.com", "https://api.example.com"),
        ):
            resolved = validate_configuration({"prompt": prompt, "base_url": raw})
            self.assertEqual(resolved["base_url"], expected)
            self.assertEqual(validate_configuration(resolved), resolved)

        for bad in (
            "", "   ", None, 42,
            "ftp://example.com/v1",
            "file:///etc/passwd",
            "javascript:alert(1)",
            "https://",
            "https://user:SYNTHETIC_SECRET@example.com/v1",
            "https://SYNTHETIC_SECRET@example.com/v1",
            "https://example.com/v1?api_key=SYNTHETIC_SECRET",
            "https://example.com/v1#",
            "https://example.com/v1#frag",
            "https://example.com/has space",
            "https://example.com:notaport/v1",
        ):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(ConfigurationError, "base_url") as raised:
                    validate_configuration({"prompt": prompt, "base_url": bad})
                self.assertNotIn("SYNTHETIC_SECRET", str(raised.exception))

        cfg = self.config_file({"prompt": prompt, "base_url": "http://localhost:11434/v1"})
        self.assertEqual(resolve_configuration(cfg)["base_url"], "http://localhost:11434/v1")
        self.assertEqual(
            resolve_configuration(cfg, api_base_url="https://api.example.com/v1/")["base_url"],
            "https://api.example.com/v1",
        )


if __name__ == "__main__":
    unittest.main()

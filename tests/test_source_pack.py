"""Synthetic-only tests in disposable local folders."""

from __future__ import annotations

import ast
import hashlib
import json
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import ai_council.source_pack as sp


class ContextPackTests(unittest.TestCase):
    """Public context-pack contract using only synthetic engineering text."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix=".context-pack-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repo = self.root / "context"
        self.repo.mkdir()
        self.dest = self.repo / "runs" / "new"
        self.roles = ("design", "quality", "security")

    def write(self, relative, raw):
        target = self.repo / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)

    def build(self, paths, **changes):
        arguments = {"root": self.repo, "dest": self.dest, "paths": paths, "roles": self.roles}
        arguments.update(changes)
        return sp.build_context_pack(**arguments)

    def evidence(self, path="docs/design.md", **changes):
        citation = {"path": path, "start_line": 2, "end_line": 2,
                    "quote": "Synthetic design"}
        citation.update(changes)
        return citation

    def _symlink(self, link: Path, target: Path, *, target_is_directory: bool = False) -> None:
        try:
            link.symlink_to(target, target_is_directory=target_is_directory)
        except OSError as exc:
            if os.name == "nt":
                self.skipTest(f"OS symlink creation is unavailable on this Windows host: {exc}")
            raise

    def test_works_inside_os_symlinked_temp_root_but_rejects_local_symlink(self):
        # Running inside tempfile.TemporaryDirectory() on macOS (/var -> private/var) must succeed
        self.write("docs/design.md", b"Heading\nSynthetic design\n")
        manifest = self.build(["docs/design.md"])
        self.assertIn("docs/design.md", manifest["files"])
        # A symlink created inside the repo root must still be rejected
        self._symlink(self.repo / "docs" / "link.md", self.repo / "docs" / "design.md")
        with self.assertRaisesRegex(sp.SourcePackError, "Symbolic links"):
            self.build(["docs/link.md"], dest=self.repo / "runs" / "sym")

    def test_real_symlinked_root_dir_and_dest_are_rejected(self):
        self.write("docs/design.md", b"Heading\nSynthetic design\n")
        linked_repo = self.root / "linked_context"
        self._symlink(linked_repo, self.repo, target_is_directory=True)
        with self.assertRaisesRegex(sp.SourcePackError, "Symbolic links"):
            self.build(["docs/design.md"], root=linked_repo, dest=self.root / "runs" / "sym_root")

        real_dir = self.root / "real_dest_target"
        real_dir.mkdir()
        linked_dest = self.root / "linked_dest"
        self._symlink(linked_dest, real_dir, target_is_directory=True)
        with self.assertRaisesRegex(sp.SourcePackError, "Symbolic links"):
            self.build(["docs/design.md"], dest=linked_dest)

    def test_prompt_only_context_inside_root_needs_no_source_or_git_reads(self):
        with patch.object(sp, "_read_source") as reads, \
                patch.object(subprocess, "run") as commands:
            manifest = self.build([])
        reads.assert_not_called()
        commands.assert_not_called()
        self.assertEqual(manifest["context_paths"], [])
        self.assertEqual(manifest["files"], {})
        self.assertEqual(manifest["source_root"], "source")
        self.assertTrue((self.dest / "source").is_dir())
        self.assertEqual(manifest["snapshot_format"], "explicit-text-context-v1")
        self.assertEqual(manifest["snapshot_sha256"], hashlib.sha256(
            b"amp-explicit-text-context-v1\0").hexdigest())
        self.assertEqual(manifest["packs"], {
            "design": "01-design.txt", "quality": "02-quality.txt",
            "security": "03-security.txt",
        })
        for filename in manifest["packs"].values():
            text = (self.dest / filename).read_text("utf-8")
            self.assertIn("prompt-only", text)
            self.assertLessEqual(len(text.encode("utf-16-le")) // 2, 60_000)
        self.assertEqual(json.loads((self.dest / "manifest.json").read_text("utf-8")), manifest)
        self.assertTrue(sp.validate_evidence(manifest, self.dest, self.evidence()))

    def test_selections_without_citable_text_fail_before_any_output(self):
        cases = (
            (b"",),
            (b" \t\r\n \n",),
            (b"\xef\xbb\xbf",),
            ("\ufeff \u2003\u00a0\r\n".encode("utf-8"),),
            (b"", b"\t\n", b"\xef\xbb\xbf \r\n"),
        )
        for index, contents in enumerate(cases):
            paths = [f"docs/uncitable-{index}-{number}.txt"
                     for number in range(len(contents))]
            for path, raw in zip(paths, contents):
                self.write(path, raw)
            for existing in (False, True):
                dest = self.repo / f"rejected-{index}-{existing}" / "output"
                if existing:
                    dest.mkdir(parents=True)
                with self.subTest(contents=contents, existing=existing):
                    with self.assertRaisesRegex(sp.SourcePackError, "citable"):
                        self.build(paths, dest=dest)
                    if existing:
                        self.assertEqual(list(dest.iterdir()), [])
                    else:
                        self.assertFalse(dest.parent.exists())

    def test_empty_and_whitespace_files_mixed_with_citable_text_remain_supported(self):
        sources = {
            "docs/empty.txt": b"",
            "docs/padding.md": b"\xef\xbb\xbf \t\r\n",
            "docs/design.md": b"\r\nSynthetic design\r\n",
        }
        for path, raw in sources.items():
            self.write(path, raw)
        manifest = self.build(list(sources))
        self.assertEqual(manifest["context_paths"], list(sources))
        for path, raw in sources.items():
            self.assertEqual((self.dest / "source" / path).read_bytes(), raw)
        self.assertEqual(sp.validate_evidence(manifest, self.dest, self.evidence()), [])
        self.assertTrue(sp.validate_evidence(manifest, self.dest, self.evidence(
            path="docs/padding.md", start_line=1, end_line=1, quote=" \t",
        )))

    def test_selected_non_python_bytes_lines_numbering_and_independent_hash(self):
        paths = ["ui/synthetic.tsx", "docs/design.md", "config/settings.yaml"]
        raw_sources = {
            paths[0]: "// synthetic code\nconst label = 'example 😀';\n".encode(),
            paths[1]: b"\xef\xbb\xbf# Engineering\r\nSynthetic design\r\n\r\nLast line",
            paths[2]: b"# synthetic non-secret config\rlabel: example\r",
        }
        expected_lines = {
            paths[0]: ["// synthetic code", "const label = 'example 😀';"],
            paths[1]: ["# Engineering", "Synthetic design", "", "Last line"],
            paths[2]: ["# synthetic non-secret config", "label: example"],
        }
        for path, raw in raw_sources.items():
            self.write(path, raw)
        self.write("unselected.md", b"Synthetic excluded engineering text\n")
        with patch.object(subprocess, "run") as commands, \
                patch.object(ast, "parse") as parses, \
                patch.object(sp, "_read_source", wraps=sp._read_source) as reads, \
                patch.object(Path, "rglob", side_effect=AssertionError("No discovery")):
            manifest = self.build(paths)
        commands.assert_not_called()
        parses.assert_not_called()
        self.assertEqual([call.args[0] for call in reads.call_args_list],
                         [self.repo / path for path in paths])
        self.assertEqual(manifest["context_paths"], paths)
        self.assertEqual(set(manifest["files"]), set(paths))
        expected_hash = hashlib.sha256(b"amp-explicit-text-context-v1\0")
        for path, raw in sorted(raw_sources.items()):
            encoded = path.encode("utf-8")
            expected_hash.update(len(encoded).to_bytes(8, "big"))
            expected_hash.update(encoded)
            expected_hash.update(len(raw).to_bytes(8, "big"))
            expected_hash.update(raw)
            self.assertEqual((self.dest / "source" / path).read_bytes(), raw)
            self.assertEqual(manifest["files"][path], {
                "sha256": hashlib.sha256(raw).hexdigest(),
                "line_count": len(expected_lines[path]),
            })
        self.assertEqual(manifest["snapshot_sha256"], expected_hash.hexdigest())
        self.assertFalse((self.dest / "source" / "unselected.md").exists())
        for filename in manifest["packs"].values():
            text = (self.dest / filename).read_text("utf-8")
            for path, lines in expected_lines.items():
                self.assertIn(f"{path}:L1-L{len(lines)}", text)
                for number, line in enumerate(lines, 1):
                    self.assertIn(f"{number:6d} | {line}\n", text)
            self.assertNotIn("OMITTED", text)
        self.assertEqual(sp.validate_evidence(manifest, self.dest, self.evidence()), [])
        self.assertEqual(sp.validate_evidence(manifest, self.dest, self.evidence(
            start_line=1, end_line=4, quote="# Engineering\nSynthetic design\n\nLast line",
        )), [])
        self.write("docs/design.md", b"Synthetic checkout changed\n")
        self.assertEqual(sp.validate_evidence(manifest, self.dest, self.evidence()), [])

    def test_all_requested_engineering_extensions_and_empty_files_are_supported(self):
        extensions = ("py", "md", "txt", "json", "yaml", "yml", "toml", "sql",
                      "js", "jsx", "ts", "tsx", "sh", "ps1", "html", "css",
                      "xml", "java", "cs", "go", "rs")
        paths = [f"engineering/example.{extension}" for extension in extensions]
        for path in paths:
            self.write(path, b"Synthetic engineering text; not necessarily parseable code\n")
        paths.append("docs/empty.txt")
        self.write(paths[-1], b"")
        manifest = self.build(paths)
        self.assertEqual(set(manifest["files"]), set(paths))
        self.assertEqual(manifest["files"][paths[-1]]["line_count"], 0)
        self.assertEqual((self.dest / "source" / paths[-1]).read_bytes(), b"")

    def test_additional_engineering_inputs_preserve_bytes_and_exact_citations(self):
        paths = ["src/example.c", "include/example.h", "src/example.cpp",
                 "docs/design.rst", "infra/main.tf", "build/Dockerfile", "build/Makefile",
                 "src/uppercase.C", "include/uppercase.H", "src/uppercase.CPP",
                 "docs/uppercase.RST", "infra/uppercase.TF"]
        raw = b"# Synthetic engineering input\r\n"
        for path in paths:
            self.write(path, raw)
        manifest = self.build(paths)
        self.assertEqual(manifest["context_paths"], paths)
        self.assertEqual(set(manifest["files"]), set(paths))
        for path in paths:
            with self.subTest(path=path):
                self.assertEqual((self.dest / "source" / path).read_bytes(), raw)
                self.assertEqual(sp.validate_evidence(manifest, self.dest, self.evidence(
                    path=path, start_line=1, end_line=1, quote="Synthetic engineering input",
                )), [])

    def test_extensionless_engineering_exceptions_require_exact_basenames(self):
        for name in ("dockerfile", "DOCKERFILE", "makefile", "MAKEFILE", "MakeFile",
                     "Dockerfile.dev", "Makefile.local", "MyDockerfile", "GNUmakefile"):
            with self.subTest(name=name):
                with self.assertRaisesRegex(sp.SourcePackError, "approved engineering-text"):
                    self.build([f"build/{name}"])
                self.assertFalse(self.dest.parent.exists())

    def test_additional_engineering_inputs_retain_content_size_and_path_checks(self):
        names = ("example.c", "example.h", "example.cpp", "design.rst", "main.tf",
                 "Dockerfile", "Makefile")
        for name in names:
            path = f"engineering/{name}"
            for raw, error in ((b"\xff", "not UTF-8"), (b"synthetic\x00", "control-byte"),
                               (b"synthetic\x1b", "control-byte")):
                self.write(path, raw)
                with self.subTest(path=path, raw=raw):
                    with self.assertRaisesRegex(sp.SourcePackError, error):
                        self.build([path])
                    self.assertFalse(self.dest.parent.exists())
            self.write(path, b"Synthetic engineering input\n")
            with self.subTest(path=path, check="size"), patch.object(sp, "MAX_TOTAL_BYTES", 8):
                with self.assertRaisesRegex(sp.SourcePackError, "size budget"):
                    self.build([path])
                self.assertFalse(self.dest.parent.exists())
            for folder, error in (("secrets", "Credential-looking"),
                                  (".ssh", "Credential-looking"),
                                  ("exports", "Data-export-looking")):
                with self.subTest(path=path, folder=folder):
                    with self.assertRaisesRegex(sp.SourcePackError, error):
                        self.build([f"{folder}/{name}"])
                    self.assertFalse(self.dest.parent.exists())

    def test_non_bmp_and_unicode_separators_keep_physical_line_grounding(self):
        self.write("docs/design.md", "Heading\nSynthetic design 😀\u2028not a new line\n".encode("utf-8"))
        manifest = self.build(["docs/design.md"])
        self.assertEqual(manifest["files"]["docs/design.md"]["line_count"], 2)
        self.assertEqual(sp.validate_evidence(manifest, self.dest, self.evidence(
            quote="Synthetic design 😀\u2028not a new line",
        )), [])
        self.assertTrue(sp.validate_evidence(manifest, self.dest, self.evidence(
            quote="Synthetic design 😀\nnot a new line",
        )))

    def test_tampering_bad_quotes_ranges_and_unselected_citations_are_rejected(self):
        self.write("docs/design.md", b"Heading\nSynthetic design\n" + b"synthetic line\n" * 45)
        manifest = self.build(["docs/design.md"])
        for changes in ({"quote": "synthetic design"}, {"quote": "Synthetic  design"},
                        {"quote": ""}, {"start_line": 1, "end_line": 1},
                        {"start_line": True}, {"end_line": 48},
                        {"start_line": 1, "end_line": 41}, {"path": "docs/unlisted.md"},
                        {"path": "../design.md"}, {"path": "credentials.json"}):
            with self.subTest(changes=changes):
                self.assertTrue(sp.validate_evidence(manifest, self.dest, self.evidence(**changes)))
        snapshot = self.dest / "source" / "docs/design.md"
        snapshot.write_bytes(snapshot.read_bytes().replace(b"Synthetic design", b"Synthetic change"))
        self.assertIn("sha256 mismatch", " ".join(sp.validate_evidence(
            manifest, self.dest, self.evidence())))
        snapshot.unlink()
        self.assertTrue(sp.validate_evidence(manifest, self.dest, self.evidence()))

    def test_context_manifest_requires_valid_unique_paths_listed_in_files(self):
        self.write("docs/design.md", b"Heading\nSynthetic design\n")
        manifest = self.build(["docs/design.md"])
        bad_paths = (None, "docs/design.md", [], ["docs/design.md", "docs/design.md"],
                     ["docs/design.md", "docs/missing.md"],
                     ["docs/design.md", "../outside.md"],
                     ["docs/design.md", "credentials.json"])
        for paths in bad_paths:
            bad = {**manifest, "context_paths": paths}
            with self.subTest(paths=paths):
                self.assertTrue(sp.validate_evidence(bad, self.dest, self.evidence()))
        for snapshot_format in (None, "explicit-text-context-v2"):
            bad = {**manifest, "snapshot_format": snapshot_format}
            self.assertTrue(sp.validate_evidence(bad, self.dest, self.evidence()))

    def test_evidence_requires_explicit_context_format(self):
        self.write("src/unapproved.py", b"# Synthetic design\n")
        manifest = self.build(["src/unapproved.py"])
        citation = self.evidence(path="src/unapproved.py", start_line=1, end_line=1)
        self.assertEqual(sp.validate_evidence(manifest, self.dest, citation), [])
        for snapshot_format in (None, "unknown"):
            invalid = {**manifest, "snapshot_format": snapshot_format}
            self.assertTrue(sp.validate_evidence(invalid, self.dest, citation))
            del invalid["context_paths"]
            self.assertTrue(sp.validate_evidence(invalid, self.dest, citation))

    def test_unsafe_and_secret_looking_paths_fail_before_any_reads_or_outputs(self):
        self.write("safe.md", b"Synthetic engineering text\n")
        bad_paths = ("../escape.md", "/absolute.md", "C:/escape.md", "docs\\note.md",
                     "docs/../note.md", "./safe.md", "docs//note.md", "docs/*.md",
                     "docs/[a].md", "safe.md:stream", "safe.md/", "safe.csv", ".env",
                     ".env.local", "config/.env.json", "credentials.json", "CREDENTIALS.JSON",
                     "config/secrets.yaml", "private_key.txt", ".ssh/config.txt",
                     "exports/example.json", "customer_records.json", "dump.sql",
                     "docs/CON.txt", "docs/CON .txt", "docs/trailing./note.md",
                     "docs/line\nname.md", "docs")
        for path in bad_paths:
            with self.subTest(path=path), patch.object(sp, "_read_source") as reads:
                with self.assertRaises(sp.SourcePackError):
                    self.build(["safe.md", path])
                reads.assert_not_called()
                self.assertFalse(self.dest.exists())

    def test_duplicate_paths_and_invalid_roles_fail_before_source_reads(self):
        for paths in (["safe.md", "safe.md"], ["Safe.md", "safe.md"], None, "safe.md", [12]):
            with self.subTest(paths=paths), patch.object(sp, "_read_source") as reads:
                with self.assertRaises(sp.SourcePackError):
                    self.build(paths)
                reads.assert_not_called()
        for roles in ((), ("one", "two"), ("one", "two", "three", "four"),
                      ("one", "one", "three"), ("one", "ONE", "three"),
                      ("../one", "two", "three"), ("a/b", "two", "three"),
                      ("a:stream", "two", "three"), ("a" * 65, "two", "three"),
                      (1, "two", "three"), ["one", "two", "three"]):
            with self.subTest(roles=roles), self.assertRaises(sp.SourcePackError):
                self.build([], roles=roles)
        self.assertFalse(self.dest.exists())

    def test_missing_directory_and_binary_inputs_never_create_outputs(self):
        (self.repo / "directory.md").mkdir()
        self.write("binary.md", b"synthetic\x00binary")
        self.write("invalid.txt", b"\xff\xfe")
        self.write("controls.txt", b"synthetic\x1b[0m")
        for path in ("missing.md", "directory.md", "binary.md", "invalid.txt", "controls.txt"):
            with self.subTest(path=path):
                with self.assertRaises(sp.SourcePackError):
                    self.build([path])
                self.assertFalse(self.dest.exists())
        with self.assertRaises(sp.SourcePackError):
            self.build([], root=self.root / "missing")

    def test_empty_destination_is_valid_but_nonempty_or_file_is_not_overwritten(self):
        self.dest.parent.mkdir()
        self.dest.write_bytes(b"Synthetic existing artifact")
        with self.assertRaises(sp.SourcePackError):
            self.build([])
        self.assertEqual(self.dest.read_bytes(), b"Synthetic existing artifact")
        self.dest.unlink()
        self.dest.mkdir()
        keep = self.dest / "keep.txt"
        keep.write_bytes(b"Synthetic existing artifact")
        with self.assertRaises(sp.SourcePackError):
            self.build([])
        self.assertEqual(list(self.dest.iterdir()), [keep])
        keep.unlink()
        self.assertEqual(self.build([])["files"], {})

    def test_links_and_junctions_in_sources_and_destinations_are_rejected(self):
        self.write("docs/design.md", b"Heading\nSynthetic design\n")
        original_lstat = Path.lstat
        for candidate in (self.repo, self.repo / "docs", self.repo / "docs/design.md",
                          self.dest.parent, self.dest):
            for mode in ("symlink", "junction"):
                def lstat(path, *args, _cand=candidate, _mode=mode, **kwargs):
                    if path == _cand:
                        return SimpleNamespace(
                            st_mode=stat.S_IFLNK if _mode == "symlink" else stat.S_IFDIR,
                            st_file_attributes=0x400 if _mode == "junction" else 0,
                        )
                    return original_lstat(path, *args, **kwargs)
                with (
                    self.subTest(candidate=candidate, mode=mode),
                    patch.object(Path, "lstat", lstat),
                    self.assertRaises(sp.SourcePackError),
                ):
                    self.build(["docs/design.md"])
        self.assertFalse(self.dest.exists())

    def test_source_total_and_rendered_utf16_budgets_fail_before_outputs(self):
        self.write("large.md", b"x" * (sp.MAX_TOTAL_BYTES + 1))
        with self.assertRaisesRegex(sp.SourcePackError, "size budget"):
            self.build(["large.md"])
        self.write("large.md", b"x" * 60_001)
        with self.assertRaisesRegex(sp.SourcePackError, "pack exceeds"):
            self.build(["large.md"])
        # Python len is below 60,000; UTF-16 is above it even before numbering.
        self.write("large.md", ("😀" * 30_001).encode("utf-8"))
        with self.assertRaisesRegex(sp.SourcePackError, "pack exceeds"):
            self.build(["large.md"])
        self.write("large.md", b"x\n" * 7_000)
        with self.assertRaisesRegex(sp.SourcePackError, "pack exceeds"):
            self.build(["large.md"])
        with patch.object(sp, "MAX_TOTAL_BYTES", 300), self.assertRaisesRegex(sp.SourcePackError, "size budget"):
            self.build([])
        self.assertEqual(sp.MAX_CONTEXT_PACK_UTF16_UNITS, 60_000)
        self.assertEqual(sp.MAX_TOTAL_BYTES, 8_000_000)
        self.assertFalse(self.dest.exists())

    def test_exact_60000_unit_boundary_accounts_for_every_role_and_all_numbering(self):
        path = "engineering/boundary.md"
        self.write(path, b"x")
        roles = ("a", "longer_role", "c")
        baseline_dest = self.repo / "runs" / "baseline"
        baseline = self.build([path], roles=roles, dest=baseline_dest)
        overhead = max(len((baseline_dest / filename).read_text("utf-8").encode("utf-16-le")) // 2
                       for filename in baseline["packs"].values()) - 1
        self.write(path, b"x" * (60_000 - overhead))
        manifest = self.build([path], roles=roles)
        units = [len((self.dest / filename).read_text("utf-8").encode("utf-16-le")) // 2
                 for filename in manifest["packs"].values()]
        self.assertEqual(max(units), 60_000)
        self.write(path, b"x" * (60_001 - overhead))
        rejected = self.repo / "runs" / "rejected"
        with self.assertRaisesRegex(sp.SourcePackError, "pack exceeds"):
            self.build([path], roles=roles, dest=rejected)
        self.assertFalse(rejected.exists())


if __name__ == "__main__":
    unittest.main()

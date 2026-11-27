"""scripts/install.py: owned installs, verification and refusals, run through its CLI."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
INSTALLER = REPO / "scripts" / "install.py"
SKILL = REPO / "skills" / "architecture-audit"
MANIFEST = ".architecture-audit-manifest.json"


def expected_files() -> set[str]:
    return {
        path.relative_to(SKILL).as_posix()
        for path in SKILL.rglob("*")
        if path.is_file()
        and path.relative_to(SKILL).parts[0] not in {"tests", ".agent"}
        and "__pycache__" not in path.parts
        and path.name != ".DS_Store"
    }


class Installer(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="install-test"))
        self.addCleanup(shutil.rmtree, self.tmp)
        self.dest = self.tmp / "skills" / "architecture-audit"

    def run_cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(INSTALLER), *args], capture_output=True, text=True, check=False, cwd=self.tmp
        )

    def install(self) -> None:
        result = self.run_cli("install", "--provider", "claude", "--dest", str(self.dest))
        self.assertEqual(result.returncode, 0, result.stderr)

    def snapshot(self) -> dict[str, bytes]:
        return {p.relative_to(self.dest).as_posix(): p.read_bytes() for p in self.dest.rglob("*") if p.is_file()}

    def rewrite_manifest(self) -> None:
        """Make the manifest match the files on disk, as an older release would have."""
        files = {name: hashlib.sha256(data).hexdigest() for name, data in self.snapshot().items() if name != MANIFEST}
        (self.dest / MANIFEST).write_text(json.dumps({"version": 1, "files": files}))

    def test_fresh_install_lists_every_shipped_file_and_skips_tests(self) -> None:
        self.install()
        manifest = json.loads((self.dest / MANIFEST).read_text())
        self.assertEqual(manifest["version"], 1)
        self.assertEqual(set(manifest["files"]), expected_files())
        for name, digest in manifest["files"].items():
            self.assertEqual(hashlib.sha256((self.dest / name).read_bytes()).hexdigest(), digest)
        self.assertFalse((self.dest / "tests").exists())
        self.assertFalse((self.dest / ".agent").exists())
        self.assertEqual(self.run_cli("verify", "--provider", "claude", "--dest", str(self.dest)).returncode, 0)

    def test_manifest_command_matches_the_installed_manifest(self) -> None:
        self.install()
        printed = self.run_cli("manifest", "--provider", "claude")
        self.assertEqual(printed.returncode, 0)
        self.assertEqual(printed.stdout, (self.dest / MANIFEST).read_text())

    def test_reinstall_of_a_current_copy_changes_nothing(self) -> None:
        self.install()
        before = self.snapshot()
        result = self.run_cli("install", "--provider", "claude", "--dest", str(self.dest))
        self.assertEqual(result.returncode, 0)
        self.assertIn("up to date", result.stdout)
        self.assertEqual(self.snapshot(), before)

    def test_an_older_owned_copy_is_reported_outdated_then_updated(self) -> None:
        self.install()
        (self.dest / "SKILL.md").write_text("older release\n")
        (self.dest / "references" / "retired.md").write_text("gone upstream\n")
        self.rewrite_manifest()
        self.assertEqual(self.run_cli("verify", "--provider", "claude", "--dest", str(self.dest)).returncode, 1)
        dry = self.run_cli("install", "--provider", "claude", "--dest", str(self.dest), "--dry-run")
        self.assertIn("would update", dry.stdout)
        self.assertEqual((self.dest / "SKILL.md").read_text(), "older release\n")
        updated = self.run_cli("install", "--provider", "claude", "--dest", str(self.dest))
        self.assertTrue(updated.stdout.startswith("updated: "), updated.stdout)
        self.assertEqual((self.dest / "SKILL.md").read_bytes(), (SKILL / "SKILL.md").read_bytes())
        self.assertFalse((self.dest / "references" / "retired.md").exists())
        self.assertFalse(self.dest.with_name("architecture-audit.previous").exists())
        self.assertEqual(self.run_cli("verify", "--provider", "claude", "--dest", str(self.dest)).returncode, 0)

    def test_a_hand_edited_copy_is_a_conflict_and_is_kept(self) -> None:
        self.install()
        (self.dest / "SKILL.md").write_text("local edit\n")
        self.assertEqual(self.run_cli("verify", "--provider", "claude", "--dest", str(self.dest)).returncode, 3)
        result = self.run_cli("install", "--provider", "claude", "--dest", str(self.dest))
        self.assertEqual(result.returncode, 3)
        self.assertIn("modified file: SKILL.md", result.stderr)
        self.assertEqual((self.dest / "SKILL.md").read_text(), "local edit\n")
        self.assertEqual(self.run_cli("uninstall", "--provider", "claude", "--dest", str(self.dest)).returncode, 3)
        self.assertTrue(self.dest.exists())

    def test_unlisted_and_missing_entries_are_conflicts(self) -> None:
        cases: list[tuple[Callable[[Path], object], str]] = [
            (lambda d: (d / "notes.md").write_text("mine\n"), "unlisted file: notes.md"),
            (lambda d: (d / "extra").mkdir(), "unlisted directory: extra"),
            (lambda d: (d / "SKILL.md").unlink(), "missing a file: SKILL.md"),
        ]
        for change, message in cases:
            with self.subTest(message):
                if self.dest.exists():
                    shutil.rmtree(self.dest)
                self.install()
                change(self.dest)
                result = self.run_cli("verify", "--provider", "claude", "--dest", str(self.dest))
                self.assertEqual(result.returncode, 3)
                self.assertIn(message, result.stderr)

    def test_a_directory_without_a_manifest_is_never_overwritten(self) -> None:
        self.dest.mkdir(parents=True)
        (self.dest / "SKILL.md").write_text("someone else's skill\n")
        result = self.run_cli("install", "--provider", "claude", "--dest", str(self.dest))
        self.assertEqual(result.returncode, 3)
        self.assertIn("not installed by this tool", result.stderr)
        self.assertEqual((self.dest / "SKILL.md").read_text(), "someone else's skill\n")

    def test_a_manifest_path_outside_the_skill_is_rejected(self) -> None:
        self.install()
        manifest = json.loads((self.dest / MANIFEST).read_text())
        manifest["files"]["../escape.md"] = "0" * 64
        (self.dest / MANIFEST).write_text(json.dumps(manifest))
        result = self.run_cli("uninstall", "--provider", "claude", "--dest", str(self.dest))
        self.assertEqual(result.returncode, 3)
        self.assertIn("invalid path", result.stderr)
        self.assertTrue(self.dest.exists())

    def test_a_symlink_to_an_intact_copy_is_a_conflict(self) -> None:
        real = self.tmp / "elsewhere"
        self.assertEqual(self.run_cli("install", "--provider", "claude", "--dest", str(real)).returncode, 0)
        self.dest.parent.mkdir(parents=True)
        self.dest.symlink_to(real, target_is_directory=True)
        result = self.run_cli("install", "--provider", "claude", "--dest", str(self.dest))
        self.assertEqual(result.returncode, 3)
        self.assertIn("is not a directory", result.stderr)
        self.assertEqual(self.run_cli("uninstall", "--provider", "claude", "--dest", str(self.dest)).returncode, 3)
        self.assertTrue((real / MANIFEST).is_file())

    def test_a_leftover_backup_blocks_the_install(self) -> None:
        self.dest.with_name("architecture-audit.previous").mkdir(parents=True)
        result = self.run_cli("install", "--provider", "claude", "--dest", str(self.dest))
        self.assertEqual(result.returncode, 3)
        self.assertIn("interrupted install", result.stderr)
        self.assertFalse(self.dest.exists())

    def test_uninstall_removes_an_intact_copy(self) -> None:
        self.install()
        self.assertEqual(
            self.run_cli("uninstall", "--provider", "claude", "--dest", str(self.dest), "--dry-run").returncode, 0
        )
        self.assertTrue(self.dest.exists())
        self.assertEqual(self.run_cli("uninstall", "--provider", "claude", "--dest", str(self.dest)).returncode, 0)
        self.assertFalse(self.dest.exists())

    def test_claude_install_resolves_agent_model_tiers_and_copies_the_rest(self) -> None:
        self.install()
        self.assertIn("\nmodel: sonnet\n", (self.dest / "agents" / "orchestrator.md").read_text())
        self.assertIn("\nmodel: opus\n", (self.dest / "agents" / "report-writer.md").read_text())
        for name in expected_files():
            installed = (self.dest / name).read_text()
            if name.startswith("agents/"):
                self.assertNotRegex(installed, r"(?m)^\s*model:\s*(cheap|mid|frontier)\s*$", name)
                source = (SKILL / name).read_text()
                for tier, model in (("cheap", "haiku"), ("mid", "sonnet"), ("frontier", "opus")):
                    source = source.replace(f"\nmodel: {tier}\n", f"\nmodel: {model}\n")
                self.assertEqual(installed, source, name)
            else:
                self.assertEqual(installed, (SKILL / name).read_text(), name)

    def test_codex_install_keeps_the_tiers_and_claude_verify_calls_it_outdated(self) -> None:
        result = self.run_cli("install", "--provider", "codex", "--dest", str(self.dest))
        self.assertEqual(result.returncode, 0, result.stderr)
        for name in expected_files():
            self.assertEqual((self.dest / name).read_bytes(), (SKILL / name).read_bytes(), name)
        self.assertEqual(self.run_cli("verify", "--provider", "codex", "--dest", str(self.dest)).returncode, 0)
        self.assertEqual(self.run_cli("verify", "--provider", "claude", "--dest", str(self.dest)).returncode, 1)

    def test_provider_with_project_dir_installs_into_the_project(self) -> None:
        for provider, folder in (("claude", ".claude"), ("codex", ".agents")):
            with self.subTest(provider):
                result = self.run_cli("install", "--provider", provider, "--project-dir", str(self.tmp))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue((self.tmp / folder / "skills" / "architecture-audit" / MANIFEST).is_file())


if __name__ == "__main__":
    unittest.main()

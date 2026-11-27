"""scripts/sync-upstream against a throwaway upstream and a throwaway copy of this repository."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "sync-upstream"
SKILL_PATH = "skills/architecture-audit"
# No inherited GIT_DIR, GIT_WORK_TREE or GIT_INDEX_FILE: run from a git hook, they
# would point these throwaway repositories at the repository being tested.
ENV = dict(
    {key: value for key, value in os.environ.items() if not key.startswith("GIT_")},
    GIT_CONFIG_GLOBAL=os.devnull,
    GIT_CONFIG_NOSYSTEM="1",
    GIT_AUTHOR_NAME="Ann",
    GIT_AUTHOR_EMAIL="ann@example.com",
    GIT_COMMITTER_NAME="Ann",
    GIT_COMMITTER_EMAIL="ann@example.com",
)


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True, env=ENV
    ).stdout.strip()


def write(repo: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = repo / SKILL_PATH / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def commit(repo: Path, files: dict[str, str], message: str) -> str:
    write(repo, files)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


BASE = {"SKILL.md": "skill\nline two\n", "references/standard.md": "rule one\nrule two\n"}


class SyncUpstream(unittest.TestCase):
    def setUp(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="sync-test"))
        self.addCleanup(shutil.rmtree, tmp)
        self.upstream = tmp / "upstream"
        self.fork = tmp / "fork"
        for repo in (self.upstream, self.fork):
            repo.mkdir()
            git(repo, "init", "-q", "-b", "main")
        self.base = commit(self.upstream, BASE, "upstream base")
        (self.fork / "scripts").mkdir()
        shutil.copy(SCRIPT, self.fork / "scripts" / "sync-upstream")
        config = {"repository": str(self.upstream), "ref": "main", "path": SKILL_PATH, "synced_commit": self.base}
        (self.fork / "upstream.json").write_text(json.dumps(config, indent=2) + "\n")
        commit(self.fork, BASE, "import")

    def sync(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(self.fork / "scripts" / "sync-upstream"), *args],
            capture_output=True,
            text=True,
            check=False,
            env=ENV,
        )

    def synced(self) -> str:
        return str(json.loads((self.fork / "upstream.json").read_text())["synced_commit"])

    def read(self, name: str) -> str:
        return (self.fork / SKILL_PATH / name).read_text()

    def test_status_reports_both_directions_and_changes_nothing(self) -> None:
        commit(self.fork, {"SKILL.md": "skill\nlocal fix\n"}, "local fix")
        commit(self.upstream, {"references/standard.md": "rule one\nrule two\nrule three\n"}, "upstream rule")
        head = git(self.fork, "rev-parse", "HEAD")
        result = self.sync("status")
        self.assertEqual(result.returncode, 0, result.stderr)
        incoming, local = result.stdout.split("local-only changes", 1)
        self.assertIn("references/standard.md", incoming)
        self.assertIn("applies cleanly", incoming)
        self.assertNotIn("SKILL.md", incoming)
        self.assertIn("SKILL.md", local)
        self.assertNotIn("standard.md", local)
        self.assertEqual((git(self.fork, "rev-parse", "HEAD"), self.synced()), (head, self.base))
        self.assertEqual(git(self.fork, "status", "--porcelain"), "")

    def test_pull_applies_upstream_changes_and_keeps_local_ones(self) -> None:
        commit(self.fork, {"SKILL.md": "skill\nlocal fix\n"}, "local fix")
        new = commit(self.upstream, {"references/standard.md": "rule one\nrule two\nrule three\n"}, "upstream rule")
        result = self.sync("pull")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read("references/standard.md"), "rule one\nrule two\nrule three\n")
        self.assertEqual(self.read("SKILL.md"), "skill\nlocal fix\n")
        self.assertEqual(self.synced(), new)
        self.assertIn("upstream.json", git(self.fork, "diff", "--cached", "--name-only"))

    def test_pull_of_a_change_upstream_merged_from_here_leaves_nothing_local_only(self) -> None:
        commit(self.fork, {"SKILL.md": "skill\nlocal fix\n"}, "local fix")
        commit(self.upstream, {"SKILL.md": "skill\nlocal fix\n"}, "merged the fix")
        self.assertEqual(self.sync("pull").returncode, 0)
        git(self.fork, "commit", "-q", "-m", "sync")
        result = self.sync("status")
        self.assertIn("incoming upstream changes since the last sync:\n  none", result.stdout)
        self.assertIn("not upstream yet):\n  none", result.stdout)

    def test_pull_with_a_conflict_stops_with_markers(self) -> None:
        commit(self.fork, {"SKILL.md": "skill\nlocal fix\n"}, "local fix")
        commit(self.upstream, {"SKILL.md": "skill\nupstream fix\n"}, "upstream fix")
        self.assertIn("will conflict", self.sync("status").stdout)
        self.assertEqual(git(self.fork, "status", "--porcelain"), "")
        result = self.sync("pull")
        self.assertEqual(result.returncode, 1)
        self.assertIn("<<<<<<<", self.read("SKILL.md"))
        self.assertIn("conflicts", result.stderr)

    def test_pull_refuses_uncommitted_skill_changes(self) -> None:
        commit(self.upstream, {"SKILL.md": "skill\nupstream fix\n"}, "upstream fix")
        write(self.fork, {"SKILL.md": "work in progress\n"})
        result = self.sync("pull")
        self.assertEqual(result.returncode, 2)
        self.assertIn("commit or stash", result.stderr)
        self.assertEqual((self.read("SKILL.md"), self.synced()), ("work in progress\n", self.base))

    def test_pull_that_cannot_apply_changes_nothing(self) -> None:
        commit(self.fork, {"references/standard.md": "rule one\nlocal rule\n"}, "local rule")
        git(self.upstream, "rm", "-q", f"{SKILL_PATH}/references/standard.md")
        commit(self.upstream, {"SKILL.md": "skill\nline two\nline three\n"}, "drop the standard, extend the skill")
        result = self.sync("pull")
        self.assertEqual(result.returncode, 2)
        self.assertIn("did not apply and nothing was changed", result.stderr)
        self.assertEqual((self.synced(), git(self.fork, "status", "--porcelain")), (self.base, ""))
        self.assertEqual(self.read("SKILL.md"), BASE["SKILL.md"])

    def test_pull_blocked_by_an_ignored_file_changes_nothing(self) -> None:
        (self.fork / ".gitignore").write_text("*.patch\n")
        commit(self.fork, {}, "ignore patches")
        write(self.fork, {"references/fix.patch": "mine\n"})
        commit(self.upstream, {"references/fix.patch": "upstream\n"}, "upstream adds a file")
        result = self.sync("pull")
        self.assertEqual(result.returncode, 2)
        self.assertEqual((self.synced(), self.read("references/fix.patch")), (self.base, "mine\n"))
        self.assertEqual(git(self.fork, "status", "--porcelain"), "")

    def test_pull_refuses_untracked_files_and_a_dirty_upstream_json(self) -> None:
        commit(self.upstream, {"SKILL.md": "skill\nupstream fix\n"}, "upstream fix")
        git(self.fork, "config", "status.showUntrackedFiles", "no")
        for dirty in (
            lambda: write(self.fork, {"references/new/notes.md": "draft\n"}),
            lambda: (self.fork / "upstream.json").write_text((self.fork / "upstream.json").read_text() + "\n"),
        ):
            with self.subTest():
                git(self.fork, "reset", "-q", "--hard")
                git(self.fork, "clean", "-qfd")
                dirty()
                result = self.sync("pull")
                self.assertEqual(result.returncode, 2, result.stdout)
                self.assertIn("commit or stash", result.stderr)
                self.assertEqual(self.read("SKILL.md"), BASE["SKILL.md"])

    def test_outgoing_keeps_crlf_lines_and_notes_uncommitted_edits(self) -> None:
        crlf = self.fork / SKILL_PATH / "references" / "windows.md"
        crlf.write_bytes(b"first\r\nsecond\r\n")
        git(self.fork, "add", "-A")
        git(self.fork, "commit", "-q", "-m", "crlf file")
        write(self.fork, {"SKILL.md": "uncommitted\n"})
        patch = self.fork.parent / "out.patch"
        result = self.sync("outgoing", "--output", str(patch))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("not in the patch", result.stdout)
        subprocess.run(["git", "-C", str(self.upstream), "apply", str(patch)], check=True, env=ENV)
        self.assertEqual((self.upstream / SKILL_PATH / "references" / "windows.md").read_bytes(), crlf.read_bytes())
        self.assertEqual((self.upstream / SKILL_PATH / "SKILL.md").read_text(), BASE["SKILL.md"])

    def test_outgoing_patch_carries_only_local_changes_onto_a_moved_upstream(self) -> None:
        commit(self.fork, {"SKILL.md": "skill\nlocal fix\n", "references/new.md": "new\n"}, "local fix")
        commit(self.upstream, {"references/standard.md": "rule one\nrule two\nrule three\n"}, "upstream rule")
        patch = self.fork.parent / "out.patch"
        result = self.sync("outgoing", "--output", str(patch))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("run `pull` first", result.stdout)
        subprocess.run(["git", "-C", str(self.upstream), "apply", str(patch)], check=True, env=ENV)
        for name in ("SKILL.md", "references/new.md"):
            self.assertEqual((self.upstream / SKILL_PATH / name).read_text(), self.read(name))
        upstream_rule = (self.upstream / SKILL_PATH / "references/standard.md").read_text()
        self.assertEqual(upstream_rule, "rule one\nrule two\nrule three\n")

    def test_a_ref_without_the_synced_commit_is_refused(self) -> None:
        self.assertEqual(self.sync("status").returncode, 0)
        git(self.upstream, "checkout", "-q", "--orphan", "rewritten")
        commit(self.upstream, {"SKILL.md": "other history\n"}, "rewrite")
        result = self.sync("--ref", "rewritten", "status")
        self.assertEqual(result.returncode, 2)
        self.assertIn("does not contain synced commit", result.stderr)

    def test_a_ref_whose_history_was_never_fetched_is_refused(self) -> None:
        git(self.upstream, "checkout", "-q", "--orphan", "rewritten")
        commit(self.upstream, {"SKILL.md": "other history\n"}, "rewrite")
        result = self.sync("--ref", "rewritten", "status")
        self.assertEqual(result.returncode, 2)
        self.assertIn("is not in the fetched history", result.stderr)


if __name__ == "__main__":
    unittest.main()

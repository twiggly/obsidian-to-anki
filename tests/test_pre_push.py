import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parents[1] / "scripts/pre_push.py"
GIT = shutil.which("git")

# The committed marker identifies the snapshot and names the target that should fail.
MAKEFILE = r""".PHONY: check smoke-install
check smoke-install:
	@printf '%s\t%s\t%s\t%s\t%s\n' "$$(cat marker)" "$@" \
		"$$OBSIDIAN_TK_SMOKE" "$(PYTHON)" "$$PWD" >> "$$PUSH_TEST_LOG"
	@test "$@" != "$$(cat marker)"
	@test ! -e untracked
"""


@unittest.skipUnless(
    GIT and shutil.which("make") and os.name == "posix", "Pre-push tests require POSIX make and Git"
)
class PrePushTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = root / "local checkout"
        self.repo.mkdir()
        self.log = root / "checks.log"
        self.python = self.repo / ".venv/bin/python"
        self.fallback = root / "bin/python3.15"
        for interpreter in (self.python, self.fallback):
            interpreter.parent.mkdir(parents=True)
            interpreter.symlink_to(sys.executable)
        (self.fallback.parent / "python3").symlink_to(sys.executable)
        # Do not inherit the calling hook's Git directory, index or remote settings.
        self.env = {
            "HOME": str(root),
            "TMPDIR": str(root),
            "PATH": f"{self.fallback.parent}{os.pathsep}{os.defpath}",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_ALLOW_PROTOCOL": "file",
            "GIT_TERMINAL_PROMPT": "0",
            "OBSIDIAN_TK_SMOKE": "0",
            "PUSH_TEST_LOG": str(self.log),
        }
        self.git("init", "--initial-branch=main")
        self.git("init", "--bare", "--initial-branch=main", str(root / "remote.git"))
        self.git("remote", "add", "origin", str(root / "remote.git"))
        self.git("config", "user.name", "Hook tests")
        self.git("config", "user.email", "hooks@example.invalid")
        self.hook = self.repo / ".git/hooks/pre-push"
        self.install()
        (self.repo / "Makefile").write_text(MAKEFILE, encoding="utf-8")
        self.marker = self.repo / "marker"

    def install(self, *, succeeds=True):
        result = subprocess.run(
            [sys.executable, "-I", HOOK, "--install"],
            cwd=self.repo,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(result.returncode == 0, succeeds, result.stdout + result.stderr)
        return result.stderr

    def git(self, *args, succeeds=True):
        result = subprocess.run(
            [GIT, *args], cwd=self.repo, env=self.env, capture_output=True, text=True, timeout=15
        )
        self.assertEqual(result.returncode == 0, succeeds, result.stdout + result.stderr)
        return result.stdout.strip()

    def commit(self, marker):
        self.marker.write_text(marker, encoding="utf-8")
        self.git("add", "Makefile", "marker")
        self.git("commit", "-m", marker)

    def checks(self, python=None):
        events = []
        for line in self.log.read_text(encoding="utf-8").splitlines():
            marker, goal, native, executable, directory = line.split("\t")
            self.assertEqual(native, "1")
            self.assertEqual(Path(executable), python or self.python)
            self.assertNotEqual(Path(directory), self.repo)
            self.assertFalse(Path(directory).exists(), f"Snapshot left behind at {directory}")
            events.append((marker, goal))
        return events

    def test_install_is_repeatable_and_preserves_custom_hooks(self):
        self.install()
        self.assertEqual(self.hook.read_bytes(), HOOK.read_bytes())
        self.assertTrue(os.access(self.hook, os.X_OK))
        self.hook.write_bytes(b"#!/bin/sh\nexit 1\n")
        self.assertIn("Existing hook", self.install(succeeds=False))
        self.assertEqual(self.hook.read_bytes(), b"#!/bin/sh\nexit 1\n")

    def test_install_respects_custom_hooks_directory(self):
        self.git("config", "core.hooksPath", "custom-hooks")
        self.assertIn("Custom Git hooks path", self.install(succeeds=False))
        self.assertEqual(self.git("config", "--get", "core.hooksPath"), "custom-hooks")
        self.assertFalse((self.repo / "custom-hooks").exists())

    def test_direct_push_checks_committed_snapshot_and_preserves_local_changes(self):
        self.commit("ready")
        self.marker.write_text("check", encoding="utf-8")
        self.git("add", "marker")
        self.marker.write_text("smoke-install", encoding="utf-8")
        (self.repo / "untracked").write_text("keep", encoding="utf-8")

        self.git("push", "origin", "main")

        self.assertEqual(self.checks(), [("ready", "check"), ("ready", "smoke-install")])
        self.assertEqual(
            self.git("ls-remote", "--heads", "origin"),
            self.git("rev-parse", "HEAD") + "\trefs/heads/main",
        )
        self.assertEqual(self.git("show", ":marker"), "check")
        self.assertEqual(self.marker.read_text(encoding="utf-8"), "smoke-install")
        self.assertEqual((self.repo / "untracked").read_text(encoding="utf-8"), "keep")

    def test_each_failed_target_blocks_push_even_with_a_local_fix(self):
        for target in ("check", "smoke-install"):
            with self.subTest(target=target):
                self.commit(target)
                self.marker.write_text("fixed", encoding="utf-8")
                self.log.write_text("", encoding="utf-8")
                self.git("push", "origin", "main", succeeds=False)
                expected = ["check"] if target == "check" else ["check", "smoke-install"]
                self.assertEqual(self.checks(), [(target, goal) for goal in expected])
                self.assertEqual(self.git("ls-remote", "--heads", "origin"), "")

    def test_each_distinct_pushed_commit_runs_once_with_fallback_python(self):
        self.python.unlink()
        self.commit("first")
        self.git("branch", "earlier")
        self.commit("second")
        self.git("push", "origin", "main", "earlier", "main:alias")
        self.assertCountEqual(
            self.checks(self.fallback),
            [
                (marker, goal)
                for marker in ("first", "second")
                for goal in ("check", "smoke-install")
            ],
        )

    def test_failure_on_non_current_branch_blocks_all_refs(self):
        self.commit("smoke-install")
        self.git("branch", "broken")
        self.commit("ready")
        self.git("push", "origin", "main", "broken", succeeds=False)
        self.assertIn(("smoke-install", "smoke-install"), self.checks())
        self.assertEqual(self.git("ls-remote", "--heads", "origin"), "")

    def test_deletion_only_push_skips_checks(self):
        self.commit("ready")
        self.git("push", "origin", "main:obsolete")
        self.log.write_text("", encoding="utf-8")
        self.commit("check")
        self.git("push", "origin", "--delete", "obsolete")
        self.assertEqual(self.checks(), [])
        self.assertEqual(self.git("ls-remote", "--heads", "origin"), "")

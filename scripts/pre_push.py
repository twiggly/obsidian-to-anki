#!/usr/bin/env python3
"""Install or run the local pre-push checks for Obsidian to Anki."""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def git(*args):
    return subprocess.check_output(["git", *args], text=True).strip()


def install():
    # Respect custom hook directories and existing hooks in this clone.
    setting = subprocess.run(["git", "config", "--get", "core.hooksPath"], capture_output=True)
    if setting.returncode != 1:
        raise SystemExit("Custom Git hooks path detected. Integrate scripts/pre_push.py manually.")
    hook = Path(git("rev-parse", "--git-path", "hooks/pre-push"))
    source = Path(__file__).read_bytes()
    hook.parent.mkdir(parents=True, exist_ok=True)
    if hook.is_symlink() or (hook.exists() and hook.read_bytes() != source):
        raise SystemExit(f"Existing hook at {hook}. Review it before installing the new hook.")
    if not hook.exists():
        with hook.open("xb") as output:
            output.write(source)
    hook.chmod(0o755)
    print(f"Local push checks enabled in {hook}.")


def check_environment():
    env = os.environ.copy()
    # Git exports repository paths to hooks. Keep them out of tests that use
    # their own repositories. Also drop flags inherited from a parent make.
    for name in git("rev-parse", "--local-env-vars").splitlines() + [
        "MAKEFLAGS",
        "MAKELEVEL",
        "MAKEOVERRIDES",
        "MFLAGS",
        "MAKEFILES",
        "PYTHONPATH",
        "PYTHONHOME",
        "PYTHONSAFEPATH",
    ]:
        env.pop(name, None)
    python = Path.cwd() / ".venv/bin/python"
    if not os.access(python, os.X_OK):
        fallback = shutil.which("python3.15")
        if not fallback:
            raise SystemExit("Push blocked. Run make setup to install the development tools.")
        python = Path(fallback).absolute()
    env.update(PYTHON=str(python), PYTHONNOUSERSITE="1", OBSIDIAN_TK_SMOKE="1")
    return env


def check_push():
    # Read all updates before starting children. Branch deletions have a zero ID.
    commits = {}
    for line in sys.stdin:
        _, oid, _, _ = line.split()
        if oid.strip("0"):
            commits[git("rev-parse", "--verify", oid + "^{commit}")] = None
    if not commits:
        return

    env = check_environment()
    for commit in commits:
        print(f"Checking pushed commit {commit[:12]} locally...", file=sys.stderr, flush=True)
        # A different branch or uncommitted files may be present in the checkout.
        with tempfile.TemporaryDirectory(prefix="obsidian-pre-push-") as directory:
            archive = Path(directory) / "commit.tar"
            source = Path(directory) / "source"
            source.mkdir()
            subprocess.run(["git", "archive", "-o", archive, commit], check=True)
            subprocess.run(["tar", "-xf", archive, "-C", source], check=True)
            # Native discovery already includes every headless test.
            subprocess.run(["make", "check", "smoke-install"], cwd=source, env=env, check=True)


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["--install"]:
            install()
        else:
            check_push()
    except (OSError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"Local push checks failed. {exc}") from exc

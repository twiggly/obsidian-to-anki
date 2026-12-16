"""Create or refresh the checkout's editable development environment."""

import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path


def copy_library(lib: Path, local: Path) -> None:
    # Renaming a synced directory can keep its iCloud identity. A fresh tree
    # also lets us leave the original untouched until the copy succeeds.
    subprocess.run(["/bin/cp", "-pRP", f"{lib}/.", local], check=True)
    # Do not follow links or enable arbitrary hidden third-party startup files.
    if not hasattr(os, "chflags"):
        return
    for folder in (local, *local.rglob("*/")):
        metadata = folder.lstat()
        if stat.S_ISDIR(metadata.st_mode) and metadata.st_flags & stat.UF_HIDDEN:
            os.chflags(folder, metadata.st_flags & ~stat.UF_HIDDEN)


def prepare_macos_lib(environment: Path) -> None:
    """Keep Python startup files out of iCloud Drive's hidden directory tree."""
    lib = environment / "lib"
    local = environment / "lib.nosync"
    if lib.is_symlink():
        if lib.readlink() == Path(local.name) and not local.is_symlink() and local.is_dir():
            return
        raise SystemExit(f"Unexpected or broken library link at {lib}. Check it before setup.")
    if local.is_symlink() or local.exists() or (lib.exists() and not lib.is_dir()):
        raise SystemExit(f"Conflicting library paths in {environment}. Check lib and lib.nosync.")

    backup = environment / "lib.before-nosync"
    if backup.exists() or backup.is_symlink():
        raise SystemExit(f"Existing library backup at {backup}. Check it before setup.")
    local.mkdir()
    moved = False
    try:
        if lib.is_dir():
            copy_library(lib, local)
            lib.rename(backup)
            moved = True
        lib.symlink_to(local.name, target_is_directory=True)
    except BaseException:
        if moved:
            backup.rename(lib)
        shutil.rmtree(local)
        raise
    if moved:
        shutil.rmtree(backup)


def setup(project: Path) -> None:
    environment = project / ".venv"
    scripts = environment / ("Scripts" if os.name == "nt" else "bin")
    python = scripts / ("python.exe" if os.name == "nt" else "python")
    config = environment / "pyvenv.cfg"
    if environment.is_symlink() or (environment.exists() and not environment.is_dir()):
        raise SystemExit(f"Expected a local directory at {environment}.")
    environment.mkdir(exist_ok=True)
    if any(environment.iterdir()) and not (config.is_file() and python.is_file()):
        raise SystemExit(f"{environment} is not a usable virtual environment. Move it aside first.")

    # venv creates site-packages through this link, including the initial pip install.
    if sys.platform == "darwin":
        prepare_macos_lib(environment)
    if not config.exists():
        subprocess.run([sys.executable, "-I", "-m", "venv", environment], check=True)

    subprocess.run(
        [python, "-I", "-m", "pip", "--require-virtualenv", "install", "-e", ".[dev]"],
        cwd=project,
        check=True,
    )
    # Neither the checkout nor a developer's PYTHONPATH should mask a broken install.
    with tempfile.TemporaryDirectory() as directory:
        env = os.environ.copy()
        env.pop("PYTHONPATH", None)
        env.pop("PYTHONHOME", None)
        subprocess.run(
            [scripts / "obsidian-to-anki", "--help"],
            cwd=directory,
            env=env,
            stdout=subprocess.DEVNULL,
            check=True,
        )


if __name__ == "__main__":
    # Check the bootstrap interpreter before pip can enforce requires-python.
    if sys.version_info < (3, 15):  # noqa: UP036
        raise SystemExit("Development setup requires Python 3.15 or newer.")
    try:
        setup(Path(__file__).resolve().parents[1])
    except (OSError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"Development setup failed: {exc}") from exc
    print("Verified obsidian-to-anki outside the checkout. The .venv environment is ready.")

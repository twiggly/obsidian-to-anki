"""Exercise the console entry point from a fresh non-editable installation."""

import os
import shutil
import subprocess
import tempfile
import venv
from pathlib import Path


def main() -> None:
    project = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        # Build from clean sources. Stale build products can conceal packaging errors.
        source = root / "source"
        source.mkdir()
        for name in ("pyproject.toml", "README.md"):
            shutil.copyfile(project / name, source / name)
        shutil.copytree(
            project / "obsidian_to_anki",
            source / "obsidian_to_anki",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
        environment = root / "environment"
        venv.create(environment, with_pip=True)
        scripts = environment / ("Scripts" if os.name == "nt" else "bin")
        env = os.environ.copy()
        env.pop("PYTHONPATH", None)
        env.pop("PYTHONHOME", None)
        env["PYTHONNOUSERSITE"] = "1"

        def run(command: str, *args: str) -> None:
            subprocess.run([scripts / command, *args], cwd=root, env=env, check=True)

        run("python", "-m", "pip", "install", "--disable-pip-version-check", str(source))
        shutil.rmtree(source)
        run("obsidian-to-anki", "--help")
        vault = root / "vault"
        vault.mkdir()
        (vault / "Term.md").write_text("meaning\n#definition", encoding="utf-8")
        run("obsidian-to-anki", "--vault", "vault", "--output", "out.tsv")
        if (root / "out.tsv").read_text(encoding="utf-8-sig") != "Term\tmeaning\tdefinition\n":
            raise SystemExit("The installed command produced unexpected TSV content.")


if __name__ == "__main__":
    main()

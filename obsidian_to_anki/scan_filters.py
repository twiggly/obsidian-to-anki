from __future__ import annotations

import os
import stat
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path

from .common import expand_user_path, validate_vault_path
from .models import ExportError


def normalize_folder_filters(raw_filters: Sequence[str], vault_path: Path) -> tuple[str, ...]:
    normalized: list[str] = []
    seen: set[str] = set()

    for raw_filter in raw_filters:
        value = raw_filter.strip()
        if not value:
            continue

        candidate = expand_user_path(Path(value))
        if candidate.is_absolute():
            resolved = candidate.resolve()
            try:
                relative = resolved.relative_to(vault_path.resolve())
            except ValueError as exc:
                raise ExportError(f"Folder filter is outside the vault: {value}") from exc
            normalized_value = relative.as_posix().strip("/")
        else:
            normalized_value = value.replace("\\", "/").strip().strip("/")

        parts = [part for part in normalized_value.split("/") if part and part != "."]
        if not parts:
            continue
        if any(part == ".." for part in parts):
            raise ExportError(f"Folder filter cannot contain '..': {value}")

        normalized_value = "/".join(parts)
        folder_path = (vault_path / normalized_value).resolve()
        if not folder_path.exists() or not folder_path.is_dir():
            raise ExportError(f"Folder filter does not exist in the vault: {normalized_value}")

        if normalized_value not in seen:
            seen.add(normalized_value)
            normalized.append(normalized_value)

    return tuple(normalized)


def note_matches_folder_filters(
    note_path: Path, vault_path: Path, include_folders: tuple[str, ...]
) -> bool:
    if not include_folders:
        return True

    relative_path = note_path.relative_to(vault_path).as_posix()
    return any(relative_path.startswith(folder + "/") for folder in include_folders)


def is_hidden_vault_entry(path: Path, vault_path: Path) -> bool:
    relative_parts = path.relative_to(vault_path).parts
    return any(part.startswith(".") for part in relative_parts)


def is_regular_source(path: Path, *, vault: Path | None = None) -> bool:
    """Check the leaf without following links, plus ancestors outside a pruned walk."""
    if vault is not None:
        try:
            parts = path.relative_to(vault).parts
        except ValueError:
            return False
        if any(part.startswith(".") for part in parts):
            return False
        current = vault
        for part in parts[:-1]:
            current /= part
            if not stat.S_ISDIR(current.lstat().st_mode):
                return False
    return stat.S_ISREG(path.lstat().st_mode)


def format_scan_exclusions(paths: Sequence[Path], *, summary_only: bool = False) -> str:
    noun = "entry" if len(paths) == 1 else "entries"
    summary = f"Excluded {len(paths)} {noun} from the scan (symlinks or non-regular files)."
    if summary_only:
        return summary + " See details for paths."
    return "\n".join([summary, *(f"  {path}" for path in paths)])


def _folder_is_in_scan_scope(relative_folder: str, include_folders: tuple[str, ...]) -> bool:
    return not include_folders or any(
        relative_folder == folder
        or relative_folder.startswith(folder + "/")
        or folder.startswith(relative_folder + "/")
        for folder in include_folders
    )


def iter_markdown_note_paths(
    vault_path: Path,
    *,
    include_folders: tuple[str, ...] = (),
    on_excluded: Callable[[Path], None] | None = None,
) -> Iterator[Path]:
    validate_vault_path(vault_path)
    include_folders = normalize_folder_filters(include_folders, vault_path)

    def report_directory_error(error: OSError) -> None:
        path = error.filename or vault_path
        message = f"Cannot read vault folder '{path}': {error.strerror or str(error)}"
        if isinstance(error, PermissionError):
            message += ". Check access permissions and try again."
        raise ExportError(message) from error

    def supported(path: Path, *, directory: bool = False) -> bool:
        try:
            allowed = stat.S_ISDIR(path.lstat().st_mode) if directory else is_regular_source(path)
        except OSError as exc:
            message = f"Cannot inspect vault source '{path}': {exc.strerror or str(exc)}"
            if isinstance(exc, PermissionError):
                message += ". Check access permissions and try again."
            raise ExportError(message) from exc
        if not allowed and on_excluded is not None:
            on_excluded(path)
        return allowed

    for root, dirnames, filenames in os.walk(
        vault_path, topdown=True, onerror=report_directory_error
    ):
        folder = Path(root)
        dirnames[:] = [
            directory
            for directory in sorted(dirnames)
            if not directory.startswith(".")
            and _folder_is_in_scan_scope(
                (folder / directory).relative_to(vault_path).as_posix(), include_folders
            )
            and supported(folder / directory, directory=True)
        ]
        for filename in sorted(filenames):
            if filename.startswith("."):
                continue
            path = folder / filename
            if (
                path.suffix.casefold() == ".md"
                and note_matches_folder_filters(path, vault_path, include_folders)
                and supported(path)
            ):
                yield path

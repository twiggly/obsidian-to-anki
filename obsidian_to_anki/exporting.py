from __future__ import annotations

import csv
import html
import os
import tempfile
from collections.abc import Iterable, Sequence
from itertools import chain
from pathlib import Path
from typing import TextIO

from .common import expand_user_path
from .models import ExportError, ExportOptions, NoteCard
from .sync_record import SyncRecordStore


def write_tsv_to_handle(
    file_handle: TextIO, cards: Iterable[NoteCard], *, html_output: bool = False
) -> int:
    count = 0
    writer = csv.writer(file_handle, delimiter="\t", quoting=csv.QUOTE_MINIMAL)
    quoted = csv.writer(file_handle, delimiter="\t", quoting=csv.QUOTE_ALL)
    for card in cards:
        # Anki treats lines starting with # as comments or import directives.
        # Backs are already rendered, but filenames are always literal text.
        front = html.escape(card.front, quote=False) if html_output else card.front
        row_writer = quoted if front.lstrip().startswith("#") else writer
        row_writer.writerow([front, card.back, " ".join(card.tags)])
        count += 1
    return count


def _same_directory(first: Path, second: Path) -> bool:
    # resolve() follows links but preserves spelling on case-insensitive volumes.
    if first == second:
        return True
    try:
        return first.samefile(second)
    except FileNotFoundError:
        # Exporting a snapshot after the vault was removed is supported.
        return False


def resolve_tsv_output_path(output_path: Path, vault_path: Path) -> Path:
    """Check both the selected filename and the file a symlink would overwrite."""
    requested = expand_user_path(output_path)
    destination = requested.resolve()
    for path in (requested, destination):
        if path.suffix.casefold() != ".md":
            continue
        candidate = path.parent.resolve() / path.name
        vault = expand_user_path(vault_path).resolve()
        if any(_same_directory(parent, vault) for parent in candidate.parents):
            raise ExportError(f"TSV output cannot replace a Markdown note in the vault: {path}")
    return destination


def validate_output_path(options: ExportOptions, cards: Sequence[NoteCard]) -> Path:
    # Import lazily to keep the GUI's own delivery imports acyclic.
    from .gui.settings import gui_settings_path

    if options.output_path is None:
        raise ExportError("Output path is required for TSV export.")
    destination = resolve_tsv_output_path(options.output_path, options.vault_path)
    store = SyncRecordStore()
    protected = (gui_settings_path().resolve(), store.path.resolve(), store.lock_path.resolve())
    # Also prevent mkdir(parents=True) from creating a directory at a reserved path.
    if any(
        candidate.name.casefold() == path.name.casefold()
        and _same_directory(candidate.parent, path.parent)
        for candidate in (destination, *destination.parents)
        for path in protected
    ):
        raise ExportError(f"TSV output cannot replace application data: {destination}")

    # An existing destination can alias a file under another name (including a hard link).
    try:
        target = destination.stat()
    except FileNotFoundError:
        return destination
    for path in chain(protected, (card.source_path for card in cards)):
        try:
            if os.path.samestat(target, path.stat()):
                raise ExportError(f"TSV output would replace a protected file: {path}")
        except FileNotFoundError:
            continue
    return destination


def run_export(options: ExportOptions, cards: Sequence[NoteCard]) -> int:
    output = validate_output_path(options, cards)

    output.parent.mkdir(parents=True, exist_ok=True)

    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8-sig",
            newline="",
            suffix=output.suffix or ".tsv",
            prefix=f".{output.stem}_",
            dir=output.parent,
            delete=False,
        ) as temp_file:
            temp_path = Path(temp_file.name)
            count = write_tsv_to_handle(temp_file, cards, html_output=options.html_output)

        if count == 0:
            if temp_path.exists():
                temp_path.unlink()
            return 0

        os.replace(temp_path, output)
        return count
    except Exception:
        if temp_path is not None and temp_path.exists():
            temp_path.unlink()
        raise

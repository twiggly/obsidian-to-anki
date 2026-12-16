from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from ..anki.deck_settings import recommended_settings_description
from ..anki.sync import normalize_anki_connect_url
from ..common import (
    duplicate_handling_warning_message as duplicate_handling_warning_message,
)
from ..common import (
    effective_italicize_quoted_text,
    format_target_tags,
    normalize_anki_existing_notes,
    normalize_duplicate_handling,
    normalize_target_tags,
    validate_anki_fields,
    validate_vault_path,
)
from ..exporting import resolve_tsv_output_path
from ..models import DeliveryResult as DeliveryResult
from ..models import ExportError, ExportOptions, ScanResult
from ..reporting import (
    delivery_complete_message as delivery_complete_message,
)
from ..reporting import (
    format_seconds as format_seconds,
)
from ..reporting import (
    timing_breakdown_lines as timing_breakdown_lines,
)
from ..scanner import normalize_folder_filters

if TYPE_CHECKING:
    from .interfaces import FormInputs


class FormValidationError(Exception):
    def __init__(self, title: str, message: str) -> None:
        super().__init__(message)
        self.title = title
        self.message = message


def build_tag_scan_request(
    vault: str,
    raw_folder_filters: Sequence[str],
) -> tuple[Path, tuple[str, ...]]:
    vault_value = vault.strip()
    if not vault_value:
        raise FormValidationError("Missing vault", "Choose an Obsidian vault folder.")

    try:
        vault_path = validate_vault_path(Path(vault_value))
    except ExportError as exc:
        raise FormValidationError("Invalid vault", str(exc)) from exc

    try:
        include_folders = normalize_folder_filters(raw_folder_filters, vault_path)
    except (ExportError, OSError, ValueError) as exc:
        raise FormValidationError("Invalid folder filter", str(exc)) from exc

    return vault_path, include_folders


@dataclass(frozen=True, kw_only=True)
class ExportForm:
    vault: str
    output: str
    tags: tuple[str, ...]
    html_output: bool
    italicize_quoted_text: bool
    raw_folder_filters: tuple[str, ...]
    duplicate_handling: str
    sync_to_anki: bool
    anki_connect_url: str
    anki_deck: str
    anki_note_type: str
    anki_front_field: str
    anki_back_field: str
    anki_existing_notes: str = "skip"
    write_tsv: bool = True
    flatten_note_links: bool = True

    @classmethod
    def from_app(cls, app: FormInputs) -> ExportForm:
        return cls(
            vault=app.vault_var.get(),
            output=app.output_var.get(),
            tags=tuple(app.get_selected_tags_from_listbox()),
            html_output=app.html_var.get(),
            italicize_quoted_text=app.quoted_italic_var.get(),
            raw_folder_filters=tuple(app.get_folder_filters_from_listbox()),
            duplicate_handling=app.duplicate_handling_var.get(),
            sync_to_anki=app.sync_to_anki_var.get(),
            anki_connect_url=app.anki_connect_url_var.get(),
            anki_deck=app.anki_deck_var.get(),
            anki_note_type=app.anki_note_type_var.get(),
            anki_front_field=app.anki_front_field_var.get(),
            anki_back_field=app.anki_back_field_var.get(),
            anki_existing_notes=app.anki_existing_notes_var.get(),
            write_tsv=app.write_tsv_var.get(),
            flatten_note_links=app.flatten_note_links_var.get(),
        )

    def build_options(self) -> ExportOptions:
        vault_value = self.vault.strip()
        output_value = self.output.strip()

        if not vault_value:
            raise FormValidationError("Missing vault", "Choose an Obsidian vault folder.")

        if not any(str(value).strip() for value in self.tags):
            raise FormValidationError("Missing tags", "Choose at least one tag to match.")

        target_tags = normalize_target_tags(self.tags)

        if self.write_tsv and not output_value:
            raise FormValidationError(
                "Missing destination",
                "Choose where to save the TSV file or turn off TSV export.",
            )

        if not self.write_tsv and not self.sync_to_anki:
            raise FormValidationError(
                "Missing destination",
                "Turn on TSV export or enable direct Anki sync.",
            )

        vault_path, include_folders = build_tag_scan_request(vault_value, self.raw_folder_filters)

        try:
            normalized_duplicate_handling = normalize_duplicate_handling(self.duplicate_handling)
        except ExportError as exc:
            raise FormValidationError("Invalid duplicate handling", str(exc)) from exc

        try:
            normalized_anki_existing_notes = normalize_anki_existing_notes(self.anki_existing_notes)
        except ExportError as exc:
            raise FormValidationError("Invalid Anki setting", str(exc)) from exc

        try:
            output_path = (
                resolve_tsv_output_path(Path(output_value), vault_path) if self.write_tsv else None
            )
        except (ExportError, OSError, ValueError) as exc:
            raise FormValidationError("Invalid TSV destination", str(exc)) from exc

        if self.sync_to_anki:
            try:
                normalized_anki_connect_url = normalize_anki_connect_url(self.anki_connect_url)
            except ExportError as exc:
                raise FormValidationError("Missing AnkiConnect URL", str(exc)) from exc
            if not self.anki_deck.strip():
                raise FormValidationError("Missing Anki deck", "Enter an Anki deck name.")
            if not self.anki_note_type.strip():
                raise FormValidationError("Missing Anki note type", "Enter an Anki note type.")
            try:
                validate_anki_fields(self.anki_front_field, self.anki_back_field)
            except ExportError as exc:
                raise FormValidationError(
                    "Invalid Anki fields", f"{exc} Choose a note type with at least two fields."
                ) from exc
        else:
            normalized_anki_connect_url = normalize_anki_connect_url("http://127.0.0.1:8765")

        return ExportOptions(
            vault_path=vault_path,
            output_path=output_path,
            target_tag=target_tags[0],
            additional_target_tags=target_tags[1:],
            html_output=self.html_output,
            italicize_quoted_text=effective_italicize_quoted_text(
                self.html_output,
                self.italicize_quoted_text,
            ),
            flatten_note_links=self.flatten_note_links,
            include_folders=include_folders,
            duplicate_handling=normalized_duplicate_handling,
            sync_to_anki=self.sync_to_anki,
            anki_connect_url=normalized_anki_connect_url,
            anki_deck=self.anki_deck.strip() or "Default",
            anki_note_type=self.anki_note_type.strip() or "Basic",
            anki_front_field=self.anki_front_field.strip() or "Front",
            anki_back_field=self.anki_back_field.strip() or "Back",
            anki_existing_notes=normalized_anki_existing_notes,
        )


def build_export_options_from_values(
    vault: str,
    output: str,
    tag: str | Sequence[str],
    html_output: bool,
    skip_empty: bool,
    italicize_quoted_text: bool,
    raw_folder_filters: Sequence[str],
    duplicate_handling: str,
    sync_to_anki: bool,
    anki_connect_url: str,
    anki_deck: str,
    anki_note_type: str,
    anki_front_field: str,
    anki_back_field: str,
    anki_existing_notes: str = "skip",
    write_tsv: bool = True,
    flatten_note_links: bool = True,
) -> ExportOptions:
    """Deprecated compatibility entry point. Empty notes are always skipped."""
    return ExportForm(
        vault=vault,
        output=output,
        tags=(tag,) if isinstance(tag, str) else tuple(tag),
        html_output=html_output,
        italicize_quoted_text=italicize_quoted_text,
        raw_folder_filters=tuple(raw_folder_filters),
        duplicate_handling=duplicate_handling,
        sync_to_anki=sync_to_anki,
        anki_connect_url=anki_connect_url,
        anki_deck=anki_deck,
        anki_note_type=anki_note_type,
        anki_front_field=anki_front_field,
        anki_back_field=anki_back_field,
        anki_existing_notes=anki_existing_notes,
        write_tsv=write_tsv,
        flatten_note_links=flatten_note_links,
    ).build_options()


def format_include_folders(include_folders: Sequence[str]) -> str:
    if not include_folders:
        return ""
    if len(include_folders) == 1:
        return f" in {include_folders[0]}"
    return " in " + ", ".join(include_folders[:-1]) + f", and {include_folders[-1]}"


def preview_no_matches_message(
    tag: str,
    additional_tags: Sequence[str] = (),
    include_folders: Sequence[str] = (),
) -> str:
    return (
        f"No notes tagged with {format_target_tags(tag, additional_tags)} were found"
        f"{format_include_folders(include_folders)}."
    )


def preview_count_text(scan_result: ScanResult) -> str:
    count = len(scan_result.preview_cards)
    if count == scan_result.total_matches == 1:
        return "Showing 1 matching note"
    return f"Showing the first {count} of {scan_result.total_matches} matching notes"


def preview_ready_message(scan_result: ScanResult) -> str:
    return f"Preview ready. {preview_count_text(scan_result)}."


def recommended_deck_settings_confirmation_message(deck_name: str, preset_name: str) -> str:
    return (
        f"Apply the recommended deck settings to '{deck_name}'?\n\n"
        f"Recommended settings for the preset '{preset_name}'\n\n"
        f"{recommended_settings_description()}"
    )


def duplicate_front_warning_message(
    duplicate_fronts: dict[str, tuple[Path, ...]],
    duplicate_handling: str,
    duplicate_resolutions: dict[str, tuple[str, ...]] | None = None,
) -> str | None:
    if not duplicate_fronts:
        return None

    duplicate_count = len(duplicate_fronts)
    return (
        f"{duplicate_popup_intro_message(duplicate_handling, duplicate_count)}\n\n"
        f"{build_duplicate_folder_summary(duplicate_fronts, duplicate_handling, duplicate_resolutions)}"
    )


def duplicate_popup_intro_message(duplicate_handling: str, duplicate_count: int) -> str:
    noun = "front" if duplicate_count == 1 else "fronts"
    summary = f"{duplicate_count} duplicate {noun} found."

    if duplicate_handling == "skip":
        behavior = "Current handling: keep the first matching note and ignore the rest."
    elif duplicate_handling == "suffix":
        behavior = (
            "Current handling: keep all matching notes and add folder suffixes to each front."
        )
    elif duplicate_handling == "error":
        behavior = "Current handling: stop before export or sync until the duplicates are resolved."
    else:
        behavior = "Current handling: keep all duplicate notes."

    return f"{summary}\nThese fronts appear in more than one note.\n{behavior}"


def build_duplicate_folder_summary(
    duplicate_fronts: dict[str, tuple[Path, ...]],
    duplicate_handling: str,
    duplicate_resolutions: dict[str, tuple[str, ...]] | None = None,
) -> str:
    lines: list[str] = []

    for front, paths in duplicate_fronts.items():
        labels = duplicate_parent_folder_labels(paths)
        lines.append(f"\u2022 {front} ({len(paths)} matches)")
        lines.append(f"  Found in: {', '.join(labels)}")
        if duplicate_handling == "suffix" and duplicate_resolutions:
            renamed_fronts = ", ".join(duplicate_resolutions.get(front, ()))
            if renamed_fronts:
                lines.append(f"  Will become: {renamed_fronts}")

    return "\n".join(lines)


def duplicate_parent_folder_labels(paths: Sequence[Path]) -> list[str]:
    if not paths:
        return []

    parent_paths = [path.parent for path in paths]
    common_parent = Path(os.path.commonpath(parent_paths))
    labels: list[str] = []

    for parent_path in parent_paths:
        try:
            relative_parent = parent_path.relative_to(common_parent).as_posix()
        except ValueError:
            relative_parent = ""

        if relative_parent and relative_parent != ".":
            labels.append(relative_parent)
            continue

        if parent_path.name:
            labels.append(parent_path.name)
            continue

        labels.append(parent_path.as_posix())

    return labels


def export_no_cards_message(
    tag: str,
    additional_tags: Sequence[str] = (),
    include_folders: Sequence[str] = (),
) -> str:
    return (
        f"No notes tagged with {format_target_tags(tag, additional_tags)} were found"
        f"{format_include_folders(include_folders)}."
    )


def delivery_action_label(options: ExportOptions) -> str:
    if options.output_path is not None and options.sync_to_anki:
        return "Export & Sync"
    if options.sync_to_anki:
        return "Sync to Anki"
    return "Export"


def delivery_progress_message(options: ExportOptions) -> str:
    if options.output_path is not None and options.sync_to_anki:
        return "Exporting and syncing cards…"
    if options.sync_to_anki:
        return "Syncing cards to Anki…"
    return "Exporting cards…"


def delivery_complete_title(options: ExportOptions) -> str:
    if options.output_path is not None and options.sync_to_anki:
        return "Export & Sync complete"
    if options.sync_to_anki:
        return "Sync complete"
    return "Export complete"

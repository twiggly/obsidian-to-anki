from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from .anki.existing_notes import ExistingAnkiNote
    from .sync_record import CollectionIdentity


@dataclass(frozen=True)
class NoteCard:
    front: str
    back: str
    tags: Sequence[str]
    source_path: Path

    def __post_init__(self) -> None:
        object.__setattr__(self, "tags", tuple(self.tags))


@dataclass(frozen=True)
class ExportOptions:
    vault_path: Path
    output_path: Path | None = None
    target_tag: str = "definition"
    additional_target_tags: tuple[str, ...] = ()
    html_output: bool = False
    skip_empty: bool = True  # Deprecated constructor argument. Empty notes are always skipped.
    italicize_quoted_text: bool = False
    flatten_note_links: bool = True
    include_folders: tuple[str, ...] = ()
    duplicate_handling: str = "error"
    sync_to_anki: bool = False
    anki_connect_url: str = "http://127.0.0.1:8765"
    anki_deck: str = "Default"
    anki_note_type: str = "Basic"
    anki_front_field: str = "Front"
    anki_back_field: str = "Back"
    anki_existing_notes: str = "skip"

    def __post_init__(self) -> None:
        object.__setattr__(self, "skip_empty", True)
        object.__setattr__(self, "additional_target_tags", tuple(self.additional_target_tags))
        object.__setattr__(self, "include_folders", tuple(self.include_folders))


@dataclass(frozen=True)
class MaskedText:
    text: str
    placeholders: list[str]
    token: str


@dataclass(frozen=True)
class ScanResult:
    cards: list[NoteCard]
    preview_cards: list[NoteCard]
    total_matches: int
    duplicate_fronts: dict[str, tuple[Path, ...]]
    duplicate_resolutions: dict[str, tuple[str, ...]] = field(default_factory=dict)
    scan_seconds: float = 0.0
    excluded_paths: tuple[Path, ...] = ()
    preview_preflight_seconds: float | None = None


@dataclass(frozen=True)
class AnkiSyncTiming:
    validation_seconds: float = 0.0
    existing_lookup_seconds: float = 0.0
    can_add_seconds: float = 0.0
    write_seconds: float = 0.0
    total_seconds: float = 0.0
    preflight_seconds: float = 0.0
    tracking_seconds: float = 0.0


@dataclass(frozen=True)
class AnkiPreflightSummary:
    new_count: int
    update_count: int
    skip_count: int
    deck_name: str
    note_type: str
    unchanged_count: int = 0
    tag_only_count: int = 0
    rejected_count: int = 0
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class SyncDecision:
    source: Path
    front: str
    back: str
    tags: tuple[str, ...]
    action: Literal["add", "update", "tags", "unchanged", "skip", "rejected", "conflict"]
    note_id: int | None = None
    prior_fields: tuple[tuple[str, str], ...] = ()
    prior_tags: frozenset[str] = frozenset()
    decks: tuple[tuple[int, str], ...] = ()
    tags_to_add: str | None = None
    warning: str | None = None


type NoteSnapshot = Mapping[str, str | Mapping[str, str | bool] | tuple[str, ...]]


def snapshot_note(note: Mapping[str, object]) -> NoteSnapshot:
    """Detach Anki's fields, options and tags from the writable transport payload."""
    return MappingProxyType(
        {
            key: MappingProxyType(dict(value))
            if isinstance(value, Mapping)
            else tuple(value)
            if isinstance(value, list)
            else value
            for key, value in note.items()
        }
    )


@dataclass(frozen=True)
class AnkiPreflightResult:
    summary: AnkiPreflightSummary
    notes: tuple[NoteSnapshot, ...]
    can_add: tuple[bool, ...]
    existing_notes_by_front: Mapping[str, tuple[ExistingAnkiNote, ...]] = field(
        default_factory=dict
    )
    collection: CollectionIdentity | None = None
    options: ExportOptions | None = None
    decisions: tuple[SyncDecision, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "notes", tuple(snapshot_note(note) for note in self.notes))
        object.__setattr__(self, "can_add", tuple(self.can_add))
        object.__setattr__(self, "decisions", tuple(self.decisions))
        object.__setattr__(
            self,
            "existing_notes_by_front",
            MappingProxyType(
                {front: tuple(matches) for front, matches in self.existing_notes_by_front.items()}
            ),
        )


@dataclass(frozen=True)
class AnkiSyncResult:
    added_count: int
    skipped_count: int
    deck_name: str
    note_type: str
    updated_count: int = 0
    skipped_fronts: tuple[str, ...] = ()
    updated_fronts: tuple[str, ...] = ()
    timing: AnkiSyncTiming = field(default_factory=AnkiSyncTiming)
    tracking_warnings: tuple[str, ...] = ()
    unchanged_fronts: tuple[str, ...] = ()
    tag_only_fronts: tuple[str, ...] = ()
    rejected_fronts: tuple[str, ...] = ()
    conflict_fronts: tuple[str, ...] = ()

    @property
    def incomplete(self) -> bool:
        return bool(self.rejected_fronts or self.conflict_fronts)

    @property
    def rejected_count(self) -> int:
        return len(self.rejected_fronts)

    @property
    def unchanged_count(self) -> int:
        return len(self.unchanged_fronts)

    @property
    def tag_only_count(self) -> int:
        return len(self.tag_only_fronts)


@dataclass(frozen=True)
class AnkiCatalog:
    deck_names: tuple[str, ...]
    note_type_names: tuple[str, ...]


@dataclass(frozen=True)
class AnkiFieldCatalog:
    note_type_name: str
    field_names: tuple[str, ...]


@dataclass(frozen=True)
class AnkiNoteTypeInstallResult:
    note_type_name: str
    created: bool
    changed: bool = True


@dataclass(frozen=True)
class AnkiDeckSettingsResult:
    deck_name: str
    preset_name: str
    created: bool
    changed: bool = True


@dataclass(frozen=True)
class DeliveryResult:
    export_count: int = 0
    output_path: Path | None = None
    sync_result: AnkiSyncResult | None = None
    report_text: str | None = None
    export_seconds: float = 0.0
    sync_seconds: float = 0.0
    total_seconds: float = 0.0

    @property
    def export_message(self) -> str:
        noun = "row" if self.export_count == 1 else "rows"
        return f"Exported {self.export_count} TSV {noun} to {self.output_path}."


class ExportError(Exception):
    report_text: str | None = None


class PartialDeliveryError(ExportError):
    """The TSV was committed before Anki sync failed or became uncertain."""

    def __init__(self, partial_result: DeliveryResult, sync_error: Exception) -> None:
        self.partial_result = partial_result
        self.sync_error = sync_error
        if isinstance(sync_error, ExportError):
            self.report_text = sync_error.report_text
        self.export_message = partial_result.export_message
        self.sync_message = f"Anki sync incomplete. {sync_error}"
        super().__init__(f"{self.export_message}\n{self.sync_message}")

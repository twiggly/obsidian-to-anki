from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

from ..models import ExportOptions
from .batching import request_ranges
from .connect_client import (
    AnkiConnectError,
    invoke_anki_connect,
    invoke_anki_connect_multi,
    unexpected_anki_response_message,
)
from .managed_notes import ManagedNote, fetch_managed_notes, validate_ids
from .write_progress import UpdateBatchError, WriteAction


@dataclass(frozen=True)
class ExistingAnkiNote:
    note_id: int
    fields: Mapping[str, str]
    tags: frozenset[str]
    cards: tuple[int, ...] = ()
    decks: tuple[tuple[int, str], ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "fields", MappingProxyType(dict(self.fields)))
        object.__setattr__(self, "tags", frozenset(self.tags))
        object.__setattr__(self, "cards", tuple(self.cards))
        object.__setattr__(self, "decks", tuple((card, deck) for card, deck in self.decks))


@dataclass(frozen=True)
class PendingExistingNoteUpdate:
    note_id: int
    front_value: str
    fields_to_update: dict[str, str] | None
    tags_to_add: str | None


def escape_anki_query_value(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def note_front_value(note: dict[str, object], front_field_name: str) -> str:
    fields = note.get("fields")
    if not isinstance(fields, dict):
        raise AnkiConnectError("Anki note fields must be a dictionary.")
    front_value = fields.get(front_field_name)
    if not isinstance(front_value, str):
        raise AnkiConnectError("Anki note front field must be a string.")
    return front_value


def note_tags(note: dict[str, object]) -> list[str]:
    tags = note.get("tags", [])
    if not isinstance(tags, list):
        raise AnkiConnectError("Anki note tags must be a list.")
    normalized_tags: list[str] = []
    for tag in tags:
        if not isinstance(tag, str):
            raise AnkiConnectError("Anki note tags must be strings.")
        normalized_tags.append(tag)
    return normalized_tags


def build_existing_note_snapshot(note_id: int, note: dict[str, object]) -> ExistingAnkiNote:
    fields = note.get("fields")
    if not isinstance(fields, dict):
        raise AnkiConnectError("Anki note fields must be a dictionary.")
    normalized_fields: dict[str, str] = {}
    for field_name, field_value in fields.items():
        if not isinstance(field_name, str) or not isinstance(field_value, str):
            raise AnkiConnectError("Anki note fields must be string pairs.")
        normalized_fields[field_name] = field_value
    return ExistingAnkiNote(
        note_id=note_id,
        fields=normalized_fields,
        tags=frozenset(note_tags(note)),
    )


def fetch_existing_notes_by_front(
    options: ExportOptions,
    *,
    wanted_fronts: set[str] | None = None,
    invoke_anki_connect_fn: Callable[[str, str, dict[str, Any] | None], Any] = invoke_anki_connect,
) -> dict[str, list[ExistingAnkiNote]]:
    query = (
        f'deck:"{escape_anki_query_value(options.anki_deck)}" '
        f'note:"{escape_anki_query_value(options.anki_note_type)}"'
    )
    note_ids = validate_ids(
        invoke_anki_connect_fn(options.anki_connect_url, "findNotes", {"query": query}),
        "findNotes",
    )

    def candidate(note: ManagedNote) -> bool:
        if note.note_type != options.anki_note_type:
            return False
        if (
            options.anki_front_field not in note.fields
            or options.anki_back_field not in note.fields
        ):
            raise AnkiConnectError(unexpected_anki_response_message("notesInfo"))
        return wanted_fronts is None or note.fields[options.anki_front_field] in wanted_fronts

    notes = fetch_managed_notes(
        options.anki_connect_url,
        note_ids,
        invoke_anki_connect_fn,
        with_decks=True,
        include=candidate,
    )

    existing_notes: dict[str, list[ExistingAnkiNote]] = defaultdict(list)
    for note_id, note in notes.items():
        if note is None:
            raise AnkiConnectError(
                f"Anki note {note_id} disappeared during lookup. Preview cards again."
            )
        # Deck searches include subdecks. Require a card in the selected deck itself.
        if not any(deck == options.anki_deck for _, deck in note.decks):
            continue
        existing_notes[note.fields[options.anki_front_field]].append(
            ExistingAnkiNote(note_id, note.fields, note.tags, note.cards, note.decks)
        )
    return {
        front: sorted(notes, key=lambda note: note.note_id)
        for front, notes in existing_notes.items()
    }


def build_existing_note_update_plan(
    options: ExportOptions,
    note: dict[str, object],
    existing_notes_by_front: dict[str, list[ExistingAnkiNote]],
) -> PendingExistingNoteUpdate | None:
    front_value = note_front_value(note, options.anki_front_field)
    existing_notes = existing_notes_by_front.get(front_value, ())
    if not existing_notes:
        return None
    fields = note.get("fields")
    if not isinstance(fields, dict):
        raise AnkiConnectError("Anki note fields must be a dictionary.")
    desired_fields: dict[str, str] = {}
    for field_name, field_value in fields.items():
        if not isinstance(field_name, str) or not isinstance(field_value, str):
            raise AnkiConnectError("Anki note fields must be string pairs.")
        desired_fields[field_name] = field_value

    return plan_existing_update(
        options, front_value, desired_fields, note_tags(note), existing_notes
    )


def plan_existing_update(
    options: ExportOptions,
    front_value: str,
    desired_fields: dict[str, str],
    tags: Sequence[str],
    existing_notes: Sequence[ExistingAnkiNote],
    *,
    source: Path | None = None,
) -> PendingExistingNoteUpdate:
    if len(existing_notes) > 1:
        ids = ", ".join(str(match.note_id) for match in existing_notes)
        origin = f" from '{source}'" if source is not None else ""
        raise AnkiConnectError(
            f"Multiple Anki notes match '{front_value}'{origin} in deck '{options.anki_deck}' "
            f"(IDs {ids}). Resolve the duplicate notes before syncing."
        )

    existing_note = existing_notes[0]
    fields_to_update = (
        desired_fields
        if any(
            existing_note.fields.get(field_name) != field_value
            for field_name, field_value in desired_fields.items()
        )
        else None
    )
    missing_tags = [tag for tag in tags if tag not in existing_note.tags]
    tags_to_add = " ".join(missing_tags) if missing_tags else None
    return PendingExistingNoteUpdate(
        note_id=existing_note.note_id,
        front_value=front_value,
        fields_to_update=fields_to_update,
        tags_to_add=tags_to_add,
    )


def apply_existing_note_updates(
    url: str,
    update_plans: Sequence[PendingExistingNoteUpdate],
    *,
    batch_size: int,
    before_next_batch: Callable[[], None] | None = None,
    invoke_anki_connect_multi_fn: Callable[
        [str, Sequence[dict[str, object]]], list[object]
    ] = invoke_anki_connect_multi,
) -> None:
    items = []
    actions = []
    for plan in update_plans:
        if plan.fields_to_update is not None:
            note = {"id": plan.note_id, "fields": plan.fields_to_update}
            items.append(WriteAction("updateNoteFields", plan.front_value, plan.note_id))
            actions.append({"action": "updateNoteFields", "params": {"note": note}})
        if plan.tags_to_add:
            tags = {"notes": [plan.note_id], "tags": plan.tags_to_add}
            items.append(WriteAction("addTags", plan.front_value, plan.note_id))
            actions.append({"action": "addTags", "params": tags})

    ranges = request_ranges(
        "multi", "actions", actions, lambda i: items[i].describe(), count_limit=batch_size
    )
    for start, stop in ranges:
        if start and before_next_batch is not None:
            try:
                before_next_batch()
            except (AnkiConnectError, OSError) as exc:
                raise UpdateBatchError(exc, items, start, 0) from exc
        batch = actions[start:stop]
        try:
            results = invoke_anki_connect_multi_fn(url, batch)
            if not isinstance(results, list) or len(results) != len(batch):
                raise AnkiConnectError(unexpected_anki_response_message("multi"))
            for index, result in enumerate(results, start):
                if result is not None:
                    raise AnkiConnectError(
                        f"AnkiConnect did not confirm {items[index].describe()}. "
                        "Some changes may have been applied. Check Anki before syncing again.",
                        raw_error=result,
                        multi_results=tuple(results),
                        uncertain=True,
                    )
        except (AnkiConnectError, OSError) as exc:
            raise UpdateBatchError(exc, items, start, len(batch)) from exc

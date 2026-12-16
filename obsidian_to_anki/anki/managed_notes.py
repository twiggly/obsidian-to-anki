from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

from ..sync_record import CollectionIdentity, content_fingerprint
from .connect_client import (
    MAX_BATCH_ITEMS,
    AnkiConnectError,
    is_valid_anki_id,
    normalize_anki_connect_url,
    unexpected_anki_response_message,
)

AnkiTransport = Callable[[str, str, dict[str, object] | None], object]


@dataclass(frozen=True)
class ManagedNote:
    note_id: int
    note_type: str
    fields: dict[str, str]
    cards: tuple[int, ...]
    decks: tuple[tuple[int, str], ...] = ()
    tags: frozenset[str] = frozenset()

    @property
    def fingerprint(self) -> str:
        return content_fingerprint(self.note_type, self.fields)


def collection_identity(url: str, invoke: AnkiTransport) -> CollectionIdentity:
    url = normalize_anki_connect_url(url)
    profile = invoke(url, "getActiveProfile", None)
    media = invoke(url, "getMediaDirPath", None)
    if not isinstance(profile, str) or not profile or not isinstance(media, str) or not media:
        raise AnkiConnectError("Cannot verify the active Anki profile and collection.")
    return CollectionIdentity(url, profile, media)


def verify_collection(identity: CollectionIdentity | None, invoke: AnkiTransport) -> None:
    if identity is None:
        raise AnkiConnectError("Cannot verify the active Anki collection for further writes.")
    if collection_identity(identity.url, invoke) != identity:
        raise AnkiConnectError("Anki's active collection changed. Preview cards again.")


def validate_ids(value: object, action: str) -> list[int]:
    if (
        not isinstance(value, list)
        or not all(map(is_valid_anki_id, value))
        or len(set(value)) != len(value)
    ):
        raise AnkiConnectError(unexpected_anki_response_message(action))
    return value


def fetch_managed_notes(
    url: str,
    note_ids: Sequence[int],
    invoke: AnkiTransport,
    *,
    with_decks: bool = False,
    include: Callable[[ManagedNote], bool] | None = None,
) -> dict[int, ManagedNote | None]:
    ids = validate_ids(list(note_ids), "notesInfo")
    notes: dict[int, ManagedNote | None] = {}
    for start in range(0, len(ids), MAX_BATCH_ITEMS):
        batch = ids[start : start + MAX_BATCH_ITEMS]
        values = invoke(url, "notesInfo", {"notes": batch})
        if not isinstance(values, list) or len(values) != len(batch):
            raise AnkiConnectError(unexpected_anki_response_message("notesInfo"))
        for note_id, value in zip(batch, values, strict=True):
            if value == {}:
                notes[note_id] = None
                continue
            if (
                not isinstance(value, dict)
                or type(value.get("noteId")) is not int
                or value["noteId"] != note_id
                or not isinstance(value.get("modelName"), str)
                or not value["modelName"]
                or not isinstance(value.get("fields"), dict)
                or not value["fields"]
            ):
                raise AnkiConnectError(unexpected_anki_response_message("notesInfo"))
            fields: dict[str, str] = {}
            for name, field in value["fields"].items():
                if (
                    not isinstance(name, str)
                    or not name
                    or not isinstance(field, dict)
                    or not isinstance(field.get("value"), str)
                ):
                    raise AnkiConnectError(unexpected_anki_response_message("notesInfo"))
                fields[name] = field["value"]
            cards = tuple(validate_ids(value.get("cards"), "notesInfo"))
            tags = value.get("tags")
            if not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags):
                raise AnkiConnectError(unexpected_anki_response_message("notesInfo"))
            note = ManagedNote(note_id, value["modelName"], fields, cards, tags=frozenset(tags))
            # Validate the whole page, but retain and fetch decks only for candidate notes.
            if include is None or include(note):
                notes[note_id] = note
    if with_decks:
        card_ids = [card for note in notes.values() if note is not None for card in note.cards]
        validate_ids(card_ids, "notesInfo")
        owners = {
            card: note.note_id for note in notes.values() if note is not None for card in note.cards
        }
        decks: dict[int, str] = {}
        for start in range(0, len(card_ids), MAX_BATCH_ITEMS):
            batch = card_ids[start : start + MAX_BATCH_ITEMS]
            values = invoke(url, "cardsInfo", {"cards": batch})
            if not isinstance(values, list) or len(values) != len(batch):
                raise AnkiConnectError(unexpected_anki_response_message("cardsInfo"))
            for card_id, value in zip(batch, values, strict=True):
                if (
                    not isinstance(value, dict)
                    or type(value.get("cardId")) is not int
                    or value["cardId"] != card_id
                    or (
                        "note" in value
                        and (type(value["note"]) is not int or value["note"] != owners[card_id])
                    )
                    or not isinstance(value.get("deckName"), str)
                    or not value["deckName"]
                ):
                    raise AnkiConnectError(unexpected_anki_response_message("cardsInfo"))
                decks[card_id] = value["deckName"]
        notes = {
            note_id: (
                replace(note, decks=tuple((card, decks[card]) for card in note.cards))
                if note is not None
                else None
            )
            for note_id, note in notes.items()
        }
    return notes

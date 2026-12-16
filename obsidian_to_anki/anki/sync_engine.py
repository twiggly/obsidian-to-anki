from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from functools import partial
from time import perf_counter

from ..common import validate_anki_fields
from ..models import (
    AnkiPreflightResult,
    AnkiPreflightSummary,
    AnkiSyncResult,
    AnkiSyncTiming,
    ExportError,
    ExportOptions,
    NoteCard,
    SyncDecision,
)
from ..sync_record import CollectionIdentity, NoteWriteReceipt, content_fingerprint
from .batching import request_ranges
from .catalog import fetch_note_type_fields, validate_anki_target
from .connect_client import (
    MAX_BATCH_ITEMS,
    AnkiConnectError,
    invoke_anki_connect_multi,
    is_duplicate_note_error,
    unexpected_anki_response_message,
)
from .existing_notes import (
    PendingExistingNoteUpdate,
    apply_existing_note_updates,
    fetch_existing_notes_by_front,
)
from .managed_notes import AnkiTransport, collection_identity, validate_ids, verify_collection
from .planning import plan_changes, summarize
from .tracking import SyncTracker
from .write_progress import UpdateBatchError, interrupted_additions, reconcile_updates


def build_anki_notes(options: ExportOptions, cards: Sequence[NoteCard]) -> list[dict[str, object]]:
    validate_anki_fields(options.anki_front_field, options.anki_back_field)
    return [_payload(options, card) for card in cards]


def _payload(options: ExportOptions, item: NoteCard | SyncDecision) -> dict[str, object]:
    return {
        "deckName": options.anki_deck,
        "modelName": options.anki_note_type,
        "fields": {options.anki_front_field: item.front, options.anki_back_field: item.back},
        "options": {"allowDuplicate": False},
        "tags": list(item.tags),
    }


def add_notes_batch(
    url: str,
    notes: Sequence[dict[str, object]],
    *,
    invoke_anki_connect_fn: AnkiTransport,
) -> list[int | None]:
    if not notes:
        return []

    note_ids = invoke_anki_connect_fn(url, "addNotes", {"notes": list(notes)})
    if not isinstance(note_ids, list) or len(note_ids) != len(notes):
        raise AnkiConnectError(unexpected_anki_response_message("addNotes"))
    validate_ids([note_id for note_id in note_ids if note_id is not None], "addNotes")
    return note_ids


def add_single_note(
    url: str,
    note: dict[str, object],
    *,
    invoke_anki_connect_fn: AnkiTransport,
) -> int:
    note_id = invoke_anki_connect_fn(url, "addNote", {"note": note})
    return validate_ids([note_id], "addNote")[0]


def _validate_can_add_results(can_add: object, expected_count: int) -> tuple[bool, ...]:
    if (
        not isinstance(can_add, list)
        or len(can_add) != expected_count
        or not all(isinstance(item, bool) for item in can_add)
    ):
        raise AnkiConnectError(unexpected_anki_response_message("canAddNotes"))
    return tuple(can_add)


def _read_plan(
    options: ExportOptions,
    cards: Sequence[NoteCard],
    invoke: AnkiTransport,
    tracker: SyncTracker | None,
    identity: CollectionIdentity | None,
) -> tuple[AnkiPreflightResult, AnkiSyncTiming]:
    started = perf_counter()
    validate_anki_target(
        options, invoke_anki_connect_fn=invoke, fetch_note_type_fields_fn=fetch_note_type_fields
    )
    validation_seconds = perf_counter() - started
    started = perf_counter()
    # Anki checks its first field for duplicates, which need not be the configured front.
    existing = fetch_existing_notes_by_front(
        options, wanted_fronts={card.front for card in cards}, invoke_anki_connect_fn=invoke
    )
    existing_lookup_seconds = perf_counter() - started
    started = perf_counter()
    can_add = []
    # Size all requests before sending them, but build writable payloads one page at a time.
    for start, stop in request_ranges(
        "canAddNotes",
        "notes",
        (_payload(options, card) for card in cards),
        lambda i: repr(cards[i].front),
    ):
        batch = build_anki_notes(options, cards[start:stop])
        results = invoke(options.anki_connect_url, "canAddNotes", {"notes": batch})
        can_add.extend(_validate_can_add_results(results, len(batch)))
    timing = AnkiSyncTiming(
        validation_seconds=validation_seconds,
        existing_lookup_seconds=existing_lookup_seconds,
        can_add_seconds=perf_counter() - started,
    )
    conflicts = {}
    if tracker is not None and options.anki_existing_notes == "update":
        for card in cards:
            matches = existing.get(card.front, ())
            if len(matches) == 1:
                note_id = matches[0].note_id
                warning = tracker.binding_conflict(options, card.source_path, note_id)
                if warning:
                    conflicts[note_id] = warning
    decisions = plan_changes(options, cards, can_add, existing, conflicts)
    if identity is not None:
        verify_collection(identity, invoke)
    return AnkiPreflightResult(
        summary=summarize(options, decisions),
        notes=tuple(_payload(options, item) for item in decisions),
        can_add=tuple(can_add),
        existing_notes_by_front={front: tuple(matches) for front, matches in existing.items()},
        collection=identity,
        options=options,
        decisions=decisions,
    ), timing


def _apply_updates(
    options: ExportOptions,
    decisions: tuple[SyncDecision, ...],
    receipts: list[NoteWriteReceipt],
    identity: CollectionIdentity | None,
    invoke: AnkiTransport,
) -> None:
    updates = []
    pending_receipts = []
    for item in decisions:
        if item.action not in ("update", "tags"):
            continue
        assert item.note_id is not None
        fields = None
        if item.action == "update":
            fields = {options.anki_front_field: item.front, options.anki_back_field: item.back}
            prior = dict(item.prior_fields)
            pending_receipts.append(
                NoteWriteReceipt(
                    item.source,
                    item.note_id,
                    "update",
                    tuple(sorted(fields.items())),
                    content_fingerprint(options.anki_note_type, prior),
                    content_fingerprint(options.anki_note_type, prior | fields),
                )
            )
        updates.append(
            PendingExistingNoteUpdate(item.note_id, item.front, fields, item.tags_to_add)
        )
    if updates:
        try:
            apply_existing_note_updates(
                options.anki_connect_url,
                updates,
                batch_size=MAX_BATCH_ITEMS,
                before_next_batch=lambda: verify_collection(identity, invoke),
                invoke_anki_connect_multi_fn=partial(
                    invoke_anki_connect_multi, invoke_anki_connect_fn=invoke
                ),
            )
        except UpdateBatchError as exc:
            progress = reconcile_updates(exc, options, decisions, identity, invoke)
            confirmed = {
                action.note_id
                for action in progress.completed
                if action.action == "updateNoteFields"
            }
            receipts.extend(receipt for receipt in pending_receipts if receipt.note_id in confirmed)
            raise progress from exc
        receipts.extend(pending_receipts)


def _add_new_notes(
    options: ExportOptions,
    decisions: tuple[SyncDecision, ...],
    additions: list[SyncDecision],
    receipts: list[NoteWriteReceipt],
    *,
    identity: CollectionIdentity | None,
    invoke: AnkiTransport,
) -> set[str]:
    if not additions:
        return set()

    used_ids = {item.note_id for item in decisions if item.note_id is not None}
    rejected: set[str] = set()

    def record(item: SyncDecision, note_id: int) -> None:
        if note_id in used_ids:
            raise AnkiConnectError(
                f"Anki returned an already used note ID {note_id}. Check Anki before retrying."
            )
        used_ids.add(note_id)
        fields = {options.anki_front_field: item.front, options.anki_back_field: item.back}
        receipts.append(
            NoteWriteReceipt(item.source, note_id, "add", tuple(sorted(fields.items())))
        )

    def duplicate(exc: AnkiConnectError, action: str, count: int) -> bool:
        error = exc.raw_error if exc.raw_error is not None else str(exc)
        if exc.uncertain or not is_duplicate_note_error(error):
            return False
        if not is_duplicate_note_error(error, expected_count=count):
            # Some add-ons list only unsuccessful items. The other outcomes are unknown.
            raise AnkiConnectError(
                f"AnkiConnect '{action}' duplicate errors do not account for every submitted note. "
                "The request was not retried.",
                uncertain=True,
            ) from exc
        return True

    ranges = request_ranges(
        "addNotes",
        "notes",
        (_payload(options, item) for item in additions),
        lambda i: repr(additions[i].front),
    )
    if identity is None and len(ranges) > 1:
        raise AnkiConnectError("Cannot verify the active Anki collection for a multi-batch sync.")
    in_flight = set()
    after_update = any(item.action in ("update", "tags") for item in decisions)
    try:
        for start, stop in ranges:
            if start or after_update:
                in_flight = set()
                verify_collection(identity, invoke)
            batch = additions[start:stop]
            in_flight = {item.front for item in batch}
            try:
                ids = add_notes_batch(
                    options.anki_connect_url,
                    [_payload(options, item) for item in batch],
                    invoke_anki_connect_fn=invoke,
                )
            except AnkiConnectError as exc:
                if not duplicate(exc, "addNotes", len(batch)):
                    raise
                ids = [None] * len(batch)

            # Preserve all confirmed IDs before a later batch or single-note fallback can fail.
            for item, note_id in zip(batch, ids, strict=True):
                if note_id is not None:
                    record(item, note_id)
                else:
                    rejected.add(item.front)
            for item, note_id in zip(batch, ids, strict=True):
                if note_id is not None:
                    continue
                in_flight = set()
                verify_collection(identity, invoke)
                rejected.remove(item.front)
                in_flight = {item.front}
                try:
                    note_id = add_single_note(
                        options.anki_connect_url,
                        _payload(options, item),
                        invoke_anki_connect_fn=invoke,
                    )
                except AnkiConnectError as exc:
                    if not duplicate(exc, "addNote", 1):
                        raise
                    # Creation can never turn into an unreviewed update.
                    rejected.add(item.front)
                    continue
                record(item, note_id)
    except (AnkiConnectError, OSError) as exc:
        added_ids = {
            dict(receipt.fields)[options.anki_front_field]: receipt.note_id
            for receipt in receipts
            if receipt.operation == "add"
        }
        raise interrupted_additions(exc, decisions, added_ids, rejected, in_flight) from exc
    return rejected


def build_anki_preflight_result(
    options: ExportOptions,
    cards: Sequence[NoteCard],
    *,
    invoke_anki_connect_fn: AnkiTransport,
    tracker: SyncTracker | None = None,
) -> AnkiPreflightResult:
    cards = tuple(cards)
    validate_anki_fields(options.anki_front_field, options.anki_back_field)
    if not cards:
        return AnkiPreflightResult(summarize(options, ()), (), (), options=options)

    identity = (
        tracker.identity
        if tracker
        else collection_identity(options.anki_connect_url, invoke_anki_connect_fn)
    )
    if identity is None:
        raise AnkiConnectError("Cannot verify the Anki collection. Preview cards again.")
    plan, _ = _read_plan(options, cards, invoke_anki_connect_fn, tracker, identity)
    return plan


def _validate_preview(
    options: ExportOptions, cards: Sequence[NoteCard], preview: AnkiPreflightResult
) -> None:
    # The GUI temporarily uses warn while scanning so it can show duplicate paths.
    expected = preview.options
    if expected and expected.duplicate_handling == "warn" and options.duplicate_handling == "error":
        expected = replace(expected, duplicate_handling="error")
    if (
        expected != options
        or (cards and preview.collection is None)
        or len(preview.notes) != len(cards)
        or len(preview.can_add) != len(cards)
        or len(preview.decisions) != len(cards)
        or not all(isinstance(allowed, bool) for allowed in preview.can_add)
        or any(
            (item.note_id is not None and type(item.note_id) is not int)
            or (card.source_path, card.front, card.back, tuple(card.tags))
            != (item.source, item.front, item.back, item.tags)
            for card, item in zip(cards, preview.decisions, strict=True)
        )
    ):
        raise AnkiConnectError("Cached Anki preview does not match this sync. Preview cards again.")


def sync_cards_to_anki(
    options: ExportOptions,
    cards: Sequence[NoteCard],
    *,
    invoke_anki_connect_fn: AnkiTransport,
    preflight_result: AnkiPreflightResult | None = None,
    tracker: SyncTracker | None = None,
    receipts: list[NoteWriteReceipt] | None = None,
) -> AnkiSyncResult:
    cards = tuple(cards)
    if preflight_result is not None:
        _validate_preview(options, cards, preflight_result)
    if not cards:
        return AnkiSyncResult(0, 0, options.anki_deck, options.anki_note_type)

    sync_started_at = perf_counter()
    identity = (
        tracker.identity
        if tracker is not None
        else collection_identity(options.anki_connect_url, invoke_anki_connect_fn)
    )
    if preflight_result is not None and identity != preflight_result.collection:
        raise AnkiConnectError("Anki's active collection changed. Preview cards again.")
    try:
        plan, timing = _read_plan(options, cards, invoke_anki_connect_fn, tracker, identity)
    except ExportError as exc:
        if preflight_result is None:
            raise
        raise AnkiConnectError(
            f"Could not revalidate Anki preview. {exc} Preview cards again."
        ) from exc

    if preflight_result is not None:
        # _validate_preview already checked the GUI's temporary duplicate policy.
        if preflight_result.options != options:
            preflight_result = replace(preflight_result, options=options)
        if plan != preflight_result:
            raise AnkiConnectError(
                "The Anki target or planned changes differ. Preview cards again."
            )
        plan = preflight_result
    decisions, summary = plan.decisions, plan.summary
    del plan  # Release lookup snapshots before allocating write payloads and receipts.

    if tracker is not None:
        for item in decisions:
            if item.warning and item.note_id is not None:
                tracker.warnings.append(item.warning)
                tracker.conflicts.add(item.note_id)

    additions = [item for item in decisions if item.action == "add"]
    write_started_at = perf_counter()
    duplicates: set[str] = set()
    write_seconds = 0.0
    if additions or summary.update_count or summary.tag_only_count:
        if tracker is not None:
            receipts = tracker.receipts
        elif receipts is None:
            receipts = []
        _apply_updates(options, decisions, receipts, identity, invoke_anki_connect_fn)
        duplicates = _add_new_notes(
            options,
            decisions,
            additions,
            receipts,
            identity=identity,
            invoke=invoke_anki_connect_fn,
        )
        write_seconds = perf_counter() - write_started_at

    def fronts(*actions: str) -> tuple[str, ...]:
        return tuple(item.front for item in decisions if item.action in actions)

    updated = fronts("update")
    skipped = fronts("skip", "conflict")
    return AnkiSyncResult(
        added_count=len(additions) - len(duplicates),
        skipped_count=len(skipped),
        deck_name=options.anki_deck,
        note_type=options.anki_note_type,
        updated_count=len(updated),
        skipped_fronts=skipped,
        updated_fronts=updated,
        unchanged_fronts=fronts("unchanged"),
        tag_only_fronts=fronts("tags"),
        conflict_fronts=fronts("conflict"),
        rejected_fronts=tuple(
            item.front
            for item in decisions
            if item.action == "rejected" or item.front in duplicates
        ),
        timing=replace(
            timing,
            preflight_seconds=write_started_at - sync_started_at,
            write_seconds=write_seconds,
            total_seconds=perf_counter() - sync_started_at,
        ),
    )


def build_anki_preflight_summary(
    options: ExportOptions,
    cards: Sequence[NoteCard],
    *,
    invoke_anki_connect_fn: AnkiTransport,
) -> AnkiPreflightSummary:
    return build_anki_preflight_result(
        options, cards, invoke_anki_connect_fn=invoke_anki_connect_fn
    ).summary

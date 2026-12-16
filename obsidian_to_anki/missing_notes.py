from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from enum import Enum, auto
from pathlib import Path

from .anki.batching import request_ranges
from .anki.catalog import fetch_note_type_fields, validate_model_fields
from .anki.existing_notes import escape_anki_query_value
from .anki.managed_notes import (
    AnkiTransport,
    ManagedNote,
    collection_identity,
    fetch_managed_notes,
    validate_ids,
)
from .common import validate_anki_fields, validate_vault_path
from .models import ExportError, ExportOptions
from .scan_filters import is_regular_source, iter_markdown_note_paths
from .scanner import scan_cards
from .sync_record import (
    CollectionIdentity,
    SourceState,
    SyncRecord,
    SyncRecordError,
    SyncRecordStore,
    confirmed_now,
    readable_source,
    source_state,
)


class ReviewStatus(Enum):
    ABSENT_IN_ANKI = auto()
    BINDING_CONFLICT = auto()
    CHANGED_IN_ANKI = auto()
    UNSUPPORTED_SOURCE = auto()
    PRESENT = auto()
    MISSING = auto()


_REVIEW_MESSAGES = {
    ReviewStatus.ABSENT_IN_ANKI: "Already absent in Anki",
    ReviewStatus.BINDING_CONFLICT: "Conflicting source bindings; locate the intended source first",
    ReviewStatus.CHANGED_IN_ANKI: "Changed in Anki since last confirmed; review it in Anki",
    ReviewStatus.UNSUPPORTED_SOURCE: "Source is not a regular file inside the vault",
    ReviewStatus.PRESENT: "Source file exists",
    ReviewStatus.MISSING: "Source file not found",
}


@dataclass(frozen=True)
class MissingNote:
    record: SyncRecord
    note: ManagedNote | None
    source_status: SourceState
    status: ReviewStatus
    source_candidates: tuple[str, ...] = ()

    @property
    def eligible(self) -> bool:
        return self.status is ReviewStatus.MISSING

    @property
    def visible(self) -> bool:
        return self.status is not ReviewStatus.PRESENT

    @property
    def reason(self) -> str:
        return _REVIEW_MESSAGES[self.status]

    @property
    def display_reason(self) -> str:
        if self.eligible and self.source_candidates:
            count = len(self.source_candidates)
            return (
                "Possible moved source (1 match)"
                if count == 1
                else f"Possible moved sources ({count} matches)"
            )
        return self.reason


@dataclass(frozen=True)
class MissingReview:
    options: ExportOptions
    collection: CollectionIdentity
    revision: str
    entries: tuple[MissingNote, ...]

    @property
    def all_missing(self) -> bool:
        present_notes = [entry for entry in self.entries if entry.note is not None]
        return bool(present_notes) and all(
            entry.source_status == "missing" for entry in present_notes
        )


@dataclass(frozen=True)
class LinkCandidate:
    source: str
    note: ManagedNote


@dataclass(frozen=True)
class LinkReview:
    options: ExportOptions
    collection: CollectionIdentity
    revision: str
    candidates: tuple[LinkCandidate, ...]
    unmatched_count: int
    excluded_paths: tuple[Path, ...] = ()


@dataclass(frozen=True)
class DeletionResult:
    deleted_ids: tuple[int, ...]
    unresolved_ids: tuple[int, ...]
    warnings: tuple[str, ...] = ()
    not_attempted_ids: tuple[int, ...] = ()


def _invoke(url: str, action: str, params: dict[str, object] | None) -> object:
    # Resolve the public injectable transport at call time.
    from .anki.sync import invoke_anki_connect

    return invoke_anki_connect(url, action, params)


def _root(options: ExportOptions) -> Path:
    validate_vault_path(options.vault_path)
    return options.vault_path.resolve(strict=True)


def _verify_collection(identity: CollectionIdentity, invoke: AnkiTransport) -> None:
    if collection_identity(identity.url, invoke) != identity:
        raise SyncRecordError("The active Anki collection changed. Open a fresh review.")


def _source_filename_index(root: Path) -> dict[str, tuple[str, ...]]:
    candidates: dict[str, list[str]] = defaultdict(list)
    try:
        for path in iter_markdown_note_paths(root):
            # Recheck ancestors before offering a source for a binding.
            if is_regular_source(path, vault=root):
                candidates[path.name].append(path.relative_to(root).as_posix())
    except ExportError as exc:
        raise SyncRecordError(str(exc)) from exc
    except OSError as exc:
        raise SyncRecordError(
            f"Cannot inspect vault source '{exc.filename or root}': {exc}"
        ) from exc
    return {
        name: tuple(sorted(paths, key=lambda value: (value.casefold(), value)))
        for name, paths in candidates.items()
    }


def _build_review(
    options: ExportOptions, store: SyncRecordStore, invoke: AnkiTransport
) -> MissingReview:
    root = _root(options)
    # Do not use filtered/rendered cards as evidence of source deletion.
    filenames = _source_filename_index(root)
    book = store.load()
    identity = collection_identity(options.anki_connect_url, invoke)
    records = [
        record
        for record in book.records
        if record.collection == identity
        and record.vault == str(root)
        and record.note_type == options.anki_note_type
    ]
    notes = fetch_managed_notes(
        identity.url, [record.note_id for record in records], invoke, with_decks=True
    )
    entries: list[MissingNote] = []
    for record in records:
        note = notes[record.note_id]
        if note is not None and options.anki_deck not in dict(note.decks).values():
            continue
        source = source_state(root, record.source)
        if note is None:
            status = ReviewStatus.ABSENT_IN_ANKI
        elif record.conflict:
            status = ReviewStatus.BINDING_CONFLICT
        elif note.note_type != record.note_type or note.fingerprint != record.fingerprint:
            status = ReviewStatus.CHANGED_IN_ANKI
        elif source == "missing":
            status = ReviewStatus.MISSING
        elif source == "present":
            status = ReviewStatus.PRESENT
        else:
            status = ReviewStatus.UNSUPPORTED_SOURCE
        candidates = tuple(
            path for path in filenames.get(Path(record.source).name, ()) if path != record.source
        )
        entries.append(MissingNote(record, note, source, status, candidates))
    _verify_collection(identity, invoke)
    return MissingReview(
        options,
        identity,
        book.revision,
        tuple(
            sorted(entries, key=lambda entry: (entry.record.front.casefold(), entry.record.note_id))
        ),
    )


def review_missing_notes(
    options: ExportOptions,
    *,
    store: SyncRecordStore | None = None,
    invoke: AnkiTransport = _invoke,
) -> MissingReview:
    store = store if store is not None else SyncRecordStore()
    with store.operation():
        return _build_review(options, store, invoke)


def _selected_ids(ids: Sequence[int]) -> tuple[int, ...]:
    values = tuple(validate_ids(list(ids), "selected notes"))
    if not values:
        raise SyncRecordError("Select at least one note.")
    return values


def _check_cancelled(cancelled: Callable[[], bool] | None) -> None:
    if cancelled is not None and cancelled():
        raise SyncRecordError("The review was closed or changed. No new operation was started.")


def _delete_batches(
    review: MissingReview,
    ids: tuple[int, ...],
    root: Path,
    invoke: AnkiTransport,
    cancelled: Callable[[], bool] | None,
) -> DeletionResult:
    url = review.collection.url
    entries = {entry.record.note_id: entry for entry in review.entries}
    deleted: list[int] = []
    unresolved: list[int] = []
    warnings: list[str] = []
    attempted = 0
    for start, stop in request_ranges("deleteNotes", "notes", ids, lambda i: str(ids[i])):
        batch = ids[start:stop]
        if start:
            # The first batch follows a fresh review. Recheck later targets after
            # the preceding write and its read-back before sending another deletion.
            try:
                current = fetch_managed_notes(url, batch, invoke, with_decks=True)
                _verify_collection(review.collection, invoke)
                if any(
                    current[i] != entries[i].note
                    or source_state(root, entries[i].record.source) != "missing"
                    for i in batch
                ):
                    raise SyncRecordError("An Anki note or source changed. Open a fresh review.")
                _check_cancelled(cancelled)
            except (ExportError, OSError) as exc:
                warnings.append(f"Further deletions stopped. {exc}")
                break
        attempted = stop
        try:
            result = invoke(url, "deleteNotes", {"notes": list(batch)})
            if result is not None:
                warnings.append("Anki returned an unexpected deletion response; checking note IDs.")
        except (ExportError, OSError) as exc:
            warnings.append(f"Deletion outcome was uncertain: {exc}. The request was not retried.")
        try:
            _verify_collection(review.collection, invoke)
            remaining = fetch_managed_notes(url, batch, invoke)
            _verify_collection(review.collection, invoke)
        except (ExportError, OSError) as exc:
            unresolved.extend(batch)
            warnings.append(f"Could not verify deletion: {exc}. Records were retained.")
            break
        deleted.extend(i for i in batch if remaining[i] is None)
        unresolved.extend(i for i in batch if remaining[i] is not None)
        if unresolved:
            warnings.append(
                "Some notes remain in Anki. Refresh and review them before trying again."
            )
        if warnings:
            break
    return DeletionResult(tuple(deleted), tuple(unresolved), tuple(warnings), ids[attempted:])


def delete_missing_notes(
    review: MissingReview,
    note_ids: Sequence[int],
    *,
    confirmed: bool = False,
    all_missing_confirmation: str = "",
    possible_moves_confirmed: bool = False,
    store: SyncRecordStore | None = None,
    invoke: AnkiTransport = _invoke,
    cancelled: Callable[[], bool] | None = None,
) -> DeletionResult:
    ids = _selected_ids(note_ids)
    if confirmed is not True:
        raise SyncRecordError("Deletion requires explicit confirmation.")
    if review.all_missing and all_missing_confirmation != "DELETE":
        raise SyncRecordError("Every recorded source path is missing. Type DELETE to confirm.")
    eligible = {entry.record.note_id for entry in review.entries if entry.eligible}
    selected = set(ids)
    if not selected.issubset(eligible):
        raise SyncRecordError("Only eligible tracked notes from this review can be deleted.")
    if possible_moves_confirmed is not True and any(
        entry.source_candidates for entry in review.entries if entry.record.note_id in selected
    ):
        raise SyncRecordError(
            "Review the possible source files and acknowledge them before deleting these notes."
        )
    store = store if store is not None else SyncRecordStore()
    with store.operation():
        current = _build_review(review.options, store, invoke)
        if current != review:
            raise SyncRecordError(
                "The review changed. Refresh it and confirm your selection again."
            )
        # Validate storage before any deletion; never replace a corrupt record after a write.
        book = store.load()
        if book.revision != review.revision:
            raise SyncRecordError("The local record changed. Open a fresh review.")
        _verify_collection(review.collection, invoke)
        root = _root(review.options)
        if any(
            source_state(root, entry.record.source) != "missing"
            for entry in review.entries
            if entry.record.note_id in selected
        ):
            raise SyncRecordError(
                "A source is available again. Refresh the review before deleting."
            )
        _check_cancelled(cancelled)
        result = _delete_batches(review, ids, root, invoke, cancelled)
        if result.deleted_ids:
            deleted_ids = set(result.deleted_ids)
            try:
                store.save(
                    [
                        record
                        for record in book.records
                        if not (
                            record.collection == review.collection and record.note_id in deleted_ids
                        )
                    ],
                    expected_revision=book.revision,
                )
            except (ExportError, OSError) as exc:
                warning = f"Deletion was verified, but the local record could not be saved: {exc}"
                return replace(result, warnings=(*result.warnings, warning))
        return result


def _build_link_review(
    options: ExportOptions, store: SyncRecordStore, invoke: AnkiTransport
) -> LinkReview:
    validate_anki_fields(options.anki_front_field, options.anki_back_field)
    root = _root(options)
    scan = scan_cards(options)
    cards = scan.cards
    skipped_duplicate_fronts = (
        {front.casefold() for front in scan.duplicate_fronts}
        if options.duplicate_handling == "skip"
        else set()
    )
    book = store.load()
    identity = collection_identity(options.anki_connect_url, invoke)
    fields = fetch_note_type_fields(
        identity.url, options.anki_note_type, invoke_anki_connect_fn=invoke
    )
    validate_model_fields(options, fields.field_names)
    query = (
        f'deck:"{escape_anki_query_value(options.anki_deck)}" '
        f'note:"{escape_anki_query_value(options.anki_note_type)}"'
    )
    ids = validate_ids(invoke(identity.url, "findNotes", {"query": query}), "findNotes")
    source_fronts = Counter(card.front for card in cards)
    notes = fetch_managed_notes(
        identity.url,
        ids,
        invoke,
        with_decks=True,
        include=lambda note: (
            note.note_type == options.anki_note_type
            and note.fields.get(options.anki_front_field) in source_fronts
        ),
    )
    matching_notes = [
        note
        for note in notes.values()
        if note is not None and options.anki_deck in dict(note.decks).values()
    ]
    by_front = {note.fields.get(options.anki_front_field): note for note in matching_notes}
    note_fronts = Counter(note.fields.get(options.anki_front_field) for note in matching_notes)
    owned = {record.note_id for record in book.records if record.collection == identity}
    candidates = []
    for card in cards:
        note = by_front.get(card.front)
        if (
            note is not None
            and note.note_id not in owned
            and note_fronts[card.front] == 1
            and source_fronts[card.front] == 1
            and card.front.casefold() not in skipped_duplicate_fronts
            and note.fields.get(options.anki_back_field) == card.back
        ):
            candidates.append(LinkCandidate(readable_source(root, card.source_path), note))
    _verify_collection(identity, invoke)
    return LinkReview(
        options,
        identity,
        book.revision,
        tuple(candidates),
        len(cards) - len(candidates),
        scan.excluded_paths,
    )


def review_existing_notes(
    options: ExportOptions,
    *,
    store: SyncRecordStore | None = None,
    invoke: AnkiTransport = _invoke,
) -> LinkReview:
    store = store if store is not None else SyncRecordStore()
    with store.operation():
        return _build_link_review(options, store, invoke)


def link_existing_notes(
    review: LinkReview,
    note_ids: Sequence[int],
    *,
    confirmed: bool = False,
    store: SyncRecordStore | None = None,
    invoke: AnkiTransport = _invoke,
    cancelled: Callable[[], bool] | None = None,
) -> int:
    ids = _selected_ids(note_ids)
    if confirmed is not True:
        raise SyncRecordError("Linking requires explicit confirmation.")
    store = store if store is not None else SyncRecordStore()
    with store.operation():
        current = _build_link_review(review.options, store, invoke)
        if current != review:
            raise SyncRecordError("The linking review changed. Refresh and confirm again.")
        by_id = {candidate.note.note_id: candidate for candidate in review.candidates}
        if not set(ids).issubset(by_id):
            raise SyncRecordError("Only unique exact matches from this review can be linked.")
        book = store.load()
        if book.revision != review.revision:
            raise SyncRecordError("The local record changed. Open a fresh review.")
        options = review.options
        root = _root(options)
        additions = [
            SyncRecord(
                review.collection,
                note_id,
                str(root),
                by_id[note_id].source,
                by_id[note_id].note.fields[options.anki_front_field],
                options.anki_note_type,
                options.anki_front_field,
                options.anki_back_field,
                by_id[note_id].note.fingerprint,
                confirmed_now(),
            )
            for note_id in ids
        ]
        _verify_collection(review.collection, invoke)
        _check_cancelled(cancelled)
        store.save((*book.records, *additions), expected_revision=book.revision)
        return len(additions)


def source_update_blockers(entries: Sequence[MissingNote]) -> dict[int, str]:
    destinations = Counter(
        entry.source_candidates[0] for entry in entries if len(entry.source_candidates) == 1
    )
    blockers = {}
    for entry in entries:
        if entry.note is None:
            reason = "Already absent in Anki"
        elif not entry.source_candidates:
            reason = "No suggested source; locate this note individually"
        elif len(entry.source_candidates) != 1:
            reason = "Multiple suggested sources; choose a source individually"
        elif destinations[entry.source_candidates[0]] > 1:
            reason = "Suggested destination is shared by selected notes"
        else:
            continue
        blockers[entry.record.note_id] = reason
    return blockers


def _selected_source_entries(
    review: MissingReview, note_ids: Sequence[int]
) -> tuple[MissingNote, ...]:
    ids = _selected_ids(note_ids)
    by_id = {entry.record.note_id: entry for entry in review.entries}
    if not set(ids).issubset(by_id) or any(by_id[note_id].note is None for note_id in ids):
        raise SyncRecordError("Select tracked notes from this review that still exist in Anki.")
    return tuple(by_id[note_id] for note_id in ids)


def _save_source_bindings(
    review: MissingReview,
    mappings: Sequence[tuple[MissingNote, Path]],
    *,
    store: SyncRecordStore | None,
    invoke: AnkiTransport,
    cancelled: Callable[[], bool] | None,
) -> int:
    _check_cancelled(cancelled)
    store = store if store is not None else SyncRecordStore()
    with store.operation():
        current = _build_review(review.options, store, invoke)
        if current != review:
            raise SyncRecordError("The review changed. Refresh before locating a source.")
        root = _root(review.options)
        updates = {}
        destinations = set()
        for entry, path in mappings:
            _check_cancelled(cancelled)
            relative = readable_source(root, path)
            if relative in destinations:
                raise SyncRecordError("Selected notes must have distinct source destinations.")
            destinations.add(relative)
            updates[entry.record] = replace(entry.record, source=relative, conflict=False)
        book = store.load()
        if book.revision != review.revision:
            raise SyncRecordError("The local record changed. Open a fresh review.")
        _verify_collection(review.collection, invoke)
        if any(source_state(root, path) != "present" for path in destinations):
            raise SyncRecordError("A proposed source is no longer available. Refresh the review.")
        _check_cancelled(cancelled)
        store.save(
            [updates.get(record, record) for record in book.records],
            expected_revision=book.revision,
        )
        return len(updates)


def update_suggested_sources(
    review: MissingReview,
    note_ids: Sequence[int],
    *,
    confirmed: bool = False,
    store: SyncRecordStore | None = None,
    invoke: AnkiTransport = _invoke,
    cancelled: Callable[[], bool] | None = None,
) -> int:
    if confirmed is not True:
        raise SyncRecordError("Relinking requires explicit confirmation.")
    entries = _selected_source_entries(review, note_ids)
    blockers = source_update_blockers(entries)
    if blockers:
        raise SyncRecordError(
            "Every selected note must have one distinct suggested source.\n"
            + "\n".join(f"Note {note_id}: {reason}" for note_id, reason in blockers.items())
        )
    return _save_source_bindings(
        review,
        [(entry, Path(entry.record.vault) / entry.source_candidates[0]) for entry in entries],
        store=store,
        invoke=invoke,
        cancelled=cancelled,
    )


def locate_source(
    review: MissingReview,
    note_id: int,
    path: Path,
    *,
    confirmed: bool = False,
    store: SyncRecordStore | None = None,
    invoke: AnkiTransport = _invoke,
    cancelled: Callable[[], bool] | None = None,
) -> None:
    if confirmed is not True:
        raise SyncRecordError("Relinking requires explicit confirmation.")
    entry = _selected_source_entries(review, (note_id,))[0]
    _save_source_bindings(review, [(entry, path)], store=store, invoke=invoke, cancelled=cancelled)

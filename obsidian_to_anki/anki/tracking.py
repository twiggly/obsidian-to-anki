from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path

from ..models import ExportError, ExportOptions
from ..sync_record import (
    CollectionIdentity,
    NoteWriteReceipt,
    RecordBook,
    SyncOperationBusy,
    SyncRecord,
    SyncRecordError,
    SyncRecordStore,
    confirmed_now,
    readable_source,
)
from .managed_notes import AnkiTransport, collection_identity, fetch_managed_notes


@dataclass
class SyncTracker:
    receipts: list[NoteWriteReceipt] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    identity: CollectionIdentity | None = None
    book: RecordBook | None = None
    bindings: dict[int, SyncRecord] = field(default_factory=dict)
    conflicts: set[int] = field(default_factory=set)

    def binding_conflict(self, options: ExportOptions, source: Path, note_id: int) -> str | None:
        if self.identity is None or self.book is None:
            raise SyncRecordError(
                f"Cannot verify the source binding for Anki note {note_id}. "
                "Restore access to the collection and sync record before updating."
            )
        record = self.bindings.get(note_id)
        if record is None:
            return None
        original = Path(record.vault) / record.source
        if (
            record.conflict
            or record.vault != str(options.vault_path.resolve())
            or original != source.resolve()
            or record.note_type != options.anki_note_type
            or record.front_field != options.anki_front_field
            or record.back_field != options.anki_back_field
        ):
            return (
                f"Skipped Anki note {note_id} due to a source or field binding conflict. "
                f"Recorded source '{original}', requested source '{source}'. "
                "Review the binding before syncing again."
            )
        return None


def read_tracking(
    options: ExportOptions, invoke: AnkiTransport, store: SyncRecordStore | None = None
) -> SyncTracker:
    tracker = SyncTracker()
    try:
        tracker.identity = collection_identity(options.anki_connect_url, invoke)
        tracker.book = (store or SyncRecordStore()).load()
        tracker.bindings = {
            record.note_id: record
            for record in tracker.book.records
            if record.collection == tracker.identity
        }
    except (ExportError, OSError) as exc:
        tracker.warnings.append(f"Local tracking is unavailable: {exc}")
    return tracker


def _persist_receipts(
    tracker: SyncTracker,
    options: ExportOptions,
    identity: CollectionIdentity,
    book: RecordBook,
    store: SyncRecordStore,
    invoke: AnkiTransport,
) -> None:
    records = {(record.collection, record.note_id): record for record in book.records}
    receipts = [
        receipt
        for receipt in tracker.receipts
        if receipt.operation == "add" or (identity, receipt.note_id) in records
    ]
    if not receipts and not tracker.conflicts:
        return
    for note_id in tracker.conflicts:
        key = (identity, note_id)
        records[key] = replace(records[key], conflict=True)
    if collection_identity(options.anki_connect_url, invoke) != identity:
        raise SyncRecordError(
            "Anki's active collection changed; confirmed writes were not tracked."
        )
    ids = list(dict.fromkeys(receipt.note_id for receipt in receipts))
    notes = fetch_managed_notes(identity.url, ids, invoke)
    vault = options.vault_path.resolve(strict=True)
    for receipt in receipts:
        key = (identity, receipt.note_id)
        previous = records.get(key)
        if previous is None and receipt.operation != "add":
            continue
        try:
            source = readable_source(options.vault_path, receipt.source_path)
        except SyncRecordError as exc:
            tracker.warnings.append(f"Note {receipt.note_id} was not tracked: {exc}")
            if previous is not None:
                records[key] = replace(previous, conflict=True)
            continue
        if previous is not None and (previous.vault != str(vault) or previous.source != source):
            records[key] = replace(previous, conflict=True)
            continue
        note = notes[receipt.note_id]
        if (
            note is None
            or note.note_type != options.anki_note_type
            or any(note.fields.get(name) != value for name, value in receipt.fields)
        ):
            if previous is not None:
                records[key] = replace(previous, conflict=True)
            tracker.warnings.append(
                f"Could not verify note {receipt.note_id}; it was not refreshed."
            )
            continue
        if (
            options.anki_front_field not in note.fields
            or options.anki_back_field not in note.fields
        ):
            raise SyncRecordError("Cannot verify the configured Anki fields for tracking.")
        # Version 1 protects all fields. Never absorb an unrelated edit into a new baseline.
        if previous is None and any(
            value and name not in (options.anki_front_field, options.anki_back_field)
            for name, value in note.fields.items()
        ):
            tracker.warnings.append(
                f"New Anki note {receipt.note_id} has content in other fields. "
                "It was not tracked. Review it before linking it explicitly."
            )
            continue
        if previous is not None and (
            previous.fingerprint != receipt.prior_fingerprint
            or note.fingerprint != receipt.expected_fingerprint
        ):
            tracker.warnings.append(
                f"Anki note {receipt.note_id} has other edits. The original tracking "
                "fingerprint was retained for missing-note review."
            )
            continue
        records[key] = SyncRecord(
            identity,
            receipt.note_id,
            str(vault),
            source,
            note.fields[options.anki_front_field],
            note.note_type,
            options.anki_front_field,
            options.anki_back_field,
            note.fingerprint,
            confirmed_now(),
            previous.conflict if previous else False,
        )
    if tuple(records.values()) == book.records:
        return
    if collection_identity(identity.url, invoke) != identity:
        raise SyncRecordError(
            "Anki's active collection changed; confirmed writes were not tracked."
        )
    store.save(tuple(records.values()), expected_revision=book.revision)


@contextmanager
def track_sync(
    options: ExportOptions, *, invoke: AnkiTransport, store: SyncRecordStore | None = None
) -> Iterator[SyncTracker]:
    store = store if store is not None else SyncRecordStore()
    operation = store.operation()
    try:
        operation.__enter__()
    except SyncOperationBusy:
        raise
    except SyncRecordError as exc:
        # Without the common lock, another cleanup might race these writes.
        raise SyncRecordError(f"Sync was not started: {exc}") from exc
    try:
        tracker = read_tracking(options, invoke, store)
        try:
            yield tracker
        finally:
            if tracker.identity is not None and tracker.book is not None:
                try:
                    _persist_receipts(
                        tracker, options, tracker.identity, tracker.book, store, invoke
                    )
                except (ExportError, OSError) as exc:
                    tracker.warnings.append(
                        f"Anki writes may have completed, but local tracking is incomplete: {exc}"
                    )
    except ExportError as exc:
        if tracker.warnings:
            exc.args = (str(exc) + "\n" + "\n".join(tracker.warnings),)
        raise
    finally:
        operation.__exit__(None, None, None)

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace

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
    if not receipts:
        return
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
    tracker = SyncTracker()
    operation = store.operation()
    try:
        operation.__enter__()
    except SyncOperationBusy:
        raise
    except SyncRecordError as exc:
        # Without the common lock, another cleanup might race these writes.
        raise SyncRecordError(f"Sync was not started: {exc}") from exc
    try:
        identity = None
        book = None
        try:
            book = store.load()
            identity = collection_identity(options.anki_connect_url, invoke)
        except (ExportError, OSError) as exc:
            tracker.warnings.append(f"Local tracking is unavailable: {exc}")
        try:
            yield tracker
        finally:
            if identity is not None and book is not None:
                try:
                    _persist_receipts(tracker, options, identity, book, store, invoke)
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

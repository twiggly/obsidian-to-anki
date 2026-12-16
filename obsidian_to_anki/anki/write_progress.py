"""Preserve per-action outcomes without retrying an uncertain write."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from ..models import ExportError, ExportOptions, SyncDecision
from ..sync_record import CollectionIdentity
from .connect_client import AnkiConnectError
from .managed_notes import AnkiTransport, ManagedNote, collection_identity, fetch_managed_notes


@dataclass(frozen=True)
class WriteAction:
    action: str
    front: str
    note_id: int | None = None

    def describe(self) -> str:
        target = f"note {self.note_id}" if self.note_id is not None else repr(self.front)
        return f"{self.action} for {target}"


class UpdateBatchError(AnkiConnectError):
    """The failed request may have applied any subset of the actions inside it."""

    def __init__(self, cause: Exception, actions: Sequence[WriteAction], start: int, size: int):
        self.completed = tuple(actions[:start])
        self.batch = tuple(actions[start : start + size])
        self.not_attempted = tuple(actions[start + size :])
        super().__init__(
            getattr(cause, "detail", str(cause)), raw_error=getattr(cause, "raw_error", None)
        )
        self.multi_results = getattr(cause, "multi_results", None)
        self.uncertain = True


class SyncWriteError(AnkiConnectError):
    """An interrupted sync, with all actions available even if the display is abbreviated."""

    def __init__(
        self,
        cause: Exception,
        *,
        completed: Sequence[WriteAction],
        failed: Sequence[WriteAction],
        unresolved: Sequence[WriteAction],
        not_attempted: Sequence[WriteAction],
    ):
        self.completed = tuple(completed)
        self.failed = tuple(failed)
        self.unresolved = tuple(unresolved)
        self.not_attempted = tuple(not_attempted)
        lines = [f"Anki sync was interrupted. {getattr(cause, 'detail', str(cause))}"]
        details = []
        for label, items in (
            ("Completed", completed),
            ("Failed", failed),
            ("Unresolved", unresolved),
            ("Not attempted", not_attempted),
        ):
            line = f"{label} {len(items)}"
            if items:
                line += " — " + ", ".join(item.describe() for item in items[:6])
                if len(items) > 6:
                    line += f" and {len(items) - 6} more"
                    details.append(f"{label} ({len(items)})")
                    details.extend(f"- {item.describe()}" for item in items)
            lines.append(line)
        if unresolved:
            lines.append("Check the unresolved changes in Anki before trying again.")
        super().__init__("\n".join(lines), raw_error=getattr(cause, "raw_error", None))
        if details:
            self.report_text = "\n".join(details)
        self.uncertain = bool(unresolved)


def _read_back(
    error: UpdateBatchError,
    identity: CollectionIdentity | None,
    invoke: AnkiTransport,
) -> dict[int, ManagedNote | None] | None:
    if identity is None or not error.batch:
        return None
    ids = list(dict.fromkeys(item.note_id for item in error.batch if item.note_id is not None))
    try:
        if collection_identity(identity.url, invoke) != identity:
            return None
        try:
            notes = fetch_managed_notes(identity.url, ids, invoke)
        except ExportError, OSError:
            # Read-back failed. Only aligned, explicit successes can still be credited.
            notes = {}
        if collection_identity(identity.url, invoke) == identity:
            return notes
    except ExportError, OSError:
        pass
    return None


def reconcile_updates(
    error: UpdateBatchError,
    options: ExportOptions,
    decisions: Sequence[SyncDecision],
    identity: CollectionIdentity | None,
    invoke: AnkiTransport,
) -> SyncWriteError:
    notes = _read_back(error, identity, invoke)
    by_id = {item.note_id: item for item in decisions if item.note_id is not None}
    completed = list(error.completed)
    failed = []
    unresolved = []
    for index, action in enumerate(error.batch):
        assert action.note_id is not None
        item = by_id[action.note_id]
        if (
            notes == {}
            and error.multi_results is not None
            and len(error.multi_results) == len(error.batch)
            and error.multi_results[index] is None
        ):
            completed.append(action)
            continue
        current = notes.get(action.note_id) if notes is not None else None
        if current is None or current.note_type != options.anki_note_type:
            unresolved.append(action)
            continue
        if action.action == "updateNoteFields":
            applied = (
                current.fields.get(options.anki_front_field) == item.front
                and current.fields.get(options.anki_back_field) == item.back
            )
            unchanged = current.fields == dict(item.prior_fields)
        else:
            assert item.tags_to_add is not None
            applied = set(item.tags_to_add.split()).issubset(current.tags)
            unchanged = current.tags == item.prior_tags
        if applied:
            completed.append(action)
        elif unchanged:
            failed.append(action)
        else:
            unresolved.append(action)

    additions = [WriteAction("addNote", item.front) for item in decisions if item.action == "add"]
    return SyncWriteError(
        error,
        completed=completed,
        failed=failed,
        unresolved=unresolved,
        not_attempted=(*error.not_attempted, *additions),
    )


def interrupted_additions(
    cause: Exception,
    decisions: Sequence[SyncDecision],
    added_ids: dict[str, int],
    rejected: set[str],
    in_flight: set[str],
) -> SyncWriteError:
    # Creation has no safe read-back key until Anki returns a valid ID.
    completed = []
    failed = []
    unresolved = []
    pending = []
    explicit_error = (
        isinstance(cause, AnkiConnectError) and cause.raw_error is not None and not cause.uncertain
    )
    for item in decisions:
        if item.action == "update":
            completed.append(WriteAction("updateNoteFields", item.front, item.note_id))
        if item.action in ("tags", "update") and item.tags_to_add:
            completed.append(WriteAction("addTags", item.front, item.note_id))
        if item.action != "add":
            continue
        action = WriteAction("addNote", item.front, added_ids.get(item.front))
        if action.note_id is not None:
            completed.append(action)
        elif item.front in rejected or (item.front in in_flight and explicit_error):
            failed.append(action)
        elif item.front in in_flight:
            unresolved.append(action)
        else:
            pending.append(action)
    return SyncWriteError(
        cause, completed=completed, failed=failed, unresolved=unresolved, not_attempted=pending
    )

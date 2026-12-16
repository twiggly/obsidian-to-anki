from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Literal

from .models import ExportError
from .scan_filters import is_regular_source

DEFAULT_SYNC_RECORD_PATH = Path.home() / ".obsidian-to-anki-sync.json"


class SyncRecordError(ExportError):
    pass


class SyncOperationBusy(SyncRecordError):
    pass


@dataclass(frozen=True)
class CollectionIdentity:
    url: str
    profile: str
    media_path: str


@dataclass(frozen=True)
class SyncRecord:
    collection: CollectionIdentity
    note_id: int
    vault: str
    source: str
    front: str
    note_type: str
    front_field: str
    back_field: str
    fingerprint: str
    confirmed_at: str
    conflict: bool = False


@dataclass(frozen=True)
class RecordBook:
    records: tuple[SyncRecord, ...]
    revision: str


@dataclass(frozen=True)
class NoteWriteReceipt:
    source_path: Path
    note_id: int
    operation: str
    fields: tuple[tuple[str, str], ...] = ()
    prior_fingerprint: str | None = None
    expected_fingerprint: str | None = None


def confirmed_now() -> str:
    return datetime.now(UTC).isoformat()


def content_fingerprint(note_type: str, fields: dict[str, str]) -> str:
    payload = json.dumps([note_type, fields], sort_keys=True, ensure_ascii=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def validate_relative_source(source: str) -> None:
    path = PurePosixPath(source)
    if (
        not source
        or "\\" in source
        or path.is_absolute()
        or path.as_posix() != source
        or any(part.startswith(".") for part in path.parts)
        or path.suffix.casefold() != ".md"
    ):
        raise SyncRecordError("The sync record contains an unsafe source path.")


type SourceState = Literal["present", "unsupported", "missing"]


def source_state(vault: Path, source: str) -> SourceState:
    """Only ENOENT establishes absence; symlinks and non-files are not deletion evidence."""
    validate_relative_source(source)
    current = vault / source
    try:
        if not is_regular_source(current, vault=vault):
            return "unsupported"
        with current.open("rb") as stream:
            stream.read(1)
    except FileNotFoundError:
        return "missing"
    except OSError as exc:
        raise SyncRecordError(
            f"Cannot check source '{current}': {exc}. Check access permissions and try again."
        ) from exc
    return "present"


def readable_source(vault: Path, path: Path) -> str:
    try:
        root = vault.resolve(strict=True)
        try:
            relative = path.absolute().relative_to(vault.absolute()).as_posix()
        except ValueError:
            relative = path.absolute().relative_to(root).as_posix()
        validate_relative_source(relative)
        if source_state(root, relative) != "present":
            raise SyncRecordError("Choose a regular Markdown source inside the selected vault.")
        (root / relative).read_text(encoding="utf-8-sig")
    except (ValueError, OSError, UnicodeError) as exc:
        raise SyncRecordError(
            f"Cannot use source '{path}': choose a readable UTF-8 Markdown file inside the vault."
        ) from exc
    return relative


def _decode_record(value: object) -> SyncRecord:
    try:
        if not isinstance(value, dict):
            raise ValueError
        data = dict(value)
        identity = data.pop("collection")
        if not isinstance(identity, dict):
            raise ValueError
        collection = CollectionIdentity(**identity)
        record = SyncRecord(collection=collection, **data)
        if not all(
            isinstance(item, str) and item
            for item in (
                collection.url,
                collection.profile,
                collection.media_path,
                record.vault,
                record.source,
                record.note_type,
                record.front_field,
                record.back_field,
                record.confirmed_at,
            )
        ):
            raise ValueError
        if (
            type(record.note_id) is not int
            or record.note_id <= 0
            or type(record.conflict) is not bool
            or not isinstance(record.front, str)
            or not Path(record.vault).is_absolute()
            or record.front_field == record.back_field
            or not isinstance(record.fingerprint, str)
            or len(record.fingerprint) != 64
            or any(char not in "0123456789abcdef" for char in record.fingerprint)
        ):
            raise ValueError
        datetime.fromisoformat(record.confirmed_at)
        validate_relative_source(record.source)
        return record
    except (KeyError, TypeError, ValueError) as exc:
        raise SyncRecordError("The local sync record contains invalid data.") from exc


class SyncRecordStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path if path is not None else DEFAULT_SYNC_RECORD_PATH
        self.lock_path = self.path.with_name(self.path.name + ".lock")
        self._locked = False

    @contextmanager
    def operation(self) -> Iterator[None]:
        try:
            fd = os.open(self.lock_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError as exc:
            raise SyncOperationBusy(
                "Another sync or missing-note operation is running. Try again when it finishes. "
                f"If an app crashed, close all app/CLI instances before removing '{self.lock_path}'."
            ) from exc
        except OSError as exc:
            raise SyncRecordError(f"Cannot lock the local sync record: {exc}") from exc
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(str(os.getpid()))
            self._locked = True
            yield
        finally:
            self._locked = False
            self.lock_path.unlink(missing_ok=True)

    def load(self) -> RecordBook:
        try:
            raw = self.path.read_bytes()
        except FileNotFoundError:
            return RecordBook((), "missing")
        except OSError as exc:
            raise SyncRecordError(f"Cannot read the local sync record: {exc}") from exc
        try:
            data = json.loads(raw)
            if (
                not isinstance(data, dict)
                or set(data) != {"version", "records"}
                or type(data["version"]) is not int
                or data["version"] != 1
                or not isinstance(data["records"], list)
            ):
                raise ValueError
            records = tuple(_decode_record(item) for item in data["records"])
            keys = [(record.collection, record.note_id) for record in records]
            if len(set(keys)) != len(keys):
                raise ValueError
        except (ValueError, TypeError, UnicodeError) as exc:
            raise SyncRecordError(
                f"Invalid or unsupported sync record '{self.path}'. It has not been overwritten."
            ) from exc
        return RecordBook(records, hashlib.sha256(raw).hexdigest())

    def save(self, records: Sequence[SyncRecord], *, expected_revision: str | None = None) -> None:
        if not self._locked:
            raise SyncRecordError("An exclusive operation lock is required to save sync records.")
        if expected_revision is not None and self.load().revision != expected_revision:
            raise SyncRecordError("The local sync record changed during the operation.")
        data = {"version": 1, "records": [asdict(record) for record in records]}
        for value in data["records"]:
            _decode_record(value)
        keys = [(record.collection, record.note_id) for record in records]
        if len(set(keys)) != len(keys):
            raise SyncRecordError("A note cannot have multiple source bindings in one collection.")
        temporary: str | None = None
        try:
            fd, temporary = tempfile.mkstemp(prefix=self.path.name + ".", dir=self.path.parent)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(data, stream, ensure_ascii=True, indent=2)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        except OSError as exc:
            raise SyncRecordError(f"Cannot save the local sync record: {exc}") from exc
        finally:
            if temporary is not None:
                Path(temporary).unlink(missing_ok=True)

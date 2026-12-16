import json
import tempfile
import unittest
from dataclasses import asdict, replace
from pathlib import Path
from unittest import mock

from obsidian_to_anki.gui.settings import delete_gui_settings
from obsidian_to_anki.sync_record import (
    CollectionIdentity,
    SyncOperationBusy,
    SyncRecord,
    SyncRecordError,
    SyncRecordStore,
    confirmed_now,
    content_fingerprint,
    readable_source,
    source_state,
)


class SyncRecordTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.store = SyncRecordStore(self.root / "sync.json")
        self.record = SyncRecord(
            CollectionIdentity("http://anki", "User", "/Anki/User/collection.media"),
            123,
            str(self.root),
            "term.md",
            "term",
            "Basic",
            "Front",
            "Back",
            content_fingerprint("Basic", {"Front": "term", "Back": "meaning"}),
            confirmed_now(),
        )

    def test_roundtrip_and_missing_record(self):
        self.assertEqual(self.store.load().records, ())
        self.assertEqual(self.store.load().revision, "missing")
        with self.store.operation():
            self.store.save([self.record])
        loaded = self.store.load()
        self.assertEqual(loaded.records, (self.record,))
        self.assertNotEqual(loaded.revision, "missing")
        self.assertFalse(self.store.lock_path.exists())

    def test_invalid_and_unsupported_records_are_not_overwritten(self):
        for value in (
            b"invalid",
            b"\xff",
            b"[]",
            b'{"version":2,"records":[]}',
            b'{"version":true,"records":[]}',
        ):
            with self.subTest(value=value):
                self.store.path.write_bytes(value)
                with self.assertRaises(SyncRecordError):
                    self.store.load()
                self.assertEqual(self.store.path.read_bytes(), value)

    def test_invalid_record_fields_and_duplicate_bindings(self):
        for changes in (
            {"note_id": True},
            {"note_id": -1},
            {"source": "../outside.md"},
            {"source": "/absolute.md"},
            {"source": ".trash/term.md"},
            {"source": "a//b.md"},
            {"source": "a\\b.md"},
            {"source": "file.txt"},
            {"vault": "relative"},
            {"fingerprint": "bad"},
            {"front_field": "Back"},
            {"conflict": "false"},
            {"confirmed_at": "not a date"},
        ):
            with self.subTest(changes=changes), self.store.operation():
                with self.assertRaises(SyncRecordError):
                    self.store.save([replace(self.record, **changes)])
        self.store.path.write_text(
            json.dumps({"version": 1, "records": [asdict(self.record), asdict(self.record)]})
        )
        with self.assertRaises(SyncRecordError):
            self.store.load()

    def test_operation_lock_is_exclusive_and_released_after_failure(self):
        other = SyncRecordStore(self.store.path)
        with self.assertRaisesRegex(ValueError, "failure"):
            with self.store.operation():
                with self.assertRaises(SyncOperationBusy):
                    with other.operation():
                        self.fail("Second operation acquired lock")
                raise ValueError("failure")
        with other.operation():
            other.save([self.record])
        with self.assertRaises(SyncRecordError):
            self.store.save([])

    def test_failed_atomic_replace_preserves_previous_record_and_removes_temp(self):
        with self.store.operation():
            self.store.save([self.record])
            before = self.store.path.read_bytes()
            with mock.patch("obsidian_to_anki.sync_record.os.replace", side_effect=OSError("full")):
                with self.assertRaisesRegex(SyncRecordError, "Cannot save"):
                    self.store.save([])
            self.assertEqual(self.store.path.read_bytes(), before)
        self.assertEqual(list(self.root.iterdir()), [self.store.path])

    def test_external_record_change_is_not_overwritten(self):
        revision = self.store.load().revision
        with self.store.operation():
            self.store.save([self.record])
            before = self.store.path.read_bytes()
            with self.assertRaisesRegex(SyncRecordError, "changed during"):
                self.store.save([], expected_revision=revision)
        self.assertEqual(self.store.path.read_bytes(), before)

    def test_settings_reset_does_not_clear_sync_records(self):
        settings = self.root / "settings.json"
        settings.write_text("{}")
        with self.store.operation():
            self.store.save([self.record])
        delete_gui_settings(settings)
        self.assertEqual(self.store.load().records, (self.record,))

    def test_source_validation_and_access_errors(self):
        path = self.root / "term.md"
        path.write_text("\ufeff#definition\nmeaning", encoding="utf-8")
        self.assertEqual(readable_source(self.root, path), "term.md")
        self.assertEqual(source_state(self.root, "absent.md"), "missing")
        with mock.patch.object(Path, "open", side_effect=PermissionError("denied")):
            with self.assertRaisesRegex(SyncRecordError, "Cannot check source"):
                source_state(self.root, "term.md")
        path.write_bytes(b"\xff")
        with self.assertRaisesRegex(SyncRecordError, "UTF-8"):
            readable_source(self.root, path)
        path.unlink()
        path.symlink_to(self.root / "absent.md")
        self.assertEqual(source_state(self.root, "term.md"), "unsupported")
        with self.assertRaises(SyncRecordError):
            readable_source(self.root, path)

    def test_fingerprint_ignores_field_order_but_not_content(self):
        self.assertEqual(
            content_fingerprint("Basic", {"Front": "a", "Back": "b"}),
            content_fingerprint("Basic", {"Back": "b", "Front": "a"}),
        )
        self.assertNotEqual(
            content_fingerprint("Basic", {"Front": "a", "Back": "b"}),
            content_fingerprint("Basic", {"Front": "a", "Back": "c"}),
        )

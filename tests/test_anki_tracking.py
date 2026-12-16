import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from obsidian_to_anki.anki import sync
from obsidian_to_anki.anki.connect_client import AnkiConnectError
from obsidian_to_anki.models import ExportOptions, NoteCard
from obsidian_to_anki.sync_record import SyncOperationBusy, SyncRecordError, SyncRecordStore
from tests.test_missing_notes import FakeAnki


class SyncAnki(FakeAnki):
    def __init__(self):
        super().__init__()
        self.next_id = 100
        self.model_names = ["Basic"]
        self.batch_mode = "normal"
        self.single_error = None
        self.profile_after_add = None

    def add_payload(self, payload):
        self.next_id += 1
        note_id = self.next_id
        self.add(
            note_id,
            front=payload["fields"]["Front"],
            back=payload["fields"]["Back"],
            note_type=payload["modelName"],
        )
        self.notes[note_id]["tags"] = list(payload["tags"])
        return note_id

    def __call__(self, url, action, params=None):
        if action in ("getActiveProfile", "getMediaDirPath", "notesInfo", "cardsInfo", "findNotes"):
            return super().__call__(url, action, params)
        self.calls.append((action, params))
        if action == "version":
            return 5
        if action == "deckNames":
            return ["Default"]
        if action == "modelNames":
            return self.model_names
        if action == "modelFieldNames":
            return ["Front", "Back"]
        if action == "canAddNotes":
            fronts = {note["fields"]["Front"]["value"] for note in self.notes.values()}
            return [note["fields"]["Front"] not in fronts for note in params["notes"]]
        if action == "multi":
            for request in params["actions"]:
                if request["action"] == "updateNoteFields":
                    note = request["params"]["note"]
                    self.notes[note["id"]]["fields"].update(
                        {name: {"value": value} for name, value in note["fields"].items()}
                    )
                elif request["action"] == "addTags":
                    for note_id in request["params"]["notes"]:
                        self.notes[note_id]["tags"].extend(request["params"]["tags"].split())
            return [None] * len(params["actions"])
        if action == "addNotes":
            ids = [
                None if self.batch_mode == "partial" and index == 1 else self.add_payload(note)
                for index, note in enumerate(params["notes"])
            ]
            if self.batch_mode == "uncertain":
                raise AnkiConnectError("timeout after write")
            if self.profile_after_add:
                self.profile = self.profile_after_add
            return ids
        if action == "addNote":
            if self.single_error:
                raise self.single_error
            return self.add_payload(params["note"])
        raise AssertionError(action)


class SyncTestCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.store = SyncRecordStore(self.root / "sync.json")
        self.options = ExportOptions(
            vault_path=self.root, sync_to_anki=True, anki_existing_notes="update"
        )
        self.anki = SyncAnki()
        patcher = mock.patch(
            "obsidian_to_anki.sync_record.DEFAULT_SYNC_RECORD_PATH", self.store.path
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.invoke = self.enterContext(
            mock.patch.object(sync, "invoke_anki_connect", side_effect=self.anki)
        )

    def card(self, name="term", back="meaning"):
        source = self.root / f"{name}.md"
        source.write_text(back)
        return NoteCard(name, back, ["definition"], source)


class AnkiTrackingTests(SyncTestCase):
    def test_public_sync_records_actual_ids_and_preserves_result_counts(self):
        cards = [self.card(), self.card("other")]
        result = sync.sync_cards_to_anki(self.options, cards)
        records = self.store.load().records
        self.assertEqual(result.added_count, 2)
        self.assertEqual(result.tracking_warnings, ())
        self.assertEqual(
            [(record.note_id, record.source) for record in records],
            [(101, "term.md"), (102, "other.md")],
        )
        self.assertEqual(self.anki.deletes, [])
        self.assertFalse(self.store.lock_path.exists())

    def test_existing_notes_are_not_implicitly_adopted(self):
        self.anki.add(1, back="old")
        result = sync.sync_cards_to_anki(self.options, [self.card()])
        self.assertEqual(result.updated_count, 1)
        self.assertEqual(self.store.load().records, ())
        result = sync.sync_cards_to_anki(
            replace(self.options, anki_existing_notes="skip"), [self.card()]
        )
        self.assertEqual(result.skipped_count, 1)
        self.assertEqual(self.store.load().records, ())

    def test_confirmed_update_refreshes_record_for_same_source(self):
        card = self.card()
        sync.sync_cards_to_anki(self.options, [card])
        old = self.store.load().records[0]
        result = sync.sync_cards_to_anki(self.options, [replace(card, back="updated")])
        record = self.store.load().records[0]
        self.assertEqual(result.updated_count, 1)
        self.assertEqual(record.note_id, old.note_id)
        self.assertNotEqual(record.fingerprint, old.fingerprint)
        self.assertFalse(record.conflict)

    def test_conflicting_binding_is_never_silently_transferred(self):
        card = self.card()
        sync.sync_cards_to_anki(self.options, [card])
        other_source = self.root / "different.md"
        other_source.write_text("meaning")
        sync.sync_cards_to_anki(self.options, [replace(card, source_path=other_source)])
        record = self.store.load().records[0]
        self.assertEqual(record.source, "term.md")
        self.assertTrue(record.conflict)

    def test_successful_batch_ids_survive_later_fallback_failure(self):
        self.anki.batch_mode = "partial"
        self.anki.single_error = AnkiConnectError("write failed")
        cards = [self.card("first"), self.card("second"), self.card("third")]
        with self.assertRaisesRegex(AnkiConnectError, "write failed"):
            sync.sync_cards_to_anki(self.options, cards)
        records = self.store.load().records
        self.assertEqual({record.source for record in records}, {"first.md", "third.md"})
        self.assertEqual({record.note_id for record in records}, {101, 102})

    def test_successful_single_fallback_is_tracked(self):
        self.anki.batch_mode = "partial"
        result = sync.sync_cards_to_anki(self.options, [self.card("first"), self.card("second")])
        self.assertEqual(result.added_count, 2)
        self.assertEqual(len(self.store.load().records), 2)

    def test_uncertain_batch_write_does_not_guess_note_ids_or_retry(self):
        self.anki.batch_mode = "uncertain"
        with self.assertRaisesRegex(AnkiConnectError, "timeout"):
            sync.sync_cards_to_anki(self.options, [self.card()])
        self.assertTrue(self.anki.notes)
        self.assertEqual(self.store.load().records, ())
        self.assertNotIn("addNote", [name for name, _ in self.anki.calls])

    def test_profile_change_prevents_tracking_wrong_collection(self):
        self.anki.profile_after_add = "Other"
        result = sync.sync_cards_to_anki(self.options, [self.card()])
        self.assertEqual(result.added_count, 1)
        self.assertTrue(result.tracking_warnings)
        self.assertEqual(self.store.load().records, ())

    def test_corrupt_record_does_not_block_sync_or_get_overwritten(self):
        self.store.path.write_text("broken")
        result = sync.sync_cards_to_anki(self.options, [self.card()])
        self.assertEqual(result.added_count, 1)
        self.assertIn("tracking is unavailable", result.tracking_warnings[0])
        self.assertEqual(self.store.path.read_text(), "broken")

    def test_save_failure_does_not_misreport_successful_anki_writes(self):
        with mock.patch.object(SyncRecordStore, "save", side_effect=SyncRecordError("disk full")):
            result = sync.sync_cards_to_anki(self.options, [self.card()])
        self.assertEqual(result.added_count, 1)
        self.assertIn("tracking is incomplete", result.tracking_warnings[0])
        self.assertEqual(len(self.anki.notes), 1)

    def test_identity_failure_allows_sync_but_warns_and_does_not_track(self):
        real_invoke = self.anki

        def invoke(url, action, params=None):
            if action == "getActiveProfile":
                raise AnkiConnectError("unsupported action")
            return real_invoke(url, action, params)

        with mock.patch.object(sync, "invoke_anki_connect", side_effect=invoke):
            result = sync.sync_cards_to_anki(self.options, [self.card()])
        self.assertEqual(result.added_count, 1)
        self.assertIn("tracking is unavailable", result.tracking_warnings[0])
        self.assertFalse(self.store.path.exists())

    def test_malformed_post_write_note_info_does_not_claim_sync_failed(self):
        real_invoke = self.anki

        def invoke(url, action, params=None):
            if action == "notesInfo" and any(name == "addNotes" for name, _ in self.anki.calls):
                return []
            return real_invoke(url, action, params)

        with mock.patch.object(sync, "invoke_anki_connect", side_effect=invoke):
            result = sync.sync_cards_to_anki(self.options, [self.card()])
        self.assertEqual(result.added_count, 1)
        self.assertTrue(result.tracking_warnings)
        self.assertEqual(self.store.load().records, ())

    def test_tracking_error_does_not_replace_original_partial_write_error(self):
        self.anki.batch_mode = "partial"
        self.anki.single_error = AnkiConnectError("write failed")
        with mock.patch.object(SyncRecordStore, "save", side_effect=SyncRecordError("disk full")):
            with self.assertRaisesRegex(AnkiConnectError, "write failed") as error:
                sync.sync_cards_to_anki(self.options, [self.card("one"), self.card("two")])
        self.assertIn("tracking is incomplete", str(error.exception))

    def test_busy_record_prevents_all_anki_operations(self):
        with self.store.operation():
            with self.assertRaises(SyncOperationBusy):
                sync.sync_cards_to_anki(self.options, [self.card()])
        self.assertEqual(self.anki.calls, [])

    def test_preflight_reuse_rechecks_target_and_duplicates_before_writing(self):
        cards = [self.card()]
        preflight = sync.build_anki_preflight_result(self.options, cards)
        self.anki.calls.clear()
        sync.sync_cards_to_anki(self.options, cards, preflight)
        actions = [action for action, _ in self.anki.calls]
        for action in ("version", "deckNames", "modelNames", "findNotes", "canAddNotes"):
            self.assertLess(actions.index(action), actions.index("addNotes"))
        self.assertIn("getActiveProfile", actions)
        self.assertEqual(len(self.store.load().records), 1)

    def test_no_cards_neither_locks_nor_contacts_anki(self):
        result = sync.sync_cards_to_anki(self.options, [])
        self.assertEqual(result.added_count, 0)
        self.assertEqual(self.anki.calls, [])
        self.assertFalse(self.store.path.exists())

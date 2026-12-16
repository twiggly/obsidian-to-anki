import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from obsidian_to_anki.anki import sync as anki_sync
from obsidian_to_anki.anki.sync import fetch_note_type_fields, sync_cards_to_anki
from obsidian_to_anki.models import ExportOptions, NoteCard
from obsidian_to_anki.sync_record import SyncRecordStore
from tests.test_anki_tracking import SyncAnki


def build_cards(vault: Path) -> list[NoteCard]:
    return [
        NoteCard(
            front="confab",
            back="noun\nan informal private conversation",
            tags=["definition"],
            source_path=vault / "confab.md",
        ),
        NoteCard(
            front="colloquy",
            back="noun\na conversation",
            tags=["definition", "lexicon"],
            source_path=vault / "colloquy.md",
        ),
    ]


class AnkiSyncTests(unittest.TestCase):
    def test_legacy_entry_points_confirm_the_same_plan_via_the_public_transport(self):
        from obsidian_to_anki import anki_sync as legacy
        from obsidian_to_anki import anki_sync_engine as engine

        self.prepare_sync()
        plan = engine.build_anki_preflight_result(
            self.options, self.cards, invoke_anki_connect_fn=self.invoke
        )
        self.assertEqual(legacy.build_anki_preflight_result(self.options, self.cards), plan)
        self.invoke.reset_mock()
        result = legacy.sync_cards_to_anki(self.options, self.cards, plan)
        self.assertEqual(result.added_count, plan.summary.new_count)
        self.assertEqual(result.updated_count, plan.summary.update_count)
        actions = [call.args[1] for call in self.invoke.call_args_list]
        self.assertLess(actions.index("canAddNotes"), actions.index("multi"))
        self.assertLess(actions.index("multi"), actions.index("addNotes"))

    def test_multi_facade_validates_lengths_using_public_transport(self) -> None:
        with mock.patch.object(anki_sync, "invoke_anki_connect", return_value=[]) as invoke:
            with self.assertRaisesRegex(anki_sync.AnkiConnectError, "'multi'"):
                anki_sync._invoke_anki_connect_multi("http://anki", [{"action": "deckNames"}])
        invoke.assert_called_once_with(
            "http://anki", "multi", {"actions": [{"action": "deckNames"}]}
        )

    def test_fetch_note_type_fields_returns_field_catalog(self) -> None:
        with mock.patch.object(
            anki_sync,
            "invoke_anki_connect",
            return_value=["Front", "Back", "Extra"],
        ) as invoke:
            field_catalog = fetch_note_type_fields("http://127.0.0.1:8765", "Basic")

        self.assertEqual(field_catalog.note_type_name, "Basic")
        self.assertEqual(field_catalog.field_names, ("Front", "Back", "Extra"))
        invoke.assert_called_once_with(
            "http://127.0.0.1:8765",
            "modelFieldNames",
            {"modelName": "Basic"},
        )

    identity_actions = ["getActiveProfile", "getMediaDirPath"]
    preparation_actions = [
        *identity_actions,
        "version",
        "deckNames",
        "modelNames",
        "modelFieldNames",
        "findNotes",
        "notesInfo",
        "cardsInfo",
        "canAddNotes",
        *identity_actions,
    ]

    def prepare_sync(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.store = SyncRecordStore(root / "sync.json")
        self.enterContext(
            mock.patch("obsidian_to_anki.sync_record.DEFAULT_SYNC_RECORD_PATH", self.store.path)
        )
        self.options = ExportOptions(
            vault_path=root, sync_to_anki=True, anki_existing_notes="update"
        )
        self.cards = build_cards(root)
        for card in self.cards:
            card.source_path.write_text(card.back, encoding="utf-8")

        self.anki = SyncAnki()
        self.anki.add(101, front="colloquy", back="old")
        self.anki.next_id = 221
        self.invoke = self.enterContext(
            mock.patch.object(anki_sync, "invoke_anki_connect", side_effect=self.anki)
        )

    def test_preflight_result_and_summary_check_identity_around_read_only_lookup(self) -> None:
        self.prepare_sync()
        result = anki_sync.build_anki_preflight_result(self.options, self.cards)
        self.assertEqual(
            [call.args[1] for call in self.invoke.call_args_list], self.preparation_actions
        )
        (note,) = result.existing_notes_by_front["colloquy"]
        self.assertEqual(note.decks, ((1010, "Default"), (1011, "Default")))
        self.invoke.reset_mock()
        summary = anki_sync.build_anki_preflight_summary(self.options, self.cards)
        self.assertEqual(
            [call.args[1] for call in self.invoke.call_args_list], self.preparation_actions
        )
        self.assertEqual(summary, result.summary)
        self.assertEqual(summary.new_count, 1)
        self.assertEqual(summary.update_count, 1)
        self.assertFalse(self.store.path.exists())
        self.assertFalse(self.store.lock_path.exists())

    def test_skip_uses_matching_front_even_when_anki_allows_adding(self) -> None:
        self.prepare_sync()
        options = replace(self.options, anki_existing_notes="skip")

        def allow_add(url, action, params=None):
            if action == "canAddNotes":
                return [True]
            return self.anki(url, action, params)

        self.invoke.side_effect = allow_add
        result = sync_cards_to_anki(options, [self.cards[1]])

        self.assertEqual(
            [call.args[1] for call in self.invoke.call_args_list], self.preparation_actions
        )
        self.assertEqual(result.skipped_fronts, ("colloquy",))
        self.assertFalse(self.store.path.exists())
        self.assertFalse(self.store.lock_path.exists())

    def test_sync_cards_to_anki_uses_public_invoke_patchpoint_for_updates(self) -> None:
        self.prepare_sync()
        result = sync_cards_to_anki(self.options, self.cards)

        self.assertEqual(result.added_count, 1)
        self.assertEqual(result.updated_count, 1)
        self.assertEqual(result.skipped_count, 0)
        self.assertEqual(result.updated_fronts, ("colloquy",))
        self.assertEqual(result.tracking_warnings, ())
        self.assertEqual(
            [call.args[1] for call in self.invoke.call_args_list],
            [
                *self.preparation_actions,
                "multi",
                *self.identity_actions,
                "addNotes",
                *self.identity_actions,
                "notesInfo",
                *self.identity_actions,
            ],
        )
        actions = self.invoke.call_args_list[len(self.preparation_actions)].args[2]["actions"]
        self.assertEqual(actions[0]["action"], "updateNoteFields")
        self.assertEqual(actions[1]["action"], "addTags")
        self.assertEqual(actions[0]["params"]["note"]["id"], 101)
        self.assertEqual(actions[1]["params"]["notes"], [101])
        (record,) = self.store.load().records
        self.assertEqual((record.note_id, record.source), (222, "confab.md"))
        self.assertFalse(self.store.lock_path.exists())

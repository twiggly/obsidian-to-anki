import unittest
from pathlib import Path
from unittest import mock

from obsidian_to_anki.anki.connect_client import AnkiConnectError
from obsidian_to_anki.anki.existing_notes import (
    ExistingAnkiNote,
    PendingExistingNoteUpdate,
    apply_existing_note_updates,
    build_existing_note_update_plan,
    fetch_existing_notes_by_front,
)
from obsidian_to_anki.anki.managed_notes import fetch_managed_notes
from obsidian_to_anki.models import ExportOptions
from tests.test_missing_notes import FakeAnki


def build_options() -> ExportOptions:
    return ExportOptions(
        vault_path=Path("/tmp/vault"),
        sync_to_anki=True,
        anki_connect_url="http://127.0.0.1:8765",
        anki_deck="Lexicon",
        anki_note_type="Basic",
        anki_front_field="Front",
        anki_back_field="Back",
        anki_existing_notes="update",
    )


class AnkiExistingNotesTests(unittest.TestCase):
    def test_lookup_checks_model_and_exact_deck_for_each_note(self) -> None:
        anki = FakeAnki()
        anki.add(101, front="term")
        anki.add(102, front="term")
        anki.add(103, front="term", note_type="Other")
        anki.add(104, front="Term")
        anki.decks.update(
            {1011: "Lexicon", 1020: "Lexicon::Child", 1030: "Lexicon", 1040: "Lexicon"}
        )

        def invoke(url, action, params=None):
            if action == "findNotes":
                # A stale search hit now belongs to another model.
                return [101, 102, 103, 104]
            return anki(url, action, params)

        existing = fetch_existing_notes_by_front(build_options(), invoke_anki_connect_fn=invoke)

        self.assertEqual(set(existing), {"term", "Term"})
        self.assertEqual([note.note_id for note in existing["term"]], [101])
        self.assertEqual(existing["term"][0].cards, (1010, 1011))
        self.assertEqual(existing["term"][0].decks, ((1010, "Default"), (1011, "Lexicon")))
        self.assertEqual(existing["Term"][0].note_id, 104)

    def test_ambiguous_matching_front_reports_all_ids_instead_of_updating_one(self) -> None:
        anki = FakeAnki()
        anki.add(102, back="second")
        anki.add(101, back="first")
        anki.decks.update({1010: "Lexicon", 1020: "Lexicon"})
        options = build_options()
        existing = fetch_existing_notes_by_front(options, invoke_anki_connect_fn=anki)
        note = {"fields": {"Front": "term", "Back": "new"}, "tags": ["new-tag"]}

        with self.assertRaises(AnkiConnectError) as error:
            build_existing_note_update_plan(options, note, existing)

        for detail in ("term", "101", "102"):
            self.assertIn(detail, str(error.exception))

    def test_lookup_rejects_malformed_or_unverified_matches(self) -> None:
        anki = FakeAnki()
        anki.add(101, cards=[1001])
        anki.decks[1001] = "Lexicon"
        note = anki.notes[101]
        cases = (
            ("notesInfo", []),
            ("notesInfo", [{}]),
            ("notesInfo", [note, note]),
            ("notesInfo", [{**note, "noteId": 102}]),
            ("notesInfo", [{**note, "fields": {"Front": {"value": "term"}}}]),
            ("notesInfo", [{**note, "tags": [None]}]),
            ("notesInfo", [{**note, "cards": [1001, 1001]}]),
            ("cardsInfo", []),
            ("cardsInfo", [{"cardId": 1002, "deckName": "Lexicon"}]),
        )
        for action, response in cases:
            with self.subTest(action=action, response=response):

                def invoke(url, name, params=None, action=action, response=response):
                    return response if name == action else anki(url, name, params)

                with self.assertRaises(AnkiConnectError):
                    fetch_existing_notes_by_front(build_options(), invoke_anki_connect_fn=invoke)

    def test_lookup_rejects_invalid_ids_before_requesting_notes(self) -> None:
        for ids in ([True], [0], [-3], [101, 101], ["101"], None):
            with self.subTest(ids=ids):
                invoke = mock.Mock(return_value=ids)
                with self.assertRaisesRegex(AnkiConnectError, "findNotes"):
                    fetch_existing_notes_by_front(build_options(), invoke_anki_connect_fn=invoke)
                invoke.assert_called_once()

    def test_managed_snapshot_detects_tag_drift_without_changing_field_fingerprint(self) -> None:
        anki = FakeAnki()
        anki.add(101)
        url = build_options().anki_connect_url
        original = fetch_managed_notes(url, [101], anki, with_decks=True)[101]
        anki.notes[101]["tags"].append("manual")
        edited = fetch_managed_notes(url, [101], anki, with_decks=True)[101]

        self.assertNotEqual(original, edited)
        self.assertEqual(original.fingerprint, edited.fingerprint)
        anki.notes[101]["tags"].reverse()
        self.assertEqual(edited, fetch_managed_notes(url, [101], anki, with_decks=True)[101])

    def test_fetch_existing_notes_by_front_normalizes_note_info(self) -> None:
        invoke = mock.Mock(
            side_effect=[
                [101, 102],
                [
                    {
                        "noteId": 101,
                        "modelName": "Basic",
                        "cards": [1001],
                        "tags": ["definition"],
                        "fields": {
                            "Front": {"value": "confab"},
                            "Back": {"value": "noun\nan informal private conversation"},
                        },
                    },
                    {
                        "noteId": 102,
                        "modelName": "Basic",
                        "cards": [1002],
                        "tags": ["definition", "lexicon"],
                        "fields": {
                            "Front": {"value": "colloquy"},
                            "Back": {"value": "noun\na conversation"},
                        },
                    },
                ],
                [
                    {"cardId": 1001, "deckName": "Lexicon"},
                    {"cardId": 1002, "deckName": "Lexicon"},
                ],
            ]
        )

        existing = fetch_existing_notes_by_front(build_options(), invoke_anki_connect_fn=invoke)

        self.assertEqual(sorted(existing.keys()), ["colloquy", "confab"])
        self.assertEqual(existing["confab"][0].note_id, 101)
        self.assertEqual(
            existing["confab"][0].fields["Back"], "noun\nan informal private conversation"
        )
        self.assertEqual(existing["colloquy"][0].tags, frozenset({"definition", "lexicon"}))

    def test_build_existing_note_update_plan_detects_field_and_tag_changes(self) -> None:
        existing_notes = {
            "colloquy": [
                ExistingAnkiNote(
                    note_id=101,
                    fields={"Front": "colloquy", "Back": "old"},
                    tags=frozenset(),
                )
            ]
        }
        note = {
            "fields": {"Front": "colloquy", "Back": "noun\na conversation"},
            "tags": ["definition", "lexicon"],
        }

        plan = build_existing_note_update_plan(build_options(), note, existing_notes)

        self.assertEqual(
            plan,
            PendingExistingNoteUpdate(
                note_id=101,
                front_value="colloquy",
                fields_to_update={"Front": "colloquy", "Back": "noun\na conversation"},
                tags_to_add="definition lexicon",
            ),
        )

    def test_build_existing_note_update_plan_returns_none_when_front_missing(self) -> None:
        note = {
            "fields": {"Front": "confab", "Back": "noun\nan informal private conversation"},
            "tags": ["definition"],
        }

        self.assertIsNone(build_existing_note_update_plan(build_options(), note, {}))

    def test_apply_existing_note_updates_batches_multi_actions(self) -> None:
        invoke_multi = mock.Mock(side_effect=[[None, None], [None]])
        updates = [
            PendingExistingNoteUpdate(
                note_id=101,
                front_value="colloquy",
                fields_to_update={"Front": "colloquy", "Back": "noun\na conversation"},
                tags_to_add="definition lexicon",
            ),
            PendingExistingNoteUpdate(
                note_id=102,
                front_value="confab",
                fields_to_update={
                    "Front": "confab",
                    "Back": "noun\nan informal private conversation",
                },
                tags_to_add=None,
            ),
        ]

        apply_existing_note_updates(
            "http://127.0.0.1:8765",
            updates,
            batch_size=2,
            invoke_anki_connect_multi_fn=invoke_multi,
        )

        self.assertEqual(invoke_multi.call_count, 2)
        self.assertEqual(len(invoke_multi.call_args_list[0].args[1]), 2)
        self.assertEqual(len(invoke_multi.call_args_list[1].args[1]), 1)
        self.assertEqual(invoke_multi.call_args_list[0].args[1][0]["action"], "updateNoteFields")
        self.assertEqual(invoke_multi.call_args_list[0].args[1][1]["action"], "addTags")

    def test_bad_update_results_stop_before_the_next_batch(self) -> None:
        updates = [
            PendingExistingNoteUpdate(101, "term", {"Back": "new"}, "definition"),
            PendingExistingNoteUpdate(102, "other", {"Back": "new"}, None),
        ]
        for response in (None, [], [None], [None, None, None], [True, None], [None, False]):
            with self.subTest(response=response):
                invoke_multi = mock.Mock(return_value=response)
                with self.assertRaises(AnkiConnectError):
                    apply_existing_note_updates(
                        "http://anki",
                        updates,
                        batch_size=2,
                        invoke_anki_connect_multi_fn=invoke_multi,
                    )
                invoke_multi.assert_called_once()

    def test_multi_action_error_identifies_affected_note_and_action(self) -> None:
        update = PendingExistingNoteUpdate(101, "term", {"Back": "new"}, "definition")
        failure = {"error": "tag failure", "result": None}

        with self.assertRaises(AnkiConnectError) as error:
            apply_existing_note_updates(
                "http://anki",
                [update],
                batch_size=2,
                invoke_anki_connect_multi_fn=mock.Mock(return_value=[None, failure]),
            )

        self.assertIn("addTags", str(error.exception))
        self.assertIn("101", str(error.exception))


if __name__ == "__main__":
    unittest.main()

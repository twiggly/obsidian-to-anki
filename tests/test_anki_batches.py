import io
import json
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from obsidian_to_anki.anki import sync, sync_engine
from obsidian_to_anki.anki.connect_client import AnkiConnectError
from obsidian_to_anki.gui.tasks import run_preview_scan_callbacks
from obsidian_to_anki.models import ExportOptions, NoteCard, ScanResult
from tests.test_anki_tracking import SyncAnki, SyncTestCase


def cards(count, back="x" * 512):
    return [
        NoteCard(f"word{i}", back, ["definition"], Path(f"/tmp/word{i}.md")) for i in range(count)
    ]


def untracked_sync(notes, invoke):
    options = ExportOptions(Path("/tmp"), sync_to_anki=True, anki_existing_notes="update")
    catalog = SyncAnki()

    def transport(url, action, params=None):
        if action in {"canAddNotes", "addNotes"}:
            return invoke(url, action, params)
        if action == "addNote":
            raise AssertionError("unexpected fallback")
        return catalog(url, action, params)

    return sync_engine.sync_cards_to_anki(options, notes, invoke_anki_connect_fn=transport)


def encoded_size(action, params):
    return len(json.dumps({"action": action, "version": 5, "params": params}).encode("utf-8"))


class RequestSizeTests(unittest.TestCase):
    def test_public_transport_rejects_oversized_writes_before_sending_them(self):
        for action, params in (
            ("addNotes", {"notes": [{}] * 251}),
            ("deleteNotes", {"notes": list(range(1, 252))}),
            ("multi", {"actions": [{"action": "addTags"}] * 251}),
            (
                "multi",
                {"actions": [{"action": "deleteNotes", "params": {"notes": list(range(1, 252))}}]},
            ),
            ("updateModelStyling", {"model": {"css": "東" * 200000}}),
        ):
            with self.subTest(action=action), patch.object(sync.request, "urlopen") as send:
                with self.assertRaisesRegex(AnkiConnectError, "limit") as error:
                    sync.invoke_anki_connect("http://anki", action, params)
                self.assertFalse(error.exception.uncertain)
                send.assert_not_called()

    def test_transport_accepts_the_exact_encoded_byte_limit(self):
        params = {"model": {"css": ""}}
        params["model"]["css"] = "x" * (1024 * 1024 - encoded_size("updateModelStyling", params))
        with patch.object(
            sync.request, "urlopen", return_value=io.BytesIO(b'{"result":null,"error":null}')
        ) as send:
            sync.invoke_anki_connect("http://anki", "updateModelStyling", params)
            self.assertEqual(len(send.call_args.args[0].data), 1024 * 1024)
            params["model"]["css"] += "x"
            with self.assertRaisesRegex(AnkiConnectError, "limit"):
                sync.invoke_anki_connect("http://anki", "updateModelStyling", params)
            send.assert_called_once()

    def check_batches(self, notes, expected):
        sizes = {"canAddNotes": [], "addNotes": []}
        fronts = {action: [] for action in sizes}

        def invoke(url, action, params):
            batch = params["notes"]
            self.assertLessEqual(encoded_size(action, params), 1024 * 1024)
            self.assertLessEqual(len(batch), 250)
            sizes[action].append(len(batch))
            offset = len(fronts[action])
            fronts[action].extend(item["fields"]["Front"] for item in batch)
            if action == "canAddNotes":
                return [True] * len(batch)
            self.assertEqual(len(fronts["canAddNotes"]), len(notes))
            return list(range(offset + 1, offset + 1 + len(batch)))

        result = untracked_sync(notes, invoke)
        self.assertEqual(result.added_count, len(notes))
        for action in sizes:
            self.assertEqual(sizes[action], expected)
            self.assertEqual(fronts[action], [c.front for c in notes])

    def test_count_boundaries_and_ten_thousand_creations(self):
        for count, expected in ((249, [249]), (250, [250]), (251, [250, 1]), (10000, [250] * 40)):
            with self.subTest(count=count):
                self.check_batches(cards(count), expected)

    def test_direct_engine_rechecks_collection_across_update_batches(self):
        options = ExportOptions(Path("/tmp"), sync_to_anki=True, anki_existing_notes="update")
        anki = SyncAnki()
        notes = cards(251)
        for i, card in enumerate(notes, 1):
            anki.add(i, card.front, "old")
        result = sync_engine.sync_cards_to_anki(options, notes, invoke_anki_connect_fn=anki)
        self.assertEqual(result.updated_count, 251)
        self.assertEqual([len(p["actions"]) for a, p in anki.calls if a == "multi"], [250, 1])
        self.assertEqual(anki.notes[251]["fields"]["Back"]["value"], notes[-1].back)

    def test_json_escaping_and_envelope_count_toward_request_limit(self):
        self.check_batches(cards(5, "東" * 90000), [1] * 5)
        self.check_batches(cards(3, '"' * 190000), [2, 1])

    def test_single_oversized_note_fails_before_any_write(self):
        def invoke(url, action, params):
            self.assertEqual(action, "canAddNotes")
            self.assertLessEqual(encoded_size(action, params), 1024 * 1024)
            return [True] * len(params["notes"])

        notes = cards(251)
        notes[-1] = replace(notes[-1], back="東" * 200000)
        with self.assertRaisesRegex(AnkiConnectError, "word250.*byte"):
            untracked_sync(notes, invoke)

    def test_blocking_duplicates_never_request_preflight(self):
        for policy in ("error", "warn"):
            options = ExportOptions(Path("/tmp"), sync_to_anki=True, duplicate_handling=policy)
            scan = ScanResult(cards(1), cards(1), 1, {"word0": (Path("a.md"), Path("b.md"))})
            preflight = Mock()
            success = Mock()
            run_preview_scan_callbacks(
                options, success, self.fail, scan_fn=Mock(return_value=scan), preflight_fn=preflight
            )
            preflight.assert_not_called()
            success.assert_called_once_with(options, scan, None, None, None)


class CollectionBatchTests(SyncTestCase):
    def test_unavailable_profile_blocks_a_multi_batch_add_before_writing(self):
        self.anki.profile = None
        notes = [self.card(f"word{i}") for i in range(251)]
        with self.assertRaisesRegex(AnkiConnectError, "Cannot verify"):
            sync.sync_cards_to_anki(self.options, notes)
        self.assertNotIn("addNotes", [a for a, _ in self.anki.calls])

    def test_unavailable_profile_blocks_further_writes_after_single_batch(self):
        self.anki.profile = None
        self.anki.batch_mode = "partial"
        with self.assertRaisesRegex(AnkiConnectError, "Cannot verify") as error:
            sync.sync_cards_to_anki(self.options, [self.card("one"), self.card("two")])
        self.assertEqual([item.front for item in error.exception.completed], ["one"])
        self.assertEqual([item.front for item in error.exception.failed], ["two"])
        self.assertNotIn("addNote", [a for a, _ in self.anki.calls])

    def test_changed_profile_stops_later_additions(self):
        self.anki.profile_after_add = "Other"
        notes = [self.card(f"word{i}") for i in range(251)]
        with self.assertRaisesRegex(AnkiConnectError, "collection changed") as error:
            sync.sync_cards_to_anki(self.options, notes)
        self.assertEqual(len(error.exception.completed), 250)
        self.assertEqual([item.front for item in error.exception.not_attempted], ["word250"])
        self.assertEqual([a for a, _ in self.anki.calls].count("addNotes"), 1)

    def test_changed_profile_stops_later_updates_and_additions(self):
        notes = [self.card(f"word{i}") for i in range(252)]
        for index, card in enumerate(notes[:-1], 1):
            self.anki.add(index, card.front, back="old")

        def invoke(url, action, params=None):
            result = self.anki(url, action, params)
            if action == "multi":
                self.anki.profile = "Other"
            return result

        self.invoke.side_effect = invoke
        with self.assertRaisesRegex(AnkiConnectError, "collection changed") as error:
            sync.sync_cards_to_anki(self.options, notes)
        self.assertEqual(len(error.exception.completed), 250)
        self.assertEqual([i.front for i in error.exception.not_attempted], ["word250", "word251"])
        self.assertEqual([a for a, _ in self.anki.calls].count("multi"), 1)
        self.assertNotIn("addNotes", [a for a, _ in self.anki.calls])

    def test_ten_thousand_candidates_retain_only_matches_and_check_only_their_cards(self):
        for i in range(10000):
            self.anki.add(i + 1, f"word{i}", cards=[i + 1])
        preview = sync.build_anki_preflight_result(self.options, [self.card("word250")])
        self.assertEqual(list(preview.existing_notes_by_front), ["word250"])
        self.assertEqual(preview.decisions[0].note_id, 251)
        self.assertEqual(
            [len(p["notes"]) for a, p in self.anki.calls if a == "notesInfo"], [250] * 40
        )
        self.assertEqual([p["cards"] for a, p in self.anki.calls if a == "cardsInfo"], [[251]])

    def test_ambiguous_front_split_across_candidate_pages_blocks_writes(self):
        for i in range(1, 252):
            self.anki.add(i, "term" if i in (1, 251) else f"other{i}")
        with self.assertRaisesRegex(AnkiConnectError, "IDs 1, 251"):
            sync.sync_cards_to_anki(self.options, [self.card()])
        self.assertFalse({"multi", "addNotes"} & {a for a, _ in self.anki.calls})

    def test_later_add_failure_keeps_earlier_ids_and_does_not_retry(self):
        batch_sizes = []

        def invoke(url, action, params=None):
            if action == "addNotes":
                batch_sizes.append(len(params["notes"]))
                if len(batch_sizes) == 2:
                    raise AnkiConnectError("timeout after write")
            return self.anki(url, action, params)

        self.invoke.side_effect = invoke
        notes = [self.card(f"word{i}") for i in range(501)]
        with self.assertRaisesRegex(AnkiConnectError, "timeout") as caught:
            sync.sync_cards_to_anki(self.options, notes)
        self.assertEqual(batch_sizes, [250, 250])
        self.assertEqual(len(self.store.load().records), 250)
        self.assertEqual(len(caught.exception.completed), 250)
        self.assertEqual(len(caught.exception.unresolved), 250)
        self.assertEqual([i.front for i in caught.exception.not_attempted], ["word500"])
        self.assertNotIn("addNote", [a for a, _ in self.anki.calls])

    def test_byte_split_update_failure_keeps_the_correct_action_boundary(self):
        notes = [self.card(f"word{i}") for i in range(4)]
        sync.sync_cards_to_anki(self.options, notes)
        batches = []

        def invoke(url, action, params=None):
            if action == "multi":
                self.assertLessEqual(encoded_size(action, params), 1024 * 1024)
                batches.append(len(params["actions"]))
                if len(batches) == 2:
                    raise AnkiConnectError("interrupted")
            return self.anki(url, action, params)

        self.invoke.side_effect = invoke
        with self.assertRaisesRegex(AnkiConnectError, "interrupted") as caught:
            sync.sync_cards_to_anki(self.options, [replace(n, back="x" * 400000) for n in notes])
        self.assertEqual(batches, [2, 2])
        self.assertEqual([a.note_id for a in caught.exception.completed], [101, 102])
        self.assertEqual([a.note_id for a in caught.exception.failed], [103, 104])

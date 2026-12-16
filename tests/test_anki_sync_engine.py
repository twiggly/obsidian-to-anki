import unittest
from dataclasses import replace
from pathlib import Path

from obsidian_to_anki.anki.connect_client import AnkiConnectError
from obsidian_to_anki.anki.existing_notes import (
    ExistingAnkiNote,
)
from obsidian_to_anki.anki.planning import plan_changes, summarize
from obsidian_to_anki.anki.sync_engine import (
    build_anki_notes,
    build_anki_preflight_result,
    build_anki_preflight_summary,
    sync_cards_to_anki,
)
from obsidian_to_anki.models import (
    ExportOptions,
    NoteCard,
)
from tests.test_anki_tracking import SyncAnki


def build_cards() -> list[NoteCard]:
    return [
        NoteCard(
            front="confab",
            back="noun\nan informal private conversation",
            tags=["definition"],
            source_path=Path("/tmp/confab.md"),
        ),
        NoteCard(
            front="colloquy",
            back="noun\na conversation",
            tags=["definition", "lexicon"],
            source_path=Path("/tmp/colloquy.md"),
        ),
    ]


def build_options(existing_notes: str = "skip") -> ExportOptions:
    return ExportOptions(
        vault_path=Path("/tmp/vault"),
        sync_to_anki=True,
        anki_connect_url="http://127.0.0.1:8765",
        anki_deck="Default",
        anki_note_type="Basic",
        anki_front_field="Front",
        anki_back_field="Back",
        anki_existing_notes=existing_notes,
    )


class AnkiSyncEngineTests(unittest.TestCase):
    def setUp(self):
        self.anki = SyncAnki()
        self.responses = {}
        self.calls = []
        self.cards = build_cards()
        self.options = build_options("update")

    def invoke(self, url, action, params=None):
        self.calls.append((action, params))
        if action in self.responses:
            response = self.responses[action]
            if isinstance(response, Exception):
                raise response
            return response
        return self.anki(url, action, params)

    def sync(self, **kwargs):
        return sync_cards_to_anki(
            self.options, self.cards, invoke_anki_connect_fn=self.invoke, **kwargs
        )

    def preview(self):
        return build_anki_preflight_result(
            self.options, self.cards, invoke_anki_connect_fn=self.invoke
        )

    def assert_no_writes(self):
        self.assertFalse({"multi", "addNote", "addNotes"} & {action for action, _ in self.calls})

    def test_invalid_can_add_responses_stop_preflight_and_sync(self):
        for response in ([], [True], [True, False, True], [True, 1], [None, False], {}, None):
            for operation in (self.sync, self.preview):
                with self.subTest(response=response, operation=operation):
                    self.responses["canAddNotes"] = response
                    with self.assertRaisesRegex(AnkiConnectError, "'canAddNotes'"):
                        operation()
                    self.assert_no_writes()

    def test_invalid_cached_preflight_stops_before_any_requests(self):
        plan = self.preview()
        self.calls.clear()
        for cached in (
            replace(plan, notes=plan.notes[:1]),
            replace(plan, can_add=(True,)),
            replace(plan, can_add=(True, False, True)),
            replace(plan, can_add=(True, 1)),
            replace(plan, can_add=(True, None)),
            replace(plan, decisions=()),
        ):
            with self.subTest(cached=cached):
                with self.assertRaisesRegex(AnkiConnectError, "Preview cards again"):
                    self.sync(preflight_result=cached)
        self.cards.clear()
        with self.assertRaisesRegex(AnkiConnectError, "Preview cards again"):
            self.sync(preflight_result=plan)
        self.assertEqual(self.calls, [])

    def test_mixed_sync_preserves_request_order_and_fronts(self):
        self.anki.add(1, "colloquy", "old")
        plan = self.preview()
        self.assert_no_writes()
        result = self.sync(preflight_result=plan)
        writes = [(a, p) for a, p in self.calls if a in ("addNotes", "multi")]
        self.assertEqual([a for a, _ in writes], ["multi", "addNotes"])
        update, tags = writes[0][1]["actions"]
        self.assertEqual(
            update["params"]["note"],
            {"id": 1, "fields": {"Front": "colloquy", "Back": self.cards[1].back}},
        )
        self.assertEqual(tags["params"], {"notes": [1], "tags": "lexicon"})
        self.assertEqual(writes[1][1]["notes"], build_anki_notes(self.options, self.cards[:1]))
        self.assertEqual(result.updated_fronts, ("colloquy",))
        self.assertEqual(result.added_count, 1)
        self.assertEqual((plan.summary.new_count, plan.summary.update_count), (1, 1))

    def test_duplicate_front_cannot_overwrite_a_note_added_in_same_batch(self):
        for front in ("confab", "CONFAB"):
            self.cards[1] = replace(self.cards[1], front=front)
            with self.assertRaisesRegex(AnkiConnectError, "Duplicate front"):
                self.sync()
            self.assert_no_writes()

    def test_repeated_update_target_stops_before_the_first_write(self):
        same = ExistingAnkiNote(1, {"Back": "old"}, frozenset())
        with self.assertRaisesRegex(AnkiConnectError, "targeted by both"):
            plan_changes(
                self.options, self.cards, (False, False), {c.front: (same,) for c in self.cards}, {}
            )

    def test_late_duplicate_is_never_promoted_to_an_update(self):
        self.responses["addNotes"] = [111, None]
        self.responses["addNote"] = AnkiConnectError("cannot create note because it is a duplicate")
        result = self.sync()
        self.assertEqual((result.added_count, result.rejected_fronts), (1, ("colloquy",)))
        self.assertNotIn("multi", [a for a, _ in self.calls])

    def test_single_add_fallback_records_successful_snapshot(self):
        self.responses.update(addNotes=[None, 222], addNote=333)
        receipts = []
        result = self.sync(receipts=receipts)
        self.assertEqual(result.added_count, 2)
        self.assertEqual([item.note_id for item in receipts], [222, 333])
        self.assertEqual(receipts[1].source_path, self.cards[0].source_path)
        self.assertEqual(dict(receipts[1].fields), {"Front": "confab", "Back": self.cards[0].back})

    def test_non_duplicate_write_errors_propagate(self):
        for action in ("addNotes", "addNote", "multi"):
            with self.subTest(action=action):
                self.calls.clear()
                failure = AnkiConnectError("Deck unavailable", raw_error="deck not found")
                self.responses = {action: failure}
                if action == "addNote":
                    self.responses["addNotes"] = [None, 222]
                if action == "multi":
                    self.anki.add(1, "colloquy", "old")
                with self.assertRaisesRegex(AnkiConnectError, "Deck unavailable") as raised:
                    self.sync()
                cause = raised.exception
                while cause.__cause__ is not None:
                    cause = cause.__cause__
                self.assertIs(cause, failure)
                if action != "addNote":
                    self.assertNotIn("addNote", [a for a, _ in self.calls])
                if action == "multi":
                    self.assertNotIn("addNotes", [a for a, _ in self.calls])

    def test_empty_sync_performs_no_work(self):
        self.cards.clear()
        result = self.sync()
        self.assertEqual(
            (result.added_count, result.skipped_count, result.updated_count), (0, 0, 0)
        )
        self.assertEqual(self.calls, [])

    def test_build_anki_preflight_summary_counts_new_and_rejected_notes(self):
        self.responses["canAddNotes"] = [True, False]
        summary = build_anki_preflight_summary(
            self.options, self.cards, invoke_anki_connect_fn=self.invoke
        )
        self.assertEqual((summary.new_count, summary.rejected_count, summary.skip_count), (1, 1, 0))
        self.assert_no_writes()

    def test_build_anki_preflight_result_captures_notes_and_can_add_results(self):
        self.anki.add(1, "confab", "old")
        result = self.preview()
        self.assertEqual(result.notes[0]["fields"]["Front"], "confab")
        self.assertEqual(result.can_add, (False, True))
        self.assertEqual(result.existing_notes_by_front["confab"][0].note_id, 1)
        self.assertEqual(result.decisions[0].note_id, 1)
        self.assertEqual(dict(result.decisions[0].prior_fields)["Back"], "old")
        self.assertEqual(result.decisions[0].source, self.cards[0].source_path)
        self.assert_no_writes()

    def test_sync_cards_to_anki_skips_existing_notes(self):
        self.options = build_options("skip")
        self.anki.add(1, "confab", "old")
        plan = self.preview()
        result = self.sync(preflight_result=plan)
        self.assertEqual(
            (plan.summary.skip_count, result.skipped_count, result.added_count), (1, 1, 1)
        )
        self.assertEqual(result.skipped_fronts, ("confab",))
        self.assertEqual(plan.decisions[0].note_id, 1)
        self.assertEqual(dict(plan.decisions[0].prior_fields)["Back"], "old")
        self.assertEqual(self.anki.notes[1]["fields"]["Back"]["value"], "old")

    def test_sync_cards_to_anki_returns_zero_when_every_note_already_exists(self):
        self.options = build_options("skip")
        for i, card in enumerate(self.cards, 1):
            self.anki.add(i, card.front, card.back)
        result = self.sync()
        self.assertEqual((result.added_count, result.skipped_count), (0, 2))
        self.assert_no_writes()

    def test_sync_cards_to_anki_treats_batch_duplicate_error_lists_as_rejections(self):
        message = "cannot create note because it is a duplicate"
        self.responses.update(
            addNotes=AnkiConnectError(message, raw_error=[message, message]),
            addNote=AnkiConnectError(message, raw_error=message),
        )
        result = self.sync()
        self.assertEqual((result.added_count, result.rejected_count), (0, 2))
        self.assertEqual([a for a, _ in self.calls].count("addNote"), 2)

    def test_sync_cards_to_anki_reuses_only_a_verified_preflight_result(self):
        cached = self.preview()
        self.calls.clear()
        result = self.sync(preflight_result=cached)
        actions = [a for a, _ in self.calls]
        for action in ("findNotes", "canAddNotes", "modelFieldNames"):
            self.assertLess(actions.index(action), actions.index("addNotes"))
        self.assertEqual(result.added_count, 2)

    def test_sync_cards_to_anki_skips_noop_updates_for_unchanged_notes(self):
        for i, card in enumerate(self.cards, 1):
            self.anki.add(i, card.front, card.back)
            self.anki.notes[i]["tags"] = list(card.tags)
        plan = self.preview()
        result = self.sync(preflight_result=plan)
        self.assertEqual((plan.summary.unchanged_count, result.unchanged_count), (2, 2))
        self.assertEqual(result.updated_count, 0)
        self.assert_no_writes()

    def test_counts_agree_with_plan_and_execution_for_each_action(self):
        first, second = self.cards
        self.cards.extend(
            replace(first, front=front, source_path=Path(front))
            for front in ("same", "new", "blocked")
        )
        for i, card in enumerate(self.cards[:3], 1):
            self.anki.add(i, card.front, card.back if i > 1 else "old")
        self.responses["canAddNotes"] = [False, False, False, True, False]
        plan = self.preview()
        self.assertEqual(
            [item.action for item in plan.decisions],
            ["update", "tags", "unchanged", "add", "rejected"],
        )
        self.assertEqual(plan.decisions[1].tags_to_add, "lexicon")
        self.assertEqual(plan.summary, summarize(self.options, plan.decisions))
        result = self.sync(preflight_result=plan)
        for preview, actual in (
            ("update", "updated"),
            ("tag_only", "tag_only"),
            ("unchanged", "unchanged"),
            ("new", "added"),
            ("rejected", "rejected"),
            ("skip", "skipped"),
        ):
            self.assertEqual(
                getattr(plan.summary, preview + "_count"), getattr(result, actual + "_count")
            )
        self.assertEqual(result.tag_only_fronts, (second.front,))
        self.assertEqual(result.rejected_fronts, ("blocked",))
        conflicts = plan_changes(
            self.options, self.cards, plan.can_add, plan.existing_notes_by_front, {1: "protected"}
        )
        self.assertEqual(conflicts[0].action, "conflict")
        summary = summarize(self.options, conflicts)
        self.assertEqual(
            (summary.skip_count, summary.update_count, summary.warnings), (1, 0, ("protected",))
        )

    def test_transport_mutation_cannot_change_subsequent_writes(self):
        def mutate(url, action, params=None):
            if action == "canAddNotes":
                params["notes"][0]["fields"]["Back"] = "modified"
                params["notes"][0]["tags"].append("extra")
                return [True, True]
            return self.invoke(url, action, params)

        sync_cards_to_anki(self.options, self.cards, invoke_anki_connect_fn=mutate)
        self.assertEqual(self.anki.notes[101]["fields"]["Back"]["value"], self.cards[0].back)
        self.assertEqual(self.anki.notes[101]["tags"], ["definition"])

    def test_snapshot_copies_input_containers_and_preserves_json_builder(self):
        tags = ["definition"]
        card = replace(self.cards[0], tags=tags)
        fields = {"Front": card.front}
        note = ExistingAnkiNote(1, fields, frozenset())
        raw = build_anki_notes(self.options, [card])
        candidates = {card.front: [note]}
        plan = replace(self.preview(), notes=raw, existing_notes_by_front=candidates)
        tags.clear()
        fields.clear()
        candidates[card.front].clear()
        raw[0]["tags"].clear()
        raw[0]["fields"].clear()
        self.assertEqual(card.tags, ("definition",))
        self.assertEqual(plan.notes[0]["tags"], ("definition",))
        self.assertEqual(plan.notes[0]["fields"]["Front"], "confab")
        self.assertEqual(plan.existing_notes_by_front["confab"][0].fields["Front"], "confab")

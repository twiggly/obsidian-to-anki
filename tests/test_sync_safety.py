from dataclasses import replace
from unittest.mock import patch

from obsidian_to_anki.anki import sync
from obsidian_to_anki.anki.connect_client import AnkiConnectError
from obsidian_to_anki.gui.preview import build_anki_preflight_text
from obsidian_to_anki.gui.tasks import run_delivery_callbacks, run_preview_scan_callbacks
from obsidian_to_anki.missing_notes import review_missing_notes
from obsidian_to_anki.models import DeliveryResult, ExportError, ScanResult
from obsidian_to_anki.reporting import build_delivery_report, delivery_complete_message
from tests import test_anki_tracking
from tests.test_cli import run_cli


class SyncSafetyTests(test_anki_tracking.SyncTestCase):
    def setUp(self):
        super().setUp()
        self.term = self.card()

    def assert_no_writes(self):
        self.assertFalse(
            {"multi", "addNotes", "addNote", "deleteNotes"}.intersection(
                a for a, _ in self.anki.calls
            )
        )
        self.assertFalse(self.store.lock_path.exists())

    def test_stale_preview_blocks_entire_delivery(self):
        for drift in (
            "profile",
            "media",
            "fields",
            "decks",
            "cards",
            "tags",
            "deleted",
            "ambiguity",
            "eligibility",
        ):
            with self.subTest(drift=drift):
                self.anki = test_anki_tracking.SyncAnki()
                self.invoke.side_effect = self.anki
                self.anki.add(1, back="old")
                cards = [self.term, self.card("new")]
                preview = sync.build_anki_preflight_result(self.options, cards)
                if drift == "profile":
                    self.anki.profile = "Other"
                    self.anki.add(1, "unrelated", "manual")
                elif drift == "media":
                    self.anki.media = "/other/collection.media"
                elif drift == "fields":
                    self.anki.notes[1]["fields"]["Back"]["value"] = "manual"
                elif drift == "decks":
                    self.anki.decks[10] = "Other"
                elif drift == "cards":
                    self.anki.add(1, back="old", cards=[10])
                elif drift == "tags":
                    self.anki.notes[1]["tags"].append("manual")
                elif drift == "deleted":
                    del self.anki.notes[1]
                elif drift == "ambiguity":
                    self.anki.add(2)
                else:
                    self.anki.add(3, "new")
                with self.assertRaisesRegex(ExportError, "Preview cards again"):
                    sync.sync_cards_to_anki(self.options, cards, preview)
                self.assert_no_writes()

    def test_preview_bound_to_target_order_source_payload_and_immutable_cache(self):
        cards = [self.term, self.card("other")]
        for options, updated in (
            (replace(self.options, anki_existing_notes="skip"), cards),
            (replace(self.options, anki_connect_url="http://other"), cards),
            (replace(self.options, anki_deck="Other"), cards),
            (replace(self.options, anki_back_field="Extra"), cards),
            (self.options, list(reversed(cards))),
            (self.options, [replace(self.term, source_path=cards[1].source_path), cards[1]]),
            (self.options, [replace(self.term, back="new"), cards[1]]),
        ):
            with self.subTest(options=options, updated=updated):
                preview = sync.build_anki_preflight_result(self.options, cards)
                with self.assertRaisesRegex(ExportError, "Preview cards again"):
                    sync.sync_cards_to_anki(options, updated, preview)
                self.assert_no_writes()
        preview = sync.build_anki_preflight_result(self.options, cards)
        with self.assertRaises(TypeError):
            preview.notes[0]["fields"]["Back"] = "tampered"
        with self.assertRaises(TypeError):
            preview.notes[0]["options"]["allowDuplicate"] = True
        with self.assertRaises(TypeError):
            preview.notes[0]["tags"][0] = "tampered"
        forged = {**preview.notes[0], "fields": {"Front": "term", "Back": "tampered"}}
        preview = replace(preview, notes=(forged, preview.notes[1]))
        with self.assertRaises(ExportError):
            sync.sync_cards_to_anki(self.options, cards, preview)
        self.assert_no_writes()

    def test_preview_to_delivery_rechecks_under_lock(self):
        self.anki.add(1, back="before")
        scan = ScanResult([self.term], [self.term], 1, {})
        results = []
        run_preview_scan_callbacks(
            self.options, lambda *args: results.append(args[-1]), self.fail, scan_fn=lambda *_: scan
        )
        self.assertIsNotNone(results[0])
        self.anki.notes[1]["fields"]["Back"]["value"] = "manual"
        errors = []

        def invoke(url, action, params=None):
            self.assertTrue(self.store.lock_path.exists())
            return self.anki(url, action, params)

        with patch.object(sync, "invoke_anki_connect", side_effect=invoke):
            run_delivery_callbacks(
                self.options,
                scan,
                self.fail,
                lambda msg, detail: errors.append(msg),
                anki_preflight_result=results[0],
            )
        self.assertIn("Preview cards again", errors[0])
        self.assert_no_writes()

    def test_ambiguous_update_includes_all_ids_and_blocks_adds(self):
        self.anki.add(11, back="first")
        self.anki.add(22, back="second")
        for operation in (sync.build_anki_preflight_result, sync.sync_cards_to_anki):
            with self.assertRaisesRegex(AnkiConnectError, "11.*22") as error:
                operation(self.options, [self.card("new"), self.term])
            self.assertIn(str(self.term.source_path), str(error.exception))
            self.assert_no_writes()

    def test_boolean_id_cannot_stand_in_for_a_verified_note_id(self):
        self.anki.add(1, back="old")
        preview = sync.build_anki_preflight_result(self.options, [self.term])
        forged = replace(preview.decisions[0], note_id=True)
        with self.assertRaisesRegex(AnkiConnectError, "Preview cards again"):
            sync.sync_cards_to_anki(
                self.options, [self.term], replace(preview, decisions=(forged,))
            )
        self.assert_no_writes()

    def test_exact_deck_only_even_if_query_includes_subdecks(self):
        self.anki.add(1, back="child")
        self.anki.decks.update({10: "Default::Study", 11: "Default::Study"})
        result = sync.sync_cards_to_anki(self.options, [self.term])
        self.assertEqual(result.updated_count, 0)
        self.assert_no_writes()
        self.anki.add(2, back="correct")
        result = sync.sync_cards_to_anki(self.options, [self.term])
        self.assertEqual(result.updated_count, 1)
        self.assertEqual(self.anki.notes[1]["fields"]["Back"]["value"], "child")
        self.assertEqual(self.anki.notes[2]["fields"]["Back"]["value"], "meaning")

    def test_known_conflict_and_other_vault_block_field_and_tag_changes(self):
        sync.sync_cards_to_anki(self.options, [self.term])
        other = self.root / "other"
        other.mkdir()
        (other / "term.md").write_text("updated")
        self.anki.calls.clear()
        result = sync.sync_cards_to_anki(
            replace(self.options, vault_path=other),
            [replace(self.term, source_path=other / "term.md", back="updated", tags=["new"])],
        )
        self.assert_no_writes()
        self.assertTrue(self.store.load().records[0].conflict)
        self.assertEqual(result.skipped_count, 1)
        self.assertEqual(result.conflict_fronts, ("term",))
        message = " ".join(result.tracking_warnings)
        self.assertIn("101", message)
        self.assertIn(str(self.term.source_path), message)
        self.assertIn(str(other / "term.md"), message)
        result = sync.sync_cards_to_anki(
            self.options, [replace(self.term, back="new", tags=["new"])]
        )
        self.assert_no_writes()
        self.assertTrue(result.tracking_warnings)

    def test_cli_reports_export_but_fails_when_an_update_has_a_source_conflict(self):
        sync.sync_cards_to_anki(self.options, [self.term])
        self.anki.calls.clear()
        other = self.root / "other"
        other.mkdir()
        source = other / "term.md"
        source.write_text("updated\n#definition", encoding="utf-8")
        output = other / "export.tsv"
        status, stdout, stderr = run_cli(
            [
                "--vault",
                str(other),
                "--output",
                str(output),
                "--anki",
                "--anki-existing-notes",
                "update",
            ]
        )
        self.assertEqual(status, 1)
        self.assertIn("Anki sync incomplete", stderr)
        for detail in (str(output), str(source), str(self.term.source_path), "101"):
            self.assertIn(detail, stdout)
        self.assertIn("term\tupdated", output.read_text(encoding="utf-8"))
        self.assert_no_writes()

    def test_extra_field_stays_protected_across_noop_tags_and_real_updates(self):
        sync.sync_cards_to_anki(self.options, [self.term])
        original = self.store.load()
        self.anki.notes[101]["fields"]["Extra"] = {"value": "manual"}
        self.anki.calls.clear()
        preview = sync.build_anki_preflight_result(self.options, [self.term])
        result = sync.sync_cards_to_anki(self.options, [self.term], preview)
        self.assertEqual(preview.summary.unchanged_count, 1)
        self.assertEqual(result.unchanged_count, 1)
        self.assertEqual(result.updated_count, 0)
        self.assert_no_writes()
        self.assertEqual(self.store.load(), original)
        tags = replace(self.term, tags=["new"])
        preview = sync.build_anki_preflight_result(self.options, [tags])
        self.assertEqual(preview.summary.tag_only_count, 1)
        result = sync.sync_cards_to_anki(self.options, [tags], preview)
        self.assertEqual(result.tag_only_fronts, ("term",))
        self.assertEqual(result.updated_count, 0)
        self.assertIn("new", self.anki.notes[101]["tags"])
        self.assertEqual(
            [
                request["action"]
                for action, params in self.anki.calls
                if action == "multi"
                for request in params["actions"]
            ],
            ["addTags"],
        )
        self.assertEqual(self.store.load(), original)
        result = sync.sync_cards_to_anki(self.options, [replace(tags, back="updated")])
        self.assertEqual(result.updated_count, 1)
        self.assertEqual(self.anki.notes[101]["fields"]["Back"]["value"], "updated")
        self.assertEqual(self.store.load().records[0].fingerprint, original.records[0].fingerprint)
        self.term.source_path.unlink()
        review = review_missing_notes(self.options, store=self.store, invoke=self.anki)
        self.assertIn("Changed in Anki", review.entries[0].reason)
        self.assertFalse(review.entries[0].eligible)

    def test_unrelated_edit_during_write_is_never_adopted(self):
        sync.sync_cards_to_anki(self.options, [self.term])
        original = self.store.load().records[0]

        def invoke(url, action, params=None):
            response = self.anki(url, action, params)
            if action == "multi":
                self.anki.notes[101]["fields"]["Extra"] = {"value": "manual"}
            return response

        with patch.object(sync, "invoke_anki_connect", side_effect=invoke):
            result = sync.sync_cards_to_anki(self.options, [replace(self.term, back="new")])
        self.assertTrue(result.tracking_warnings)
        self.assertEqual(self.store.load().records[0].fingerprint, original.fingerprint)

    def test_card_reporting_a_different_owner_cannot_authorize_an_update(self):
        self.anki.add(1, back="old")
        for owner in (99, True, None):

            def invoke(url, action, params=None, owner=owner):
                result = self.anki(url, action, params)
                if action == "cardsInfo":
                    result[0]["note"] = owner
                return result

            with (
                self.subTest(owner=owner),
                patch.object(sync, "invoke_anki_connect", side_effect=invoke),
            ):
                with self.assertRaisesRegex(AnkiConnectError, "cardsInfo"):
                    sync.sync_cards_to_anki(self.options, [self.term])
                self.assert_no_writes()

    def test_new_note_with_unexpected_content_is_not_adopted_for_deletion(self):
        blank = self.card("blank")

        def invoke(url, action, params=None):
            result = self.anki(url, action, params)
            if action == "addNotes":
                for note_id, value in zip(result, ("manual", ""), strict=True):
                    self.anki.notes[note_id]["fields"]["Extra"] = {"value": value}
            return result

        with patch.object(sync, "invoke_anki_connect", side_effect=invoke):
            result = sync.sync_cards_to_anki(self.options, [self.term, blank])
        self.assertEqual(result.added_count, 2)
        self.assertIn("101", " ".join(result.tracking_warnings))
        self.term.source_path.unlink()
        review = review_missing_notes(self.options, store=self.store, invoke=self.anki)
        self.assertEqual([entry.record.note_id for entry in review.entries], [102])
        self.assertFalse(any(entry.eligible for entry in review.entries))

    def test_configured_front_match_wins_over_first_field_add_eligibility(self):
        self.anki.add(1, back="old")

        def invoke(url, action, params=None):
            if action == "modelFieldNames":
                return ["Back", "Front"]
            if action == "canAddNotes":
                return [True]
            return self.anki(url, action, params)

        with patch.object(sync, "invoke_anki_connect", side_effect=invoke):
            preview = sync.build_anki_preflight_result(self.options, [self.term])
            self.assertEqual(preview.summary.update_count, 1)
            result = sync.sync_cards_to_anki(self.options, [self.term], preview)
        self.assertEqual(result.updated_count, 1)
        self.assertEqual(result.added_count, 0)
        self.assertEqual(list(self.anki.notes), [1])

    def test_identity_switch_during_target_reads_stops_preview_and_sync(self):
        self.anki.add(1, back="before")
        cached = sync.build_anki_preflight_result(self.options, [self.term])

        def switch(url, action, params=None):
            response = self.anki(url, action, params)
            if action == "canAddNotes":
                self.anki.profile = "Other"
            return response

        self.invoke.side_effect = switch
        for operation in (
            lambda: sync.build_anki_preflight_result(self.options, [self.term]),
            lambda: sync.sync_cards_to_anki(self.options, [self.term], cached),
            lambda: sync.sync_cards_to_anki(self.options, [self.term]),
        ):
            self.anki.profile = "User"
            with self.assertRaisesRegex(AnkiConnectError, "Preview cards again"):
                operation()
            self.assert_no_writes()

    def test_new_binding_conflict_invalidates_a_preview_before_any_writes(self):
        sync.sync_cards_to_anki(self.options, [self.term])
        cards = [replace(self.term, back="updated"), self.card("new")]
        preview = sync.build_anki_preflight_result(self.options, cards)
        original = self.store.load()
        moved = replace(original.records[0], source="different.md")
        with self.store.operation():
            self.store.save([moved], expected_revision=original.revision)
        self.anki.calls.clear()
        with self.assertRaisesRegex(AnkiConnectError, "Preview cards again"):
            sync.sync_cards_to_anki(self.options, cards, preview)
        self.assert_no_writes()
        fresh = sync.build_anki_preflight_result(self.options, cards)
        text = build_anki_preflight_text(fresh.summary)
        self.assertIn("101", text)
        self.assertIn("different.md", text)
        self.assertIn(str(self.term.source_path), text)
        self.assertEqual(self.store.load().records, (moved,))

    def test_corrupt_record_cannot_bypass_update_ownership_check(self):
        self.anki.add(1, back="before")
        self.store.path.write_text("broken")
        with self.assertRaisesRegex(ExportError, "source binding"):
            sync.sync_cards_to_anki(self.options, [self.term])
        self.assert_no_writes()
        self.assertEqual(self.store.path.read_text(), "broken")

    def test_declined_adds_and_non_field_changes_have_distinct_outcomes(self):
        self.anki.add(1, "unchanged")
        self.anki.add(2, "tags")
        self.anki.add(3, "elsewhere")
        self.anki.decks.update({30: "Other", 31: "Other"})
        cards = [
            self.card("unchanged"),
            replace(self.card("tags"), tags=["new"]),
            self.card("empty", ""),
            self.card("elsewhere"),
        ]

        def invoke(url, action, params=None):
            if action == "modelFieldNames":
                return ["Back", "Front"]
            if action == "canAddNotes":
                return [True, True, False, False]
            return self.anki(url, action, params)

        self.invoke.side_effect = invoke
        preview = sync.build_anki_preflight_result(self.options, cards)
        self.assertEqual(preview.summary.rejected_count, 2)
        preflight_text = build_anki_preflight_text(preview.summary)
        self.assertIn("1 unchanged", preflight_text)
        self.assertIn("1 tags only", preflight_text)
        self.assertIn("2 rejected", preflight_text)
        result = sync.sync_cards_to_anki(self.options, cards, preview)
        self.assertEqual(result.rejected_fronts, ("empty", "elsewhere"))
        self.assertEqual(result.unchanged_fronts, ("unchanged",))
        self.assertEqual(result.tag_only_fronts, ("tags",))
        self.assertEqual(result.updated_count, 0)
        delivery = DeliveryResult(sync_result=result)
        summary = delivery_complete_message(self.options, delivery, 0)
        self.assertIn("tags only", summary)
        self.assertIn("unchanged", summary)
        self.assertIn("declined to add 2", summary)
        report = build_delivery_report(self.options, ScanResult(cards, cards, 4, {}), delivery)
        self.assertIn("declined to add these notes:\n- empty\n- elsewhere", report)
        self.assertNotIn("Existing Anki notes skipped", report)
        self.assertIn("Unchanged Anki notes:\n- unchanged", report)
        self.assertIn("only tags added:\n- tags", report)
        self.assertEqual(self.anki.notes[3]["fields"]["Back"]["value"], "meaning")

    def test_alias_of_same_vault_does_not_create_a_permanent_binding_conflict(self):
        sync.sync_cards_to_anki(self.options, [self.term])
        alias = self.root / "alias"
        alias.symlink_to(self.root, target_is_directory=True)
        card = replace(self.term, source_path=alias / "term.md", back="updated")
        result = sync.sync_cards_to_anki(replace(self.options, vault_path=alias), [card])
        self.assertEqual(result.updated_count, 1)
        self.assertFalse(self.store.load().records[0].conflict)

    def test_cache_with_changed_target_snapshot_never_authorizes_a_write(self):
        self.anki.add(1, back="original")
        cached = sync.build_anki_preflight_result(self.options, [self.term])
        match = cached.existing_notes_by_front["term"][0]
        with self.assertRaises(TypeError):
            match.fields["Back"] = "tampered"
        with self.assertRaises(TypeError):
            cached.existing_notes_by_front["term"] = ()
        forged = replace(match, fields={**match.fields, "Back": "tampered"})
        cached = replace(cached, existing_notes_by_front={"term": (forged,)})
        with self.assertRaisesRegex(AnkiConnectError, "Preview cards again"):
            sync.sync_cards_to_anki(self.options, [self.term], cached)
        self.assert_no_writes()

    def test_invalid_or_repeated_add_ids_never_become_tracking_receipts(self):
        for ids in ([0, 2], [-1, 2], [1, 1]):
            with self.subTest(ids=ids):

                def invoke(url, action, params=None, ids=ids):
                    if action == "addNotes":
                        return ids
                    return self.anki(url, action, params)

                self.invoke.side_effect = invoke
                with self.assertRaisesRegex(AnkiConnectError, "addNotes"):
                    sync.sync_cards_to_anki(self.options, [self.term, self.card("second")])
                self.assertFalse(self.store.path.exists())
                self.assertNotIn("notesInfo", [action for action, _ in self.anki.calls])

    def test_duplicate_single_fallback_id_does_not_reassign_the_first_receipt(self):
        self.anki.batch_mode = "partial"

        def invoke(url, action, params=None):
            if action == "addNote":
                return 101
            return self.anki(url, action, params)

        self.invoke.side_effect = invoke
        with self.assertRaisesRegex(AnkiConnectError, "already used note ID 101"):
            sync.sync_cards_to_anki(self.options, [self.term, self.card("second")])
        (record,) = self.store.load().records
        self.assertEqual(record.source, "term.md")
        self.assertFalse(record.conflict)

    def test_recorded_anki_eligibility_is_independent_of_configured_front(self):
        # Recorded via AnkiConnect's legacy dispatcher on a temporary Anki 26.9.3 collection.
        # ReverseFields has Back first, "term" in Default and "outside" in Other.
        # The empty Back and the duplicate in Other were declined by canAddNotes.
        fields = ["Back", "Front"]
        eligibility = [True, False, False, True]
        inputs = [("term", "changed"), ("empty", ""), ("outside", "elsewhere"), ("fresh", "new")]
        cards = [self.card(front, back) for front, back in inputs]
        self.anki.add(1, "term", "old", "ReverseFields")
        self.anki.add(2, "outside", "elsewhere", "ReverseFields")
        self.anki.decks.update({20: "Other", 21: "Other"})

        def recorded(url, action, params=None):
            if action == "modelNames":
                return ["ReverseFields"]
            if action == "modelFieldNames":
                return fields
            if action == "findNotes":
                self.assertEqual(params["query"], 'deck:"Default" note:"ReverseFields"')
                return [1]
            if action == "canAddNotes":
                self.assertEqual(
                    [(n["fields"]["Front"], n["fields"]["Back"]) for n in params["notes"]], inputs
                )
                return eligibility
            return self.anki(url, action, params)

        self.invoke.side_effect = recorded
        for policy in ("skip", "update"):
            with self.subTest(policy=policy):
                options = replace(
                    self.options, anki_note_type="ReverseFields", anki_existing_notes=policy
                )
                preview = sync.build_anki_preflight_result(options, cards)
                self.assertEqual(
                    [item.action for item in preview.decisions],
                    [policy, "rejected", "rejected", "add"],
                )
                self.assertEqual(preview.summary.skip_count, int(policy == "skip"))
                self.assertEqual(preview.summary.rejected_count, 2)
                result = sync.sync_cards_to_anki(options, cards, preview)
                self.assertEqual(result.skipped_count, preview.summary.skip_count)
                self.assertEqual(result.rejected_count, 2)
                self.assertEqual(result.skipped_fronts, ("term",) if policy == "skip" else ())
                self.assertEqual(result.rejected_fronts, ("empty", "outside"))
                self.assertEqual(result.updated_count, int(policy == "update"))
                self.assertEqual(result.added_count, 1)
                self.assertEqual(self.anki.notes[2]["fields"]["Back"]["value"], "elsewhere")
                self.anki.notes.pop(self.anki.next_id)

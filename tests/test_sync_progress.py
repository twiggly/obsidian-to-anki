from dataclasses import replace

from obsidian_to_anki.anki import sync
from obsidian_to_anki.anki.connect_client import AnkiConnectError
from obsidian_to_anki.sync_record import content_fingerprint
from tests.test_anki_tracking import SyncTestCase


class SyncProgressTests(SyncTestCase):
    def seed(self, count):
        cards = [self.card(f"word{i}", "old") for i in range(count)]
        sync.sync_cards_to_anki(self.options, cards)
        self.seeded_ids = set(self.anki.notes)
        self.assertEqual(len(self.seeded_ids), count)
        self.anki.calls.clear()
        return [replace(card, back="new") for card in cards]

    def intercept(self, handler):
        self.sizes = []

        def invoke(url, action, params=None):
            if action == "multi":
                self.sizes.append(len(params["actions"]))
                return handler(len(self.sizes), params["actions"])
            return self.anki(url, action, params)

        self.invoke.side_effect = invoke

    def apply(self, actions):
        return self.anki(self.options.anki_connect_url, "multi", {"actions": actions})

    def assert_tracked(self, changed):
        records = self.store.load().records
        self.assertEqual({record.note_id for record in records}, self.seeded_ids)
        for record in records:
            back = "new" if record.note_id in changed else "old"
            self.assertEqual(
                record.fingerprint,
                content_fingerprint("Basic", {"Front": record.front, "Back": back}),
                record.front,
            )
            self.assertFalse(record.conflict)
        self.assertFalse(self.store.lock_path.exists())

    def test_failed_second_batch_keeps_first_250_and_stops_additions(self):
        cards = self.seed(251)

        def handle(batch, actions):
            if batch == 2:
                raise AnkiConnectError("failed batch 2")
            return self.apply(actions)

        self.intercept(handle)
        with self.assertRaisesRegex(AnkiConnectError, "failed batch 2") as error:
            sync.sync_cards_to_anki(self.options, [*cards, self.card("fresh")])
        self.assertEqual(self.sizes, [250, 1])
        self.assert_tracked(set(range(101, 351)))
        exc = error.exception
        self.assertEqual(len(exc.completed), 250)
        self.assertEqual([x.note_id for x in exc.failed], [351])
        self.assertEqual([x.front for x in exc.not_attempted], ["fresh"])
        self.assertIn("Completed 250", str(exc))
        self.assertIn("Failed 1", str(exc))
        self.assertNotIn("addNotes", [a for a, _ in self.anki.calls])

    def test_action_250_rejection_stops_before_251_and_preserves_successes(self):
        cards = self.seed(251)

        def handle(batch, actions):
            return self.apply(actions[:-1]) + [{"error": "rejected"}]

        self.intercept(handle)
        with self.assertRaises(AnkiConnectError) as error:
            sync.sync_cards_to_anki(self.options, cards)
        self.assertEqual(self.sizes, [250])
        self.assert_tracked(set(range(101, 350)))
        self.assertEqual([x.note_id for x in error.exception.failed], [350])
        self.assertEqual([x.note_id for x in error.exception.not_attempted], [351])

    def test_split_note_retains_field_receipt_when_251st_tag_action_fails(self):
        cards = self.seed(250)
        cards[-1] = replace(cards[-1], tags=["added"])

        def handle(batch, actions):
            if batch == 2:
                self.assertEqual(actions[0]["action"], "addTags")
                return [{"error": "tag failure"}]
            return self.apply(actions)

        self.intercept(handle)
        with self.assertRaises(AnkiConnectError) as error:
            sync.sync_cards_to_anki(self.options, cards)
        self.assertEqual(self.sizes, [250, 1])
        self.assert_tracked(set(range(101, 351)))
        self.assertEqual(len(error.exception.completed), 250)
        (failed,) = error.exception.failed
        self.assertEqual((failed.note_id, failed.action), (350, "addTags"))

    def test_timeout_after_server_applied_write_is_reconciled_without_replay(self):
        cards = self.seed(2)
        cards[0] = replace(cards[0], tags=["added"])

        def handle(batch, actions):
            self.apply(actions[:2])
            raise AnkiConnectError("timeout", uncertain=True)

        self.intercept(handle)
        with self.assertRaisesRegex(AnkiConnectError, "timeout") as error:
            sync.sync_cards_to_anki(self.options, cards)
        self.assertEqual(self.sizes, [3])
        self.assert_tracked({101})
        self.assertEqual(
            [x.action for x in error.exception.completed], ["updateNoteFields", "addTags"]
        )
        self.assertEqual([x.note_id for x in error.exception.failed], [102])
        self.assertEqual(error.exception.unresolved, ())
        self.assertFalse(error.exception.uncertain)
        self.assertNotIn("outcome is uncertain", str(error.exception))

    def test_timeout_with_drift_and_deleted_note_is_unresolved(self):
        cards = self.seed(3)

        def handle(batch, actions):
            self.apply(actions)
            self.anki.notes[102]["fields"]["Back"]["value"] = "different"
            del self.anki.notes[103]
            raise TimeoutError("no response")

        self.intercept(handle)
        with self.assertRaisesRegex(AnkiConnectError, "Unresolved 2") as error:
            sync.sync_cards_to_anki(self.options, cards)
        self.assertEqual(self.sizes, [3])
        self.assertEqual([x.note_id for x in error.exception.unresolved], [102, 103])
        self.assertTrue(error.exception.uncertain)
        self.assert_tracked({101})

    def test_recovery_never_credits_a_different_collection_or_unreadable_state(self):
        for change in ("profile", "read"):
            with self.subTest(change=change):
                self.anki.profile = "User"
                self.anki.add(1, back="old")

                def invoke(url, action, params=None, change=change):
                    if action == "multi":
                        self.apply(params["actions"])
                        if change == "profile":
                            self.anki.profile = "Other"
                        raise AnkiConnectError("write response missing")
                    if action == "notesInfo" and any(a == "multi" for a, _ in self.anki.calls):
                        raise AnkiConnectError("read failed")
                    return self.anki(url, action, params)

                self.anki.calls.clear()
                self.invoke.side_effect = invoke
                with self.assertRaisesRegex(AnkiConnectError, "write response missing") as error:
                    sync.sync_cards_to_anki(self.options, [self.card()])
                self.assertEqual([x.note_id for x in error.exception.unresolved], [1])
                self.assertFalse(self.store.path.exists())
                self.assertEqual([a for a, _ in self.anki.calls].count("multi"), 1)

    def test_unknown_add_after_confirmed_update_is_not_retried_or_guessed(self):
        changed = self.seed(1)
        self.anki.batch_mode = "uncertain"
        with self.assertRaisesRegex(AnkiConnectError, "timeout") as error:
            sync.sync_cards_to_anki(self.options, [*changed, self.card("new")])
        self.assertEqual([x.note_id for x in error.exception.completed], [101])
        self.assertEqual([x.front for x in error.exception.unresolved], ["new"])
        self.assertTrue(error.exception.uncertain)
        self.assertEqual([name for name, _ in self.anki.calls].count("addNotes"), 1)
        self.assertNotIn("addNote", [name for name, _ in self.anki.calls])
        self.assertEqual(len(self.store.load().records), 1)
        self.assert_tracked({101})

    def test_confirmed_ids_on_either_side_of_a_failed_single_add_are_reported(self):
        self.anki.batch_mode = "partial"
        self.anki.single_error = AnkiConnectError("rejected", raw_error="invalid note")
        with self.assertRaisesRegex(AnkiConnectError, "rejected") as error:
            sync.sync_cards_to_anki(self.options, [self.card(n) for n in ("one", "two", "three")])
        self.assertEqual([x.front for x in error.exception.completed], ["one", "three"])
        self.assertEqual([x.front for x in error.exception.failed], ["two"])
        self.assertFalse(error.exception.unresolved)
        self.assertFalse(error.exception.uncertain)

    def test_declined_batch_items_are_failed_even_when_fallback_stops_early(self):
        def invoke(url, action, params=None):
            if action == "addNotes":
                return [None, None, None]
            if action == "addNote":
                raise AnkiConnectError("rejected", raw_error="invalid note")
            return self.anki(url, action, params)

        self.invoke.side_effect = invoke
        with self.assertRaisesRegex(AnkiConnectError, "rejected") as error:
            sync.sync_cards_to_anki(self.options, [self.card(n) for n in ("one", "two", "three")])
        self.assertEqual([item.front for item in error.exception.failed], ["one", "two", "three"])
        self.assertFalse(error.exception.not_attempted)

    def test_valid_sibling_receipt_survives_failed_readback_of_uncertain_action(self):
        cards = self.seed(2)
        recovery = False

        def invoke(url, action, params=None):
            nonlocal recovery
            if action == "multi":
                self.apply(params["actions"][:1])
                recovery = True
                return [None, {"error": "action failure"}]
            if action == "notesInfo" and recovery:
                recovery = False
                raise AnkiConnectError("read unavailable")
            return self.anki(url, action, params)

        self.invoke.side_effect = invoke
        with self.assertRaises(AnkiConnectError) as error:
            sync.sync_cards_to_anki(self.options, cards)
        self.assertEqual([x.note_id for x in error.exception.completed], [101])
        self.assertEqual([x.note_id for x in error.exception.unresolved], [102])
        self.assert_tracked({101})

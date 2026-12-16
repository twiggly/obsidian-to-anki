import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from obsidian_to_anki.anki.connect_client import AnkiConnectError
from obsidian_to_anki.delivery import deliver_cards
from obsidian_to_anki.models import AnkiSyncResult, ExportOptions, NoteCard, PartialDeliveryError


class DeliveryTests(unittest.TestCase):
    def test_failed_export_never_starts_sync(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        options = ExportOptions(root, root / "out.tsv", sync_to_anki=True)
        cards = [NoteCard("word", "meaning", [], root / "word.md")]
        sync = mock.Mock()
        with self.assertRaisesRegex(OSError, "disk full"):
            deliver_cards(
                options, cards, export_fn=mock.Mock(side_effect=OSError("disk full")), sync_fn=sync
            )
        sync.assert_not_called()
        self.assertFalse(options.output_path.exists())

    def test_failed_sync_retains_tsv_result_and_exact_cause(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        options = ExportOptions(root, root / "out.tsv", sync_to_anki=True)
        cards = [NoteCard("word", "meaning", [], root / "word.md")]
        for error in (
            AnkiConnectError("offline"),
            AnkiConnectError("write outcome uncertain"),
            OSError("connection lost"),
        ):
            with self.subTest(error=error):
                sync = mock.Mock(side_effect=error)
                with self.assertRaises(PartialDeliveryError) as raised:
                    deliver_cards(options, cards, sync_fn=sync)
                self.assertIs(raised.exception.__cause__, error)
                self.assertIs(raised.exception.sync_error, error)
                result = raised.exception.partial_result
                self.assertEqual(result.export_count, 1)
                self.assertEqual(result.output_path, options.output_path)
                self.assertIsNone(result.sync_result)
                self.assertGreaterEqual(result.total_seconds, result.export_seconds)
                self.assertIn(str(error), str(raised.exception))
                self.assertIn("word\tmeaning", result.output_path.read_text(encoding="utf-8-sig"))
                sync.assert_called_once()

    def test_deliver_cards_runs_export_and_sync_when_both_are_enabled(self) -> None:
        options = ExportOptions(
            vault_path=Path("/tmp/vault"),
            output_path=Path("/tmp/out.tsv"),
            sync_to_anki=True,
            anki_deck="Lexicon",
            anki_note_type="Basic",
        )
        cards = [
            NoteCard(
                front="confab",
                back="Body",
                tags=["definition"],
                source_path=Path("/tmp/confab.md"),
            )
        ]
        calls: list[str] = []

        result = deliver_cards(
            options,
            cards,
            export_fn=lambda received_options, received_cards: calls.append("export") or 1,
            sync_fn=lambda received_options, received_cards, anki_preflight_result=None: (
                calls.append("sync")
                or AnkiSyncResult(
                    added_count=1,
                    skipped_count=0,
                    deck_name="Lexicon",
                    note_type="Basic",
                )
            ),
        )

        self.assertEqual(calls, ["export", "sync"])
        self.assertEqual(result.export_count, 1)
        self.assertIsNotNone(result.sync_result)
        self.assertGreaterEqual(result.export_seconds, 0.0)
        self.assertGreaterEqual(result.sync_seconds, 0.0)
        self.assertGreaterEqual(result.total_seconds, 0.0)

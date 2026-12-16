import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from obsidian_to_anki.anki.note_types import OBSIDIAN_DEFINITIONS_NOTE_TYPE_NAME
from obsidian_to_anki.delivery import deliver_cards
from obsidian_to_anki.models import (
    AnkiSyncResult,
    AnkiSyncTiming,
    DeliveryResult,
    ExportOptions,
    NoteCard,
    ScanResult,
)
from obsidian_to_anki.reporting import (
    attach_delivery_report,
    build_delivery_report,
    delivery_complete_message,
    timing_breakdown_lines,
)
from tests.test_anki_tracking import SyncTestCase


def build_scan_result(vault_path: Path) -> ScanResult:
    card = NoteCard(
        front="Term",
        back="Body",
        tags=["definition"],
        source_path=vault_path / "A" / "Term.md",
    )
    return ScanResult(
        cards=[card],
        preview_cards=[card],
        total_matches=1,
        duplicate_fronts={"Term": (vault_path / "A" / "Term.md", vault_path / "B" / "Term.md")},
        duplicate_resolutions={"Term": ("Term (A)", "Term (B)")},
    )


class ReportingTests(unittest.TestCase):
    def test_wall_time_includes_tracking_and_labels_delivery_separately_from_scan(self):
        root = Path("/vault")
        scan = replace(build_scan_result(root), scan_seconds=1.25)
        timing = AnkiSyncTiming(
            validation_seconds=0.10,
            existing_lookup_seconds=0.20,
            can_add_seconds=0.15,
            preflight_seconds=0.50,
            write_seconds=0.25,
            tracking_seconds=1.50,
            total_seconds=0.75,
        )
        synced = AnkiSyncResult(1, 0, "Default", "Basic", timing=timing)
        with mock.patch(
            "obsidian_to_anki.delivery.perf_counter", side_effect=[10, 10, 12.25, 12.25]
        ):
            result = deliver_cards(
                ExportOptions(root, sync_to_anki=True),
                scan.cards,
                sync_fn=mock.Mock(return_value=synced),
            )
        self.assertEqual(result.sync_seconds, 2.25)
        self.assertEqual(
            timing_breakdown_lines(scan, result),
            [
                "Timing: scan 1.25s, sync 2.25s, delivery total 2.25s",
                "Anki sync: preflight 0.50s, writes 0.25s, tracking 1.50s",
                "Preflight: validate 0.10s, lookup 0.20s, check duplicates 0.15s",
            ],
        )

    def test_preview_preflight_is_separate_from_scan_and_delivery(self):
        scan = ScanResult([], [], 0, {}, scan_seconds=0.20, preview_preflight_seconds=0.75)
        self.assertEqual(
            timing_breakdown_lines(scan), ["Timing: scan 0.20s, preview preflight 0.75s"]
        )
        self.assertEqual(
            timing_breakdown_lines(scan, DeliveryResult(total_seconds=0.25)),
            ["Timing: scan 0.20s, preview preflight 0.75s, delivery total 0.25s"],
        )

    def test_tracking_warnings_reach_summary_and_details_without_losing_sync_counts(self):
        options = ExportOptions(Path("/vault"))
        result = DeliveryResult(
            sync_result=AnkiSyncResult(
                2, 0, "Default", "Basic", tracking_warnings=("Local tracking is incomplete.",)
            )
        )
        summary = delivery_complete_message(options, result, 0)
        report = build_delivery_report(options, ScanResult([], [], 0, {}), result)
        self.assertIn("Added 2 notes", summary)
        self.assertIn("Warning: Local tracking is incomplete.", summary)
        self.assertIn("Local sync tracking warnings:", report)
        self.assertIn("Local tracking is incomplete.", report)

    def test_summary_limits_warnings_but_the_report_keeps_every_detail(self):
        options = ExportOptions(Path("/vault"), sync_to_anki=True)
        warnings = tuple(f"Conflict for note {i}." for i in range(100))
        result = DeliveryResult(
            sync_result=AnkiSyncResult(0, 100, "Default", "Basic", tracking_warnings=warnings)
        )
        message = delivery_complete_message(options, result, 0)
        self.assertIn("all 100 tracking warnings", message)
        self.assertNotIn(warnings[-1], message)
        report = build_delivery_report(options, ScanResult([], [], 0, {}), result)
        for warning in warnings:
            self.assertIn(warning, report)

    def test_build_delivery_report_includes_duplicates_and_sync_changes(self) -> None:
        scan_result = build_scan_result(Path("/tmp/vault"))
        delivery_result = DeliveryResult(
            sync_result=AnkiSyncResult(
                added_count=1,
                skipped_count=1,
                updated_count=1,
                deck_name="Lexicon",
                note_type="Basic",
                skipped_fronts=("Term",),
                updated_fronts=("Word",),
            )
        )

        report = build_delivery_report(
            ExportOptions(vault_path=Path("/tmp/vault"), output_path=Path("/tmp/out.tsv")),
            scan_result,
            delivery_result,
        )

        self.assertIsNotNone(report)
        self.assertIn("Duplicate fronts detected:", report or "")
        self.assertIn("resolved as: Term (A), Term (B)", report or "")
        self.assertIn("Existing Anki notes skipped:", report or "")
        self.assertIn("Existing Anki notes updated:", report or "")

    def test_attach_delivery_report_attaches_report_text(self) -> None:
        vault_path = Path("/tmp/vault")
        scan_result = build_scan_result(vault_path)
        options = ExportOptions(vault_path=vault_path, output_path=Path("/tmp/out.tsv"))

        delivery_result = attach_delivery_report(options, scan_result, DeliveryResult())

        self.assertIsNotNone(delivery_result.report_text)
        self.assertIn("Duplicate fronts detected:", delivery_result.report_text or "")


class TwoCardModelReportingTests(SyncTestCase):
    def test_full_call_accounts_for_setup_and_finalization(self):
        from unittest.mock import patch

        with (
            patch("obsidian_to_anki.anki.sync.perf_counter", side_effect=[0, 2, 12, 16]),
            patch("obsidian_to_anki.anki.sync_engine.perf_counter", side_effect=range(2, 12)),
            patch("obsidian_to_anki.delivery.perf_counter", side_effect=[0, 0, 16, 16]),
        ):
            result = deliver_cards(self.options, [self.card()])
        timing = result.sync_result.timing
        self.assertEqual(result.sync_seconds, 16)
        self.assertEqual(timing.tracking_seconds, 6)
        self.assertEqual(timing.preflight_seconds, 7)
        self.assertEqual(timing.write_seconds, 1)

    def test_one_note_generating_two_cards_and_an_unchanged_repeat(self):
        model = OBSIDIAN_DEFINITIONS_NOTE_TYPE_NAME
        self.anki.model_names = [model]
        options = replace(self.options, anki_note_type=model, output_path=self.root / "notes.tsv")
        cards = [self.card()]
        added = deliver_cards(options, cards)
        (note,) = self.anki.notes.values()
        self.assertEqual(len(note["cards"]), 2)
        summary = delivery_complete_message(options, added, 0)
        self.assertIn("Exported 1 TSV row", summary)
        self.assertIn("Added 1 note to Anki deck", summary)
        self.assertNotIn("cards", summary)
        self.anki.calls.clear()
        repeated = deliver_cards(options, cards)
        self.assertEqual(repeated.sync_result.unchanged_count, 1)
        self.assertEqual(repeated.sync_result.timing.write_seconds, 0)
        self.assertIn("Left 1 note unchanged", delivery_complete_message(options, repeated, 0))
        self.assertFalse({"addNotes", "multi"} & {action for action, _ in self.anki.calls})

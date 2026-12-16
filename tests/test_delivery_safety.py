import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from obsidian_to_anki.anki import sync
from obsidian_to_anki.delivery import deliver_cards
from obsidian_to_anki.exporting import run_export
from obsidian_to_anki.gui.logic import FormValidationError, build_export_options_from_values
from obsidian_to_anki.missing_notes import review_existing_notes
from obsidian_to_anki.models import ExportError, ExportOptions, NoteCard
from tests.test_cli import run_cli


class DeliverySafetyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.vault = self.root / "vault"
        self.vault.mkdir()
        self.source = self.vault / "Term.md"
        self.source.write_text("meaning\n#definition")
        self.cards = [NoteCard("Term", "meaning", ["definition"], self.source)]
        self.options = ExportOptions(self.vault, self.root / "out.tsv", sync_to_anki=True)
        self.record = self.root / "tracking.json"
        self.settings = self.root / "settings.json"
        self.enterContext(
            mock.patch("obsidian_to_anki.sync_record.DEFAULT_SYNC_RECORD_PATH", self.record)
        )
        self.enterContext(
            mock.patch("obsidian_to_anki.gui.settings.DEFAULT_GUI_SETTINGS_PATH", self.settings)
        )

    def test_protected_destinations_prevent_both_deliveries(self):
        filtered = self.vault / "Other.MD"
        lock = self.root / "tracking.json.lock"
        for path in (filtered, self.record, self.settings, lock):
            path.write_text("keep")
        alias = self.root / "alias.tsv"
        alias.symlink_to(filtered)
        hardlink = self.root / "hardlink.tsv"
        hardlink.hardlink_to(self.source)
        for path in (self.source, filtered, alias, hardlink, self.record, self.settings, lock):
            with self.subTest(path=path):
                before = path.read_bytes()
                options = replace(self.options, output_path=path)
                export, send = mock.Mock(), mock.Mock()
                with self.assertRaises(ExportError):
                    deliver_cards(options, self.cards, export_fn=export, sync_fn=send)
                export.assert_not_called()
                send.assert_not_called()
                with self.assertRaises(ExportError):
                    run_export(options, self.cards)
                self.assertEqual(path.read_bytes(), before)

    def test_first_export_cannot_turn_reserved_files_into_directories(self):
        for reserved in (self.settings, self.record, self.root / "tracking.json.lock"):
            with self.subTest(reserved=reserved):
                output = reserved / "nested" / "notes.tsv"
                send = mock.Mock()
                with self.assertRaisesRegex(ExportError, "application data"):
                    deliver_cards(
                        replace(self.options, output_path=output), self.cards, sync_fn=send
                    )
                self.assertFalse(reserved.exists())
                send.assert_not_called()

    def test_cli_output_link_to_unmatched_note_preserves_bytes(self):
        other = self.vault / "unmatched.md"
        other.write_text("unrelated")
        link = self.root / "out.tsv"
        link.symlink_to(other)
        with mock.patch.object(sync, "invoke_anki_connect") as invoke:
            status, _, message = run_cli(
                ["--vault", str(self.vault), "--output", str(link), "--anki"]
            )
        self.assertEqual(status, 1)
        self.assertIn("TSV", message)
        self.assertEqual(other.read_text(), "unrelated")
        invoke.assert_not_called()

    def test_different_spelling_of_the_vault_cannot_replace_an_unmatched_note(self):
        alias = self.root / "VAULT"
        if not alias.exists():
            self.skipTest("Requires a case-insensitive filesystem")
        other = self.vault / "Study" / "Other.md"
        other.parent.mkdir()
        other.write_text("keep this unmatched note")
        destination = alias / "Study" / "Other.md"
        self.assertTrue(destination.samefile(other))
        options = replace(self.options, output_path=destination)
        send = mock.Mock()
        with self.assertRaises(ExportError):
            deliver_cards(options, self.cards, sync_fn=send)
        self.assertEqual(other.read_text(), "keep this unmatched note")
        send.assert_not_called()

    def test_unmatched_markdown_link_is_protected_before_resolving_its_target(self):
        outside = self.root / "outside.txt"
        outside.write_text("unmatched note")
        link = self.vault / "Unmatched.md"
        link.symlink_to(outside)
        with self.subTest("CLI"), mock.patch.object(sync, "invoke_anki_connect") as invoke:
            status, _, message = run_cli(
                ["--vault", str(self.vault), "--output", str(link), "--anki"]
            )
            self.assertEqual(status, 1)
            self.assertIn("TSV", message)
            invoke.assert_not_called()
        with self.subTest("GUI"), self.assertRaisesRegex(FormValidationError, "TSV"):
            build_export_options_from_values(
                vault=str(self.vault),
                output=str(link),
                tag="definition",
                html_output=False,
                skip_empty=True,
                italicize_quoted_text=False,
                raw_folder_filters=(),
                duplicate_handling="error",
                sync_to_anki=False,
                anki_connect_url="",
                anki_deck="",
                anki_note_type="",
                anki_front_field="",
                anki_back_field="",
            )
        with self.subTest("export"), self.assertRaisesRegex(ExportError, "TSV"):
            run_export(replace(self.options, output_path=link), self.cards)
        self.assertEqual(outside.read_text(), "unmatched note")
        self.assertTrue(link.is_symlink())

    def test_existing_tsv_can_still_be_replaced(self):
        path = self.vault / "existing.tsv"
        path.write_text("old")
        self.assertEqual(run_export(replace(self.options, output_path=path), self.cards), 1)
        self.assertEqual(path.read_text(encoding="utf-8-sig"), "Term\tmeaning\tdefinition\n")

    def test_case_aliases_cannot_create_reserved_application_files(self):
        if not (self.root / "VAULT").exists():
            self.skipTest("Requires a case-insensitive filesystem")
        for name in ("TRACKING.JSON", "TRACKING.JSON.LOCK", "SETTINGS.JSON"):
            with self.subTest(name=name):
                destination = self.root / name
                self.assertFalse(destination.exists())
                with self.assertRaises(ExportError):
                    run_export(replace(self.options, output_path=destination), self.cards)
                self.assertFalse(destination.exists())

    def test_invalid_fields_prevent_payload_preflight_link_and_writes(self):
        for front, back in (("Front", "Front"), ("Back", " Back "), ("", "Back"), ("Front", " ")):
            options = replace(self.options, anki_front_field=front, anki_back_field=back)
            with (
                self.subTest(front=front, back=back),
                mock.patch.object(sync, "invoke_anki_connect") as invoke,
            ):
                for operation in (
                    sync.build_anki_notes,
                    sync.build_anki_preflight_result,
                    sync.sync_cards_to_anki,
                ):
                    with self.assertRaises(ExportError):
                        operation(options, self.cards)
                with self.assertRaises(ExportError):
                    review_existing_notes(options, invoke=invoke)
                invoke.assert_not_called()

    def test_cli_equal_fields_stop_before_export_or_anki(self):
        with mock.patch.object(sync, "invoke_anki_connect") as invoke:
            status, _, message = run_cli(
                [
                    "--vault",
                    str(self.vault),
                    "--anki",
                    "--anki-back-field",
                    "Front",
                    "--output",
                    str(self.options.output_path),
                ]
            )
        self.assertEqual(status, 1)
        self.assertIn("different", message)
        self.assertFalse(self.options.output_path.exists())
        invoke.assert_not_called()

    def test_one_field_model_fails_preflight_linking_and_sync(self):
        from tests.test_anki_tracking import SyncAnki

        fake = SyncAnki()

        def invoke(url, action, params=None):
            if action == "modelFieldNames":
                return ["Back"]
            return fake(url, action, params)

        with mock.patch.object(sync, "invoke_anki_connect", side_effect=invoke):
            for operation in (
                lambda: sync.build_anki_preflight_result(self.options, self.cards),
                lambda: sync.sync_cards_to_anki(self.options, self.cards),
                lambda: review_existing_notes(self.options, invoke=invoke),
            ):
                with (
                    self.subTest(operation=operation),
                    self.assertRaisesRegex(ExportError, "missing.*Front"),
                ):
                    operation()
        self.assertFalse(self.record.exists())
        self.assertFalse(
            {"addNote", "addNotes", "multi", "findNotes"}.intersection(
                action for action, _ in fake.calls
            )
        )

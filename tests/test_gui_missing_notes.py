import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest import mock

from obsidian_to_anki.gui import missing_notes as gui
from obsidian_to_anki.gui.app import ExporterApp
from obsidian_to_anki.gui.tasks import start_missing_note_task
from obsidian_to_anki.missing_notes import LinkReview, MissingNote, MissingReview, ReviewStatus
from obsidian_to_anki.models import ExportOptions
from obsidian_to_anki.sync_record import CollectionIdentity, SyncRecord
from tests.test_gui_controller import build_controller
from tests.test_missing_notes import FakeAnki


class Value:
    def __init__(self, value):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


class GuiMissingNoteTests(unittest.TestCase):
    def test_invalid_vault_at_startup_cannot_crash_preview_or_review(self):
        app = build_controller()
        app.sync_to_anki_var.set(True)
        app.vault_var.set("~unresolvable-user/vault")
        with (
            mock.patch.object(Path, "expanduser", side_effect=RuntimeError("No home")),
            mock.patch("obsidian_to_anki.gui.app.messagebox") as form_dialogs,
            mock.patch.object(gui, "messagebox") as review_dialogs,
            mock.patch.object(gui, "MissingNotesDialog") as create,
        ):
            self.assertIsNone(app.build_options_from_form())
            gui.open_missing_notes(app)
            form_dialogs.showerror.assert_called_once()
            review_dialogs.showerror.assert_called_once()
            create.assert_not_called()
        self.assertFalse(app.is_busy)

    def test_linking_and_export_share_validated_scan_options(self):
        with tempfile.TemporaryDirectory() as directory:
            vault = Path(directory).resolve()
            (vault / "Study").mkdir()
            app = build_controller()
            app.sync_to_anki_var.set(True)
            app.vault_var.set(f" {vault} ")
            app.get_selected_tags_from_listbox.return_value = [" #Definition ", "Other", "other"]
            app.get_folder_filters_from_listbox.return_value = ["Study/.", "Study"]
            app.duplicate_handling_var.set(" SUFFIX ")
            app.quoted_italic_var.set(True)
            app.anki_deck_var.set(" Default ")
            app.output_var.set(str(vault / "cards.tsv"))
            for html in (True, False):
                app.html_var.set(html)
                exported = app.build_options_from_form()
                linked = gui.review_options(app)
                self.assertEqual(linked, replace(exported, output_path=None))
                self.assertEqual(linked.include_folders, ("Study",))
                self.assertEqual(linked.duplicate_handling, "suffix")
                self.assertEqual(linked.italicize_quoted_text, html)
                self.assertEqual(linked.anki_deck, "Default")
            app.output_var.set("")
            self.assertEqual(gui.review_options(app), linked)

    def test_missing_check_ignores_filters_and_invalid_link_keeps_review(self):
        with tempfile.TemporaryDirectory() as directory:
            app = build_controller()
            app.vault_var.set(directory)
            app.sync_to_anki_var.set(True)
            app.get_selected_tags_from_listbox.return_value = []
            app.get_folder_filters_from_listbox.return_value = ["removed"]
            app.output_var.set("")
            with mock.patch.object(gui, "MissingNotesDialog") as create:
                gui.open_missing_notes(app)
            options = create.call_args.args[1]
            self.assertEqual(options.vault_path, Path(directory).resolve())
            self.assertEqual(options.include_folders, ())
            dialog = self.dialog()
            dialog.app = app
            dialog.mode = "missing"
            dialog.options = dialog.missing_options = options
            dialog.refresh = mock.Mock()
            review = dialog.review
            with mock.patch.object(gui, "messagebox") as dialogs:
                dialog.switch_mode()
                self.assertEqual(dialogs.showerror.call_args.args[0], "Missing tags")
                app.get_selected_tags_from_listbox.return_value = ["definition"]
                dialog.switch_mode()
                self.assertEqual(dialogs.showerror.call_args.args[0], "Invalid folder filter")
            self.assertIs(dialog.review, review)
            self.assertEqual(dialog.mode, "missing")
            dialog.refresh.assert_not_called()
            app.get_folder_filters_from_listbox.return_value = []
            dialog.switch_mode()
            self.assertEqual(dialog.mode, "link")
            dialog.switch_mode()
            self.assertIs(dialog.options, options)

    def dialog(self):
        dialog = object.__new__(gui.MissingNotesDialog)
        dialog.options = ExportOptions(Path("/vault"))
        dialog.app = SimpleNamespace(
            _closing=False,
            root=mock.Mock(),
            status_var=Value(""),
            log=mock.Mock(),
            set_busy=mock.Mock(),
        )
        dialog.closed = dialog.busy = dialog.writing = False
        dialog.generation = 0
        dialog.cancelled = Event()
        dialog.status = Value("")
        dialog.explanation = Value("")
        dialog.details = mock.Mock()
        dialog.window = mock.Mock()
        dialog.tree = mock.Mock()
        dialog.tree.selection.return_value = ("1",)
        dialog.tree.get_children.return_value = ()
        dialog._buttons = mock.Mock()
        dialog.traces = []
        dialog.app._missing_review_dialog = dialog
        dialog.review = MissingReview(
            dialog.options, CollectionIdentity("http://anki", "User", "/media"), "revision", ()
        )
        return dialog

    def with_entry(self, dialog, candidates=("moved/term.md",), status=ReviewStatus.MISSING):
        record = SyncRecord(
            dialog.review.collection,
            1,
            "/vault",
            "old/term.md",
            "term",
            "Basic",
            "Front",
            "Back",
            "0" * 64,
            "2026-01-01T00:00:00+00:00",
        )
        note = SimpleNamespace(
            note_id=1,
            note_type="Basic",
            cards=(10, 11),
            decks=((10, "Default"), (11, "Other")),
            fields={"Front": "term", "Back": "meaning"},
        )
        entry = MissingNote(record, note, "missing", status, candidates)
        dialog.review = replace(dialog.review, entries=(entry,))
        return entry

    def test_review_displays_hints_and_preserves_protection_messages(self):
        dialog = self.dialog()
        self.with_entry(dialog)
        dialog._show_review(dialog.review)
        self.assertEqual(
            dialog.tree.insert.call_args.kwargs["values"][-1], "Possible moved source (1 match)"
        )
        self.assertIn("1 missing sources have possible filename matches", dialog.status.get())
        self.assertIn("All recorded source paths", dialog.status.get())
        self.assertIn("do not prove a move", dialog.explanation.get())
        dialog._selection_changed()
        details = dialog.details.insert.call_args.args[1]
        self.assertIn("moved/term.md", details)
        self.assertIn("contents not compared", details)
        self.with_entry(dialog, status=ReviewStatus.BINDING_CONFLICT)
        dialog._show_review(dialog.review)
        self.assertIn(
            "Conflicting source bindings", dialog.tree.insert.call_args.kwargs["values"][-1]
        )
        dialog._selection_changed()
        self.assertIn("moved/term.md", dialog.details.insert.call_args.args[1])

    def test_wording_cannot_hide_missing_or_show_present_rows(self):
        dialog = self.dialog()
        missing = self.with_entry(dialog, candidates=())
        present = replace(
            missing,
            record=replace(missing.record, note_id=2),
            source_status="present",
            status=ReviewStatus.PRESENT,
        )
        changed = replace(
            missing,
            record=replace(missing.record, note_id=3),
            source_status="present",
            status=ReviewStatus.CHANGED_IN_ANKI,
        )
        review = replace(dialog.review, entries=(missing, present, changed))
        with mock.patch.dict(
            "obsidian_to_anki.missing_notes._REVIEW_MESSAGES",
            {
                ReviewStatus.MISSING: "Source file exists",
                ReviewStatus.PRESENT: "Source file not found",
                ReviewStatus.CHANGED_IN_ANKI: "Source file exists",
            },
        ):
            dialog._show_review(review)
            self.assertEqual(
                [call.kwargs["iid"] for call in dialog.tree.insert.call_args_list], ["1", "3"]
            )
            self.assertEqual([e.eligible for e in review.entries], [True, False, False])

    def test_primary_action_follows_selected_source_hints(self):
        cases = (
            ("missing", (), ("1",), False, True, "normal", "active"),
            ("suggestion", ("moved/term.md",), ("1",), False, True, "active", "normal"),
            ("no selection", ("moved/term.md",), (), False, True, "normal", "normal"),
            ("busy", ("moved/term.md",), ("1",), True, True, "normal", "normal"),
            ("protected", (), ("1",), False, False, "normal", "normal"),
            ("protected suggestion", ("moved/term.md",), ("1",), False, False, "active", "normal"),
            ("multiple missing", (), ("1", "2"), False, True, "normal", "active"),
            ("mixed selection", ("moved/term.md",), ("1", "2"), False, True, "normal", "normal"),
        )
        for name, candidates, ids, busy, eligible, locate_default, delete_default in cases:
            with self.subTest(name=name):
                dialog = self.dialog()
                dialog.mode = "missing"
                for button in (
                    "refresh_button",
                    "link_button",
                    "close_button",
                    "action_button",
                    "locate_button",
                ):
                    setattr(dialog, button, mock.Mock())
                entry = self.with_entry(
                    dialog,
                    candidates=candidates,
                    status=ReviewStatus.MISSING if eligible else ReviewStatus.CHANGED_IN_ANKI,
                )
                other = replace(
                    entry, record=replace(entry.record, note_id=2), source_candidates=()
                )
                dialog.review = replace(dialog.review, entries=(entry, other))
                dialog.tree.selection.return_value = ids
                dialog.busy = busy
                gui.MissingNotesDialog._buttons(dialog)
                self.assertEqual(
                    dialog.locate_button.configure.call_args.kwargs["default"], locate_default
                )
                expected_label = (
                    "Update Sources..."
                    if len(ids) > 1
                    else "Update Source..."
                    if len(ids) == 1 and len(candidates) == 1
                    else "Locate Source..."
                )
                self.assertEqual(
                    dialog.locate_button.configure.call_args.kwargs["text"], expected_label
                )
                dialog.action_button.configure.assert_called_with(default=delete_default)
                if not eligible or busy:
                    dialog.action_button.state.assert_called_with(["disabled"])
                if len(ids) != 1 or busy:
                    dialog.locate_button.state.assert_called_with(["disabled"])
                dialog.review = None
                gui.MissingNotesDialog._buttons(dialog)
                dialog.locate_button.configure.assert_called_with(
                    text="Locate Source...", default="normal"
                )
                dialog.action_button.configure.assert_called_with(default="normal")
                dialog.mode = "link"
                dialog.review = LinkReview(
                    dialog.options, entry.record.collection, "revision", (), 0
                )
                gui.MissingNotesDialog._buttons(dialog)
                dialog.action_button.configure.assert_called_with(default="normal")

    def test_bulk_confirmation_preserves_review_order_without_scanning_ids_per_entry(self):
        class OrderedIds(tuple):
            def __contains__(self, item):
                raise AssertionError("Repeated tuple membership would be quadratic")

        dialog = self.dialog()
        entry = self.with_entry(dialog)
        entries = tuple(
            replace(
                entry,
                record=replace(entry.record, note_id=i, front=f"word{i}"),
                source_candidates=("moved.md",) if i == 2 else (),
            )
            for i in range(1, 1001)
        )
        review = replace(dialog.review, entries=entries)
        for ids in ((990, 1, 7), tuple(range(1000, 0, -1))):
            with self.subTest(size=len(ids)):
                text = gui.deletion_confirmation_text(review, OrderedIds(ids))
                self.assertEqual(text, gui.deletion_confirmation_text(review, set(ids)))
                self.assertIn(
                    f"Delete {len(ids)} Anki notes and all {2 * len(ids)} associated cards?", text
                )
                self.assertEqual("POSSIBLE MOVED SOURCES" in text, 2 in ids)
                self.assertEqual(
                    [
                        int(line.split(" ")[0][4:])
                        for line in text.splitlines()
                        if line.startswith("word")
                    ],
                    sorted(ids),
                )

    def test_deletion_text_lists_candidates_for_selected_notes_only(self):
        dialog = self.dialog()
        entry = self.with_entry(dialog)
        other = replace(
            entry,
            record=replace(entry.record, note_id=2),
            source_candidates=("unselected/term.md",),
        )
        dialog.review = replace(dialog.review, entries=(entry, other))
        text = gui.deletion_confirmation_text(dialog.review, (1,))
        self.assertIn("2 associated cards", text)
        self.assertIn("moved/term.md", text)
        self.assertIn("filename matches only", text)
        self.assertNotIn("unselected/term.md", text)

    def test_single_ambiguous_and_absent_notes_keep_locate_label(self):
        for absent in (False, True):
            with self.subTest(absent=absent):
                dialog = self.dialog()
                dialog.mode = "missing"
                for name in (
                    "refresh_button",
                    "link_button",
                    "close_button",
                    "action_button",
                    "locate_button",
                ):
                    setattr(dialog, name, mock.Mock())
                entry = self.with_entry(
                    dialog,
                    candidates=("a/term.md",) if absent else ("a/term.md", "b/term.md"),
                )
                if absent:
                    dialog.review = replace(
                        dialog.review,
                        entries=(replace(entry, note=None, status=ReviewStatus.ABSENT_IN_ANKI),),
                    )
                gui.MissingNotesDialog._buttons(dialog)
                dialog.locate_button.configure.assert_called_with(
                    text="Locate Source...", default="normal" if absent else "active"
                )
                dialog.locate_button.state.assert_called_with(
                    ["disabled"] if absent else ["!disabled"]
                )
                dialog.action_button.configure.assert_called_with(default="normal")

    def test_single_suggestion_skips_picker_and_dispatches_suggested_update(self):
        dialog = self.dialog()
        self.with_entry(dialog)
        dialog._run = mock.Mock()
        path = Path("/vault/moved/term.md")
        with (
            mock.patch.object(gui, "choose_source_path") as picker,
            mock.patch.object(gui, "confirm_source_updates", return_value="update") as confirm,
            mock.patch.object(gui, "update_suggested_sources", return_value=1) as update,
        ):
            dialog.locate()
            picker.assert_not_called()
            text = gui.source_confirmation_text(confirm.call_args.args[1])
            self.assertIn("Previous source: old/term.md", text)
            self.assertIn(str(path), text)
            self.assertIn("Contents have not been compared", text)
            self.assertEqual(dialog._run.call_args.args[0](), 1)
            update.assert_called_once_with(
                dialog.review, (1,), confirmed=True, cancelled=dialog.cancelled.is_set
            )
            self.assertTrue(dialog._run.call_args.kwargs["writing"])

    def test_choose_another_reconfirms_manual_override(self):
        dialog = self.dialog()
        self.with_entry(dialog)
        dialog._run = mock.Mock()
        path = Path("/vault/renamed.md")
        with (
            mock.patch.object(
                gui, "confirm_source_updates", side_effect=["choose", "update"]
            ) as confirm,
            mock.patch.object(gui, "choose_source_path", return_value=path) as picker,
            mock.patch.object(gui, "locate_source") as locate,
            mock.patch.object(gui, "update_suggested_sources") as update,
        ):
            dialog.locate()
            picker.assert_called_once()
            self.assertEqual(confirm.call_count, 2)
            self.assertEqual(confirm.call_args.args[1][0][1], path)
            self.assertEqual(dialog._run.call_args.args[0](), 1)
            locate.assert_called_once_with(
                dialog.review, 1, path, confirmed=True, cancelled=dialog.cancelled.is_set
            )
            update.assert_not_called()

    def test_bulk_selection_updates_all_once_and_logs_each_mapping(self):
        dialog = self.dialog()
        entry = self.with_entry(dialog)
        other = replace(
            entry,
            record=replace(entry.record, note_id=2, front="other", source="old/other.md"),
            source_candidates=("moved/other.md",),
            status=ReviewStatus.CHANGED_IN_ANKI,
        )
        dialog.review = replace(dialog.review, entries=(entry, other))
        dialog.tree.selection.return_value = ("1", "2")
        dialog._run = mock.Mock()
        with (
            mock.patch.object(gui, "choose_source_path") as picker,
            mock.patch.object(gui, "confirm_source_updates", return_value="update") as confirm,
            mock.patch.object(gui, "update_suggested_sources", return_value=2) as update,
        ):
            dialog.locate()
            picker.assert_not_called()
            text = gui.source_confirmation_text(confirm.call_args.args[1])
            self.assertIn("Current status: Changed in Anki", text)
            self.assertIn("note 1", text)
            self.assertIn("note 2", text)
            operation, completed = dialog._run.call_args.args
            self.assertEqual(operation(), 2)
            update.assert_called_once_with(
                dialog.review, (1, 2), confirmed=True, cancelled=dialog.cancelled.is_set
            )
            completed(2)
        self.assertIsNone(dialog.review)
        logs = "\n".join(call.args[0] for call in dialog.app.log.call_args_list)
        self.assertEqual(dialog.app.log.call_count, 2)
        self.assertIn("old/term.md -> /vault/moved/term.md", logs)
        self.assertIn("old/other.md -> /vault/moved/other.md", logs)
        self.assertEqual(dialog.app.status_var.get(), "Updated 2 local source bindings.")

    def test_bulk_button_and_details_explain_qualification(self):
        for mode in ("qualified", "unmatched", "ambiguous", "shared", "absent", "busy"):
            with self.subTest(mode=mode):
                dialog = self.dialog()
                dialog.mode = "missing"
                for name in (
                    "refresh_button",
                    "link_button",
                    "close_button",
                    "action_button",
                    "locate_button",
                ):
                    setattr(dialog, name, mock.Mock())
                entry = self.with_entry(dialog)
                candidates = {
                    "unmatched": (),
                    "ambiguous": ("a/other.md", "b/other.md"),
                    "shared": ("moved/term.md",),
                }.get(mode, ("moved/other.md",))
                other = replace(
                    entry,
                    record=replace(entry.record, note_id=2),
                    source_candidates=candidates,
                    note=None if mode == "absent" else entry.note,
                )
                dialog.review = replace(dialog.review, entries=(entry, other))
                dialog.tree.selection.return_value = ("1", "2")
                dialog.busy = mode == "busy"
                gui.MissingNotesDialog._buttons(dialog)
                dialog.locate_button.configure.assert_called_with(
                    text="Update Sources...", default="active" if mode == "qualified" else "normal"
                )
                dialog.locate_button.state.assert_called_with(
                    ["!disabled"] if mode == "qualified" else ["disabled"]
                )
                dialog._selection_changed()
                details = dialog.details.insert.call_args.args[1]
                if mode not in ("qualified", "busy"):
                    self.assertIn("Bulk updating is unavailable", details)
                    dialog._run = mock.Mock()
                    with mock.patch.object(gui, "confirm_source_updates") as confirm:
                        dialog.locate()
                    confirm.assert_not_called()
                    dialog._run.assert_not_called()
                else:
                    self.assertIn("one distinct suggestion", details)

    def test_cancelled_locate_selection_or_confirmation_makes_no_writes(self):
        for path, confirmed in ((None, "update"), (Path("/vault/moved/term.md"), None)):
            with self.subTest(path=path, confirmed=confirmed):
                dialog = self.dialog()
                self.with_entry(dialog, candidates=())
                dialog._run = mock.Mock()
                with (
                    mock.patch.object(gui, "choose_source_path", return_value=path),
                    mock.patch.object(gui, "confirm_source_updates", return_value=confirmed),
                ):
                    dialog.locate()
                dialog._run.assert_not_called()

    def test_cancelled_shortcut_bulk_or_manual_override_never_starts_worker(self):
        for mode in ("shortcut", "bulk", "override"):
            with self.subTest(mode=mode):
                dialog = self.dialog()
                entry = self.with_entry(dialog)
                if mode == "bulk":
                    other = replace(
                        entry,
                        record=replace(entry.record, note_id=2),
                        source_candidates=("moved/other.md",),
                    )
                    dialog.review = replace(dialog.review, entries=(entry, other))
                    dialog.tree.selection.return_value = ("1", "2")
                dialog._run = mock.Mock()
                with (
                    mock.patch.object(
                        gui,
                        "confirm_source_updates",
                        return_value="choose" if mode == "override" else None,
                    ),
                    mock.patch.object(gui, "choose_source_path", return_value=None),
                ):
                    dialog.locate()
                dialog._run.assert_not_called()

    def test_stale_locate_dialog_or_confirmation_never_dispatches_write(self):
        for stage in ("picker", "confirmation"):
            for change in ("closed", "generation", "review", "target"):
                with self.subTest(stage=stage, change=change):
                    dialog = self.dialog()
                    self.with_entry(
                        dialog, candidates=() if stage == "picker" else ("moved/term.md",)
                    )
                    dialog._run = mock.Mock()

                    def invalidate(*args, change=change, dialog=dialog, stage=stage, **kwargs):
                        if change == "closed":
                            dialog.closed = True
                        elif change == "generation":
                            dialog.generation += 1
                        elif change == "review":
                            dialog.review = replace(dialog.review, revision="new")
                        else:
                            dialog._target_changed()
                        return Path("/vault/moved/term.md") if stage == "picker" else "update"

                    with (
                        mock.patch.object(
                            gui, "choose_source_path", return_value=Path("/vault/moved/term.md")
                        ) as picker,
                        mock.patch.object(
                            gui, "confirm_source_updates", return_value="update"
                        ) as confirm,
                    ):
                        if stage == "picker":
                            picker.side_effect = invalidate
                        else:
                            confirm.side_effect = invalidate
                        dialog.locate()
                    dialog._run.assert_not_called()

    def test_confirmed_deletion_passes_acknowledgement_to_service(self):
        dialog = self.dialog()
        self.with_entry(dialog)
        dialog._run = mock.Mock()
        with (
            mock.patch.object(gui, "confirm_deletion", return_value="DELETE"),
            mock.patch.object(gui, "delete_missing_notes") as delete,
        ):
            dialog.act()
            dialog._run.call_args.args[0]()
            delete.assert_called_once_with(
                dialog.review,
                (1,),
                confirmed=True,
                all_missing_confirmation="DELETE",
                possible_moves_confirmed=True,
                cancelled=dialog.cancelled.is_set,
            )

    def test_stale_deletion_confirmation_starts_no_worker(self):
        dialog = self.dialog()
        self.with_entry(dialog)
        dialog._run = mock.Mock()

        def confirm(*args):
            dialog.generation += 1
            return "DELETE"

        with mock.patch.object(gui, "confirm_deletion", side_effect=confirm):
            dialog.act()
        dialog._run.assert_not_called()

    def test_button_requires_all_preconditions(self):
        app = SimpleNamespace(
            is_busy=False,
            _closing=False,
            review_missing_notes_button=mock.Mock(),
            sync_to_anki_var=Value(True),
            anki_connection_var=Value("Connected"),
            vault_var=Value("/vault"),
        )
        gui.sync_review_button_state(app)
        app.review_missing_notes_button.state.assert_called_with(["!disabled"])
        for name, value in (
            ("is_busy", True),
            ("_closing", True),
            ("sync_to_anki_var", Value(False)),
            ("anki_connection_var", Value("Connection failed")),
            ("vault_var", Value("")),
        ):
            with self.subTest(name=name):
                original = getattr(app, name)
                setattr(app, name, value)
                gui.sync_review_button_state(app)
                app.review_missing_notes_button.state.assert_called_with(["disabled"])
                setattr(app, name, original)

    def test_cancelling_deletion_and_linking_starts_no_worker(self):
        dialog = self.dialog()
        dialog._run = mock.Mock()
        with mock.patch.object(gui, "confirm_deletion", return_value=None):
            dialog.act()
        dialog._run.assert_not_called()
        dialog.review = LinkReview(dialog.options, dialog.review.collection, "revision", (), 0)
        with mock.patch.object(gui, "messagebox") as messagebox:
            messagebox.askokcancel.return_value = False
            dialog.act()
        dialog._run.assert_not_called()

    def test_callbacks_ignore_closed_changed_newer_and_closing_dialogs(self):
        for change in ("closed", "newer", "cancelled", "closing"):
            with self.subTest(change=change):
                dialog = self.dialog()
                done = mock.Mock()
                with mock.patch.object(gui, "start_missing_note_task") as start:
                    dialog._run(lambda: 1, done)
                success, error = start.call_args.args[2:]
                if change == "closed":
                    dialog.closed = True
                elif change == "newer":
                    dialog.generation += 1
                elif change == "cancelled":
                    dialog.cancelled.set()
                else:
                    dialog.app._closing = True
                with mock.patch.object(gui, "report_gui_error") as report:
                    success(1)
                    error("stale", "trace")
                done.assert_not_called()
                report.assert_not_called()
                self.assertTrue(dialog.busy)
                self.assertEqual(dialog.status.get(), "Loading...")

    def test_current_error_releases_busy_state_and_invalidates_review(self):
        dialog = self.dialog()
        with mock.patch.object(gui, "start_missing_note_task") as start:
            dialog._run(lambda: 1, mock.Mock(), writing=True)
        with mock.patch.object(gui, "report_gui_error") as report:
            start.call_args.args[3]("failure", "traceback details")
        self.assertFalse(dialog.busy)
        self.assertFalse(dialog.writing)
        self.assertIsNone(dialog.review)
        self.assertIn("Refresh", dialog.status.get())
        self.assertEqual(report.call_args.args[1:3], ("failure", "traceback details"))

    def test_target_change_cancels_pending_action_and_closes_dialog(self):
        dialog = self.dialog()
        dialog._target_changed()
        self.assertTrue(dialog.closed)
        self.assertTrue(dialog.cancelled.is_set())
        dialog.app.set_busy.assert_called_once_with(False)
        dialog.window.destroy.assert_called_once()

    def test_dialog_close_waits_for_confirmed_write(self):
        dialog = self.dialog()
        dialog.writing = True
        dialog.close()
        self.assertFalse(dialog.closed)
        dialog.window.destroy.assert_not_called()

    def test_new_task_uses_existing_scheduling_and_traceback_handling(self):
        callbacks = []
        root = SimpleNamespace(after=lambda delay, callback: callbacks.append(callback))
        success = mock.Mock()
        error = mock.Mock()

        def thread(**kwargs):
            return SimpleNamespace(start=kwargs["target"])

        with mock.patch("obsidian_to_anki.gui.tasks.threading.Thread", side_effect=thread):
            start_missing_note_task(root, lambda: 42, success, error)
        success.assert_not_called()
        callbacks.pop()()
        success.assert_called_once_with(42)

        def fail():
            raise RuntimeError("unexpected")

        with mock.patch("obsidian_to_anki.gui.tasks.threading.Thread", side_effect=thread):
            start_missing_note_task(root, fail, success, error)
        callbacks.pop()()
        self.assertIn("RuntimeError: unexpected", error.call_args.args[1])


@unittest.skipUnless(os.environ.get("OBSIDIAN_TK_SMOKE") == "1", "Opt-in native Tk smoke test")
class MissingNotesTkSmokeTests(unittest.TestCase):
    # Tk 9.0 skips <<TreeviewSelect>> if a withdrawn parent keeps the tree unmapped.
    def test_native_bulk_confirmation_save_cancel_and_stale_target(self):
        import tkinter as tk
        from tkinter import ttk

        from tests.test_missing_notes import MissingNoteTests

        fixture = MissingNoteTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.bulk_review()
        root = tk.Tk()
        root.update()
        self.addCleanup(root.destroy)
        app = SimpleNamespace(
            root=root,
            _closing=False,
            set_busy=mock.Mock(),
            log=mock.Mock(),
            status_var=tk.StringVar(master=root),
        )
        for name in (
            "vault_var",
            "sync_to_anki_var",
            "anki_connect_url_var",
            "anki_deck_var",
            "anki_note_type_var",
            "anki_front_field_var",
            "anki_back_field_var",
        ):
            setattr(app, name, tk.StringVar(master=root))
        errors = []

        def immediate(root, operation, success, error):
            try:
                result = operation()
            except Exception as exc:
                errors.append(exc)
                error(str(exc), None)
            else:
                success(result)

        def descendants(widget):
            for child in widget.winfo_children():
                yield child
                yield from descendants(child)

        def respond(label):
            def run():
                modal = next(
                    child
                    for child in dialog.window.winfo_children()
                    if isinstance(child, tk.Toplevel)
                )
                try:
                    widgets = list(descendants(modal))
                    text = next(w for w in widgets if isinstance(w, tk.Text)).get("1.0", "end")
                    self.assertIn("term (note 1)", text)
                    self.assertIn("other (note 2)", text)
                    self.assertIn("Current status: Conflicting", text)
                    buttons = {w.cget("text"): w for w in widgets if isinstance(w, ttk.Button)}
                    self.assertNotIn("Choose Another...", buttons)
                    self.assertEqual(str(buttons["Cancel"].cget("default")), "active")
                    buttons[label].invoke()
                except Exception as exc:
                    errors.append(exc)
                    modal.destroy()

            root.after(50, run)

        with (
            mock.patch("obsidian_to_anki.sync_record.DEFAULT_SYNC_RECORD_PATH", fixture.store.path),
            mock.patch("obsidian_to_anki.anki.sync.invoke_anki_connect", side_effect=fixture.anki),
            mock.patch.object(gui, "start_missing_note_task", side_effect=immediate),
        ):
            dialog = gui.MissingNotesDialog(app, fixture.options)
            self.addCleanup(dialog.close)
            root.update()
            self.assertTrue(dialog.tree.winfo_ismapped())
            dialog.tree.selection_set("1", "2")
            root.update()
            self.assertEqual(dialog.locate_button.cget("text"), "Update Sources...")
            self.assertEqual(str(dialog.locate_button.cget("default")), "active")
            before = fixture.store.path.read_bytes()
            respond("Cancel")
            dialog.locate()
            self.assertEqual(fixture.store.path.read_bytes(), before)
            respond("Update Sources")
            dialog.locate()
            self.assertEqual(errors, [])
            records = fixture.store.load().records
            self.assertEqual(records[0].source, "moved/term.md")
            self.assertEqual(records[1].source, "moved/other.md")
            self.assertFalse(records[1].conflict)
            self.assertIsNone(dialog.review)
            self.assertEqual(app.status_var.get(), "Updated 2 local source bindings.")
            (fixture.vault / "moved").rename(fixture.vault / "next")
            dialog.refresh()
            root.update()
            dialog.tree.selection_set("1", "2")
            before = fixture.store.path.read_bytes()
            root.after(50, lambda: app.vault_var.set("changed target"))
            dialog.locate()
            self.assertTrue(dialog.closed)
            self.assertEqual(fixture.store.path.read_bytes(), before)
            self.assertEqual(fixture.anki.deletes, [])

    def test_confirmation_combinations_and_closed_picker(self):
        import tkinter as tk
        from tkinter import ttk

        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        fixture = GuiMissingNoteTests()

        def descendants(widget):
            for child in widget.winfo_children():
                yield child
                yield from descendants(child)

        for all_missing, has_matches in ((False, False), (False, True), (True, False)):
            with self.subTest(all_missing=all_missing, has_matches=has_matches):
                dialog = fixture.dialog()
                entry = fixture.with_entry(
                    dialog, candidates=("moved/term.md",) if has_matches else ()
                )
                if not all_missing:
                    present = replace(
                        entry,
                        record=replace(entry.record, note_id=2),
                        source_status="present",
                        status=ReviewStatus.PRESENT,
                        source_candidates=(),
                    )
                    dialog.review = replace(dialog.review, entries=(entry, present))
                parent = tk.Toplevel(root)
                observations = []
                errors = []

                def accept(parent=parent, observations=observations, errors=errors):
                    modal = next(w for w in parent.winfo_children() if isinstance(w, tk.Toplevel))
                    try:
                        widgets = list(descendants(modal))
                        checks = [w for w in widgets if isinstance(w, ttk.Checkbutton)]
                        entries = [w for w in widgets if isinstance(w, ttk.Entry)]
                        delete = next(
                            w
                            for w in widgets
                            if isinstance(w, ttk.Button)
                            and w.cget("text") == "Delete Selected Notes"
                        )
                        observations.append(
                            (len(checks), len(entries), delete.instate(["disabled"]))
                        )
                        if checks:
                            checks[0].invoke()
                        if entries:
                            entries[0].insert(0, "DELETE")
                        observations.append(delete.instate(["!disabled"]))
                        delete.invoke()
                    except Exception as exc:
                        errors.append(exc)
                        modal.destroy()

                root.after(50, accept)
                result = gui.confirm_deletion(parent, dialog.review, (1,))
                self.assertEqual(errors, [])
                self.assertEqual(
                    observations,
                    [(int(has_matches), int(all_missing), has_matches or all_missing), True],
                )
                self.assertEqual(result, "DELETE" if all_missing else "")
                parent.destroy()

        dialog = fixture.dialog()
        fixture.with_entry(dialog, candidates=())
        dialog.window = tk.Toplevel(root)
        dialog._run = mock.Mock()
        root.after(50, dialog._target_changed)
        dialog.locate()
        self.assertTrue(dialog.closed)
        dialog._run.assert_not_called()
        self.assertFalse(dialog.window.winfo_exists())

    def test_real_widgets_review_linking_confirmation_and_existing_preview(self):
        import tkinter as tk
        from tkinter import ttk

        from obsidian_to_anki.gui import app as app_module
        from obsidian_to_anki.gui.preview import show_preview_dialog
        from obsidian_to_anki.models import NoteCard, ScanResult
        from obsidian_to_anki.sync_record import SyncRecordStore

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            vault = base / "vault"
            vault.mkdir()
            (vault / "term.md").write_text("meaning\n#definition")
            anki = FakeAnki()
            from obsidian_to_anki.scanner import scan_cards

            options = ExportOptions(vault)
            card = scan_cards(options).cards[0]
            anki.add(1, back=card.back)
            root = tk.Tk()
            root.update()
            self.addCleanup(root.destroy)

            def immediate(root, operation, success, error):
                try:
                    result = operation()
                except Exception as exc:
                    error(str(exc), None)
                else:
                    success(result)

            def descendants(widget):
                for child in widget.winfo_children():
                    yield child
                    yield from descendants(child)

            callback_errors = []

            def schedule(callback):
                def run():
                    try:
                        callback()
                    except Exception as exc:
                        callback_errors.append(exc)
                        for child in dialog.window.winfo_children():
                            if isinstance(child, tk.Toplevel):
                                child.destroy()

                root.after(50, run)

            def modal_widgets():
                modal = next(
                    child
                    for child in dialog.window.winfo_children()
                    if isinstance(child, tk.Toplevel)
                )
                return list(descendants(modal))

            def button(widgets, text):
                return next(
                    widget
                    for widget in widgets
                    if isinstance(widget, ttk.Button) and widget.cget("text") == text
                )

            with (
                mock.patch.object(app_module, "load_gui_settings", return_value={}),
                mock.patch.object(app_module, "start_anki_catalog_refresh"),
                mock.patch.object(app_module, "start_anki_connection_check"),
                mock.patch.object(app_module, "start_anki_field_catalog_refresh"),
                mock.patch(
                    "obsidian_to_anki.sync_record.DEFAULT_SYNC_RECORD_PATH", base / "sync.json"
                ),
                mock.patch("obsidian_to_anki.anki.sync.invoke_anki_connect", side_effect=anki),
                mock.patch.object(gui, "start_missing_note_task", side_effect=immediate),
            ):
                app = ExporterApp(root)
                app.vault_var.set(str(vault))
                app.sync_to_anki_var.set(True)
                app.anki_note_type_var.set("Basic")
                app.anki_connection_var.set("Connected")
                app.set_selected_tags_in_listbox(["definition"])
                app.html_var.set(False)
                app.flatten_note_links_var.set(False)
                gui.open_missing_notes(app)
                dialog = app._missing_review_dialog
                root.update()
                self.assertTrue(dialog.tree.winfo_ismapped())
                self.assertEqual(dialog.tree.selection(), ())
                dialog.switch_mode()
                root.update()
                self.assertEqual(len(dialog.tree.get_children()), 1)
                dialog.tree.selection_set("1")
                with mock.patch.object(gui.messagebox, "askokcancel", return_value=True):
                    dialog.act()
                self.assertEqual(len(SyncRecordStore(base / "sync.json").load().records), 1)
                moved = vault / "moved/term.md"
                moved.parent.mkdir()
                (vault / "term.md").rename(moved)
                dialog.switch_mode()
                root.update()
                self.assertTrue(dialog.review.all_missing)
                self.assertEqual(dialog.tree.selection(), ())
                self.assertEqual(
                    dialog.tree.item("1", "values")[-1], "Possible moved source (1 match)"
                )
                self.assertEqual(str(dialog.locate_button.cget("default")), "normal")
                self.assertEqual(str(dialog.action_button.cget("default")), "normal")
                dialog.tree.selection_set("1")
                root.update()
                self.assertEqual(str(dialog.locate_button.cget("default")), "active")
                self.assertEqual(str(dialog.action_button.cget("default")), "normal")
                source_states = []

                def cancel_location():
                    widgets = modal_widgets()
                    source_states.append(not any(isinstance(w, ttk.Treeview) for w in widgets))
                    source_states.append(str(button(widgets, "Cancel").cget("default")) == "active")
                    button(widgets, "Cancel").invoke()

                schedule(cancel_location)
                dialog.locate()
                self.assertEqual(source_states, [True, True])
                self.assertEqual(
                    SyncRecordStore(base / "sync.json").load().records[0].source, "term.md"
                )

                def accept_source():
                    widgets = modal_widgets()
                    source_states.append(not any(isinstance(w, ttk.Treeview) for w in widgets))
                    button(widgets, "Update Source").invoke()

                schedule(accept_source)
                dialog.locate()
                self.assertEqual(source_states, [True, True, True])
                self.assertEqual(
                    SyncRecordStore(base / "sync.json").load().records[0].source, "moved/term.md"
                )
                next_path = vault / "next/term.md"
                next_path.parent.mkdir()
                moved.rename(next_path)
                renamed = vault / "renamed.md"
                renamed.write_text("manually chosen source")
                dialog.refresh()
                root.update()
                dialog.tree.selection_set("1")

                def browse_to_renamed():
                    widgets = modal_widgets()
                    paths = next(w for w in widgets if isinstance(w, ttk.Treeview))
                    source_states.append(paths.selection() == ())
                    source_states.append(button(widgets, "Use Selected...").instate(["disabled"]))
                    button(widgets, "Browse Manually...").invoke()
                    schedule(accept_source)

                def choose_another():
                    button(modal_widgets(), "Choose Another...").invoke()
                    schedule(browse_to_renamed)

                schedule(choose_another)
                with mock.patch.object(
                    gui.filedialog, "askopenfilename", return_value=str(renamed)
                ):
                    dialog.locate()
                self.assertEqual(
                    SyncRecordStore(base / "sync.json").load().records[0].source, "renamed.md"
                )
                self.assertEqual(source_states, [True] * 6)
                manual = vault / "manual.md"
                renamed.rename(manual)
                dialog.refresh()
                root.update()
                dialog.tree.selection_set("1")
                root.update()
                self.assertEqual(dialog.review.entries[0].source_candidates, ())
                self.assertEqual(str(dialog.locate_button.cget("default")), "normal")
                self.assertEqual(str(dialog.action_button.cget("default")), "active")

                def browse_manual():
                    button(modal_widgets(), "Browse Manually...").invoke()
                    schedule(accept_source)

                schedule(browse_manual)
                with mock.patch.object(gui.filedialog, "askopenfilename", return_value=str(manual)):
                    dialog.locate()
                self.assertEqual(
                    SyncRecordStore(base / "sync.json").load().records[0].source, "manual.md"
                )
                manual.rename(vault / "moved/manual.md")
                dialog.refresh()
                root.update()
                self.assertTrue(dialog.review.all_missing)
                dialog.tree.selection_set("1")
                root.after(
                    50,
                    lambda: [
                        child.destroy()
                        for child in dialog.window.winfo_children()
                        if isinstance(child, tk.Toplevel)
                    ],
                )
                dialog.act()
                self.assertEqual(anki.deletes, [])
                confirmation_states = []

                def confirm():
                    widgets = modal_widgets()
                    entry = next(widget for widget in widgets if isinstance(widget, ttk.Entry))
                    delete = button(widgets, "Delete Selected Notes")
                    acknowledgement = next(
                        widget for widget in widgets if isinstance(widget, ttk.Checkbutton)
                    )
                    confirmation_states.append(not acknowledgement.instate(["selected"]))
                    confirmation_states.append(delete.instate(["disabled"]))
                    entry.insert(0, "delete")
                    confirmation_states.append(delete.instate(["disabled"]))
                    entry.delete(0, "end")
                    entry.insert(0, "DELETE")
                    confirmation_states.append(delete.instate(["disabled"]))
                    acknowledgement.invoke()
                    confirmation_states.append(delete.instate(["!disabled"]))
                    acknowledgement.invoke()
                    confirmation_states.append(delete.instate(["disabled"]))
                    acknowledgement.invoke()
                    delete.invoke()

                schedule(confirm)
                dialog.act()
                self.assertEqual(callback_errors, [])
                self.assertEqual(confirmation_states, [True] * 6)
                self.assertEqual(anki.deletes, [[1]])
                self.assertEqual(SyncRecordStore(base / "sync.json").load().records, ())
                dialog.close()
                self.assertFalse(app.is_busy)
                cards = [NoteCard("term", "meaning", [], vault / "term.md")]
                show_preview_dialog(root, options, ScanResult(cards, cards, 1, {}), lambda: None)
                root.update()
                for child in root.winfo_children():
                    if isinstance(child, tk.Toplevel):
                        child.destroy()

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic
from unittest import mock

from obsidian_to_anki.anki import sync
from obsidian_to_anki.anki.connect_client import AnkiConnectError
from obsidian_to_anki.gui import app as gui
from obsidian_to_anki.gui import preview, tasks
from obsidian_to_anki.sync_record import SyncRecordStore
from tests.test_anki_tracking import SyncAnki
from tests.test_gui_controller import build_controller
from tests.test_gui_shutdown import DispatchRoot


class GuiConfirmationTests(unittest.TestCase):
    def setUp(self):
        vault = Path(self.enterContext(TemporaryDirectory())).resolve()
        for name in ("first", "second"):
            (vault / f"{name}.md").write_text("meaning\n#definition", encoding="utf-8")
        self.store = SyncRecordStore(vault / "tracking.json")
        self.enterContext(
            mock.patch("obsidian_to_anki.sync_record.DEFAULT_SYNC_RECORD_PATH", self.store.path)
        )
        self.anki = SyncAnki()
        self.enterContext(mock.patch.object(sync, "invoke_anki_connect", side_effect=self.anki))
        self.dialogs = self.enterContext(mock.patch.object(gui, "messagebox"))
        self.tk = self.enterContext(mock.patch.object(preview, "tk"))
        self.ttk = self.enterContext(mock.patch.object(preview, "ttk"))
        self.thread = self.enterContext(mock.patch.object(tasks.threading, "Thread"))
        self.app = build_controller()
        del self.app.begin_delivery  # Use the real controller method instead of the fixture spy.
        self.app.vault_var.set(str(vault))
        self.app.write_tsv_var.set(False)
        self.app.sync_to_anki_var.set(True)
        self.app.anki_existing_notes_var.set("update")

    def dispatch_worker(self):
        self.thread.return_value.start.assert_called_once()
        self.thread.call_args.kwargs["target"]()
        self.assertTrue(self.app.is_busy)
        self.app.root.after_calls.pop(0)[1]()
        self.assertFalse(self.app.is_busy)
        self.assertFalse(self.store.lock_path.exists())
        self.thread.reset_mock()

    def preview_text(self):
        return self.tk.Text.return_value.insert.call_args_list[0].args[1]

    def open_preview(self):
        self.app.start_preview()
        self.dispatch_worker()
        self.assertFalse(self.store.path.exists())
        self.dialogs.showerror.assert_not_called()
        self.assertIn("Anki preflight:", self.preview_text())
        button = self.ttk.Button.call_args.kwargs
        self.assertEqual(button["text"], "Sync to Anki")
        self.assertEqual(button["state"], "normal")
        return button["command"]

    def confirm_and_check_error(self, confirm, reason):
        confirm()
        self.tk.Toplevel.return_value.destroy.assert_called_once()
        self.dispatch_worker()
        message = self.app.status_var.get()
        self.assertIn(reason, message)
        self.dialogs.showerror.assert_called_once_with("Delivery failed", message)
        self.dialogs.showinfo.assert_not_called()
        self.app.log.assert_any_call(f"Error: {message}")

    def test_stable_preview_confirms_a_new_note_and_leaves_the_unchanged_note_alone(self):
        self.anki.add(1, front="first")
        confirm = self.open_preview()
        self.assertIn("1 unchanged", self.preview_text())
        confirm()
        self.dispatch_worker()
        self.dialogs.showerror.assert_not_called()
        self.dialogs.showinfo.assert_called_once()
        self.assertNotIn("multi", [action for action, _ in self.anki.calls])
        (record,) = self.store.load().records
        self.assertEqual(record.source, "second.md")

    def test_unavailable_preflight_disables_confirmation_and_blocks_direct_invocation(self):
        with mock.patch.object(
            sync, "invoke_anki_connect", side_effect=AnkiConnectError("offline")
        ):
            self.app.start_preview()
            self.dispatch_worker()
        button = self.ttk.Button.call_args.kwargs
        self.assertEqual(button["state"], "disabled")
        self.assertIn("Anki preflight unavailable", self.preview_text())
        self.assertIn("Preview again before syncing", self.preview_text())
        button["command"]()
        self.thread.assert_not_called()
        self.tk.Toplevel.return_value.destroy.assert_not_called()
        self.assertFalse(self.store.path.exists())

    def test_changed_profile_blocks_confirmation_before_any_writes(self):
        confirm = self.open_preview()
        self.anki.profile = "Other"
        self.confirm_and_check_error(confirm, "Preview cards again")
        self.assertEqual(self.anki.notes, {})
        self.assertFalse(self.store.path.exists())

    def test_mixed_delivery_reports_the_saved_tsv_and_uncertain_anki_write(self):
        output = self.store.path.parent / "words.tsv"
        self.app.write_tsv_var.set(True)
        self.app.output_var.set(str(output))
        self.app.start_preview()
        self.dispatch_worker()
        self.anki.batch_mode = "uncertain"
        button = self.ttk.Button.call_args.kwargs
        self.assertEqual(button["text"], "Export & Sync")
        button["command"]()
        self.dispatch_worker()
        self.assertEqual(len(output.read_text(encoding="utf-8-sig").splitlines()), 2)
        message = self.app.status_var.get()
        self.assertIn("Exported 2 TSV rows", message)
        self.assertIn(str(output), message)
        self.assertIn("Anki sync incomplete", message)
        self.assertIn("timeout after write", message)
        self.app.log.assert_any_call(f"Error: {message}")
        self.assertEqual(self.dialogs.showerror.call_args.args[1], message)
        self.dialogs.showinfo.assert_not_called()
        self.assertEqual(
            [name for name, _ in self.anki.calls if name.startswith("add")], ["addNotes"]
        )

    def test_failed_preflight_offers_explicit_tsv_only_export(self):
        output = self.store.path.parent / "words.tsv"
        self.app.write_tsv_var.set(True)
        self.app.output_var.set(str(output))
        self.app.anki_connection_var.set("Connection failed")
        with mock.patch.object(
            sync, "invoke_anki_connect", side_effect=AnkiConnectError("offline")
        ) as invoke:
            self.app.start_preview()
            self.dispatch_worker()
            self.assertTrue(invoke.called)
            self.assertFalse(output.exists())
            buttons = {call.kwargs["text"]: call.kwargs for call in self.ttk.Button.call_args_list}
            self.assertEqual(buttons["Export & Sync"]["state"], "disabled")
            self.assertIn(str(output), self.preview_text())
            invoke.reset_mock()
            buttons["Export & Sync"]["command"]()
            self.thread.assert_not_called()
            buttons["Export TSV Only"]["command"]()
            self.dispatch_worker()
            invoke.assert_not_called()
        self.assertEqual(len(output.read_text(encoding="utf-8-sig").splitlines()), 2)
        self.assertIn("Exported 2 TSV rows", self.app.status_var.get())
        self.assertIn(str(output), self.app.status_var.get())
        self.assertTrue(self.app.sync_to_anki_var.get())
        self.assertFalse(self.store.path.exists())
        self.dialogs.showerror.assert_not_called()

    def test_recovered_connection_still_allows_the_combined_action(self):
        output = self.store.path.parent / "words.tsv"
        self.app.write_tsv_var.set(True)
        self.app.output_var.set(str(output))
        self.app.anki_connection_var.set("Connection failed")
        self.app.start_preview()
        self.dispatch_worker()
        button = self.ttk.Button.call_args.kwargs
        self.assertEqual(button["text"], "Export & Sync")
        self.assertEqual(button["state"], "normal")
        button["command"]()
        self.dispatch_worker()
        self.assertTrue(output.exists())
        self.assertEqual(len(self.anki.notes), 2)
        self.dialogs.showerror.assert_not_called()

    def test_manual_edit_blocks_both_the_previewed_update_and_new_note(self):
        self.anki.add(1, front="first", back="old")
        confirm = self.open_preview()
        self.anki.notes[1]["fields"]["Back"]["value"] = "manual"
        self.confirm_and_check_error(confirm, "Preview cards again")
        self.assertEqual(self.anki.notes[1]["fields"]["Back"]["value"], "manual")
        actions = {action for action, _ in self.anki.calls}
        self.assertFalse(actions & {"multi", "addNotes", "addNote", "deleteNotes"})
        self.assertFalse(self.store.path.exists())

    def test_confirmation_requeries_only_the_requested_model_and_deck_tree(self):
        model = 'Vocabulary "A"'
        self.app.anki_note_type_var.set(model)
        self.anki.model_names = [model, "Basic"]
        for i in range(1, 5):
            self.anki.add(i, front="first", back="old", note_type="Basic" if i == 4 else model)
        self.anki.decks.update(
            {20: "Default::Child", 21: "Default::Child", 30: "Other", 31: "Other"}
        )
        confirm = self.open_preview()
        self.assertIn("1 update", self.preview_text())
        # A second exact match appeared after the user reviewed the original.
        self.anki.add(5, front="first", back="new", note_type=model)
        self.confirm_and_check_error(confirm, "Preview cards again")
        self.assertEqual(
            [p["notes"] for action, p in self.anki.calls if action == "notesInfo"],
            [[1, 2], [1, 2, 5]],
        )
        self.assertFalse({"multi", "addNote", "addNotes"} & {a for a, _ in self.anki.calls})

    def test_close_during_confirmed_partial_write_reports_error_after_unlock(self):
        self.app.root = DispatchRoot()
        self.app.save_settings = mock.Mock()
        self.anki.batch_mode = "partial"
        entered, release = Event(), Event()
        workers = []

        def worker(**kwargs):
            workers.append(Thread(**kwargs))
            return workers[-1]

        def invoke(url, action, params=None):
            if action == "addNote":
                entered.set()
                if not release.wait(5):
                    raise AssertionError("Worker never released")
                raise AnkiConnectError("fallback failed", raw_error="declined")
            return self.anki(url, action, params)

        def error_presented(title, message):
            self.assertFalse(self.app.root.destroyed)
            self.assertFalse(self.store.lock_path.exists())
            self.assertEqual([r.note_id for r in self.store.load().records], [101])

        self.dialogs.showerror.side_effect = error_presented
        self.thread.side_effect = worker
        with mock.patch.object(sync, "invoke_anki_connect", side_effect=invoke):
            self.app.start_preview()
            workers[0].join(5)
            self.assertFalse(workers[0].is_alive())
            self.app.root.dispatch()
            confirm = self.ttk.Button.call_args.kwargs["command"]
            confirm()
            try:
                self.assertTrue(entered.wait(5))
                self.assertTrue(self.store.lock_path.exists())
                self.assertEqual(list(self.anki.notes), [101])
                self.app.close()
                self.app.root.dispatch()
                self.app.save_settings.assert_not_called()
                self.assertFalse(self.app.root.destroyed)
                self.dialogs.showerror.assert_not_called()
            finally:
                release.set()
                workers[-1].join(5)
            self.assertFalse(workers[-1].is_alive())
            self.app.root.dispatch()
        self.assertEqual(self.app.root.invalid_calls, [])
        self.assertEqual(self.app.root.destroy_count, 1)
        self.app.save_settings.assert_called_once()
        self.dialogs.showerror.assert_called_once()
        message = self.dialogs.showerror.call_args.args[1]
        for phrase in ("fallback failed", "Completed 1", "Failed 1", "second"):
            self.assertIn(phrase, message)
        self.app.log.assert_any_call(f"Error: {message}")

    def test_partial_batch_failure_preserves_the_confirmed_receipt(self):
        confirm = self.open_preview()
        self.anki.batch_mode = "partial"
        self.anki.single_error = AnkiConnectError("fallback failed")
        self.confirm_and_check_error(confirm, "fallback failed")
        (record,) = self.store.load().records
        self.assertEqual((record.note_id, record.source), (101, "first.md"))
        self.assertEqual(list(self.anki.notes), [101])

    def test_large_interrupted_delivery_logs_every_unresolved_front(self):
        vault = self.store.path.parent
        for i in range(9):
            (vault / f"term{i}.md").write_text("meaning\n#definition", encoding="utf-8")
        self.app.write_tsv_var.set(True)
        self.app.output_var.set(str(vault / "out.tsv"))
        self.app.start_preview()
        self.dispatch_worker()
        self.anki.batch_mode = "uncertain"
        self.ttk.Button.call_args.kwargs["command"]()
        self.dispatch_worker()
        message = self.dialogs.showerror.call_args.args[1]
        self.assertIn("Unresolved 11", message)
        self.assertIn("Exported 11", message)
        self.assertNotIn("term8", message)
        details = self.app.log.call_args.args[0]
        for front in ("first", "second", *(f"term{i}" for i in range(9))):
            self.assertIn(repr(front), details)


@unittest.skipUnless(os.environ.get("OBSIDIAN_TK_SMOKE") == "1", "Opt-in native Tk smoke test")
class NativeConfirmationTests(unittest.TestCase):
    def test_long_preflight_error_keeps_tsv_only_button_visible(self):
        import tkinter as tk
        from tkinter import ttk

        from obsidian_to_anki.models import ExportOptions
        from tests.test_gui_preview import build_scan_result

        root = tk.Tk()
        self.addCleanup(root.destroy)
        options = ExportOptions(Path("/vault"), Path("/out.tsv"), sync_to_anki=True)
        export = mock.Mock()
        preview.show_preview_dialog(
            root,
            options,
            build_scan_result(),
            self.fail,
            anki_preflight_error="\n".join(f"Conflict {i}" for i in range(500)),
            on_export_only=export,
        )
        dialog = next(w for w in root.winfo_children() if isinstance(w, tk.Toplevel))
        dialog.geometry("820x480")
        root.update()
        widgets = list(dialog.winfo_children())
        for widget in widgets:
            widgets.extend(widget.winfo_children())
        button = next(
            w for w in widgets if isinstance(w, ttk.Button) and w.cget("text") == "Export TSV Only"
        )
        self.assertLessEqual(
            button.winfo_rooty() + button.winfo_height(),
            dialog.winfo_rooty() + dialog.winfo_height(),
        )
        self.assertTrue(
            any(isinstance(w, tk.Text) and "Conflict 499" in w.get("1.0", "end") for w in widgets)
        )
        button.invoke()
        export.assert_called_once()

    def test_real_preview_button_runs_delivery_and_displays_a_stale_target_error(self):
        import tkinter as tk
        from tkinter import ttk

        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        vault = Path(self.enterContext(TemporaryDirectory())).resolve()
        (vault / "word.md").write_text("new\n#definition", encoding="utf-8")
        store = SyncRecordStore(vault / "sync.json")
        anki = SyncAnki()
        anki.add(1, "word", "old")
        app = build_controller()
        del app.begin_delivery
        app.root = root
        app.vault_var.set(str(vault))
        app.write_tsv_var.set(False)
        app.sync_to_anki_var.set(True)
        app.anki_existing_notes_var.set("update")

        def wait_for_worker():
            end = monotonic() + 5
            while app.is_busy and monotonic() < end:
                root.update()
                root.after(5)
            self.assertFalse(app.is_busy)

        with (
            mock.patch("obsidian_to_anki.sync_record.DEFAULT_SYNC_RECORD_PATH", store.path),
            mock.patch.object(sync, "invoke_anki_connect", side_effect=anki),
            mock.patch.object(gui, "messagebox") as dialogs,
        ):
            app.start_preview()
            wait_for_worker()
            widgets = list(root.winfo_children())
            for widget in widgets:
                widgets.extend(widget.winfo_children())
            confirm = next(
                w for w in widgets if isinstance(w, ttk.Button) and w.cget("text") == "Sync to Anki"
            )
            anki.notes[1]["fields"]["Back"]["value"] = "manual"
            confirm.invoke()
            wait_for_worker()
            dialogs.showerror.assert_called_once()
            self.assertIn("Preview cards again", dialogs.showerror.call_args.args[1])
            self.assertFalse({"multi", "addNote", "addNotes"} & {a for a, _ in anki.calls})
            self.assertFalse(store.lock_path.exists())

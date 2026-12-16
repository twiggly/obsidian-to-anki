import threading
import unittest
from contextlib import nullcontext
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from obsidian_to_anki.gui import app as gui
from obsidian_to_anki.gui import missing_notes, tasks
from obsidian_to_anki.models import (
    AnkiDeckSettingsResult,
    AnkiNoteTypeInstallResult,
    DeliveryResult,
    ExportError,
    ExportOptions,
)
from obsidian_to_anki.sync_record import SyncRecordStore
from tests import test_gui_missing_notes
from tests.test_gui_controller import FakeRoot, build_controller, build_scan_result


class DispatchRoot(FakeRoot):
    def __init__(self):
        super().__init__()
        self.destroy_count = 0
        self.invalid_calls = []

    def after(self, delay_ms, callback):
        if self.destroyed or threading.current_thread() is not threading.main_thread():
            self.invalid_calls.append("after")
        return super().after(delay_ms, callback)

    def destroy(self):
        self.destroy_count += 1
        super().destroy()

    def dispatch(self):
        # Deliberately exercise even callbacks queued just before shutdown.
        pending, self.after_calls = self.after_calls, []
        for _, callback, _ in pending:
            callback()


class GuiShutdownTests(unittest.TestCase):
    def run_close_scenario(self, action: str, fail: bool):
        app = build_controller()
        app.root = DispatchRoot()
        app.save_settings = mock.Mock()
        entered, release = threading.Event(), threading.Event()
        workers = []
        cleanups = []
        locked = action in ("sync", "review", "write", "dismissed review")
        protected = action != "preview"
        review_done = mock.Mock()
        with (
            TemporaryDirectory() as directory,
            mock.patch.object(gui, "messagebox") as dialogs,
            mock.patch.object(missing_notes, "messagebox") as review_dialogs,
            mock.patch.object(app, "finish_preview_success") as preview,
            mock.patch.object(tasks, "deliver_cards") as deliver,
            mock.patch.object(app, "finish_preview_error") as preview_error,
        ):
            store = SyncRecordStore(Path(directory) / "records.json")
            options = ExportOptions(
                Path(directory),
                output_path=Path(directory) / "cards.tsv" if action == "export" else None,
                sync_to_anki=action == "sync",
            )

            def check_alive(*args):
                self.assertFalse(app.root.destroyed)
                self.assertFalse(store.lock_path.exists())

            dialogs.showinfo.side_effect = dialogs.showerror.side_effect = check_alive
            review_dialogs.showerror.side_effect = review_done.side_effect = check_alive

            def operation(*args, **kwargs):
                workers.append(threading.current_thread())
                with store.operation() if locked else nullcontext():
                    entered.set()
                    try:
                        if not release.wait(5):
                            raise RuntimeError("Worker was never released")
                        if fail:
                            raise ExportError("controlled failure")
                        if action == "install":
                            return AnkiNoteTypeInstallResult("Custom", True)
                        if action == "preset":
                            return AnkiDeckSettingsResult("Deck", "Preset", True)
                        if action == "preview":
                            return build_scan_result()
                        return DeliveryResult()
                    finally:
                        cleanups.append(action)

            deliver.side_effect = operation
            with (
                mock.patch.object(
                    gui,
                    "start_configuration_review",
                    side_effect=lambda root, read, success, error: success(mock.Mock()),
                ),
                mock.patch.object(gui, "confirm_configuration_changes", return_value=True),
                mock.patch.object(
                    tasks,
                    "run_anki_note_type_install_callbacks",
                    partial(tasks.run_anki_note_type_install_callbacks, install_fn=operation),
                ),
                mock.patch.object(
                    tasks,
                    "run_anki_deck_settings_callbacks",
                    partial(tasks.run_anki_deck_settings_callbacks, apply_fn=operation),
                ),
                mock.patch.object(
                    tasks,
                    "run_preview_scan_callbacks",
                    partial(tasks.run_preview_scan_callbacks, scan_fn=operation),
                ),
            ):
                if action == "install":
                    app.install_obsidian_definitions_note_type()
                elif action == "preset":
                    app.apply_recommended_deck_settings()
                elif action in ("sync", "export"):
                    gui.ExporterApp.begin_delivery(app, options, build_scan_result())
                elif action == "preview":
                    app.build_options_from_form = mock.Mock(return_value=options)
                    app.start_preview()
                else:
                    dialog = test_gui_missing_notes.GuiMissingNoteTests().dialog()
                    dialog.app = app
                    app._missing_review_dialog = dialog
                    app.set_busy(True)
                    dialog._run(operation, review_done, writing=action == "write")
                try:
                    self.assertTrue(entered.wait(5))
                    self.assertEqual(store.lock_path.exists(), locked)
                    if action == "dismissed review":
                        dialog.close()
                    app.close()
                    app.close()
                    app.root.dispatch()
                    self.assertEqual(app.root.destroyed, not protected)
                    if protected:
                        self.assertIn("wait", app.status_var.get())
                        self.assertEqual(store.lock_path.exists(), locked)
                        app.save_settings.assert_not_called()
                finally:
                    release.set()
                    for worker in workers:
                        worker.join(5)
                        self.assertFalse(worker.is_alive())

            app.root.dispatch()
            self.assertEqual(cleanups, [action])
            self.assertEqual(workers[0].daemon, not protected)
            self.assertFalse(store.lock_path.exists())
            self.assertEqual(app.root.destroy_count, 1)
            app.save_settings.assert_called_once()
            self.assertEqual(app.root.invalid_calls, [])
            preview.assert_not_called()
            preview_error.assert_not_called()
            if action in ("review", "dismissed review"):
                review_done.assert_not_called()
                review_dialogs.showerror.assert_not_called()
            elif action == "write":
                (review_dialogs.showerror if fail else review_done).assert_called_once()
            elif protected:
                (dialogs.showerror if fail else dialogs.showinfo).assert_called_once()

    def test_close_during_writes_and_locked_reads_waits_for_cleanup(self):
        actions = ("sync", "export", "install", "preset", "write", "review", "dismissed review")
        for action in actions:
            for fail in (False, True):
                with self.subTest(action=action, fail=fail):
                    self.run_close_scenario(action, fail)

    def test_close_drops_late_preview_callbacks_without_touching_tk(self):
        for fail in (False, True):
            with self.subTest(fail=fail):
                self.run_close_scenario("preview", fail)

    def test_failed_thread_start_reports_the_failure_and_does_not_block_close(self):
        app = build_controller()
        app.save_settings = mock.Mock()
        with (
            mock.patch.object(tasks.threading, "Thread") as thread,
            mock.patch.object(gui, "messagebox") as dialogs,
        ):
            thread.return_value.start.side_effect = RuntimeError("cannot start thread")
            app.install_obsidian_definitions_note_type()
            dialogs.showerror.assert_called_once()
            self.assertFalse(app.is_busy)
            app.close()
            self.assertTrue(app.root.destroyed)

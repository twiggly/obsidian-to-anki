import tempfile
import unittest
from pathlib import Path
from unittest import mock

from obsidian_to_anki.gui import app as gui
from obsidian_to_anki.gui import settings
from obsidian_to_anki.gui.settings import load_gui_settings, save_gui_settings
from obsidian_to_anki.sync_record import SyncRecordStore
from tests.test_gui_controller import build_controller


class GuiSettingsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / "settings.json"
        self.enterContext(mock.patch.object(settings, "DEFAULT_GUI_SETTINGS_PATH", self.path))

    def test_bad_encoding_or_json_warns_and_cannot_be_overwritten_by_an_ordinary_save(self):
        for data in (b"\xff\xfe", b'{"tags":', b"[]"):
            with self.subTest(data=data):
                self.path.write_bytes(data)
                with self.assertWarnsRegex(RuntimeWarning, "defaults"):
                    self.assertEqual(load_gui_settings(), {})
                with self.assertRaises(OSError):
                    save_gui_settings({"vault": "new"})
                self.assertEqual(self.path.read_bytes(), data)

    def test_interrupted_save_preserves_old_bytes_and_cleans_up_sibling(self):
        original = b'{"vault":"old"}\n'
        self.path.write_bytes(original)
        for operation in ("os.fsync", "os.replace"):
            with (
                self.subTest(operation=operation),
                mock.patch(operation, side_effect=OSError("disk full")) as failed,
            ):
                with self.assertRaisesRegex(OSError, "disk full"):
                    save_gui_settings({"vault": "new"})
                if operation == "os.replace":
                    source, destination = failed.call_args.args
                    self.assertEqual(Path(source).parent.resolve(), self.root.resolve())
                    self.assertEqual(Path(destination), self.path)
                    self.assertNotEqual(source, destination)
                self.assertEqual(self.path.read_bytes(), original)
                self.assertEqual(list(self.root.iterdir()), [self.path])

    def test_startup_and_close_keep_damaged_settings_until_explicit_replacement(self):
        for accept in (False, True):
            self.path.write_bytes(b"\xff")
            app = build_controller()
            app.sync_anki_option_state = mock.Mock()
            app.apply_default_settings()
            with self.subTest(accept=accept), mock.patch.object(gui, "messagebox") as dialogs:
                app.apply_saved_settings()
                dialogs.showwarning.assert_called_once()
                self.assertIn(str(self.path), dialogs.showwarning.call_args.args[1])
                self.assertFalse(app.sync_to_anki_var.get())
                self.assertEqual(app.vault_var.get(), "")
                self.assertEqual(self.path.read_bytes(), b"\xff")
                app.vault_var.set("/new-vault")
                dialogs.askyesno.return_value = accept
                app.close()
                self.assertTrue(app.root.destroyed)
                dialogs.askyesno.assert_called_once()
                self.assertEqual(dialogs.askyesno.call_args.kwargs["default"], "no")
                if accept:
                    self.assertEqual(load_gui_settings()["vault"], "/new-vault")
                else:
                    self.assertEqual(self.path.read_bytes(), b"\xff")

    def test_reset_is_explicit_and_never_touches_tracking_or_its_lock(self):
        self.enterContext(
            mock.patch(
                "obsidian_to_anki.sync_record.DEFAULT_SYNC_RECORD_PATH", self.root / "sync.json"
            )
        )
        store = SyncRecordStore()
        store.path.write_bytes(b"tracking")
        store.lock_path.write_bytes(b"lock")
        self.path.write_bytes(b"\xff")
        app = build_controller()
        app.sync_anki_option_state = mock.Mock()
        with mock.patch.object(gui, "messagebox") as dialogs:
            dialogs.askyesno.return_value = False
            app.reset_settings()
            self.assertEqual(self.path.read_bytes(), b"\xff")
            dialogs.askyesno.return_value = True
            app.reset_settings()
        self.assertFalse(self.path.exists())
        self.assertEqual(store.path.read_bytes(), b"tracking")
        self.assertEqual(store.lock_path.read_bytes(), b"lock")

    def test_save_and_load_gui_settings_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            settings_path = Path(temp_dir) / "settings.json"
            settings = {
                "vault": "/tmp/vault",
                "output": "/tmp/out.tsv",
                "write_tsv": True,
                "tag": "definition",
                "tags": ["definition", "fallacy"],
                "html_output": True,
                "italicize_quoted_text": False,
                "flatten_note_links": False,
                "duplicate_handling": "suffix",
                "include_folders": ["Lexicon"],
                "sync_to_anki": True,
                "anki_connect_url": "http://127.0.0.1:8765",
                "anki_deck": "Lexicon",
                "anki_note_type": "Basic",
                "anki_front_field": "Front",
                "anki_back_field": "Back",
                "anki_existing_notes": "update",
            }

            save_gui_settings(settings, settings_path)
            loaded_settings = load_gui_settings(settings_path)

            self.assertEqual(loaded_settings, settings)

    def test_obsolete_skip_empty_preference_is_not_restored_or_saved(self):
        self.path.write_text('{"skip_empty":false,"vault":"old"}', encoding="utf-8")
        self.assertEqual(load_gui_settings(), {"vault": "old"})
        save_gui_settings({"skip_empty": True, "vault": "new"})
        self.assertNotIn("skip_empty", self.path.read_text(encoding="utf-8"))

    def test_load_gui_settings_ignores_invalid_values(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            settings_path = Path(temp_dir) / "settings.json"
            settings_path.write_text(
                '{"vault": 3, "include_folders": ["Lexicon", 2], "sync_to_anki": true}',
                encoding="utf-8",
            )

            loaded_settings = load_gui_settings(settings_path)

            self.assertEqual(loaded_settings, {"sync_to_anki": True})

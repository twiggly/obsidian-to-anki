import unittest
from copy import deepcopy
from unittest import mock

from obsidian_to_anki.anki import sync
from obsidian_to_anki.anki.note_types import (
    OBSIDIAN_DEFINITIONS_CARD_TEMPLATES,
    OBSIDIAN_DEFINITIONS_NOTE_TYPE_NAME,
    OBSIDIAN_DEFINITIONS_STYLING,
)
from obsidian_to_anki.gui import app as gui
from obsidian_to_anki.gui import tasks
from tests.test_gui_controller import build_controller


class GuiConfigurationTests(unittest.TestCase):
    def setUp(self):
        self.app = build_controller()
        self.thread = self.enterContext(mock.patch.object(tasks.threading, "Thread"))
        self.dialogs = self.enterContext(mock.patch.object(gui, "messagebox"))
        self.confirm = self.enterContext(mock.patch.object(gui, "confirm_configuration_changes"))
        self.confirm.return_value = True
        self.templates = {
            template["Name"]: {"Front": template["Front"], "Back": template["Back"]}
            for template in OBSIDIAN_DEFINITIONS_CARD_TEMPLATES
        }
        self.templates["Word to Definition"]["Front"] = "<b>My question</b>"
        self.templates["Other"] = {"Front": "Untouched", "Back": "Untouched"}
        self.responses = {
            "getActiveProfile": "Study",
            "getMediaDirPath": "/study/media",
            "version": 6,
            "modelNames": [OBSIDIAN_DEFINITIONS_NOTE_TYPE_NAME],
            "modelFieldNames": ["Front", "Back"],
            "modelTemplates": self.templates,
            "modelStyling": {"css": ".custom {color: blue}"},
            "getDeckConfig": {
                "id": 1,
                "name": "Shared",
                "new": {"ints": [2, 8, 12], "perDay": 10},
                "untouched": 55,
            },
        }
        self.writes = []
        self.enterContext(mock.patch.object(sync, "invoke_anki_connect", self.invoke))

    def invoke(self, url, action, params=None):
        if action in self.responses:
            return deepcopy(self.responses[action])
        self.writes.append(action)
        if action == "updateModelTemplates":
            self.assertEqual(list(params["model"]["templates"]), ["Word to Definition"])
            self.templates.update(params["model"]["templates"])
        elif action == "updateModelStyling":
            self.responses["modelStyling"]["css"] = params["model"]["css"]
        elif action == "cloneDeckConfigId":
            return 99
        elif action == "saveDeckConfig":
            self.responses["getDeckConfig"] = params["config"]
            return True
        elif action == "setDeckConfigId":
            return True
        else:
            self.fail(f"Unexpected action {action}")

    def dispatch(self, *, writing=False):
        self.assertEqual(self.thread.call_args.kwargs["daemon"], not writing)
        self.thread.call_args.kwargs["target"]()
        self.app.root.after_calls.pop(0)[1]()

    def test_custom_model_cancel_displays_actual_changes_and_preserves_all_content(self):
        self.confirm.return_value = False
        self.app.install_obsidian_definitions_note_type()
        self.confirm.assert_not_called()
        self.dispatch()
        self.confirm.assert_called_once()
        details = self.confirm.call_args.args[-1]
        for text in ("Study", "Word to Definition", "My question", ".custom", ".card"):
            self.assertIn(text, details)
        for text in ("Definition to Word", "Untouched"):
            self.assertNotIn(text, details)
        self.assertFalse(self.writes)
        self.assertFalse(self.app.is_busy)
        self.assertIsNone(self.app.anki.configuration)

    def test_install_only_writes_reviewed_changes_and_a_second_install_is_a_no_op(self):
        self.app.install_obsidian_definitions_note_type()
        self.dispatch()
        self.assertFalse(self.writes)
        self.dispatch(writing=True)
        self.assertEqual(self.responses["modelStyling"]["css"], OBSIDIAN_DEFINITIONS_STYLING)
        self.app.install_obsidian_definitions_note_type()
        self.dispatch()
        self.confirm.assert_called_once()
        self.assertEqual(self.writes, ["updateModelTemplates", "updateModelStyling"])
        self.assertFalse(self.app.is_busy)
        self.assertIn("already", self.app.status_var.get().lower())

    def test_review_includes_changed_intervals_and_preserves_other_settings(self):
        self.app.apply_recommended_deck_settings()
        self.dispatch()
        details = self.confirm.call_args.args[-1]
        for text in ("Shared", "Default", "interval", "[2, 8, 12]", "[1, 4, 12]"):
            self.assertIn(text, details)
        self.assertNotIn("new cards/day", details.lower())
        self.assertFalse(self.writes)
        self.dispatch(writing=True)
        self.assertEqual(self.writes, ["cloneDeckConfigId", "saveDeckConfig", "setDeckConfigId"])
        saved = self.responses["getDeckConfig"]
        self.assertEqual(saved["new"]["ints"], [1, 4, 12])
        self.assertEqual(saved["untouched"], 55)
        self.app.apply_recommended_deck_settings()
        self.dispatch()
        self.confirm.assert_called_once()
        self.assertFalse(self.app.is_busy)
        self.assertIn("already", self.app.status_var.get().lower())

    def test_changed_model_profile_or_source_preset_blocks_approved_writes(self):
        for key, value in (
            ("modelStyling", {"css": ".newer {}"}),
            ("getActiveProfile", "Other"),
            ("getDeckConfig", dict(self.responses["getDeckConfig"], id=33)),
        ):
            with self.subTest(key=key):
                if key == "getDeckConfig":
                    self.app.apply_recommended_deck_settings()
                else:
                    self.app.install_obsidian_definitions_note_type()
                self.dispatch()
                with mock.patch.dict(self.responses, {key: value}):
                    self.dispatch(writing=True)
                self.assertFalse(self.writes)
                self.assertFalse(self.app.is_busy)
                self.assertIn("changed", self.app.status_var.get().lower())

    def test_close_during_review_discards_late_completion(self):
        self.app.save_settings = mock.Mock()
        self.app.install_obsidian_definitions_note_type()
        self.app.close()
        self.assertTrue(self.app.root.destroyed)
        self.dispatch()
        self.confirm.assert_not_called()
        self.assertFalse(self.writes)

    def test_closing_during_confirmation_does_not_start_a_write(self):
        self.app.save_settings = mock.Mock()

        def close_app(root, details):
            self.app.close()
            return True

        self.confirm.side_effect = close_app
        self.app.apply_recommended_deck_settings()
        self.dispatch()
        self.assertTrue(self.app.root.destroyed)
        self.thread.assert_called_once()
        self.assertFalse(self.writes)

    def test_profile_switch_after_clone_stops_before_save(self):
        def switch_profile(url, action, params=None):
            result = self.invoke(url, action, params)
            if action == "cloneDeckConfigId":
                self.responses["getActiveProfile"] = "Other"
            return result

        with mock.patch.object(sync, "invoke_anki_connect", switch_profile):
            self.app.apply_recommended_deck_settings()
            self.dispatch()
            self.dispatch(writing=True)
        self.assertEqual(self.writes, ["cloneDeckConfigId"])
        self.assertIn("profile changed", self.app.status_var.get())
        self.assertIn("Created the preset", self.app.status_var.get())
        self.assertFalse(self.app.is_busy)

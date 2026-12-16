import os
import sys
import unittest
from unittest.mock import Mock, patch

from obsidian_to_anki.gui.configuration import confirm_configuration_changes


class ConfigurationDialogTests(unittest.TestCase):
    def test_only_apply_confirms_and_the_full_review_is_read_only(self):
        for choice in ("close", "Cancel", "Apply Changes"):
            tk = Mock()
            root = Mock()
            details = "Current\n.custom {}\n" + "Template {{Front}}\n" * 100
            buttons = {}

            def button(parent, buttons=buttons, **kwargs):
                buttons[kwargs["text"]] = kwargs
                return Mock()

            def respond(dialog, choice=choice, buttons=buttons):
                if choice == "close":
                    dialog.destroy()
                else:
                    buttons[choice]["command"]()

            tk.ttk.Button.side_effect = button
            root.wait_window.side_effect = respond
            with self.subTest(choice=choice), patch.dict(sys.modules, {"tkinter": tk}):
                self.assertEqual(
                    confirm_configuration_changes(root, details), choice == "Apply Changes"
                )
                self.assertEqual(buttons["Cancel"]["default"], "active")
                tk.Text.return_value.insert.assert_called_once_with("1.0", details)
                tk.Text.return_value.configure.assert_any_call(state="disabled")

    @unittest.skipUnless(os.environ.get("OBSIDIAN_TK_SMOKE") == "1", "Opt-in native Tk smoke test")
    def test_native_review_apply_cancel_and_shutdown(self):
        import tkinter as tk
        from tkinter import ttk

        root = tk.Tk()
        root.withdraw()
        details = "Before\n旧\nAfter\n" + ".card { color: blue; }\n" * 100
        errors = []

        def inspect_and_act(choice):
            dialog = next(
                child for child in root.winfo_children() if isinstance(child, tk.Toplevel)
            )
            try:
                widgets = [dialog]
                for widget in widgets:
                    widgets.extend(widget.winfo_children())
                text = next(w for w in widgets if isinstance(w, tk.Text))
                self.assertEqual(text.get("1.0", "end-1c"), details)
                self.assertEqual(str(text.cget("state")), "disabled")
                self.assertTrue(text.cget("yscrollcommand"))
                buttons = {w.cget("text"): w for w in widgets if isinstance(w, ttk.Button)}
                self.assertEqual(str(buttons["Cancel"].cget("default")), "active")
                buttons[choice].invoke()
            except Exception as exc:
                errors.append(exc)
                dialog.destroy()

        try:
            for choice in ("Cancel", "Apply Changes"):
                root.after_idle(inspect_and_act, choice)
                result = confirm_configuration_changes(root, details)
                self.assertEqual(errors, [])
                self.assertEqual(result, choice == "Apply Changes")
        finally:
            root.after_idle(root.destroy)
            self.assertFalse(confirm_configuration_changes(root, details))

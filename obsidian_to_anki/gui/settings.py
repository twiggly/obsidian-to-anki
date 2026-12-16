from __future__ import annotations

import json
import os
import tempfile
import warnings
from collections.abc import Callable
from pathlib import Path

DEFAULT_GUI_SETTINGS_PATH = Path.home() / ".obsidian-to-anki-gui.json"
DEFAULT_OUTPUT_PATH = str(Path.home() / "Desktop" / "obsidian-to-anki.tsv")
DEFAULT_TARGET_TAG = ""
DEFAULT_ANKI_CONNECT_URL = "http://127.0.0.1:8765"
DEFAULT_ANKI_DECK = "Default"
DEFAULT_ANKI_NOTE_TYPE = "Basic"
DEFAULT_ANKI_FRONT_FIELD = "Front"
DEFAULT_ANKI_BACK_FIELD = "Back"
DEFAULT_ANKI_EXISTING_NOTES = "update"
DEFAULT_DUPLICATE_HANDLING = "error"
DEFAULT_FLATTEN_NOTE_LINKS = False

_SCALAR_SETTINGS = {
    "vault": ("vault_var", ""),
    "output": ("output_var", DEFAULT_OUTPUT_PATH),
    "write_tsv": ("write_tsv_var", False),
    "tag": ("tag_var", DEFAULT_TARGET_TAG),
    "html_output": ("html_var", False),
    "italicize_quoted_text": ("quoted_italic_var", False),
    "flatten_note_links": ("flatten_note_links_var", DEFAULT_FLATTEN_NOTE_LINKS),
    "duplicate_handling": ("duplicate_handling_var", DEFAULT_DUPLICATE_HANDLING),
    "sync_to_anki": ("sync_to_anki_var", False),
    "anki_connect_url": ("anki_connect_url_var", DEFAULT_ANKI_CONNECT_URL),
    "anki_deck": ("anki_deck_var", DEFAULT_ANKI_DECK),
    "anki_note_type": ("anki_note_type_var", DEFAULT_ANKI_NOTE_TYPE),
    "anki_front_field": ("anki_front_field_var", DEFAULT_ANKI_FRONT_FIELD),
    "anki_back_field": ("anki_back_field_var", DEFAULT_ANKI_BACK_FIELD),
    "anki_existing_notes": ("anki_existing_notes_var", DEFAULT_ANKI_EXISTING_NOTES),
}
GUI_SETTINGS_KEYS = {
    **{key: type(default) for key, (_, default) in _SCALAR_SETTINGS.items()},
    "tags": list,
    "include_folders": list,
}


def gui_settings_path(path: Path | None = None) -> Path:
    return path or DEFAULT_GUI_SETTINGS_PATH


def sanitize_gui_settings(raw_settings: object) -> dict[str, object]:
    if not isinstance(raw_settings, dict):
        return {}

    sanitized: dict[str, object] = {}
    for key, expected_type in GUI_SETTINGS_KEYS.items():
        value = raw_settings.get(key)
        if expected_type is list:
            if isinstance(value, list) and all(isinstance(item, str) for item in value):
                sanitized[key] = list(value)
            continue
        if isinstance(value, expected_type):
            sanitized[key] = value
    return sanitized


class DamagedSettingsError(OSError):
    """Saving over damaged preferences requires an explicit recovery choice."""


def _read_settings(path: Path) -> dict[str, object]:
    try:
        raw_settings = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (ValueError, RecursionError) as exc:
        raise DamagedSettingsError(f"Invalid UTF-8 or JSON in {path}.") from exc
    if not isinstance(raw_settings, dict):
        raise DamagedSettingsError(f"Expected a settings object in {path}.")
    return sanitize_gui_settings(raw_settings)


def load_gui_settings(
    path: Path | None = None, *, on_warning: Callable[[str], None] | None = None
) -> dict[str, object]:
    try:
        return _read_settings(gui_settings_path(path))
    except OSError as exc:
        message = f"Could not load saved settings. {exc} Using defaults. The file was kept."
        if on_warning is None:
            warnings.warn(message, RuntimeWarning, stacklevel=2)
        else:
            on_warning(message)
        return {}


def save_gui_settings(
    settings: dict[str, object], path: Path | None = None, *, replace_damaged: bool = False
) -> Path:
    resolved_path = gui_settings_path(path)
    # Check again at save time, including damage that occurred while the GUI was open.
    if not replace_damaged:
        _read_settings(resolved_path)
    fd, temporary = tempfile.mkstemp(prefix=resolved_path.name + ".", dir=resolved_path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(sanitize_gui_settings(settings), stream, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, resolved_path)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return resolved_path


def delete_gui_settings(path: Path | None = None) -> None:
    resolved_path = gui_settings_path(path)
    try:
        resolved_path.unlink()
    except FileNotFoundError:
        return

from __future__ import annotations

from typing import TYPE_CHECKING

from ..common import duplicate_handling_display_label
from .refresh import AnkiState
from .settings import _SCALAR_SETTINGS
from .settings import DEFAULT_ANKI_BACK_FIELD as DEFAULT_ANKI_BACK_FIELD
from .settings import DEFAULT_ANKI_CONNECT_URL as DEFAULT_ANKI_CONNECT_URL
from .settings import DEFAULT_ANKI_DECK as DEFAULT_ANKI_DECK
from .settings import DEFAULT_ANKI_EXISTING_NOTES as DEFAULT_ANKI_EXISTING_NOTES
from .settings import DEFAULT_ANKI_FRONT_FIELD as DEFAULT_ANKI_FRONT_FIELD
from .settings import DEFAULT_ANKI_NOTE_TYPE as DEFAULT_ANKI_NOTE_TYPE
from .settings import DEFAULT_DUPLICATE_HANDLING as DEFAULT_DUPLICATE_HANDLING
from .settings import DEFAULT_FLATTEN_NOTE_LINKS as DEFAULT_FLATTEN_NOTE_LINKS
from .settings import DEFAULT_OUTPUT_PATH as DEFAULT_OUTPUT_PATH
from .settings import DEFAULT_TARGET_TAG as DEFAULT_TARGET_TAG

if TYPE_CHECKING:
    import tkinter as tk

    from .interfaces import WindowBindings


DEFAULT_STATUS_MESSAGE = (
    "Choose a vault folder, then turn on Output TSV or enable direct Anki sync."
)
ANKI_FOCUS_REFRESH_DELAY_MS = 200
ANKI_POLL_REFRESH_INTERVAL_MS = 15000


def configure_root_window(root: tk.Tk) -> None:
    root.title("Obsidian to Anki")
    root.geometry("800x560")
    root.minsize(600, 560)


def initialize_form_variables(app: WindowBindings, tk_module: object) -> None:
    for variable_name, default in _SCALAR_SETTINGS.values():
        variable_type = tk_module.BooleanVar if isinstance(default, bool) else tk_module.StringVar
        setattr(app, variable_name, variable_type(value=default))
    app.duplicate_handling_display_var = tk_module.StringVar(
        value=duplicate_handling_display_label(DEFAULT_DUPLICATE_HANDLING)
    )
    app.anki_connection_var = tk_module.StringVar(value="Sync off")
    app.status_var = tk_module.StringVar(value=DEFAULT_STATUS_MESSAGE)
    app.status_details_var = tk_module.StringVar(value="Show Details")


def initialize_runtime_state(app: WindowBindings) -> None:
    app._closing = False
    app.anki = AnkiState()
    app.is_busy = False
    app.status_details_visible = False
    app._missing_review_dialog = None
    app.selected_tags = []
    app.folder_filters = []
    app.folder_filter_remove_buttons = []
    app.selected_tag_remove_buttons = []

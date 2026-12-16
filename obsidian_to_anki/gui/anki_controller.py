from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from ..models import AnkiCatalog, AnkiFieldCatalog, ExportError
from .refresh import Refresh, RefreshRequest
from .state import report_gui_error

if TYPE_CHECKING:
    from .interfaces import RefreshHost


def invalidate_anki_refreshes(app: RefreshHost, *, fields_only: bool = False) -> None:
    app.anki.invalidate(fields_only=fields_only)


def _observe_url(app: RefreshHost, url: str) -> None:
    if app.anki.observed_url is not None and app.anki.observed_url != url:
        invalidate_anki_refreshes(app)
    app.anki.observed_url = url


def _observe_note_type(app: RefreshHost, note_type: str) -> None:
    if app.anki.observed_note_type is not None and app.anki.observed_note_type != note_type:
        invalidate_anki_refreshes(app, fields_only=True)
    app.anki.observed_note_type = note_type


def _guard_refresh_callback(
    app: RefreshHost,
    refresh: Refresh,
    request: RefreshRequest,
    normalize_url: Callable[[str], str],
    callback: Callable[..., None],
) -> Callable[..., None]:
    def complete(*args: object, **kwargs: object) -> None:
        # An obsolete completion must never release a newer request's loading flag.
        if app._closing or refresh.pending is not request:
            return
        try:
            current_url = normalize_url(app.anki_connect_url_var.get())
        except ExportError:
            current_url = None
        if (
            not app.sync_to_anki_var.get()
            or current_url != request.url
            or (
                request.note_type is not None
                and app.anki_note_type_var.get().strip() != request.note_type
            )
        ):
            refresh.pending = None
            return
        callback(*args, **kwargs)

    return complete


def set_anki_connection_status(app: RefreshHost, status: str) -> None:
    status_map = {
        "off": ("Sync off", "AnkiOff.TLabel"),
        "loading": ("Checking…", "AnkiPending.TLabel"),
        "connected": ("Connected", "AnkiConnected.TLabel"),
        "error": ("Connection failed", "AnkiError.TLabel"),
    }
    text, style_name = status_map.get(status, status_map["off"])
    app.anki_connection_var.set(text)
    app.anki_connection_indicator.configure(style=style_name)


def sync_anki_option_state(
    app: RefreshHost,
    apply_widget_state: Callable[[bool, object], None],
) -> None:
    sync_enabled = app.sync_to_anki_var.get()
    apply_widget_state(
        sync_enabled,
        [
            app.anki_connect_url_entry,
            app.anki_deck_combobox,
            app.anki_note_type_combobox,
            app.anki_front_field_combobox,
            app.anki_back_field_combobox,
            app.anki_existing_notes_combobox,
            app.install_note_type_button,
            app.apply_deck_settings_button,
        ],
    )
    if sync_enabled:
        app.start_anki_connection_polling()
        if app.anki.catalog.loaded is not None:
            app.set_anki_connection_status("connected")
        app.refresh_anki_catalog_if_needed()
    else:
        invalidate_anki_refreshes(app)
        app.cancel_anki_connection_refresh()
        app.stop_anki_connection_polling()
        app.set_anki_connection_status("off")


def refresh_anki_catalog_if_needed(
    app: RefreshHost,
    normalize_anki_connect_url: Callable[[str], str],
) -> None:
    if app._closing or not app.sync_to_anki_var.get():
        return
    try:
        normalized_url = normalize_anki_connect_url(app.anki_connect_url_var.get())
    except ExportError:
        invalidate_anki_refreshes(app)
        return
    _observe_url(app, normalized_url)
    if RefreshRequest(normalized_url) == app.anki.catalog.loaded:
        app.refresh_anki_fields_if_needed()
        return
    app.refresh_anki_catalog(show_error_dialog=False)


def refresh_anki_fields_if_needed(
    app: RefreshHost,
    normalize_anki_connect_url: Callable[[str], str],
) -> None:
    if app._closing or not app.sync_to_anki_var.get():
        return
    note_type_name = app.anki_note_type_var.get().strip()
    _observe_note_type(app, note_type_name)
    if not note_type_name:
        return
    try:
        normalized_url = normalize_anki_connect_url(app.anki_connect_url_var.get())
    except ExportError:
        invalidate_anki_refreshes(app)
        return
    _observe_url(app, normalized_url)
    if app.anki.fields.loaded == RefreshRequest(normalized_url, note_type_name):
        return
    app.refresh_anki_fields(note_type_name=note_type_name, show_error_dialog=False)


def refresh_anki_catalog(
    app: RefreshHost,
    normalize_anki_connect_url: Callable[[str], str],
    start_anki_catalog_refresh: Callable[..., None],
    messagebox_module: object,
    *,
    show_error_dialog: bool = True,
    quiet: bool = False,
) -> None:
    if app._closing or app.is_busy or not app.sync_to_anki_var.get():
        return

    try:
        normalized_url = normalize_anki_connect_url(app.anki_connect_url_var.get())
    except ExportError as exc:
        invalidate_anki_refreshes(app)
        app.set_anki_connection_status("error")
        report_gui_error(
            app,
            str(exc),
            title="Anki refresh failed",
            messagebox_module=messagebox_module,
            show_error_dialog=show_error_dialog,
            quiet=quiet,
        )
        return
    _observe_url(app, normalized_url)
    if app.anki.catalog.loading:
        return
    app.anki.connection.pending = None
    request = app.anki.catalog.begin(normalized_url)
    if not quiet:
        app.set_anki_connection_status("loading")
        app.status_var.set("Loading Anki decks and note types…")
        app.log("Loading deck and note type lists from AnkiConnect.")
    start_anki_catalog_refresh(
        app.root,
        normalized_url,
        _guard_refresh_callback(
            app,
            app.anki.catalog,
            request,
            normalize_anki_connect_url,
            lambda catalog: app.finish_anki_catalog_refresh_success(catalog, quiet=quiet),
        ),
        _guard_refresh_callback(
            app,
            app.anki.catalog,
            request,
            normalize_anki_connect_url,
            lambda error_message, details=None: app.finish_anki_catalog_refresh_error(
                error_message,
                details,
                show_error_dialog=show_error_dialog,
                quiet=quiet,
            ),
        ),
    )


def refresh_anki_connection(
    app: RefreshHost,
    normalize_anki_connect_url: Callable[[str], str],
    start_anki_connection_check: Callable[..., None],
    messagebox_module: object,
    *,
    show_error_dialog: bool = True,
    quiet: bool = False,
) -> None:
    if app._closing or app.is_busy or not app.sync_to_anki_var.get():
        return

    try:
        normalized_url = normalize_anki_connect_url(app.anki_connect_url_var.get())
    except ExportError as exc:
        invalidate_anki_refreshes(app)
        app.set_anki_connection_status("error")
        report_gui_error(
            app,
            str(exc),
            title="Anki refresh failed",
            messagebox_module=messagebox_module,
            show_error_dialog=show_error_dialog,
            quiet=quiet,
        )
        return
    _observe_url(app, normalized_url)
    if app.anki.catalog.loading or app.anki.connection.loading:
        return
    request = app.anki.connection.begin(normalized_url)
    if not quiet:
        app.set_anki_connection_status("loading")
        app.status_var.set("Checking Anki availability…")
        app.log("Checking whether AnkiConnect is available.")
    start_anki_connection_check(
        app.root,
        normalized_url,
        _guard_refresh_callback(
            app,
            app.anki.connection,
            request,
            normalize_anki_connect_url,
            lambda: app.finish_anki_connection_check_success(normalized_url, quiet=quiet),
        ),
        _guard_refresh_callback(
            app,
            app.anki.connection,
            request,
            normalize_anki_connect_url,
            lambda error_message, details=None: app.finish_anki_connection_check_error(
                error_message,
                details,
                show_error_dialog=show_error_dialog,
                quiet=quiet,
            ),
        ),
    )


def refresh_anki_fields(
    app: RefreshHost,
    normalize_anki_connect_url: Callable[[str], str],
    start_anki_field_catalog_refresh: Callable[..., None],
    messagebox_module: object,
    *,
    note_type_name: str | None = None,
    show_error_dialog: bool = True,
) -> None:
    if app._closing or app.is_busy or not app.sync_to_anki_var.get():
        return

    resolved_note_type = (note_type_name or app.anki_note_type_var.get()).strip()
    _observe_note_type(app, resolved_note_type)
    if not resolved_note_type:
        return
    try:
        normalized_url = normalize_anki_connect_url(app.anki_connect_url_var.get())
    except ExportError as exc:
        invalidate_anki_refreshes(app)
        report_gui_error(
            app,
            str(exc),
            title="Anki field refresh failed",
            messagebox_module=messagebox_module,
            show_error_dialog=show_error_dialog,
        )
        return
    _observe_url(app, normalized_url)
    if app.anki.fields.loading:
        return
    request = app.anki.fields.begin(normalized_url, resolved_note_type)
    app.status_var.set(f"Loading fields for note type '{resolved_note_type}'…")
    app.log(f"Loading Anki field names for note type '{resolved_note_type}'.")
    start_anki_field_catalog_refresh(
        app.root,
        normalized_url,
        resolved_note_type,
        _guard_refresh_callback(
            app,
            app.anki.fields,
            request,
            normalize_anki_connect_url,
            app.finish_anki_field_refresh_success,
        ),
        _guard_refresh_callback(
            app,
            app.anki.fields,
            request,
            normalize_anki_connect_url,
            lambda error_message, details=None: app.finish_anki_field_refresh_error(
                error_message,
                details,
                show_error_dialog=show_error_dialog,
            ),
        ),
    )


def finish_anki_catalog_refresh_success(
    app: RefreshHost,
    catalog: AnkiCatalog,
    set_combobox_choices: Callable[[object, object, str], str],
    *,
    quiet: bool = False,
) -> None:
    app.anki.catalog.succeed()
    set_combobox_choices(app.anki_deck_combobox, catalog.deck_names, app.anki_deck_var.get())
    set_combobox_choices(
        app.anki_note_type_combobox,
        catalog.note_type_names,
        app.anki_note_type_var.get(),
    )
    app.set_anki_connection_status("connected")
    loaded_message = f"Loaded {len(catalog.deck_names)} decks and {len(catalog.note_type_names)} note types from AnkiConnect."
    if not quiet:
        app.status_var.set(loaded_message)
        app.log(loaded_message)
    app.refresh_anki_fields_if_needed()


def finish_anki_catalog_refresh_error(
    app: RefreshHost,
    error_message: str,
    details: str | None,
    messagebox_module: object,
    *,
    show_error_dialog: bool = True,
    quiet: bool = False,
) -> None:
    invalidate_anki_refreshes(app)
    app.set_anki_connection_status("error")
    report_gui_error(
        app,
        error_message,
        details,
        title="Anki refresh failed",
        messagebox_module=messagebox_module,
        show_error_dialog=show_error_dialog,
        quiet=quiet,
    )


def finish_anki_connection_check_success(
    app: RefreshHost,
    normalized_url: str,
    *,
    quiet: bool = False,
) -> None:
    app.anki.connection.succeed()
    app.set_anki_connection_status("connected")
    if app.anki.catalog.loaded != RefreshRequest(normalized_url):
        app.refresh_anki_catalog(show_error_dialog=False, quiet=True)
        return
    if not quiet:
        app.status_var.set("Connected to AnkiConnect.")
        app.log("Connected to AnkiConnect.")


def finish_anki_connection_check_error(
    app: RefreshHost,
    error_message: str,
    details: str | None,
    messagebox_module: object,
    *,
    show_error_dialog: bool = True,
    quiet: bool = False,
) -> None:
    invalidate_anki_refreshes(app)
    app.set_anki_connection_status("error")
    report_gui_error(
        app,
        error_message,
        details,
        title="Anki refresh failed",
        messagebox_module=messagebox_module,
        show_error_dialog=show_error_dialog,
        quiet=quiet,
    )


def finish_anki_field_refresh_success(
    app: RefreshHost,
    field_catalog: AnkiFieldCatalog,
    set_anki_field_choices: Callable[[object, object, object, str, str], tuple[str, str]],
) -> None:
    app.anki.fields.succeed()
    set_anki_field_choices(
        app.anki_front_field_combobox,
        app.anki_back_field_combobox,
        field_catalog.field_names,
        app.anki_front_field_var.get(),
        app.anki_back_field_var.get(),
    )
    loaded_message = f"Loaded {len(field_catalog.field_names)} fields for note type '{field_catalog.note_type_name}'."
    app.status_var.set(loaded_message)
    app.log(loaded_message)


def finish_anki_field_refresh_error(
    app: RefreshHost,
    error_message: str,
    details: str | None,
    messagebox_module: object,
    *,
    show_error_dialog: bool = True,
) -> None:
    app.anki.fields.clear()
    report_gui_error(
        app,
        error_message,
        details,
        title="Anki field refresh failed",
        messagebox_module=messagebox_module,
        show_error_dialog=show_error_dialog,
    )

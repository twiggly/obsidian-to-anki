"""Tk bindings and the parts of the window used by each controller."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    import tkinter as tk
    from tkinter import ttk

    from ..models import (
        AnkiCatalog,
        AnkiFieldCatalog,
        AnkiPreflightResult,
        AnkiPreflightSummary,
        DeliveryResult,
        ExportOptions,
        ScanResult,
    )
    from .missing_notes import MissingNotesDialog
    from .refresh import AnkiState


class FormVariables(Protocol):
    vault_var: tk.StringVar
    output_var: tk.StringVar
    write_tsv_var: tk.BooleanVar
    tag_var: tk.StringVar
    html_var: tk.BooleanVar
    quoted_italic_var: tk.BooleanVar
    flatten_note_links_var: tk.BooleanVar
    duplicate_handling_var: tk.StringVar
    sync_to_anki_var: tk.BooleanVar
    anki_connect_url_var: tk.StringVar
    anki_deck_var: tk.StringVar
    anki_note_type_var: tk.StringVar
    anki_front_field_var: tk.StringVar
    anki_back_field_var: tk.StringVar
    anki_existing_notes_var: tk.StringVar


class WindowBindings(FormVariables):
    """Attributes supplied by the Tk widget builders and bootstrap."""

    anki: AnkiState
    _closing: bool
    _missing_review_dialog: MissingNotesDialog | None
    is_busy: bool
    status_details_visible: bool
    selected_tags: list[str]
    folder_filters: list[str]
    selected_tag_remove_buttons: list[object]
    folder_filter_remove_buttons: list[object]
    duplicate_handling_display_var: tk.StringVar
    anki_connection_var: tk.StringVar
    status_var: tk.StringVar
    status_details_var: tk.StringVar
    output_tsv_checkbutton: ttk.Checkbutton
    output_entry: ttk.Entry
    output_button: ttk.Button
    tag_combobox: ttk.Combobox
    selected_tags_container: tk.Frame
    tag_scan_button: ttk.Button
    folder_filters_container: tk.Frame
    add_folder_button: ttk.Button
    html_checkbutton: ttk.Checkbutton
    quoted_italic_checkbutton: ttk.Checkbutton
    flatten_note_links_checkbutton: ttk.Checkbutton
    duplicate_handling_combobox: ttk.Combobox
    sync_to_anki_checkbutton: ttk.Checkbutton
    anki_connection_indicator: ttk.Label
    anki_deck_combobox: ttk.Combobox
    anki_note_type_combobox: ttk.Combobox
    anki_front_field_combobox: ttk.Combobox
    anki_back_field_combobox: ttk.Combobox
    anki_existing_notes_combobox: ttk.Combobox
    install_note_type_button: ttk.Button
    apply_deck_settings_button: ttk.Button
    review_missing_notes_button: ttk.Button
    anki_connect_url_entry: ttk.Entry
    reset_button: ttk.Button
    preview_button: ttk.Button
    status_toggle_button: ttk.Button
    log_widget: tk.Text


class StatusHost(Protocol):
    status_var: tk.StringVar

    def log(self, message: str) -> None: ...


class TaskHost(StatusHost, Protocol):
    root: tk.Tk
    is_busy: bool
    _closing: bool

    def set_busy(self, busy: bool) -> None: ...


class Selections(Protocol):
    def get_selected_tags_from_listbox(self) -> list[str]: ...
    def get_folder_filters_from_listbox(self) -> list[str]: ...


class FormInputs(FormVariables, Selections, Protocol):
    pass


class SelectionEditor(Selections, Protocol):
    def set_selected_tags_in_listbox(self, tags: list[str]) -> None: ...
    def set_folder_filters_in_listbox(self, folder_filters: list[str]) -> None: ...


class SettingsHost(FormVariables, SelectionEditor, StatusHost, Protocol):
    anki: AnkiState
    duplicate_handling_display_var: tk.StringVar
    status_details_var: tk.StringVar
    status_details_visible: bool
    log_widget: tk.Text

    def sync_anki_option_state(self) -> None: ...
    def sync_html_option_state(self) -> None: ...
    def sync_output_option_state(self) -> None: ...


class SelectionHost(SelectionEditor, TaskHost, Protocol):
    tag_var: tk.StringVar
    vault_var: tk.StringVar
    selected_tags: list[str]
    folder_filters: list[str]
    selected_tag_remove_buttons: list[object]
    folder_filter_remove_buttons: list[object]
    tag_combobox: ttk.Combobox
    selected_tags_container: tk.Frame
    folder_filters_container: tk.Frame

    def remove_tag(self, tag: str) -> None: ...
    def remove_folder_filter(self, folder_filter: str) -> None: ...
    def finish_tag_scan_error(self, error_message: str, details: str | None = None) -> None: ...
    def finish_tag_scan_success(self, tag_names: tuple[str, ...]) -> None: ...


class RefreshHost(TaskHost, Protocol):
    anki: AnkiState
    sync_to_anki_var: tk.BooleanVar
    anki_connect_url_var: tk.StringVar
    anki_connection_var: tk.StringVar
    anki_deck_var: tk.StringVar
    anki_note_type_var: tk.StringVar
    anki_front_field_var: tk.StringVar
    anki_back_field_var: tk.StringVar
    anki_connection_indicator: ttk.Label
    anki_deck_combobox: ttk.Combobox
    anki_note_type_combobox: ttk.Combobox
    anki_front_field_combobox: ttk.Combobox
    anki_back_field_combobox: ttk.Combobox
    anki_existing_notes_combobox: ttk.Combobox
    install_note_type_button: ttk.Button
    apply_deck_settings_button: ttk.Button
    anki_connect_url_entry: ttk.Entry

    def set_anki_connection_status(self, status: str) -> None: ...
    def start_anki_connection_polling(self) -> None: ...
    def stop_anki_connection_polling(self) -> None: ...
    def cancel_anki_connection_refresh(self) -> None: ...
    def refresh_anki_catalog_if_needed(self) -> None: ...
    def refresh_anki_fields_if_needed(self) -> None: ...
    def refresh_anki_catalog(self, show_error_dialog: bool = True, quiet: bool = False) -> None: ...
    def refresh_anki_fields(
        self, note_type_name: str | None = None, show_error_dialog: bool = True
    ) -> None: ...
    def finish_anki_catalog_refresh_success(
        self, catalog: AnkiCatalog, *, quiet: bool = False
    ) -> None: ...
    def finish_anki_catalog_refresh_error(
        self,
        error_message: str,
        details: str | None = None,
        *,
        show_error_dialog: bool = True,
        quiet: bool = False,
    ) -> None: ...
    def finish_anki_connection_check_success(
        self, normalized_url: str, *, quiet: bool = False
    ) -> None: ...
    def finish_anki_connection_check_error(
        self,
        error_message: str,
        details: str | None = None,
        *,
        show_error_dialog: bool = True,
        quiet: bool = False,
    ) -> None: ...
    def finish_anki_field_refresh_success(self, field_catalog: AnkiFieldCatalog) -> None: ...
    def finish_anki_field_refresh_error(
        self, error_message: str, details: str | None = None, *, show_error_dialog: bool = True
    ) -> None: ...


class ReviewButtonHost(Protocol):
    _closing: bool
    is_busy: bool
    vault_var: tk.StringVar
    anki_connection_var: tk.StringVar
    sync_to_anki_var: tk.BooleanVar
    review_missing_notes_button: ttk.Button


class ReviewHost(FormInputs, TaskHost, Protocol):
    anki: AnkiState
    _missing_review_dialog: MissingNotesDialog | None

    def cancel_anki_connection_refresh(self) -> None: ...


class DeliveryHost(ReviewButtonHost, SelectionEditor, TaskHost, Protocol):
    log_widget: tk.Text
    preview_button: ttk.Button
    reset_button: ttk.Button
    tag_scan_button: ttk.Button
    add_folder_button: ttk.Button
    install_note_type_button: ttk.Button
    apply_deck_settings_button: ttk.Button

    def build_options_from_form(self) -> ExportOptions | None: ...
    def begin_delivery(
        self,
        options: ExportOptions,
        scan_result: ScanResult,
        anki_preflight_result: AnkiPreflightResult | None = None,
    ) -> None: ...
    def finish_preview_success(
        self,
        options: ExportOptions,
        scan_result: ScanResult,
        anki_preflight_summary: AnkiPreflightSummary | None = None,
        anki_preflight_error: str | None = None,
        anki_preflight_result: AnkiPreflightResult | None = None,
    ) -> None: ...
    def finish_preview_error(self, error_message: str, details: str | None = None) -> None: ...
    def finish_delivery_success(
        self, options: ExportOptions, scan_result: ScanResult, delivery_result: DeliveryResult
    ) -> None: ...
    def finish_delivery_error(self, error_message: str, details: str | None = None) -> None: ...

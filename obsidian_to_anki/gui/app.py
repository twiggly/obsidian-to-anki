from __future__ import annotations

import sys
from collections.abc import Callable, Sequence
from dataclasses import replace
from functools import partial
from typing import TYPE_CHECKING

from ..anki.configuration import ConfigurationPlan
from ..anki.deck_settings import (
    recommended_deck_settings_preset_name as recommended_deck_settings_preset_name,
)
from ..anki.sync import normalize_anki_connect_url, review_deck_settings, review_note_type_install
from ..common import (
    duplicate_handling_display_label,
    duplicate_handling_from_display,
    format_target_tags,
)
from ..models import (
    AnkiCatalog,
    AnkiDeckSettingsResult,
    AnkiFieldCatalog,
    AnkiNoteTypeInstallResult,
    AnkiPreflightResult,
    AnkiPreflightSummary,
    DeliveryResult,
    ExportError,
    ExportOptions,
    ScanResult,
)
from ..reporting import delivery_complete_message, timing_breakdown_lines
from .anki_controller import (
    finish_anki_catalog_refresh_error as finish_anki_catalog_refresh_error_helper,
)
from .anki_controller import (
    finish_anki_catalog_refresh_success as finish_anki_catalog_refresh_success_helper,
)
from .anki_controller import (
    finish_anki_connection_check_error as finish_anki_connection_check_error_helper,
)
from .anki_controller import (
    finish_anki_connection_check_success as finish_anki_connection_check_success_helper,
)
from .anki_controller import (
    finish_anki_field_refresh_error as finish_anki_field_refresh_error_helper,
)
from .anki_controller import (
    finish_anki_field_refresh_success as finish_anki_field_refresh_success_helper,
)
from .anki_controller import invalidate_anki_refreshes
from .anki_controller import (
    refresh_anki_catalog as refresh_anki_catalog_helper,
)
from .anki_controller import (
    refresh_anki_catalog_if_needed as refresh_anki_catalog_if_needed_helper,
)
from .anki_controller import (
    refresh_anki_connection as refresh_anki_connection_helper,
)
from .anki_controller import (
    refresh_anki_fields as refresh_anki_fields_helper,
)
from .anki_controller import (
    refresh_anki_fields_if_needed as refresh_anki_fields_if_needed_helper,
)
from .anki_controller import (
    set_anki_connection_status as set_anki_connection_status_helper,
)
from .anki_controller import (
    sync_anki_option_state as sync_anki_option_state_helper,
)
from .bootstrap import (
    ANKI_FOCUS_REFRESH_DELAY_MS,
    ANKI_POLL_REFRESH_INTERVAL_MS,
    DEFAULT_ANKI_BACK_FIELD,
    DEFAULT_ANKI_CONNECT_URL,
    DEFAULT_ANKI_DECK,
    DEFAULT_ANKI_EXISTING_NOTES,
    DEFAULT_ANKI_FRONT_FIELD,
    DEFAULT_ANKI_NOTE_TYPE,
    DEFAULT_DUPLICATE_HANDLING,
    DEFAULT_FLATTEN_NOTE_LINKS,
    DEFAULT_OUTPUT_PATH,
    DEFAULT_STATUS_MESSAGE,
    DEFAULT_TARGET_TAG,
    configure_root_window,
    initialize_form_variables,
    initialize_runtime_state,
)
from .configuration import confirm_configuration_changes
from .delivery_controller import (
    begin_delivery as begin_delivery_helper,
)
from .delivery_controller import (
    finish_delivery_error as finish_delivery_error_helper,
)
from .delivery_controller import (
    finish_delivery_success as finish_delivery_success_helper,
)
from .delivery_controller import (
    finish_preview_error as finish_preview_error_helper,
)
from .delivery_controller import (
    finish_preview_success as finish_preview_success_helper,
)
from .delivery_controller import (
    log as log_helper,
)
from .delivery_controller import (
    set_busy as set_busy_helper,
)
from .delivery_controller import (
    start_preview as start_preview_helper,
)
from .interfaces import WindowBindings
from .logic import (
    ExportForm,
    FormValidationError,
    build_tag_scan_request,
    delivery_action_label,
    delivery_complete_title,
    delivery_progress_message,
    duplicate_front_warning_message,
    export_no_cards_message,
    preview_no_matches_message,
    preview_ready_message,
)
from .missing_notes import open_missing_notes, sync_review_button_state
from .preview import show_preview_dialog
from .refresh import RefreshRequest
from .selection_controller import (
    add_folder_filter as add_folder_filter_helper,
)
from .selection_controller import (
    add_selected_tag as add_selected_tag_helper,
)
from .selection_controller import (
    finish_tag_scan_error as finish_tag_scan_error_helper,
)
from .selection_controller import (
    finish_tag_scan_success as finish_tag_scan_success_helper,
)
from .selection_controller import (
    remove_folder_filter as remove_folder_filter_helper,
)
from .selection_controller import (
    remove_tag as remove_tag_helper,
)
from .selection_controller import (
    scan_vault_tags as scan_vault_tags_helper,
)
from .selection_controller import (
    set_folder_filters as set_folder_filters_helper,
)
from .selection_controller import (
    set_selected_tags as set_selected_tags_helper,
)
from .settings import (
    DamagedSettingsError,
    delete_gui_settings,
    load_gui_settings,
    save_gui_settings,
)
from .state import (
    apply_default_settings as apply_default_settings_helper,
)
from .state import (
    apply_saved_settings as apply_saved_settings_helper,
)
from .state import (
    collect_settings as collect_settings_helper,
)
from .state import report_gui_error
from .state import (
    sync_status_details_visibility as sync_status_details_visibility_helper,
)
from .tasks import (
    shutdown_tasks,
    start_anki_catalog_refresh,
    start_anki_connection_check,
    start_anki_deck_settings_update,
    start_anki_field_catalog_refresh,
    start_anki_note_type_install,
    start_configuration_review,
    start_delivery,
    start_preview_scan,
    start_tag_catalog_scan,
)
from .view import (
    add_folder_filter_from_dialog,
    append_unique_value,
    build_main_window,
    choose_output,
    choose_vault,
    set_anki_field_choices,
    set_combobox_choices,
    sync_anki_option_state,
    sync_html_option_state,
    sync_output_option_state,
)
from .view import (
    append_folder_filter as append_folder_filter,
)
from .view import (
    get_folder_filters as get_folder_filters,
)
from .widgets import render_tag_chips

if TYPE_CHECKING:
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
else:
    try:
        import tkinter as tk
        from tkinter import filedialog, messagebox, ttk
    except ImportError:
        tk = None
        filedialog = None
        messagebox = None
        ttk = None


def remove_folder_filters(
    existing_filters: Sequence[str], selected_indexes: Sequence[int]
) -> list[str]:
    selected = {index for index in selected_indexes if 0 <= index < len(existing_filters)}
    return [value for index, value in enumerate(existing_filters) if index not in selected]


def get_combobox_values(combobox: object) -> tuple[str, ...]:
    try:
        values = combobox.cget("values")
    except Exception:
        values = getattr(combobox, "values", ())

    if isinstance(values, tuple):
        return values
    if isinstance(values, list):
        return tuple(values)
    if isinstance(values, str):
        tk_obj = getattr(combobox, "tk", None)
        if tk_obj is not None and hasattr(tk_obj, "splitlist"):
            try:
                return tuple(tk_obj.splitlist(values))
            except Exception:
                pass
        return (values,) if values else ()
    return ()


class ExporterApp(WindowBindings):
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        configure_root_window(self.root)
        initialize_form_variables(self, tk)
        initialize_runtime_state(self)

        self.build_ui()
        self.apply_default_settings()
        self.apply_saved_settings()
        self.root.protocol("WM_DELETE_WINDOW", self.close)

    def build_ui(self) -> None:
        build_main_window(self)
        for variable in (self.vault_var, self.sync_to_anki_var, self.anki_connection_var):
            variable.trace_add("write", lambda *_: sync_review_button_state(self))
        sync_review_button_state(self)
        self.sync_status_details_visibility()
        if hasattr(self.root, "bind"):
            self.root.bind("<FocusIn>", self.on_root_focus, add="+")

    def apply_default_settings(self) -> None:
        dialog = getattr(self, "_missing_review_dialog", None)
        if dialog is not None:
            dialog.close(force=True)
        invalidate_anki_refreshes(self)
        apply_default_settings_helper(
            self,
            default_output_path=DEFAULT_OUTPUT_PATH,
            default_target_tag=DEFAULT_TARGET_TAG,
            default_duplicate_handling=DEFAULT_DUPLICATE_HANDLING,
            default_flatten_note_links=DEFAULT_FLATTEN_NOTE_LINKS,
            default_anki_connect_url=DEFAULT_ANKI_CONNECT_URL,
            default_anki_deck=DEFAULT_ANKI_DECK,
            default_anki_note_type=DEFAULT_ANKI_NOTE_TYPE,
            default_anki_front_field=DEFAULT_ANKI_FRONT_FIELD,
            default_anki_back_field=DEFAULT_ANKI_BACK_FIELD,
            default_anki_existing_notes=DEFAULT_ANKI_EXISTING_NOTES,
            default_status_message=DEFAULT_STATUS_MESSAGE,
        )

    def apply_saved_settings(self) -> None:
        def warn(message: str) -> None:
            self.log(message)
            messagebox.showwarning("Using default settings", message)

        apply_saved_settings_helper(
            self,
            load_gui_settings(on_warning=warn),
            default_duplicate_handling=DEFAULT_DUPLICATE_HANDLING,
        )

    def collect_settings(self) -> dict[str, object]:
        return collect_settings_helper(self)

    def save_settings(self) -> None:
        settings = self.collect_settings()
        try:
            save_gui_settings(settings)
        except DamagedSettingsError as exc:
            if messagebox.askyesno(
                "Replace damaged settings?",
                f"{exc}\n\nReplace this file with your current settings? "
                "Choose No to keep the original file for recovery.",
                default="no",
            ):
                save_gui_settings(settings, replace_damaged=True)

    def close(self) -> None:
        if self._closing:
            return
        self._closing = True
        invalidate_anki_refreshes(self)
        self.cancel_anki_connection_refresh()
        self.stop_anki_connection_polling()
        self.status_var.set("Please wait for background operations to finish before closing.")
        shutdown_tasks(self.root, self._finish_close)

    def _finish_close(self) -> None:
        dialog = getattr(self, "_missing_review_dialog", None)
        if dialog is not None:
            dialog.close(force=True)
        try:
            self.save_settings()
        except OSError as exc:
            self.log(f"Error saving settings: {exc}")
        self.root.destroy()

    def choose_vault(self) -> None:
        choose_vault(self.vault_var, self.log)

    def choose_output(self) -> None:
        choose_output(self.output_var, self.log)

    def reset_settings(self) -> None:
        if self.is_busy:
            return
        if not messagebox.askyesno(
            "Reset settings",
            "Delete the saved settings file and restore defaults? This also deletes any "
            "damaged settings file. Your sync records will be kept.",
            default="no",
        ):
            return
        try:
            delete_gui_settings()
        except OSError as exc:
            messagebox.showerror("Reset failed", f"Could not delete saved settings: {exc}")
            return
        self.apply_default_settings()
        self.log("Settings reset to defaults.")

    def sync_html_option_state(self) -> None:
        sync_html_option_state(self.html_var.get(), self.quoted_italic_checkbutton)

    def sync_output_option_state(self) -> None:
        sync_output_option_state(
            self.write_tsv_var.get(),
            [self.output_entry, self.output_button],
        )

    def sync_status_details_visibility(self) -> None:
        sync_status_details_visibility_helper(self)

    def toggle_status_details(self) -> None:
        self.status_details_visible = not self.status_details_visible
        self.sync_status_details_visibility()

    def on_duplicate_handling_change(self, _: object | None = None) -> None:
        try:
            normalized = duplicate_handling_from_display(self.duplicate_handling_display_var.get())
        except ExportError:
            normalized = DEFAULT_DUPLICATE_HANDLING
        self.duplicate_handling_var.set(normalized)
        self.duplicate_handling_display_var.set(duplicate_handling_display_label(normalized))

    def set_anki_connection_status(self, status: str) -> None:
        set_anki_connection_status_helper(self, status)

    def sync_anki_option_state(self) -> None:
        sync_anki_option_state_helper(self, sync_anki_option_state)

    def refresh_anki_catalog_if_needed(self) -> None:
        refresh_anki_catalog_if_needed_helper(self, normalize_anki_connect_url)

    def refresh_anki_fields_if_needed(self) -> None:
        refresh_anki_fields_if_needed_helper(self, normalize_anki_connect_url)

    def refresh_anki_catalog(
        self,
        show_error_dialog: bool = True,
        quiet: bool = False,
    ) -> None:
        refresh_anki_catalog_helper(
            self,
            normalize_anki_connect_url,
            start_anki_catalog_refresh,
            messagebox,
            show_error_dialog=show_error_dialog,
            quiet=quiet,
        )

    def refresh_anki_connection(
        self,
        show_error_dialog: bool = True,
        quiet: bool = False,
    ) -> None:
        refresh_anki_connection_helper(
            self,
            normalize_anki_connect_url,
            start_anki_connection_check,
            messagebox,
            show_error_dialog=show_error_dialog,
            quiet=quiet,
        )

    def refresh_anki_fields(
        self,
        note_type_name: str | None = None,
        show_error_dialog: bool = True,
    ) -> None:
        refresh_anki_fields_helper(
            self,
            normalize_anki_connect_url,
            start_anki_field_catalog_refresh,
            messagebox,
            note_type_name=note_type_name,
            show_error_dialog=show_error_dialog,
        )

    def _configuration_busy(self) -> bool:
        return (
            self._closing
            or self.is_busy
            or self.anki.catalog.loading
            or self.anki.fields.loading
            or self.anki.configuration is not None
        )

    def _review_configuration[Result](
        self,
        url: str,
        read_plan: Callable[[], ConfigurationPlan[Result]],
        start_write: Callable[..., None],
        on_success: Callable[[Result], None],
        on_error: Callable[[str, str | None], None],
        *,
        deck: str | None = None,
    ) -> None:
        def review(plan: ConfigurationPlan[Result]) -> None:
            accepted = not plan.steps or confirm_configuration_changes(self.root, plan.details)
            if self._closing:
                return
            if not accepted:
                self.anki.configuration = None
                self.set_busy(False)
                self.status_var.set("Cancelled. No Anki settings were changed.")
                return
            if url != self.anki_connect_url_var.get() or (
                deck is not None and deck != self.anki_deck_var.get().strip()
            ):
                on_error("The Anki target changed. Review the changes again.", None)
                return
            if not plan.steps:
                on_success(plan.result)
                return
            self.status_var.set(f"Applying reviewed changes to {plan.target}…")
            self.log(self.status_var.get())
            start_write(on_success, on_error, approved_plan=plan)

        self.set_busy(True)
        self.status_var.set("Checking current settings in Anki…")
        start_configuration_review(self.root, read_plan, review, on_error)

    def install_obsidian_definitions_note_type(self) -> None:
        if self._configuration_busy():
            return
        self.anki.configuration = "note_type"
        url = self.anki_connect_url_var.get()
        self._review_configuration(
            url,
            partial(review_note_type_install, url),
            partial(start_anki_note_type_install, self.root, url),
            self.finish_anki_note_type_install_success,
            self.finish_anki_note_type_install_error,
        )

    def apply_recommended_deck_settings(self) -> None:
        if self._configuration_busy():
            return
        deck_name = self.anki_deck_var.get().strip()
        if not deck_name:
            messagebox.showerror(
                "Deck settings update failed",
                "Choose an Anki deck before applying the recommended deck settings.",
            )
            return
        self.anki.configuration = "deck_settings"
        url = self.anki_connect_url_var.get()
        self._review_configuration(
            url,
            partial(review_deck_settings, url, deck_name),
            partial(start_anki_deck_settings_update, self.root, url, deck_name),
            self.finish_anki_deck_settings_success,
            self.finish_anki_deck_settings_error,
            deck=deck_name,
        )

    def finish_anki_catalog_refresh_success(
        self,
        catalog: AnkiCatalog,
        *,
        quiet: bool = False,
    ) -> None:
        finish_anki_catalog_refresh_success_helper(self, catalog, set_combobox_choices, quiet=quiet)

    def finish_anki_catalog_refresh_error(
        self,
        error_message: str,
        details: str | None = None,
        *,
        show_error_dialog: bool = True,
        quiet: bool = False,
    ) -> None:
        finish_anki_catalog_refresh_error_helper(
            self,
            error_message,
            details,
            messagebox,
            show_error_dialog=show_error_dialog,
            quiet=quiet,
        )

    def finish_anki_connection_check_success(
        self,
        normalized_url: str,
        *,
        quiet: bool = False,
    ) -> None:
        finish_anki_connection_check_success_helper(
            self,
            normalized_url,
            quiet=quiet,
        )

    def finish_anki_connection_check_error(
        self,
        error_message: str,
        details: str | None = None,
        *,
        show_error_dialog: bool = True,
        quiet: bool = False,
    ) -> None:
        finish_anki_connection_check_error_helper(
            self,
            error_message,
            details,
            messagebox,
            show_error_dialog=show_error_dialog,
            quiet=quiet,
        )

    def finish_anki_field_refresh_success(self, field_catalog: AnkiFieldCatalog) -> None:
        finish_anki_field_refresh_success_helper(self, field_catalog, set_anki_field_choices)

    def finish_anki_field_refresh_error(
        self,
        error_message: str,
        details: str | None = None,
        *,
        show_error_dialog: bool = True,
    ) -> None:
        finish_anki_field_refresh_error_helper(
            self,
            error_message,
            details,
            messagebox,
            show_error_dialog=show_error_dialog,
        )

    def finish_anki_note_type_install_success(self, result: AnkiNoteTypeInstallResult) -> None:
        self.anki.configuration = None
        self.set_busy(False)
        self.set_anki_connection_status("connected")

        if not result.changed:
            message = f"The Anki note type '{result.note_type_name}' is already up to date."
        elif result.created:
            message = f"Installed the Anki note type '{result.note_type_name}' with forward and reverse definition cards."
        else:
            message = f"Updated the Anki note type '{result.note_type_name}' with the latest templates and styling."
        self.status_var.set(message)
        self.log(message)

        note_type_choices = sorted(
            set((*get_combobox_values(self.anki_note_type_combobox), result.note_type_name)),
            key=str.casefold,
        )
        resolved_note_type = set_combobox_choices(
            self.anki_note_type_combobox,
            note_type_choices,
            result.note_type_name,
        )
        self.anki_note_type_var.set(resolved_note_type)
        front_value, back_value = set_anki_field_choices(
            self.anki_front_field_combobox,
            self.anki_back_field_combobox,
            (DEFAULT_ANKI_FRONT_FIELD, DEFAULT_ANKI_BACK_FIELD),
            DEFAULT_ANKI_FRONT_FIELD,
            DEFAULT_ANKI_BACK_FIELD,
        )
        self.anki_front_field_var.set(front_value)
        self.anki_back_field_var.set(back_value)
        try:
            url = normalize_anki_connect_url(self.anki_connect_url_var.get())
        except ExportError:
            self.anki.invalidate()
        else:
            self.anki.fields.loaded = RefreshRequest(url, resolved_note_type)
        messagebox.showinfo("Note type ready", message)

    def finish_anki_note_type_install_error(
        self,
        error_message: str,
        details: str | None = None,
    ) -> None:
        self.anki.configuration = None
        self.set_busy(False)
        report_gui_error(
            self,
            error_message,
            details,
            title="Note type install failed",
            messagebox_module=messagebox,
        )

    def finish_anki_deck_settings_success(self, result: AnkiDeckSettingsResult) -> None:
        self.anki.configuration = None
        self.set_busy(False)
        self.set_anki_connection_status("connected")

        if not result.changed:
            message = f"The preset '{result.preset_name}' already has the recommended settings."
        elif result.created:
            message = f"Applied the recommended deck settings to '{result.deck_name}' using the preset '{result.preset_name}'."
        else:
            message = f"Updated the recommended deck settings preset '{result.preset_name}' for '{result.deck_name}'."
        self.status_var.set(message)
        self.log(message)
        messagebox.showinfo("Deck settings ready", message)

    def finish_anki_deck_settings_error(
        self,
        error_message: str,
        details: str | None = None,
    ) -> None:
        self.anki.configuration = None
        self.set_busy(False)
        report_gui_error(
            self,
            error_message,
            details,
            title="Deck settings update failed",
            messagebox_module=messagebox,
        )

    def on_anki_connect_url_change(self, _: object | None = None) -> None:
        self.refresh_anki_catalog_if_needed()

    def on_anki_note_type_change(self, _: object | None = None) -> None:
        self.refresh_anki_fields_if_needed()

    def on_anki_target_interact(self, _: object | None = None) -> None:
        if self.sync_to_anki_var.get():
            self.refresh_anki_catalog(show_error_dialog=False, quiet=True)

    def on_root_focus(self, _: object | None = None) -> None:
        if self.sync_to_anki_var.get():
            self.schedule_anki_connection_refresh()

    def cancel_anki_connection_refresh(self) -> None:
        after_id = self.anki.focus_timer
        self.anki.focus_timer = None
        if after_id is None or not hasattr(self.root, "after_cancel"):
            return
        try:
            self.root.after_cancel(after_id)
        except Exception:
            return

    def schedule_anki_connection_refresh(self, delay_ms: int = ANKI_FOCUS_REFRESH_DELAY_MS) -> None:
        self.cancel_anki_connection_refresh()
        if self._closing or not self.sync_to_anki_var.get():
            return
        if not hasattr(self.root, "after"):
            self.run_anki_connection_refresh()
            return
        self.anki.focus_timer = self.root.after(delay_ms, self.run_anki_connection_refresh)

    def run_anki_connection_refresh(self) -> None:
        self.anki.focus_timer = None
        if self.sync_to_anki_var.get():
            self.refresh_anki_catalog(show_error_dialog=False, quiet=True)

    def stop_anki_connection_polling(self) -> None:
        after_id = self.anki.poll_timer
        self.anki.poll_timer = None
        if after_id is None or not hasattr(self.root, "after_cancel"):
            return
        try:
            self.root.after_cancel(after_id)
        except Exception:
            return

    def start_anki_connection_polling(self) -> None:
        self.stop_anki_connection_polling()
        if self._closing or not self.sync_to_anki_var.get() or not hasattr(self.root, "after"):
            return
        self.anki.poll_timer = self.root.after(
            ANKI_POLL_REFRESH_INTERVAL_MS,
            self.run_anki_connection_poll,
        )

    def run_anki_connection_poll(self) -> None:
        self.anki.poll_timer = None
        if not self.sync_to_anki_var.get():
            return
        self.refresh_anki_connection(show_error_dialog=False, quiet=True)
        self.start_anki_connection_polling()

    def get_folder_filters_from_listbox(self) -> list[str]:
        return list(self.folder_filters)

    def set_folder_filters_in_listbox(self, folder_filters: list[str]) -> None:
        set_folder_filters_helper(self, folder_filters, render_tag_chips)

    def get_selected_tags_from_listbox(self) -> list[str]:
        return list(self.selected_tags)

    def set_selected_tags_in_listbox(self, tags: list[str]) -> None:
        set_selected_tags_helper(self, tags, render_tag_chips)

    def add_selected_tag(self, _: object | None = None) -> None:
        add_selected_tag_helper(self, append_unique_value)

    def remove_tag(self, tag: str) -> None:
        remove_tag_helper(self, tag)

    def add_folder_filter(self) -> None:
        add_folder_filter_helper(self, add_folder_filter_from_dialog)

    def remove_folder_filter(self, folder_filter: str) -> None:
        remove_folder_filter_helper(self, folder_filter)

    def scan_vault_tags(self) -> None:
        scan_vault_tags_helper(self, build_tag_scan_request, start_tag_catalog_scan, messagebox)

    def finish_tag_scan_success(self, tag_names: tuple[str, ...]) -> None:
        finish_tag_scan_success_helper(self, tag_names)

    def finish_tag_scan_error(self, error_message: str, details: str | None = None) -> None:
        finish_tag_scan_error_helper(self, error_message, details, messagebox)

    def build_options_from_form(self) -> ExportOptions | None:
        try:
            return ExportForm.from_app(self).build_options()
        except FormValidationError as exc:
            messagebox.showerror(exc.title, exc.message)
            return None

    def set_busy(self, busy: bool) -> None:
        set_busy_helper(self, busy)

    def start_preview(self) -> None:
        start_preview_helper(
            self,
            replace_options=replace,
            format_target_tags=format_target_tags,
            start_preview_scan=start_preview_scan,
            messagebox_module=messagebox,
        )

    def review_missing_notes(self) -> None:
        open_missing_notes(self)

    def finish_preview_success(
        self,
        options: ExportOptions,
        scan_result: ScanResult,
        anki_preflight_summary: AnkiPreflightSummary | None = None,
        anki_preflight_error: str | None = None,
        anki_preflight_result: AnkiPreflightResult | None = None,
    ) -> None:
        finish_preview_success_helper(
            self,
            options,
            scan_result,
            anki_preflight_summary,
            anki_preflight_error,
            anki_preflight_result,
            preview_no_matches_message=preview_no_matches_message,
            preview_ready_message=preview_ready_message,
            timing_breakdown_lines=timing_breakdown_lines,
            duplicate_front_warning_message=duplicate_front_warning_message,
            show_preview_dialog=show_preview_dialog,
            delivery_action_label=delivery_action_label,
            messagebox_module=messagebox,
        )

    def finish_preview_error(self, error_message: str, details: str | None = None) -> None:
        finish_preview_error_helper(
            self,
            error_message,
            details,
            messagebox_module=messagebox,
        )

    def begin_delivery(
        self,
        options: ExportOptions,
        scan_result: ScanResult,
        anki_preflight_result: AnkiPreflightResult | None = None,
    ) -> None:
        begin_delivery_helper(
            self,
            options,
            scan_result,
            anki_preflight_result,
            delivery_action_label=delivery_action_label,
            delivery_progress_message=delivery_progress_message,
            format_target_tags=format_target_tags,
            start_delivery=start_delivery,
        )

    def finish_delivery_success(
        self,
        options: ExportOptions,
        scan_result: ScanResult,
        delivery_result: DeliveryResult,
    ) -> None:
        finish_delivery_success_helper(
            self,
            options,
            scan_result,
            delivery_result,
            export_no_cards_message=export_no_cards_message,
            delivery_complete_message=delivery_complete_message,
            delivery_complete_title=delivery_complete_title,
            timing_breakdown_lines=timing_breakdown_lines,
            messagebox_module=messagebox,
        )

    def finish_delivery_error(self, error_message: str, details: str | None = None) -> None:
        finish_delivery_error_helper(
            self,
            error_message,
            details,
            messagebox_module=messagebox,
        )

    def log(self, message: str) -> None:
        log_helper(self, message)


def launch_gui() -> int:
    if tk is None or ttk is None or filedialog is None or messagebox is None:
        print("Error: Tkinter is not available in this Python installation.", file=sys.stderr)
        return 1

    root = tk.Tk()
    ExporterApp(root)
    root.mainloop()
    return 0

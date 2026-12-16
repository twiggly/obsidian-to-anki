from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from ..common import duplicate_handling_display_label, format_target_tags
from ..models import AnkiPreflightSummary, ExportOptions, ScanResult
from ..rendering import populate_preview_text_widget
from .logic import preview_count_text

if TYPE_CHECKING:
    import tkinter as tk
    from tkinter import ttk
else:
    try:
        import tkinter as tk
        from tkinter import ttk
    except ImportError:
        tk = None
        ttk = None


def build_anki_preflight_text(
    summary: AnkiPreflightSummary | None,
    error_message: str | None = None,
) -> str | None:
    if summary is not None:
        parts: list[str] = [f"{summary.new_count} new"]
        if summary.update_count:
            noun = "update" if summary.update_count == 1 else "updates"
            parts.append(f"{summary.update_count} {noun}")
        if summary.tag_only_count:
            parts.append(f"{summary.tag_only_count} tags only")
        if summary.unchanged_count:
            parts.append(f"{summary.unchanged_count} unchanged")
        skips = summary.skip_count
        if skips:
            noun = "skip" if skips == 1 else "skips"
            parts.append(f"{skips} {noun}")
        if summary.rejected_count:
            parts.append(f"{summary.rejected_count} rejected by Anki")
        return "\n".join(("Anki preflight: " + ", ".join(parts) + ".", *summary.warnings))
    if error_message:
        return f"Anki preflight unavailable: {error_message.rstrip('.')}."
    return None


def build_preview_info_text(
    options: ExportOptions,
    scan_result: ScanResult,
    anki_preflight_summary: AnkiPreflightSummary | None = None,
    anki_preflight_error: str | None = None,
) -> str:
    tags = format_target_tags(options.target_tag, options.additional_target_tags)
    lines = [f"{preview_count_text(scan_result)} for {tags}."]
    if options.include_folders:
        lines.append("Included folders: " + ", ".join(options.include_folders) + ".")
    if options.sync_to_anki:
        lines.append(f"Anki target: {options.anki_deck} / {options.anki_note_type}.")
        lines.append(
            f"Duplicate handling: {duplicate_handling_display_label(options.duplicate_handling)}."
        )
        preflight_text = build_anki_preflight_text(anki_preflight_summary, anki_preflight_error)
        if preflight_text is not None:
            lines.append(preflight_text)
        if anki_preflight_summary is None or anki_preflight_error is not None:
            lines.append("Preview again before syncing.")
            if options.output_path is not None:
                lines.append(
                    f"Export TSV Only saves the cards to {options.output_path} without syncing."
                )
    if scan_result.duplicate_fronts:
        lines.append(f"Duplicate fronts: {len(scan_result.duplicate_fronts)}.")
    return "\n".join(lines)


def close_dialog_and_run_action(dialog: object, on_confirm: Callable[[], None]) -> None:
    dialog.destroy()
    on_confirm()


def show_preview_dialog(
    root: tk.Tk,
    options: ExportOptions,
    scan_result: ScanResult,
    on_confirm: Callable[[], None],
    action_label: str = "Export",
    anki_preflight_summary: AnkiPreflightSummary | None = None,
    anki_preflight_error: str | None = None,
    on_export_only: Callable[[], None] | None = None,
) -> None:
    if tk is None or ttk is None:
        raise RuntimeError("Tkinter is not available in this Python installation.")

    cards = scan_result.preview_cards

    dialog = tk.Toplevel(root)
    dialog.title("Preview cards")
    dialog.geometry("960x620")
    dialog.minsize(820, 480)
    dialog.transient(root)
    dialog.grab_set()

    container = ttk.Frame(dialog, padding=16)
    container.grid(row=0, column=0, sticky="nsew")
    dialog.columnconfigure(0, weight=1)
    dialog.rowconfigure(0, weight=1)
    container.columnconfigure(1, weight=1)
    container.rowconfigure(1, weight=1)

    # A long error or many binding conflicts must leave room for the action buttons.
    summary = build_preview_info_text(
        options, scan_result, anki_preflight_summary, anki_preflight_error
    )
    info_frame = ttk.Frame(container)
    info_frame.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 12))
    info_frame.columnconfigure(0, weight=1)
    info = tk.Text(
        info_frame,
        font="TkDefaultFont",
        wrap="word",
        width=1,
        height=min(7, len(summary.splitlines()) + 1),
        padx=6,
        pady=4,
    )
    info_scroll = ttk.Scrollbar(info_frame, orient="vertical", command=info.yview)
    info.configure(yscrollcommand=info_scroll.set)
    info.insert("1.0", summary)
    info.configure(state="disabled")
    info.grid(row=0, column=0, sticky="ew")
    info_scroll.grid(row=0, column=1, sticky="ns")

    list_frame = ttk.Frame(container)
    list_frame.grid(row=1, column=0, sticky="nsw", padx=(0, 12))
    list_frame.rowconfigure(0, weight=1)

    listbox = tk.Listbox(list_frame, exportselection=False, width=32)
    listbox.grid(row=0, column=0, sticky="nsw")
    list_scroll = ttk.Scrollbar(list_frame, orient="vertical", command=listbox.yview)
    list_scroll.grid(row=0, column=1, sticky="ns")
    listbox.configure(yscrollcommand=list_scroll.set)

    preview_frame = ttk.Frame(container)
    preview_frame.grid(row=1, column=1, sticky="nsew")
    preview_frame.columnconfigure(0, weight=1)
    preview_frame.rowconfigure(0, weight=1)

    preview_text = tk.Text(preview_frame, wrap="word", state="disabled")
    preview_text.grid(row=0, column=0, sticky="nsew")
    preview_scroll = ttk.Scrollbar(preview_frame, orient="vertical", command=preview_text.yview)
    preview_scroll.grid(row=0, column=1, sticky="ns")
    preview_text.configure(yscrollcommand=preview_scroll.set)

    button_row = ttk.Frame(container)
    button_row.grid(row=2, column=0, columnspan=2, sticky="e", pady=(12, 0))

    def show_selected_card(index: int) -> None:
        card = cards[index]
        populate_preview_text_widget(preview_text, card, html_output=options.html_output)

    def on_select(_: object) -> None:
        selection = listbox.curselection()
        if selection:
            show_selected_card(selection[0])

    ready = not options.sync_to_anki or (
        anki_preflight_summary is not None and anki_preflight_error is None
    )

    def confirm_from_preview() -> None:
        if ready:
            close_dialog_and_run_action(dialog, on_confirm)

    for card in cards:
        listbox.insert("end", card.front)

    listbox.bind("<<ListboxSelect>>", on_select)
    ttk.Button(button_row, text="Cancel", command=dialog.destroy).grid(row=0, column=0, padx=(0, 8))
    if not ready and options.output_path is not None and on_export_only is not None:
        ttk.Button(
            button_row,
            text="Export TSV Only",
            command=lambda: close_dialog_and_run_action(dialog, on_export_only),
        ).grid(row=0, column=1, padx=(0, 8))
    action_button = ttk.Button(
        button_row,
        text=action_label,
        command=confirm_from_preview,
        default="active" if ready else "normal",
        state="normal" if ready else "disabled",
    )
    action_button.grid(row=0, column=2)

    listbox.selection_set(0)
    show_selected_card(0)
    dialog.focus_set()

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from threading import Event
from typing import TYPE_CHECKING

from ..common import validate_vault_path
from ..missing_notes import (
    DeletionResult,
    LinkReview,
    MissingNote,
    MissingReview,
    delete_missing_notes,
    link_existing_notes,
    locate_source,
    review_existing_notes,
    review_missing_notes,
    source_update_blockers,
    update_suggested_sources,
)
from ..models import ExportError, ExportOptions
from ..scan_filters import format_scan_exclusions
from .logic import ExportForm, FormValidationError
from .state import report_gui_error
from .tasks import start_missing_note_task
from .widgets import attach_tooltip

if TYPE_CHECKING:
    from .interfaces import FormInputs, ReviewButtonHost, ReviewHost

try:
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
except ImportError:
    tk = ttk = filedialog = messagebox = None


def review_options(app: FormInputs) -> ExportOptions:
    """Link only sources that would pass the current export scan."""
    return replace(ExportForm.from_app(app), write_tsv=False, sync_to_anki=True).build_options()


def missing_source_options(app: FormInputs) -> ExportOptions:
    # Missing sources are checked across the entire vault, even with stale scan filters.
    return ExportOptions(
        vault_path=validate_vault_path(Path(app.vault_var.get().strip())),
        sync_to_anki=True,
        anki_connect_url=app.anki_connect_url_var.get().strip(),
        anki_deck=app.anki_deck_var.get().strip(),
        anki_note_type=app.anki_note_type_var.get().strip(),
    )


def sync_review_button_state(app: ReviewButtonHost) -> None:
    button = getattr(app, "review_missing_notes_button", None)
    if button is None:
        return
    enabled = (
        not app.is_busy
        and not getattr(app, "_closing", False)
        and app.sync_to_anki_var.get()
        and app.anki_connection_var.get() == "Connected"
        and bool(app.vault_var.get().strip())
    )
    button.state(["!disabled"] if enabled else ["disabled"])


def deletion_confirmation_text(review: MissingReview, ids: Sequence[int]) -> str:
    selected = set(ids)
    entries = [entry for entry in review.entries if entry.record.note_id in selected]
    count = sum(len(entry.note.cards) for entry in entries if entry.note is not None)
    lines = [
        f"Delete {len(entries)} Anki notes and all {count} associated cards?",
        "",
        f"Vault: {review.options.vault_path}",
        f"Anki profile: {review.collection.profile}",
        "",
    ]
    for entry in entries:
        decks = ", ".join(sorted(set(dict(entry.note.decks).values()))) if entry.note else ""
        lines.append(f"{entry.record.front} (note {entry.record.note_id})")
        lines.append(f"  Source: {entry.record.source}; decks: {decks}")
        if entry.source_candidates:
            lines.append("  POSSIBLE MOVED SOURCES (filename matches only):")
            lines.extend(f"    {path}" for path in entry.source_candidates)
    lines.extend(
        [
            "",
            "All associated cards will be deleted, including reverse cards and cards in other decks.",
            "A missing source may have been moved or renamed. Use Locate Source if needed.",
            "This app cannot undo deletion. Keep an Anki backup.",
            "Do not switch Anki profiles during this operation.",
        ]
    )
    return "\n".join(lines)


def _restore_modal_grab(parent: object) -> None:
    try:
        if parent.winfo_exists():
            parent.grab_set()
    except tk.TclError:
        # The root may have closed while a nested dialog was waiting.
        pass


def confirm_deletion(parent: object, review: MissingReview, ids: Sequence[int]) -> str | None:
    dialog = tk.Toplevel(parent)
    dialog.title("Confirm deletion")
    dialog.geometry("740x520")
    dialog.minsize(560, 380)
    dialog.transient(parent)
    dialog.grab_set()
    frame = ttk.Frame(dialog, padding=12)
    frame.pack(fill="both", expand=True)
    text = tk.Text(frame, wrap="word", height=14)
    scrollbar = ttk.Scrollbar(frame, orient="vertical", command=text.yview)
    text.configure(yscrollcommand=scrollbar.set)
    text.grid(row=0, column=0, sticky="nsew")
    scrollbar.grid(row=0, column=1, sticky="ns")
    frame.rowconfigure(0, weight=1)
    frame.columnconfigure(0, weight=1)
    text.insert("1.0", deletion_confirmation_text(review, ids))
    text.configure(state="disabled")
    typed = tk.StringVar()
    acknowledged = tk.BooleanVar(value=False)
    selected = set(ids)
    has_possible_moves = any(
        entry.source_candidates for entry in review.entries if entry.record.note_id in selected
    )
    if review.all_missing:
        ttk.Label(
            frame,
            text="All recorded source paths are missing. Files may have moved, or the vault/cloud "
            "storage may be unavailable.\nType DELETE to confirm that you want to proceed.",
            wraplength=680,
        ).grid(row=1, column=0, columnspan=2, sticky="w", pady=8)
        ttk.Entry(frame, textvariable=typed).grid(row=2, column=0, columnspan=2, sticky="ew")
    if has_possible_moves:
        ttk.Checkbutton(
            frame,
            text="I have reviewed the possible source files and still want to\n"
            "delete these Anki notes.",
            variable=acknowledged,
        ).grid(row=3, column=0, columnspan=2, sticky="w", pady=8)
    result = None

    def ready() -> bool:
        return (not review.all_missing or typed.get() == "DELETE") and (
            not has_possible_moves or acknowledged.get()
        )

    def accept() -> None:
        nonlocal result
        if not ready():
            return
        result = typed.get()
        dialog.destroy()

    actions = ttk.Frame(frame)
    actions.grid(row=4, column=0, columnspan=2, sticky="e", pady=(12, 0))
    cancel = ttk.Button(actions, text="Cancel", command=dialog.destroy, default="active")
    cancel.pack(side="left", padx=8)
    delete = ttk.Button(actions, text="Delete Selected Notes", command=accept)
    delete.pack(side="left")

    def update_button(*_: object) -> None:
        delete.state(["!disabled"] if ready() else ["disabled"])

    typed.trace_add("write", update_button)
    acknowledged.trace_add("write", update_button)
    update_button()
    dialog.bind("<Escape>", lambda _: dialog.destroy())
    cancel.focus_set()
    parent.wait_window(dialog)
    _restore_modal_grab(parent)
    return result


def choose_source_path(parent: object, entry: MissingNote, vault: Path) -> Path | None:
    dialog = tk.Toplevel(parent)
    dialog.title("Locate Source")
    dialog.geometry("760x420")
    dialog.minsize(560, 340)
    dialog.transient(parent)
    dialog.grab_set()
    frame = ttk.Frame(dialog, padding=12)
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text=f"Previous source: {entry.record.source}", wraplength=700).pack(fill="x")
    ttk.Label(
        frame,
        text="These files have the same filename. Their contents have not been compared."
        if entry.source_candidates
        else "No matching filenames found. The file may have been renamed. Use Browse Manually.",
        wraplength=700,
    ).pack(fill="x", pady=8)
    table = ttk.Frame(frame)
    table.pack(fill="both", expand=True)
    paths = ttk.Treeview(table, columns=("path",), show="headings", selectmode="browse", height=7)
    paths.heading("path", text="Possible source path")
    paths.column("path", width=700, minwidth=200)
    vertical = ttk.Scrollbar(table, orient="vertical", command=paths.yview)
    horizontal = ttk.Scrollbar(table, orient="horizontal", command=paths.xview)
    paths.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
    paths.grid(row=0, column=0, sticky="nsew")
    vertical.grid(row=0, column=1, sticky="ns")
    horizontal.grid(row=1, column=0, sticky="ew")
    table.rowconfigure(0, weight=1)
    table.columnconfigure(0, weight=1)
    for path in entry.source_candidates:
        paths.insert("", "end", iid=path, values=(path,))
    result = None

    def use_selected() -> None:
        nonlocal result
        selected = paths.selection()
        if len(selected) == 1:
            result = vault / selected[0]
            dialog.destroy()

    def browse() -> None:
        nonlocal result
        path = filedialog.askopenfilename(
            parent=dialog,
            title="Locate the source Markdown note",
            initialdir=str(vault),
            filetypes=[("Markdown files", "*.md"), ("All files", "*")],
        )
        if path:
            try:
                if dialog.winfo_exists():
                    result = Path(path)
                    dialog.destroy()
            except tk.TclError:
                pass

    actions = ttk.Frame(frame)
    actions.pack(fill="x", pady=(12, 0))
    ttk.Button(actions, text="Browse Manually...", command=browse).pack(side="left")
    use = ttk.Button(actions, text="Use Selected...", command=use_selected, state="disabled")
    use.pack(side="right")
    cancel = ttk.Button(actions, text="Cancel", command=dialog.destroy, default="active")
    cancel.pack(side="right", padx=8)
    paths.bind(
        "<<TreeviewSelect>>",
        lambda _: use.state(["!disabled"] if paths.selection() else ["disabled"]),
    )
    dialog.bind("<Escape>", lambda _: dialog.destroy())
    cancel.focus_set()
    parent.wait_window(dialog)
    _restore_modal_grab(parent)
    return result


def source_confirmation_text(mappings: Sequence[tuple[MissingNote, Path]]) -> str:
    lines = [
        f"Update {len(mappings)} local source binding(s)?",
        "",
        "Filename suggestions are not proof of a move. Contents have not been compared.",
        "Only local bindings change; Anki content and review history stay unchanged.",
        "Normal sync still matches front text. If a word was renamed, manually adjust its "
        "Anki front to match before syncing again.",
        "",
    ]
    for entry, path in mappings:
        lines.extend(
            [
                f"{entry.record.front} (note {entry.record.note_id})",
                f"Previous source: {entry.record.source}",
                f"New source: {path}",
            ]
        )
        if not entry.eligible:
            lines.append(f"Current status: {entry.reason}")
        lines.append("")
    if len(mappings) > 1:
        lines.append(
            "All displayed mappings will be saved together. To change an individual destination, "
            "cancel and locate that note separately."
        )
    return "\n".join(lines)


def confirm_source_updates(
    parent: object, mappings: Sequence[tuple[MissingNote, Path]]
) -> str | None:
    dialog = tk.Toplevel(parent)
    dialog.title("Confirm source updates")
    dialog.geometry("760x480")
    dialog.minsize(560, 360)
    dialog.transient(parent)
    dialog.grab_set()
    frame = ttk.Frame(dialog, padding=12)
    frame.pack(fill="both", expand=True)
    text = tk.Text(frame, wrap="word", height=16)
    scrollbar = ttk.Scrollbar(frame, orient="vertical", command=text.yview)
    text.configure(yscrollcommand=scrollbar.set)
    text.grid(row=0, column=0, sticky="nsew")
    scrollbar.grid(row=0, column=1, sticky="ns")
    frame.rowconfigure(0, weight=1)
    frame.columnconfigure(0, weight=1)
    text.insert("1.0", source_confirmation_text(mappings))
    text.configure(state="disabled")
    result = None

    def finish(choice: str) -> None:
        nonlocal result
        result = choice
        dialog.destroy()

    actions = ttk.Frame(frame)
    actions.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(12, 0))
    if len(mappings) == 1:
        ttk.Button(actions, text="Choose Another...", command=lambda: finish("choose")).pack(
            side="left"
        )
    ttk.Button(
        actions,
        text="Update Source" if len(mappings) == 1 else "Update Sources",
        command=lambda: finish("update"),
    ).pack(side="right")
    cancel = ttk.Button(actions, text="Cancel", command=dialog.destroy, default="active")
    cancel.pack(side="right", padx=8)
    cancel.focus_set()
    dialog.bind("<Escape>", lambda _: dialog.destroy())
    parent.wait_window(dialog)
    _restore_modal_grab(parent)
    return result


def open_missing_notes(app: ReviewHost) -> None:
    if (
        app._closing
        or app.is_busy
        or not app.vault_var.get().strip()
        or not app.sync_to_anki_var.get()
    ):
        return
    try:
        options = missing_source_options(app)
    except ExportError as exc:
        messagebox.showerror("Invalid vault", str(exc), parent=app.root)
        return
    # A late combobox refresh would write traced variables and close the review.
    app.cancel_anki_connection_refresh()
    app.anki.invalidate()
    app._missing_review_dialog = MissingNotesDialog(app, options)


class MissingNotesDialog:
    def __init__(self, app: ReviewHost, options: ExportOptions) -> None:
        self.app = app
        self.options = options
        self.missing_options = options
        self.closed = False
        self.busy = False
        self.writing = False
        self.generation = 0
        self.cancelled = Event()
        self.review: MissingReview | LinkReview | None = None
        self.mode = "missing"
        self.traces: list[tuple[object, str]] = []
        self.window = tk.Toplevel(app.root)
        self.window.title("Review Missing Notes")
        self.window.geometry("980x660")
        self.window.minsize(760, 520)
        self.window.transient(app.root)
        self.window.grab_set()
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        app.set_busy(True)
        self._build()
        for name in (
            "vault_var",
            "sync_to_anki_var",
            "anki_connect_url_var",
            "anki_deck_var",
            "anki_note_type_var",
            "anki_front_field_var",
            "anki_back_field_var",
        ):
            variable = getattr(app, name)
            self.traces.append((variable, variable.trace_add("write", self._target_changed)))
        self.refresh()

    def _build(self) -> None:
        frame = ttk.Frame(self.window, padding=12)
        frame.pack(fill="both", expand=True)
        self.explanation = tk.StringVar()
        ttk.Label(frame, textvariable=self.explanation, wraplength=900).pack(fill="x", pady=(0, 8))
        self.status = tk.StringVar(value="Loading...")
        ttk.Label(frame, textvariable=self.status, wraplength=900).pack(fill="x", pady=(0, 8))
        table = ttk.Frame(frame)
        table.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(
            table,
            columns=("front", "source", "cards", "status"),
            show="headings",
            selectmode="extended",
            height=10,
        )
        for key, label, width in (
            ("front", "Word / note ID", 170),
            ("source", "Source path", 220),
            ("cards", "Cards", 50),
            ("status", "Status", 330),
        ):
            self.tree.heading(key, text=label)
            self.tree.column(key, width=width, minwidth=40)
        vertical = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        horizontal = ttk.Scrollbar(table, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        table.rowconfigure(0, weight=1)
        table.columnconfigure(0, weight=1)
        self.tree.bind("<<TreeviewSelect>>", self._selection_changed)
        self.details = tk.Text(frame, height=8, wrap="word", state="disabled")
        self.details.pack(fill="both", pady=8)
        actions = ttk.Frame(frame)
        actions.pack(fill="x")
        self.refresh_button = ttk.Button(actions, text="Refresh", command=self.refresh)
        self.refresh_button.pack(side="left")
        self.link_button = ttk.Button(
            actions, text="Link Existing Notes...", command=self.switch_mode
        )
        self.link_button.pack(side="left", padx=8)
        self.locate_button = ttk.Button(actions, text="Locate Source...", command=self.locate)
        self.locate_button.pack(side="left")
        attach_tooltip(
            self.locate_button,
            "A single suggestion opens confirmation directly. Select several notes to update "
            "them together only when every selected note still exists in Anki and has one distinct "
            "suggestion. Otherwise locate notes individually. Choose Another lets you browse for "
            "a different file. Filename matches do not prove a move; only confirmed local bindings "
            "change, not Anki content.",
        )
        self.close_button = ttk.Button(actions, text="Close", command=self.close)
        self.close_button.pack(side="right")
        self.action_button = ttk.Button(actions, text="Delete Selected...", command=self.act)
        self.action_button.pack(side="right", padx=8)
        self._buttons()

    def _current(self, generation: int) -> bool:
        return (
            not self.closed
            and (self.writing or not getattr(self.app, "_closing", False))
            and generation == self.generation
            and not self.cancelled.is_set()
        )

    def _target_changed(self, *_: object) -> None:
        self.cancelled.set()
        self.close(force=True)

    def close(self, *, force: bool = False) -> None:
        if self.closed or (self.writing and not force):
            return
        self.closed = True
        self.generation += 1
        self.cancelled.set()
        for variable, token in self.traces:
            variable.trace_remove("write", token)
        self.traces.clear()
        if getattr(self.app, "_missing_review_dialog", None) is self:
            self.app._missing_review_dialog = None
        if not getattr(self.app, "_closing", False):
            self.app.set_busy(False)
        self.window.destroy()

    def _run(self, operation: Callable[[], object], done: Callable, *, writing=False) -> None:
        if self.busy or self.closed or self.app._closing:
            return
        self.generation += 1
        generation = self.generation
        self.busy = True
        self.writing = writing
        self.status.set("Working..." if writing else "Loading...")
        self._buttons()

        def success(result: object) -> None:
            if not self._current(generation):
                return
            self.busy = self.writing = False
            done(result)
            self._buttons()

        def error(message: str, details: str | None = None) -> None:
            if not self._current(generation):
                return
            self.busy = self.writing = False
            self.review = None
            self.status.set(message + " Refresh before continuing.")
            report_gui_error(
                self.app,
                message,
                details,
                title="Missing-note review",
                messagebox_module=messagebox,
            )
            self._buttons()

        start_missing_note_task(self.app.root, operation, success, error)

    def refresh(self) -> None:
        operation = review_missing_notes if self.mode == "missing" else review_existing_notes
        self._run(lambda: operation(self.options), self._show_review)

    def switch_mode(self) -> None:
        if self.busy:
            return
        if self.mode == "missing":
            try:
                self.options = review_options(self.app)
            except FormValidationError as exc:
                messagebox.showerror(exc.title, exc.message, parent=self.window)
                return
            self.mode = "link"
        else:
            self.mode = "missing"
            self.options = self.missing_options
        self.review = None
        self.refresh()

    def _show_review(self, review: MissingReview | LinkReview) -> None:
        self.review = review
        self.tree.delete(*self.tree.get_children())
        self.details.configure(state="normal")
        self.details.delete("1.0", "end")
        self.details.configure(state="disabled")
        if isinstance(review, MissingReview):
            self.explanation.set(
                "Nothing is selected for deletion. Missing files may have moved or been renamed. "
                "Filename matches do not prove a move; renamed files will not match. "
                "Filters do not imply deletion."
            )
            for entry in review.entries:
                if not entry.visible:
                    continue
                self.tree.insert(
                    "",
                    "end",
                    iid=str(entry.record.note_id),
                    values=(
                        f"{entry.record.front} ({entry.record.note_id})",
                        entry.record.source,
                        len(entry.note.cards) if entry.note else 0,
                        entry.display_reason,
                    ),
                )
            eligible = sum(entry.eligible for entry in review.entries)
            hinted = sum(
                entry.source_status == "missing" and bool(entry.source_candidates)
                for entry in review.entries
            )
            self.status.set(
                f"{len(review.entries)} tracked notes in this scope; {eligible} eligible for review. "
                f"{hinted} missing sources have possible filename matches. "
                + (
                    "All recorded source paths are missing. Files may have moved, or the "
                    "vault/cloud storage may be unavailable."
                    if review.all_missing
                    else "Use Link Existing Notes to include notes you synced before tracking."
                )
            )
        else:
            self.explanation.set(
                "Link existing notes to their sources without editing Anki. Only unique exact "
                "front/back matches are offered. Select the notes to track, then confirm."
            )
            for candidate in review.candidates:
                note = candidate.note
                self.tree.insert(
                    "",
                    "end",
                    iid=str(note.note_id),
                    values=(
                        f"{note.fields[self.options.anki_front_field]} ({note.note_id})",
                        candidate.source,
                        len(note.cards),
                        "Unique exact match",
                    ),
                )
            self.status.set(
                f"{len(review.candidates)} linkable notes; {review.unmatched_count} sources not "
                "offered (already tracked, unmatched, or ambiguous). Sync differing content first."
            )
            if review.excluded_paths:
                self.app.log(format_scan_exclusions(review.excluded_paths))
                summary = format_scan_exclusions(review.excluded_paths, summary_only=True)
                self.status.set(f"{self.status.get()} {summary}")
        self.app.status_var.set("Missing-note review ready.")
        self.app.log(self.status.get())

    def _buttons(self) -> None:
        for button in (self.refresh_button, self.link_button):
            button.state(["disabled"] if self.busy else ["!disabled"])
        self.close_button.state(["disabled"] if self.writing else ["!disabled"])
        self.link_button.configure(
            text="Link Existing Notes..." if self.mode == "missing" else "Back to Missing Notes"
        )
        self.action_button.configure(
            text="Delete Selected..." if self.mode == "missing" else "Link Selected..."
        )
        ids = set(self.tree.selection())
        can_act = bool(ids) and self.review is not None and not self.busy
        can_locate = False
        has_suggested_source = False
        source_label = "Locate Source..."
        if isinstance(self.review, MissingReview):
            selected = [entry for entry in self.review.entries if str(entry.record.note_id) in ids]
            has_suggested_source = any(entry.source_candidates for entry in selected)
            blockers = source_update_blockers(selected)
            if len(ids) > 1:
                source_label = "Update Sources..."
            elif len(selected) == 1 and not blockers:
                source_label = "Update Source..."
            eligible = {
                str(entry.record.note_id) for entry in self.review.entries if entry.eligible
            }
            can_act = can_act and ids.issubset(eligible)
            can_locate = (
                not self.busy
                and bool(ids)
                and len(selected) == len(ids)
                and all(entry.note is not None for entry in selected)
                and (len(ids) == 1 or not blockers)
            )
        self.action_button.state(["!disabled"] if can_act else ["disabled"])
        self.locate_button.state(["!disabled"] if can_locate else ["disabled"])
        self.locate_button.configure(
            text=source_label, default="active" if can_locate and has_suggested_source else "normal"
        )
        self.action_button.configure(
            default="active"
            if isinstance(self.review, MissingReview) and can_act and not has_suggested_source
            else "normal"
        )

    def _selection_changed(self, *_: object) -> None:
        self._buttons()
        ids = self.tree.selection()
        note = None
        source_details = ""
        if len(ids) == 1 and self.review is not None:
            note_id = int(ids[0])
            if isinstance(self.review, MissingReview):
                entry = next(
                    (entry for entry in self.review.entries if entry.record.note_id == note_id),
                    None,
                )
                if entry is not None:
                    note = entry.note
                    source_details = f"Recorded source: {entry.record.source}\n"
                    if entry.source_candidates:
                        source_details += (
                            "Possible moved sources (filename matches only; contents not compared):\n"
                            + "\n".join(entry.source_candidates)
                            + "\nUse the source button to review and confirm a mapping.\n"
                        )
            else:
                note = next(
                    (item.note for item in self.review.candidates if item.note.note_id == note_id),
                    None,
                )
        text = source_details
        if len(ids) > 1 and isinstance(self.review, MissingReview):
            selected_ids = set(ids)
            selected = [
                entry for entry in self.review.entries if str(entry.record.note_id) in selected_ids
            ]
            blockers = source_update_blockers(selected)
            lines = [
                "Bulk updating is unavailable. Resolve these notes individually or change "
                "the selection."
                if blockers
                else "All selected notes have one distinct suggestion. Update Sources will "
                "show every mapping for confirmation.",
                "Filename matches do not prove a move; contents have not been compared.",
                "",
            ]
            for entry in selected:
                reason = blockers.get(entry.record.note_id)
                lines.append(f"{entry.record.front} (note {entry.record.note_id})")
                lines.append(reason or f"{entry.record.source} -> {entry.source_candidates[0]}")
            text = "\n".join(lines)
        if note is not None:
            text += f"\nNote {note.note_id} | {note.note_type}\n"
            text += "Decks: " + ", ".join(sorted(set(dict(note.decks).values()))) + "\n\n"
            text += "\n\n".join(f"{key}:\n{value}" for key, value in note.fields.items())
        self.details.configure(state="normal")
        self.details.delete("1.0", "end")
        self.details.insert("1.0", text)
        self.details.configure(state="disabled")

    def act(self) -> None:
        if self.closed or self.busy or self.review is None or not self.tree.selection():
            return
        review = self.review
        ids = tuple(int(value) for value in self.tree.selection())
        if isinstance(review, LinkReview):
            if not messagebox.askokcancel(
                "Link existing notes",
                f"Track {len(ids)} existing notes using the displayed source mappings?\n\n"
                "This only saves local bindings. It does not edit Anki or your Obsidian files.",
                parent=self.window,
                default="cancel",
            ):
                return
            self._run(
                lambda: link_existing_notes(
                    review, ids, confirmed=True, cancelled=self.cancelled.is_set
                ),
                lambda count: self._completed(f"Linked {count} existing notes."),
                writing=True,
            )
            return
        generation = self.generation
        typed = confirm_deletion(self.window, review, ids)
        if typed is None or not self._current(generation) or self.review is not review:
            return
        self._run(
            lambda: delete_missing_notes(
                review,
                ids,
                confirmed=True,
                all_missing_confirmation=typed,
                possible_moves_confirmed=True,
                cancelled=self.cancelled.is_set,
            ),
            self._deleted,
            writing=True,
        )

    def _completed(self, message: str) -> None:
        self.app.status_var.set(message)
        self.app.log(message)
        self.review = None
        self.status.set(message + " Refresh to review the current state.")
        self.tree.delete(*self.tree.get_children())

    def _deleted(self, result: DeletionResult) -> None:
        message = f"Verified deletion of {len(result.deleted_ids)} Anki notes."
        if result.unresolved_ids:
            message += f" {len(result.unresolved_ids)} notes have an unresolved deletion outcome."
        if result.not_attempted_ids:
            message += f" {len(result.not_attempted_ids)} deletions were not attempted."
        self._completed(message)
        if result.warnings:
            warning = "\n".join(result.warnings)
            self.app.log(warning)
            messagebox.showwarning("Deletion results", warning, parent=self.window)

    def locate(self) -> None:
        if self.closed or self.busy or not isinstance(self.review, MissingReview):
            return
        selected = set(self.tree.selection())
        if not selected:
            return
        review = self.review
        generation = self.generation
        entries = [entry for entry in review.entries if str(entry.record.note_id) in selected]
        if len(entries) != len(selected) or any(entry.note is None for entry in entries):
            return
        suggested = not source_update_blockers(entries)
        if len(entries) > 1 and not suggested:
            return

        def current() -> bool:
            return self._current(generation) and self.review is review

        if suggested:
            mappings = tuple(
                (entry, self.options.vault_path / entry.source_candidates[0]) for entry in entries
            )
        else:
            path = choose_source_path(self.window, entries[0], self.options.vault_path)
            if path is None or not current():
                return
            mappings = ((entries[0], path),)
        while current():
            choice = confirm_source_updates(self.window, mappings)
            if not current() or choice is None:
                return
            if choice == "update":
                break
            if choice != "choose" or len(entries) != 1:
                return
            path = choose_source_path(self.window, entries[0], self.options.vault_path)
            if path is None or not current():
                return
            suggested = False
            mappings = ((entries[0], path),)
        else:
            return

        def update() -> int:
            if suggested:
                return update_suggested_sources(
                    review,
                    tuple(entry.record.note_id for entry in entries),
                    confirmed=True,
                    cancelled=self.cancelled.is_set,
                )
            locate_source(
                review,
                entries[0].record.note_id,
                mappings[0][1],
                confirmed=True,
                cancelled=self.cancelled.is_set,
            )
            return 1

        def completed(count: int) -> None:
            self.app.log(
                "\n".join(
                    f"Updated source for '{entry.record.front}' (note {entry.record.note_id}): "
                    f"{entry.record.source} -> {path}"
                    for entry, path in mappings
                )
            )
            noun = "binding" if count == 1 else "bindings"
            self._completed(f"Updated {count} local source {noun}.")

        self._run(
            update,
            completed,
            writing=True,
        )

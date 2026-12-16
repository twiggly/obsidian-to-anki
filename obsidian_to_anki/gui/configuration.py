"""Review the exact, ordered changes to the active Anki profile."""

from __future__ import annotations


def confirm_configuration_changes(root: object, details: str) -> bool:
    import tkinter as tk
    from tkinter import ttk

    dialog = tk.Toplevel(root)
    dialog.title("Review Anki changes")
    dialog.transient(root)
    dialog.geometry("760x520")
    dialog.minsize(480, 300)
    dialog.grab_set()
    frame = ttk.Frame(dialog, padding=14)
    frame.pack(fill="both", expand=True)
    frame.columnconfigure(0, weight=1)
    frame.rowconfigure(0, weight=1)
    text = tk.Text(frame, wrap="word", font="TkFixedFont", padx=8, pady=8)
    scroll = ttk.Scrollbar(frame, orient="vertical", command=text.yview)
    text.configure(yscrollcommand=scroll.set)
    text.grid(row=0, column=0, sticky="nsew")
    scroll.grid(row=0, column=1, sticky="ns")
    text.insert("1.0", details)
    text.configure(state="disabled")

    approved = False

    def approve() -> None:
        nonlocal approved
        approved = True
        dialog.destroy()

    actions = ttk.Frame(frame)
    actions.grid(row=1, column=0, columnspan=2, sticky="e", pady=(12, 0))
    cancel = ttk.Button(actions, text="Cancel", command=dialog.destroy, default="active")
    cancel.pack(side="left", padx=8)
    ttk.Button(actions, text="Apply Changes", command=approve).pack(side="left")
    dialog.bind("<Escape>", lambda _: dialog.destroy())
    cancel.focus_set()
    root.wait_window(dialog)
    return approved

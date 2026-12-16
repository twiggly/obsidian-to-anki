from __future__ import annotations

import threading
import traceback
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from queue import Empty, SimpleQueue
from time import perf_counter
from typing import TYPE_CHECKING

from ..anki.configuration import ConfigurationPlan
from ..anki.sync import (
    apply_recommended_deck_settings,
    build_anki_preflight_result,
    check_anki_connection,
    fetch_anki_catalog,
    fetch_note_type_fields,
    install_obsidian_definitions_note_type,
)
from ..common import PREVIEW_CARD_LIMIT, unexpected_error_message
from ..delivery import deliver_cards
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
    NoteCard,
    ScanResult,
)
from ..reporting import attach_delivery_report
from ..scanner import scan_cards, scan_vault_tags

if TYPE_CHECKING:
    import tkinter as tk


_ErrorCallback = Callable[[str, str | None], None]


def _run_task[Result](
    operation: Callable[[], Result],
    action: str,
    on_success: Callable[[Result], None],
    on_error: _ErrorCallback,
) -> None:
    try:
        result = operation()
    except (ExportError, OSError) as exc:
        on_error(str(exc), exc.report_text if isinstance(exc, ExportError) else None)
    except Exception:
        on_error(unexpected_error_message(action), traceback.format_exc())
    else:
        # Completion failures must not be reported as failed exports or Anki writes.
        on_success(result)


@dataclass
class _TaskState:
    """Owned by the Tk thread, shared by the main window and all its dialogs."""

    protected: int = 0
    read_polls: set[str] = field(default_factory=set)
    closing: bool = False
    when_idle: Callable[[], None] | None = None

    def finish_protected(self) -> None:
        self.protected -= 1
        if not self.protected and self.when_idle is not None:
            finish, self.when_idle = self.when_idle, None
            finish()


def _task_state(root: tk.Misc) -> _TaskState:
    state = vars(root).get("_exporter_tasks")
    if state is None:
        state = root._exporter_tasks = _TaskState()
    return state


def shutdown_tasks(root: tk.Misc, when_idle: Callable[[], None]) -> None:
    """Drop disposable reads, keeping Tk alive until writes and record locks finish."""
    state = _task_state(root)
    state.closing = True
    for token in state.read_polls:
        root.after_cancel(token)
    state.read_polls.clear()
    if state.protected:
        state.when_idle = when_idle
    else:
        when_idle()


def _start_task[**Args](
    root: tk.Misc,
    run_callbacks: Callable[[Callable[Args, None], _ErrorCallback], None],
    on_success: Callable[Args, None],
    on_error: _ErrorCallback,
    *,
    protected: bool = False,
) -> None:
    state = _task_state(root)
    if state.closing:
        return

    # Even calling root.after from a worker can race destruction of the Tcl interpreter.
    results: SimpleQueue[tuple[bool, tuple, dict]] = SimpleQueue()

    def success(*args: Args.args, **kwargs: Args.kwargs) -> None:
        results.put((True, args, kwargs))

    def error(message: str, details: str | None) -> None:
        results.put((False, (message, details), {}))

    worker = threading.Thread(target=partial(run_callbacks, success, error), daemon=not protected)
    try:
        worker.start()
    except RuntimeError as exc:
        on_error(f"Could not start background task: {exc}", None)
        return
    if protected:
        state.protected += 1

    def dispatch() -> None:
        nonlocal token
        if not protected:
            state.read_polls.discard(token)
            if state.closing:
                return
        try:
            succeeded, args, kwargs = results.get_nowait()
        except Empty:
            token = root.after(25, dispatch)
            if not protected:
                state.read_polls.add(token)
            return
        try:
            callback = on_success if succeeded else on_error
            callback(*args, **kwargs)
        finally:
            if protected:
                state.finish_protected()

    token = root.after(0, dispatch)
    if not protected:
        state.read_polls.add(token)


def start_missing_note_task(
    root: tk.Misc,
    operation: Callable[[], object],
    on_success: Callable[[object], None],
    on_error: _ErrorCallback,
) -> None:
    _start_task(
        root,
        lambda success, error: _run_task(operation, "missing-note review", success, error),
        on_success,
        on_error,
        protected=True,  # Read-only reviews also hold the exclusive record lock.
    )


def run_preview_scan_callbacks(
    options: ExportOptions,
    on_success: Callable[
        [
            ExportOptions,
            ScanResult,
            AnkiPreflightSummary | None,
            str | None,
            AnkiPreflightResult | None,
        ],
        None,
    ],
    on_error: Callable[[str, str | None], None],
    scan_fn: Callable[[ExportOptions, int], ScanResult] = scan_cards,
    preflight_fn: Callable[
        [ExportOptions, list], AnkiPreflightResult
    ] = build_anki_preflight_result,
) -> None:
    def operation() -> tuple[
        ScanResult, AnkiPreflightSummary | None, str | None, AnkiPreflightResult | None
    ]:
        scan_result = scan_fn(options, PREVIEW_CARD_LIMIT)
        preflight_summary: AnkiPreflightSummary | None = None
        preflight_error: str | None = None
        preflight_result: AnkiPreflightResult | None = None
        blocked = scan_result.duplicate_fronts and options.duplicate_handling in ("error", "warn")
        if options.sync_to_anki and not blocked:
            started = perf_counter()
            try:
                preflight_result = preflight_fn(options, scan_result.cards)
                preflight_summary = preflight_result.summary
            except (ExportError, OSError) as exc:
                preflight_error = str(exc)
            except Exception:
                preflight_error = unexpected_error_message("Anki preflight")
            scan_result = replace(scan_result, preview_preflight_seconds=perf_counter() - started)
        return scan_result, preflight_summary, preflight_error, preflight_result

    _run_task(operation, "preview", lambda result: on_success(options, *result), on_error)


def start_preview_scan(
    root: tk.Misc,
    options: ExportOptions,
    on_success: Callable[
        [
            ExportOptions,
            ScanResult,
            AnkiPreflightSummary | None,
            str | None,
            AnkiPreflightResult | None,
        ],
        None,
    ],
    on_error: Callable[[str, str | None], None],
) -> None:
    _start_task(
        root,
        lambda success, error: run_preview_scan_callbacks(options, success, error),
        on_success,
        on_error,
    )


def run_tag_catalog_callbacks(
    vault_path: Path,
    include_folders: tuple[str, ...],
    on_success: Callable[[tuple[str, ...]], None],
    on_error: Callable[[str, str | None], None],
    scan_fn: Callable[[Path, tuple[str, ...]], tuple[str, ...]] = scan_vault_tags,
) -> None:
    _run_task(lambda: scan_fn(vault_path, include_folders), "tag scan", on_success, on_error)


def start_tag_catalog_scan(
    root: tk.Misc,
    vault_path: Path,
    include_folders: tuple[str, ...],
    on_success: Callable[[tuple[str, ...]], None],
    on_error: Callable[[str, str | None], None],
    *,
    on_exclusions: Callable[[tuple[Path, ...]], None] | None = None,
) -> None:
    excluded: list[Path] = []

    def complete(tags: tuple[str, ...]) -> None:
        on_success(tags)
        if excluded and on_exclusions is not None:
            on_exclusions(tuple(excluded))

    _start_task(
        root,
        lambda success, error: run_tag_catalog_callbacks(
            vault_path,
            include_folders,
            success,
            error,
            scan_fn=partial(scan_vault_tags, on_excluded=excluded.append),
        ),
        complete,
        on_error,
    )


def run_anki_catalog_callbacks(
    anki_connect_url: str,
    on_success: Callable[[AnkiCatalog], None],
    on_error: Callable[[str, str | None], None],
    fetch_fn: Callable[[str], AnkiCatalog] = fetch_anki_catalog,
) -> None:
    _run_task(lambda: fetch_fn(anki_connect_url), "Anki refresh", on_success, on_error)


def run_anki_connection_check_callbacks(
    anki_connect_url: str,
    on_success: Callable[[], None],
    on_error: Callable[[str, str | None], None],
    check_fn: Callable[[str], None] = check_anki_connection,
) -> None:
    _run_task(
        lambda: check_fn(anki_connect_url),
        "Anki connection check",
        lambda _: on_success(),
        on_error,
    )


def start_anki_connection_check(
    root: tk.Misc,
    anki_connect_url: str,
    on_success: Callable[[], None],
    on_error: Callable[[str, str | None], None],
) -> None:
    _start_task(
        root,
        lambda success, error: run_anki_connection_check_callbacks(
            anki_connect_url, success, error
        ),
        on_success,
        on_error,
    )


def start_anki_catalog_refresh(
    root: tk.Misc,
    anki_connect_url: str,
    on_success: Callable[[AnkiCatalog], None],
    on_error: Callable[[str, str | None], None],
) -> None:
    _start_task(
        root,
        lambda success, error: run_anki_catalog_callbacks(anki_connect_url, success, error),
        on_success,
        on_error,
    )


def run_anki_field_catalog_callbacks(
    anki_connect_url: str,
    note_type_name: str,
    on_success: Callable[[AnkiFieldCatalog], None],
    on_error: Callable[[str, str | None], None],
    fetch_fn: Callable[[str, str], AnkiFieldCatalog] = fetch_note_type_fields,
) -> None:
    _run_task(
        lambda: fetch_fn(anki_connect_url, note_type_name),
        "Anki field refresh",
        on_success,
        on_error,
    )


def start_anki_field_catalog_refresh(
    root: tk.Misc,
    anki_connect_url: str,
    note_type_name: str,
    on_success: Callable[[AnkiFieldCatalog], None],
    on_error: Callable[[str, str | None], None],
) -> None:
    _start_task(
        root,
        lambda success, error: run_anki_field_catalog_callbacks(
            anki_connect_url, note_type_name, success, error
        ),
        on_success,
        on_error,
    )


def start_configuration_review[Result](
    root: tk.Misc,
    read_plan: Callable[[], ConfigurationPlan[Result]],
    on_success: Callable[[ConfigurationPlan[Result]], None],
    on_error: _ErrorCallback,
) -> None:
    _start_task(
        root,
        lambda success, error: _run_task(read_plan, "Anki settings review", success, error),
        on_success,
        on_error,
    )


def run_anki_note_type_install_callbacks(
    anki_connect_url: str,
    on_success: Callable[[AnkiNoteTypeInstallResult], None],
    on_error: Callable[[str, str | None], None],
    install_fn: Callable[..., AnkiNoteTypeInstallResult] = install_obsidian_definitions_note_type,
    *,
    approved_plan: ConfigurationPlan[AnkiNoteTypeInstallResult] | None = None,
) -> None:
    if approved_plan is not None:
        install_fn = partial(install_fn, approved_plan=approved_plan)
    _run_task(lambda: install_fn(anki_connect_url), "note type install", on_success, on_error)


def run_anki_deck_settings_callbacks(
    anki_connect_url: str,
    deck_name: str,
    on_success: Callable[[AnkiDeckSettingsResult], None],
    on_error: Callable[[str, str | None], None],
    apply_fn: Callable[..., AnkiDeckSettingsResult] = apply_recommended_deck_settings,
    *,
    approved_plan: ConfigurationPlan[AnkiDeckSettingsResult] | None = None,
) -> None:
    if approved_plan is not None:
        apply_fn = partial(apply_fn, approved_plan=approved_plan)
    _run_task(
        lambda: apply_fn(anki_connect_url, deck_name),
        "deck settings update",
        on_success,
        on_error,
    )


def start_anki_note_type_install(
    root: tk.Misc,
    anki_connect_url: str,
    on_success: Callable[[AnkiNoteTypeInstallResult], None],
    on_error: Callable[[str, str | None], None],
    *,
    approved_plan: ConfigurationPlan[AnkiNoteTypeInstallResult] | None = None,
) -> None:
    _start_task(
        root,
        lambda success, error: run_anki_note_type_install_callbacks(
            anki_connect_url, success, error, approved_plan=approved_plan
        ),
        on_success,
        on_error,
        protected=True,
    )


def start_anki_deck_settings_update(
    root: tk.Misc,
    anki_connect_url: str,
    deck_name: str,
    on_success: Callable[[AnkiDeckSettingsResult], None],
    on_error: Callable[[str, str | None], None],
    *,
    approved_plan: ConfigurationPlan[AnkiDeckSettingsResult] | None = None,
) -> None:
    _start_task(
        root,
        lambda success, error: run_anki_deck_settings_callbacks(
            anki_connect_url, deck_name, success, error, approved_plan=approved_plan
        ),
        on_success,
        on_error,
        protected=True,
    )


def _deliver_with_preflight(
    options: ExportOptions,
    cards: list[NoteCard],
    anki_preflight_result: AnkiPreflightResult | None,
) -> DeliveryResult:
    return deliver_cards(options, cards, anki_preflight_result=anki_preflight_result)


def run_delivery_callbacks(
    options: ExportOptions,
    scan_result: ScanResult,
    on_success: Callable[[ExportOptions, ScanResult, DeliveryResult], None],
    on_error: Callable[[str, str | None], None],
    deliver_fn: Callable[
        [ExportOptions, list, AnkiPreflightResult | None], DeliveryResult
    ] = _deliver_with_preflight,
    anki_preflight_result: AnkiPreflightResult | None = None,
) -> None:
    def operation() -> DeliveryResult:
        delivery_result = deliver_fn(options, scan_result.cards, anki_preflight_result)
        return attach_delivery_report(options, scan_result, delivery_result)

    _run_task(
        operation, "delivery", lambda result: on_success(options, scan_result, result), on_error
    )


def start_delivery(
    root: tk.Misc,
    options: ExportOptions,
    scan_result: ScanResult,
    on_success: Callable[[ExportOptions, ScanResult, DeliveryResult], None],
    on_error: Callable[[str, str | None], None],
    anki_preflight_result: AnkiPreflightResult | None = None,
) -> None:
    _start_task(
        root,
        lambda success, error: run_delivery_callbacks(
            options,
            scan_result,
            success,
            error,
            anki_preflight_result=anki_preflight_result,
        ),
        on_success,
        on_error,
        protected=True,
    )

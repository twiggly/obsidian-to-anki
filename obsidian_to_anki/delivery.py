from __future__ import annotations

from collections.abc import Callable, Sequence
from time import perf_counter

from .anki.sync import sync_cards_to_anki
from .common import validate_anki_fields
from .exporting import run_export, validate_output_path
from .models import (
    AnkiPreflightResult,
    AnkiSyncResult,
    DeliveryResult,
    ExportOptions,
    NoteCard,
    PartialDeliveryError,
)


def deliver_cards(
    options: ExportOptions,
    cards: Sequence[NoteCard],
    export_fn: Callable[[ExportOptions, Sequence[NoteCard]], int] = run_export,
    sync_fn: Callable[
        [ExportOptions, Sequence[NoteCard], AnkiPreflightResult | None], AnkiSyncResult
    ] = sync_cards_to_anki,
    anki_preflight_result: AnkiPreflightResult | None = None,
) -> DeliveryResult:
    if not cards:
        return DeliveryResult(output_path=options.output_path)

    if options.sync_to_anki:
        validate_anki_fields(options.anki_front_field, options.anki_back_field)
    if options.output_path is not None and export_fn is not run_export:
        validate_output_path(options, cards)

    delivery_started_at = perf_counter()
    export_count = 0
    export_seconds = 0.0
    if options.output_path is not None:
        export_started_at = perf_counter()
        export_count = export_fn(options, cards)
        export_seconds = perf_counter() - export_started_at

    sync_result = None
    sync_seconds = 0.0
    if options.sync_to_anki:
        sync_started_at = perf_counter()
        try:
            sync_result = sync_fn(options, cards, anki_preflight_result)
        except Exception as exc:
            if options.output_path is None or not export_count:
                raise
            # Keep the committed file visible even if sync failed after some remote writes.
            stopped_at = perf_counter()
            partial = DeliveryResult(
                export_count=export_count,
                output_path=options.output_path,
                export_seconds=export_seconds,
                sync_seconds=stopped_at - sync_started_at,
                total_seconds=stopped_at - delivery_started_at,
            )
            raise PartialDeliveryError(partial, exc) from exc
        sync_seconds = perf_counter() - sync_started_at

    return DeliveryResult(
        export_count=export_count,
        output_path=options.output_path,
        sync_result=sync_result,
        export_seconds=export_seconds,
        sync_seconds=sync_seconds,
        total_seconds=perf_counter() - delivery_started_at,
    )

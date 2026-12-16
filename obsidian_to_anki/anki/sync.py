from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from functools import partial
from time import perf_counter

from ..common import validate_anki_fields
from ..models import (
    AnkiCatalog,
    AnkiDeckSettingsResult,
    AnkiFieldCatalog,
    AnkiNoteTypeInstallResult,
    AnkiPreflightResult,
    AnkiPreflightSummary,
    AnkiSyncResult,
    ExportOptions,
    NoteCard,
)
from .catalog import (
    check_anki_connection as check_anki_connection_impl,
)
from .catalog import (
    fetch_anki_catalog as fetch_anki_catalog_impl,
)
from .catalog import (
    fetch_note_type_fields as fetch_note_type_fields_impl,
)
from .configuration import ConfigurationPlan, review_configuration
from .connect_client import (
    ANKI_CONNECT_API_VERSION,
    MAX_BATCH_ITEMS,
    AnkiConnectError,
    format_anki_error,
    normalize_anki_connect_url,
)
from .connect_client import (
    invoke_anki_connect as invoke_anki_connect_impl,
)
from .connect_client import (
    invoke_anki_connect_multi as invoke_anki_connect_multi_impl,
)
from .connect_client import (
    request as request,
)
from .connect_client import (
    unexpected_anki_response_message as unexpected_anki_response_message,
)
from .deck_settings import apply_recommended_deck_settings as apply_recommended_deck_settings_impl
from .deck_settings import read_deck_plan
from .note_types import (
    OBSIDIAN_DEFINITIONS_NOTE_TYPE_NAME,
    read_note_type_plan,
)
from .note_types import (
    install_obsidian_definitions_note_type as install_obsidian_definitions_note_type_impl,
)
from .sync_engine import (
    build_anki_notes as build_anki_notes_impl,
)
from .sync_engine import (
    build_anki_preflight_result as build_anki_preflight_result_impl,
)
from .sync_engine import (
    sync_cards_to_anki as sync_cards_to_anki_impl,
)
from .tracking import read_tracking, track_sync

ANKI_MULTI_ACTION_BATCH_SIZE = MAX_BATCH_ITEMS

__all__ = [
    "ANKI_CONNECT_API_VERSION",
    "AnkiCatalog",
    "AnkiConnectError",
    "AnkiDeckSettingsResult",
    "AnkiFieldCatalog",
    "AnkiNoteTypeInstallResult",
    "AnkiPreflightResult",
    "AnkiPreflightSummary",
    "AnkiSyncResult",
    "OBSIDIAN_DEFINITIONS_NOTE_TYPE_NAME",
    "ExportOptions",
    "NoteCard",
    "build_anki_notes",
    "build_anki_preflight_result",
    "build_anki_preflight_summary",
    "apply_recommended_deck_settings",
    "check_anki_connection",
    "fetch_anki_catalog",
    "fetch_note_type_fields",
    "format_anki_error",
    "install_obsidian_definitions_note_type",
    "invoke_anki_connect",
    "normalize_anki_connect_url",
    "sync_cards_to_anki",
]


def invoke_anki_connect(url: str, action: str, params: dict[str, object] | None = None) -> object:
    return invoke_anki_connect_impl(url, action, params)


def _invoke_anki_connect_multi(url: str, actions: Sequence[dict[str, object]]) -> list[object]:
    return invoke_anki_connect_multi_impl(url, actions, invoke_anki_connect_fn=invoke_anki_connect)


def fetch_anki_catalog(anki_connect_url: str) -> AnkiCatalog:
    return fetch_anki_catalog_impl(
        anki_connect_url,
        invoke_anki_connect_fn=invoke_anki_connect,
    )


def check_anki_connection(anki_connect_url: str) -> None:
    check_anki_connection_impl(
        anki_connect_url,
        invoke_anki_connect_fn=invoke_anki_connect,
    )


def fetch_note_type_fields(anki_connect_url: str, note_type_name: str) -> AnkiFieldCatalog:
    return fetch_note_type_fields_impl(
        anki_connect_url,
        note_type_name,
        invoke_anki_connect_fn=invoke_anki_connect,
    )


def build_anki_notes(options: ExportOptions, cards: Sequence[NoteCard]) -> list[dict[str, object]]:
    return build_anki_notes_impl(options, cards)


def sync_cards_to_anki(
    options: ExportOptions,
    cards: Sequence[NoteCard],
    preflight_result: AnkiPreflightResult | None = None,
) -> AnkiSyncResult:
    validate_anki_fields(options.anki_front_field, options.anki_back_field)
    if not cards:
        return sync_cards_to_anki_impl(
            options,
            cards,
            preflight_result=preflight_result,
            invoke_anki_connect_fn=invoke_anki_connect,
        )

    started = perf_counter()
    with track_sync(options, invoke=invoke_anki_connect) as tracker:
        setup_seconds = perf_counter() - started
        result = sync_cards_to_anki_impl(
            options,
            cards,
            preflight_result=preflight_result,
            invoke_anki_connect_fn=invoke_anki_connect,
            tracker=tracker,
        )
        finalizing = perf_counter()
    tracking_seconds = setup_seconds + (perf_counter() - finalizing)
    return replace(
        result,
        tracking_warnings=tuple(tracker.warnings),
        timing=replace(result.timing, tracking_seconds=tracking_seconds),
    )


def build_anki_preflight_summary(
    options: ExportOptions,
    cards: Sequence[NoteCard],
) -> AnkiPreflightSummary:
    return build_anki_preflight_result(options, cards).summary


def build_anki_preflight_result(
    options: ExportOptions,
    cards: Sequence[NoteCard],
) -> AnkiPreflightResult:
    validate_anki_fields(options.anki_front_field, options.anki_back_field)
    return build_anki_preflight_result_impl(
        options,
        cards,
        tracker=read_tracking(options, invoke_anki_connect) if cards else None,
        invoke_anki_connect_fn=invoke_anki_connect,
    )


def review_note_type_install(
    anki_connect_url: str,
) -> ConfigurationPlan[AnkiNoteTypeInstallResult]:
    return review_configuration(anki_connect_url, invoke_anki_connect, read_note_type_plan)


def review_deck_settings(
    anki_connect_url: str, deck_name: str
) -> ConfigurationPlan[AnkiDeckSettingsResult]:
    return review_configuration(
        anki_connect_url, invoke_anki_connect, partial(read_deck_plan, deck_name=deck_name)
    )


def install_obsidian_definitions_note_type(
    anki_connect_url: str,
    *,
    approved_plan: ConfigurationPlan[AnkiNoteTypeInstallResult] | None = None,
) -> AnkiNoteTypeInstallResult:
    return install_obsidian_definitions_note_type_impl(
        anki_connect_url,
        invoke_anki_connect_fn=invoke_anki_connect,
        approved_plan=approved_plan,
    )


def apply_recommended_deck_settings(
    anki_connect_url: str,
    deck_name: str,
    *,
    approved_plan: ConfigurationPlan[AnkiDeckSettingsResult] | None = None,
) -> AnkiDeckSettingsResult:
    return apply_recommended_deck_settings_impl(
        anki_connect_url,
        deck_name,
        invoke_anki_connect_fn=invoke_anki_connect,
        approved_plan=approved_plan,
    )

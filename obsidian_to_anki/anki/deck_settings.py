from __future__ import annotations

from copy import deepcopy
from functools import partial
from typing import Any

from ..models import AnkiDeckSettingsResult
from .configuration import ConfigurationPlan, ConfigurationStep, apply_configuration
from .connect_client import (
    AnkiConnectError,
    invoke_anki_connect,
    is_valid_anki_id,
    unexpected_anki_response_message,
)
from .managed_notes import AnkiTransport
from .note_types import OBSIDIAN_DEFINITIONS_NOTE_TYPE_NAME

RECOMMENDED_DECK_NEW_CARDS_PER_DAY = 10
RECOMMENDED_DECK_MAX_REVIEWS_PER_DAY = 200
RECOMMENDED_DECK_LEARNING_STEPS = (1, 10)
RECOMMENDED_DECK_RELEARNING_STEPS = (10,)
RECOMMENDED_DECK_NEW_GATHER_PRIORITY = 4
RECOMMENDED_DECK_NEW_SORT_ORDER = 2
RECOMMENDED_DECK_REVIEW_ORDER = 0


def _validate_deck_name(deck_name: str) -> str:
    normalized = deck_name.strip()
    if not normalized:
        raise AnkiConnectError("Choose an Anki deck before applying the recommended deck settings.")
    return normalized


def _validate_mapping(value: object, action: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise AnkiConnectError(unexpected_anki_response_message(action))
    return value


def recommended_deck_settings_preset_name(deck_name: str) -> str:
    return f"{OBSIDIAN_DEFINITIONS_NOTE_TYPE_NAME} - {deck_name}"


def _setting_changes(config: dict[str, Any]) -> list[str]:
    new = _validate_mapping(config.setdefault("new", {}), "getDeckConfig")
    review = _validate_mapping(config.setdefault("rev", {}), "getDeckConfig")
    lapse = _validate_mapping(config.setdefault("lapse", {}), "getDeckConfig")
    intervals = new.get("ints", [])
    if not isinstance(intervals, list) or any(type(value) is not int for value in intervals):
        raise AnkiConnectError(unexpected_anki_response_message("getDeckConfig"))

    changes = []

    def set_value(section: dict[str, Any], key: str, label: str, value: object) -> None:
        current = section.get(key)
        if current != value:
            before = "unset" if current is None else str(current)
            changes.append(f"• {label}   {before} → {value}")
            section[key] = value

    set_value(
        config,
        "newGatherPriority",
        "New gather order (random notes)",
        RECOMMENDED_DECK_NEW_GATHER_PRIORITY,
    )
    set_value(
        config,
        "newSortOrder",
        "New sort order (card type, then random)",
        RECOMMENDED_DECK_NEW_SORT_ORDER,
    )
    set_value(
        config, "reviewOrder", "Review order (due date, then random)", RECOMMENDED_DECK_REVIEW_ORDER
    )
    set_value(new, "bury", "Bury new siblings", True)
    set_value(new, "perDay", "New cards/day", RECOMMENDED_DECK_NEW_CARDS_PER_DAY)
    set_value(new, "delays", "Learning steps (minutes)", list(RECOMMENDED_DECK_LEARNING_STEPS))
    set_value(new, "ints", "Graduating and easy intervals (days)", [1, 4, *intervals[2:]])
    set_value(review, "bury", "Bury review siblings", True)
    set_value(review, "perDay", "Max reviews/day", RECOMMENDED_DECK_MAX_REVIEWS_PER_DAY)
    set_value(
        lapse, "delays", "Relearning steps (minutes)", list(RECOMMENDED_DECK_RELEARNING_STEPS)
    )
    return changes


def recommended_settings_description() -> str:
    return "\n".join(_setting_changes({}))


def read_deck_plan(
    url: str, invoke: AnkiTransport, *, deck_name: str
) -> ConfigurationPlan[AnkiDeckSettingsResult]:
    deck = _validate_deck_name(deck_name)
    response = invoke(url, "getDeckConfig", {"deck": deck})
    if response is False:
        raise AnkiConnectError(
            f"Anki couldn't load the current deck settings for '{deck}'. Try again in Anki and make sure the deck still exists."
        )
    source = _validate_mapping(response, "getDeckConfig")
    source_id = source.get("id")
    source_name = source.get("name")
    if (
        not is_valid_anki_id(source_id)
        or not isinstance(source_name, str)
        or not source_name.strip()
    ):
        raise AnkiConnectError(unexpected_anki_response_message("getDeckConfig"))

    preset = recommended_deck_settings_preset_name(deck)
    create = source_name != preset
    updated = deepcopy(source)
    changes = _setting_changes(updated)
    steps = []
    if create:
        steps.append(
            ConfigurationStep(
                "cloneDeckConfigId",
                {"name": preset, "cloneFrom": source_id},
                f"Copy the preset ‘{source_name}’ to a new preset ‘{preset}’.",
                f"Created the preset ‘{preset}’.",
            )
        )
        updated.update(id=None, name=preset)
    if changes:
        steps.append(
            ConfigurationStep(
                "saveDeckConfig",
                {"config": updated},
                "\n".join([f"Save these changes in ‘{preset}’", *changes]),
                f"Saved the preset ‘{preset}’.",
            )
        )
    if create:
        steps.append(
            ConfigurationStep(
                "setDeckConfigId",
                {"decks": [deck]},
                f"Assign ‘{preset}’ to ‘{deck}’ in place of ‘{source_name}’.",
                f"Assigned the preset ‘{preset}’ to ‘{deck}’.",
            )
        )
    target = f"Deck ‘{deck}’"
    if not create:
        target += f" (affects all decks using the preset ‘{preset}’)"
    return ConfigurationPlan(
        target,
        deepcopy(source),
        tuple(steps),
        AnkiDeckSettingsResult(deck, preset, created=create, changed=bool(steps)),
    )


def apply_recommended_deck_settings(
    anki_connect_url: str,
    deck_name: str,
    *,
    invoke_anki_connect_fn: AnkiTransport = invoke_anki_connect,
    approved_plan: ConfigurationPlan[AnkiDeckSettingsResult] | None = None,
) -> AnkiDeckSettingsResult:
    return apply_configuration(
        anki_connect_url,
        invoke_anki_connect_fn,
        partial(read_deck_plan, deck_name=deck_name),
        approved_plan,
    )

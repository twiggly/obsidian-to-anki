"""Pure classification shared by preview and execution."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path

from ..models import AnkiPreflightSummary, ExportOptions, NoteCard, SyncDecision
from .connect_client import AnkiConnectError
from .existing_notes import ExistingAnkiNote, plan_existing_update


def plan_changes(
    options: ExportOptions,
    cards: Sequence[NoteCard],
    can_add: Sequence[bool],
    existing: Mapping[str, Sequence[ExistingAnkiNote]],
    conflicts: Mapping[int, str],
) -> tuple[SyncDecision, ...]:
    decisions = []
    fronts: dict[str, Path] = {}
    targets: dict[int, Path] = {}
    for card, allowed in zip(cards, can_add, strict=True):
        front = card.front
        key = front.casefold()
        if key in fronts:
            raise AnkiConnectError(
                f"Duplicate front '{front}' for '{fronts[key]}' and '{card.source_path}'. "
                "Resolve duplicate fronts before syncing."
            )
        fronts[key] = card.source_path
        decision = SyncDecision(
            card.source_path, front, card.back, tuple(card.tags), "add" if allowed else "rejected"
        )
        matches = existing.get(front)
        if not matches:
            decisions.append(decision)
            continue
        # A skip can cover several matches. Never imply that one was selected.
        if options.anki_existing_notes != "update" and len(matches) > 1:
            decisions.append(replace(decision, action="skip"))
            continue

        prior = matches[0]
        decision = replace(
            decision,
            action="skip",
            note_id=prior.note_id,
            prior_fields=tuple(sorted(prior.fields.items())),
            prior_tags=prior.tags,
            decks=tuple(sorted(prior.decks)),
        )
        if options.anki_existing_notes != "update":
            decisions.append(decision)
            continue

        update = plan_existing_update(
            options,
            front,
            {options.anki_front_field: front, options.anki_back_field: card.back},
            card.tags,
            matches,
            source=card.source_path,
        )
        note_id = update.note_id
        if note_id in targets:
            raise AnkiConnectError(
                f"Anki note {note_id} is targeted by both '{targets[note_id]}' and "
                f"'{card.source_path}'. Resolve the conflict before syncing."
            )
        targets[note_id] = card.source_path
        if note_id in conflicts:
            action = "conflict"
        elif update.fields_to_update:
            action = "update"
        elif update.tags_to_add:
            action = "tags"
        else:
            action = "unchanged"
        decisions.append(
            replace(
                decision,
                action=action,
                tags_to_add=update.tags_to_add,
                warning=conflicts.get(note_id),
            )
        )
    return tuple(decisions)


def summarize(options: ExportOptions, decisions: tuple[SyncDecision, ...]) -> AnkiPreflightSummary:
    counts = Counter(item.action for item in decisions)
    return AnkiPreflightSummary(
        new_count=counts["add"],
        update_count=counts["update"],
        skip_count=counts["skip"] + counts["conflict"],
        deck_name=options.anki_deck,
        note_type=options.anki_note_type,
        tag_only_count=counts["tags"],
        unchanged_count=counts["unchanged"],
        rejected_count=counts["rejected"],
        warnings=tuple(item.warning for item in decisions if item.warning),
    )

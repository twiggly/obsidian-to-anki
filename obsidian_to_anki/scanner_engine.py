from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from collections.abc import Callable, Iterator, Sequence
from dataclasses import replace
from pathlib import Path
from time import perf_counter

from .body_cleanup import clean_body
from .common import (
    DUPLICATE_PATH_LIMIT,
    DUPLICATE_SUMMARY_LIMIT,
    PREVIEW_CARD_LIMIT,
    effective_target_tags,
    validate_vault_path,
)
from .html_render import markdownish_to_html
from .models import ExportError, ExportOptions, NoteCard, ScanResult
from .note_parser import extract_tags, split_frontmatter
from .scan_filters import iter_markdown_note_paths


def scan_cards(options: ExportOptions, preview_limit: int = PREVIEW_CARD_LIMIT) -> ScanResult:
    scan_started_at = perf_counter()
    validate_vault_path(options.vault_path)
    excluded: list[Path] = []
    cards = list(
        iter_cards(
            vault_path=options.vault_path,
            target_tags=effective_target_tags(
                options.target_tag,
                options.additional_target_tags,
            ),
            html_output=options.html_output,
            italicize_quoted_text=options.italicize_quoted_text,
            flatten_note_links=options.flatten_note_links,
            include_folders=options.include_folders,
            on_excluded=excluded.append,
        )
    )
    front_groups = group_cards_by_front(cards)
    duplicate_fronts = build_duplicate_front_map(front_groups)
    resolved_cards, duplicate_resolutions = resolve_duplicate_fronts(
        cards,
        front_groups,
        options.duplicate_handling,
        options.vault_path,
    )
    preview_cards = resolved_cards[:preview_limit] if preview_limit > 0 else []

    return ScanResult(
        cards=resolved_cards,
        preview_cards=preview_cards,
        total_matches=len(resolved_cards),
        duplicate_fronts=duplicate_fronts,
        duplicate_resolutions=duplicate_resolutions,
        scan_seconds=perf_counter() - scan_started_at,
        excluded_paths=tuple(excluded),
    )


def _iter_parsed_notes(
    vault_path: Path,
    include_folders: tuple[str, ...],
    on_excluded: Callable[[Path], None] | None,
) -> Iterator[tuple[Path, str, set[str]]]:
    for path in iter_markdown_note_paths(
        vault_path, include_folders=include_folders, on_excluded=on_excluded
    ):
        try:
            raw_text = path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ExportError(
                f"Cannot read note '{path}': the file must be saved as UTF-8 text."
            ) from exc
        except OSError as exc:
            message = f"Cannot read note '{path}': {exc.strerror or str(exc)}"
            if isinstance(exc, PermissionError):
                message += ". Check access permissions and try again."
            raise ExportError(message) from exc

        frontmatter, body = split_frontmatter(raw_text)
        yield path, body, extract_tags(frontmatter, body)


def scan_vault_tags(
    vault_path: Path,
    include_folders: tuple[str, ...] = (),
    *,
    on_excluded: Callable[[Path], None] | None = None,
) -> tuple[str, ...]:
    validate_vault_path(vault_path)
    tags: set[str] = set()
    for _, _, note_tags in _iter_parsed_notes(vault_path, include_folders, on_excluded):
        tags.update(note_tags)

    return tuple(sorted(tags, key=str.casefold))


def build_duplicate_summary(duplicate_fronts: dict[str, tuple[Path, ...]]) -> str:
    lines: list[str] = []
    items = list(duplicate_fronts.items())

    for front, paths in items[:DUPLICATE_SUMMARY_LIMIT]:
        lines.append(f"- {front} ({len(paths)} matches)")
        for path in paths[:DUPLICATE_PATH_LIMIT]:
            lines.append(f"    {path}")
        if len(paths) > DUPLICATE_PATH_LIMIT:
            lines.append(f"    ... {len(paths) - DUPLICATE_PATH_LIMIT} more")

    remaining = len(items) - DUPLICATE_SUMMARY_LIMIT
    if remaining > 0:
        lines.append(f"... {remaining} more duplicate fronts")

    return "\n".join(lines)


def group_cards_by_front(cards: Sequence[NoteCard]) -> dict[str, list[NoteCard]]:
    groups: dict[str, list[NoteCard]] = defaultdict(list)
    for card in cards:
        groups[card.front.casefold()].append(card)
    return groups


def build_duplicate_front_map(
    front_groups: dict[str, list[NoteCard]],
) -> dict[str, tuple[Path, ...]]:
    duplicate_fronts: dict[str, tuple[Path, ...]] = {}
    for entries in front_groups.values():
        if len(entries) > 1:
            display_front = entries[0].front
            duplicate_fronts[display_front] = tuple(card.source_path for card in entries)
    return dict(sorted(duplicate_fronts.items(), key=lambda item: item[0].casefold()))


def resolve_duplicate_fronts(
    cards: Sequence[NoteCard],
    front_groups: dict[str, list[NoteCard]],
    strategy: str,
    vault_path: Path,
) -> tuple[list[NoteCard], dict[str, tuple[str, ...]]]:
    if strategy == "warn":
        return list(cards), {}

    duplicate_groups = {key: entries for key, entries in front_groups.items() if len(entries) > 1}
    if not duplicate_groups:
        return list(cards), {}

    if strategy == "error":
        raise ExportError(
            f"Detected {len(duplicate_groups)} duplicate card fronts. Change the duplicate handling option to continue."
        )

    if strategy == "skip":
        seen_fronts: set[str] = set()
        resolved_cards: list[NoteCard] = []
        duplicate_resolutions = {
            entries[0].front: (entries[0].front,) for entries in duplicate_groups.values()
        }
        for card in cards:
            front_key = card.front.casefold()
            if front_key in seen_fronts:
                continue
            seen_fronts.add(front_key)
            resolved_cards.append(card)
        return resolved_cards, dict(
            sorted(duplicate_resolutions.items(), key=lambda item: item[0].casefold())
        )

    if strategy == "suffix":
        # A generated front may also be a real filename, or match another group's suffix.
        reserved_fronts = set(front_groups)
        replacements: dict[tuple[str, Path], NoteCard] = {}
        duplicate_resolutions: dict[str, tuple[str, ...]] = {}
        for entries in duplicate_groups.values():
            updated_cards: list[NoteCard] = []
            for original_card, label in zip(
                entries, build_duplicate_suffix_labels(entries, vault_path), strict=True
            ):
                front = f"{original_card.front} ({label})"
                number = 1
                while front.casefold() in reserved_fronts:
                    number += 1
                    front = f"{original_card.front} ({label} #{number})"
                reserved_fronts.add(front.casefold())
                updated_card = replace(original_card, front=front)
                replacements[(original_card.front.casefold(), original_card.source_path)] = (
                    updated_card
                )
                updated_cards.append(updated_card)
            duplicate_resolutions[entries[0].front] = tuple(card.front for card in updated_cards)
        return [
            replacements.get((card.front.casefold(), card.source_path), card) for card in cards
        ], dict(sorted(duplicate_resolutions.items(), key=lambda item: item[0].casefold()))

    raise ExportError(f"Unsupported duplicate handling strategy: {strategy}")


def build_duplicate_suffix_labels(cards: Sequence[NoteCard], vault_path: Path) -> list[str]:
    parent_labels = [duplicate_parent_label(card, vault_path) for card in cards]
    if len({label.casefold() for label in parent_labels}) == len(parent_labels):
        return parent_labels

    return [duplicate_full_label(card, vault_path) for card in cards]


def duplicate_parent_label(card: NoteCard, vault_path: Path) -> str:
    relative_path = card.source_path.relative_to(vault_path)
    parent_label = relative_path.parent.as_posix()
    if parent_label != ".":
        return parent_label
    return duplicate_full_label(card, vault_path)


def duplicate_full_label(card: NoteCard, vault_path: Path) -> str:
    return card.source_path.relative_to(vault_path).with_suffix("").as_posix()


def iter_cards(
    vault_path: Path,
    target_tags: tuple[str, ...],
    html_output: bool,
    italicize_quoted_text: bool,
    flatten_note_links: bool,
    include_folders: tuple[str, ...],
    *,
    on_excluded: Callable[[Path], None] | None = None,
) -> Iterator[NoteCard]:
    for path, body, tags in _iter_parsed_notes(vault_path, include_folders, on_excluded):
        if not any(target_tag in tags for target_tag in target_tags):
            continue

        front = path.stem.strip()
        back = clean_body(body, flatten_note_links=flatten_note_links)

        if html_output:
            back = markdownish_to_html(back, italicize_quoted_text=italicize_quoted_text)
            # The renderer escapes user text. Only its own tags can appear literally.
            text = re.sub(r"<[^>]+>", "", back)
        else:
            text = back
        # Formatting controls alone have no visible answer. Preserve them inside real text.
        if not any(not ch.isspace() and unicodedata.category(ch) != "Cf" for ch in text):
            continue

        yield NoteCard(front=front, back=back, tags=sorted(tags), source_path=path)

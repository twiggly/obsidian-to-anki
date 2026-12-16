from __future__ import annotations

from dataclasses import replace

from .common import duplicate_handling_warning_message
from .models import DeliveryResult, ExportOptions, ScanResult


def format_seconds(seconds: float) -> str:
    return f"{seconds:.2f}s"


def timing_breakdown_lines(
    scan_result: ScanResult,
    delivery_result: DeliveryResult | None = None,
) -> list[str]:
    summary_parts = [f"scan {format_seconds(scan_result.scan_seconds)}"]
    if scan_result.preview_preflight_seconds is not None:
        summary_parts.append(
            f"preview preflight {format_seconds(scan_result.preview_preflight_seconds)}"
        )

    if delivery_result is None:
        return [f"Timing: {', '.join(summary_parts)}"]

    if delivery_result.output_path is not None:
        summary_parts.append(f"export {format_seconds(delivery_result.export_seconds)}")

    if delivery_result.sync_result is not None:
        summary_parts.append(f"sync {format_seconds(delivery_result.sync_seconds)}")

    summary_parts.append(f"delivery total {format_seconds(delivery_result.total_seconds)}")
    lines = [f"Timing: {', '.join(summary_parts)}"]
    if delivery_result.sync_result is not None:
        timing = delivery_result.sync_result.timing
        lines.append(
            f"Anki sync: preflight {format_seconds(timing.preflight_seconds)}, "
            f"writes {format_seconds(timing.write_seconds)}, "
            f"tracking {format_seconds(timing.tracking_seconds)}"
        )
        if timing.validation_seconds or timing.existing_lookup_seconds or timing.can_add_seconds:
            lines.append(
                f"Preflight: validate {format_seconds(timing.validation_seconds)}, "
                f"lookup {format_seconds(timing.existing_lookup_seconds)}, "
                f"check duplicates {format_seconds(timing.can_add_seconds)}"
            )
    return lines


def _notes(count: int, adjective: str = "") -> str:
    noun = "note" if count == 1 else "notes"
    return f"{count} {adjective}{noun}"


def delivery_complete_message(
    options: ExportOptions,
    delivery_result: DeliveryResult,
    duplicate_count: int,
) -> str:
    message_parts: list[str] = []
    if delivery_result.export_count and delivery_result.output_path is not None:
        message_parts.append(delivery_result.export_message)

    if delivery_result.sync_result is not None:
        sync_result = delivery_result.sync_result
        if sync_result.added_count:
            sync_message = (
                f"Added {_notes(sync_result.added_count)} to Anki deck '{sync_result.deck_name}' "
                f"using note type '{sync_result.note_type}'."
            )
        elif sync_result.updated_count:
            sync_message = (
                f"Updated {_notes(sync_result.updated_count, 'existing Anki ')} in deck '{sync_result.deck_name}' "
                f"using note type '{sync_result.note_type}'."
            )
        else:
            sync_message = f"No new Anki notes were added to deck '{sync_result.deck_name}'."
        if sync_result.updated_count and sync_result.added_count:
            sync_message += f" Updated {_notes(sync_result.updated_count, 'existing ')}."
        if sync_result.tag_only_count:
            sync_message += f" Added tags only to {_notes(sync_result.tag_only_count)}."
        if sync_result.unchanged_count:
            sync_message += f" Left {_notes(sync_result.unchanged_count)} unchanged."
        skips = sync_result.skipped_count
        if skips:
            sync_message += f" Skipped {_notes(skips, 'existing ')}."
        if sync_result.rejected_fronts:
            sync_message += f" Anki declined to add {_notes(sync_result.rejected_count)}."
        message_parts.append(sync_message)
        warnings = sync_result.tracking_warnings
        message_parts.extend(f"Warning: {warning}" for warning in warnings[:3])
        if len(warnings) > 3:
            message_parts.append(f"See the report for all {len(warnings)} tracking warnings.")

    message = " ".join(message_parts) or "Completed processing cards."
    if duplicate_count:
        message += (
            f" {duplicate_handling_warning_message(options.duplicate_handling, duplicate_count)}"
        )
    return message


def build_delivery_report(
    options: ExportOptions,
    scan_result: ScanResult,
    delivery_result: DeliveryResult,
) -> str | None:
    lines: list[str] = []

    if scan_result.duplicate_fronts:
        lines.append("Duplicate fronts detected:")
        for front, paths in scan_result.duplicate_fronts.items():
            lines.append(f"- {front}")
            for path in paths:
                lines.append(f"  - {path}")
            resolved_fronts = scan_result.duplicate_resolutions.get(front, ())
            if resolved_fronts:
                lines.append(f"  - resolved as: {', '.join(resolved_fronts)}")
        lines.append("")

    sync_result = delivery_result.sync_result
    if sync_result is not None and sync_result.tracking_warnings:
        lines.append("Local sync tracking warnings:")
        lines.extend(f"- {warning}" for warning in sync_result.tracking_warnings)
        lines.append("")
    if sync_result is not None:
        for heading, fronts in (
            ("Existing Anki notes skipped", sync_result.skipped_fronts),
            ("Anki declined to add these notes", sync_result.rejected_fronts),
            ("Existing Anki notes updated", sync_result.updated_fronts),
            ("Anki notes with only tags added", sync_result.tag_only_fronts),
            ("Unchanged Anki notes", sync_result.unchanged_fronts),
        ):
            if fronts:
                lines.append(f"{heading}:")
                lines.extend(f"- {front}" for front in fronts)
                lines.append("")

    while lines and not lines[-1]:
        lines.pop()
    if not lines:
        return None
    return "\n".join(lines) + "\n"


def attach_delivery_report(
    options: ExportOptions,
    scan_result: ScanResult,
    delivery_result: DeliveryResult,
) -> DeliveryResult:
    report_text = build_delivery_report(options, scan_result, delivery_result)
    if report_text is None:
        return delivery_result

    return replace(delivery_result, report_text=report_text)

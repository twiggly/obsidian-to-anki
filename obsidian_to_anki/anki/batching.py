"""Plan bounded requests using the same JSON envelope as the transport."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable

from .connect_client import (
    MAX_BATCH_ITEMS,
    MAX_REQUEST_BYTES,
    AnkiConnectError,
    encode_anki_request,
)


def request_ranges(
    action: str,
    key: str,
    items: Iterable[object],
    label: Callable[[int], str],
    *,
    count_limit: int = MAX_BATCH_ITEMS,
) -> list[tuple[int, int]]:
    """Validate every item before sending anything. Return half-open ranges in input order."""
    if count_limit < 1:
        raise ValueError("Batch size must be positive.")
    limit = min(count_limit, MAX_BATCH_ITEMS)
    envelope = len(encode_anki_request(action, {key: []}))
    ranges = []
    start = 0
    size = envelope
    count = 0
    for index, item in enumerate(items):
        # The transport uses json.dumps defaults, so escaped JSON is ASCII and
        # each additional list member is preceded by a comma and one space.
        encoded = len(json.dumps(item).encode("utf-8"))
        if envelope + encoded > MAX_REQUEST_BYTES:
            raise AnkiConnectError(
                f"{action} for {label(index)} needs {envelope + encoded} bytes. "
                f"The request limit is {MAX_REQUEST_BYTES} bytes. Shorten the note and preview again."
            )
        if index - start == limit or (index > start and size + 2 + encoded > MAX_REQUEST_BYTES):
            ranges.append((start, index))
            start = index
            size = envelope
        size += encoded + (2 if index > start else 0)
        count = index + 1
    if count:
        ranges.append((start, count))
    return ranges

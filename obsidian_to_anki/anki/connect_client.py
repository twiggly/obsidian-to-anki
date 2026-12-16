from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from http.client import HTTPException
from typing import Any
from urllib import error, request
from urllib.parse import urlsplit

from ..models import ExportError

ANKI_CONNECT_API_VERSION = 5
MAX_BATCH_ITEMS = 250
MAX_REQUEST_BYTES = 1024 * 1024

_BATCH_KEYS = {
    "addNotes": "notes",
    "canAddNotes": "notes",
    "deleteNotes": "notes",
    "notesInfo": "notes",
    "cardsInfo": "cards",
    "multi": "actions",
    "addTags": "notes",
}

_NULL_WRITES = {
    "updateNoteFields",
    "addTags",
    "deleteNotes",
    "modelTemplateAdd",
    "updateModelTemplates",
    "updateModelStyling",
}
_ID_WRITES = {"addNote", "cloneDeckConfigId"}
_BOOLEAN_WRITES = {"saveDeckConfig", "setDeckConfigId"}
_WRITE_ACTIONS = _NULL_WRITES | _ID_WRITES | _BOOLEAN_WRITES | {"createModel", "addNotes"}


class AnkiConnectError(ExportError):
    def __init__(
        self,
        message: str,
        raw_error: object | None = None,
        *,
        uncertain: bool = False,
        multi_results: tuple[object, ...] | None = None,
    ) -> None:
        self.detail = message
        if uncertain:
            message += " The write outcome is uncertain. Check Anki before trying again."
        super().__init__(message)
        self.raw_error = raw_error
        self.uncertain = uncertain
        self.multi_results = multi_results


def unexpected_anki_response_message(action: str) -> str:
    return f"AnkiConnect returned an unexpected response while running '{action}'."


def format_anki_error(error_value: object) -> str:
    if isinstance(error_value, list):
        return "; ".join(str(item) for item in error_value)
    return str(error_value)


def is_duplicate_note_error(error_value: object, *, expected_count: int | None = None) -> bool:
    duplicate = "cannot create note because it is a duplicate"
    if isinstance(error_value, list):
        return (
            bool(error_value)
            and expected_count in (None, len(error_value))
            and all(
                isinstance(item, str) and item.strip().casefold() == duplicate
                for item in error_value
            )
        )
    if not isinstance(error_value, str):
        return False
    message = error_value.strip().casefold()
    if message.startswith("[") and message.endswith("]"):
        # The legacy dispatcher stringifies its error list. Only an exact list of
        # duplicate failures permits single-note fallback, never a mixed failure.
        quoted = {f"'{duplicate}'", f'"{duplicate}"'}
        errors = message[1:-1].split(",")
        return expected_count in (None, len(errors)) and all(
            item.strip() in quoted for item in errors
        )
    return expected_count in (None, 1) and message == duplicate


def is_valid_anki_id(value: object) -> bool:
    return type(value) is int and 0 < value < 2**63


def normalize_anki_connect_url(url: str) -> str:
    normalized = url.strip().rstrip("/")
    if not normalized:
        raise AnkiConnectError("Enter an AnkiConnect URL to sync directly to Anki.")
    try:
        parsed = urlsplit(normalized)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.port == 0
            or any(char.isspace() or not char.isprintable() for char in normalized)
        ):
            raise ValueError
    except ValueError as exc:
        raise AnkiConnectError("Enter a valid HTTP or HTTPS AnkiConnect URL.") from exc
    return normalized


def encode_anki_request(action: str, params: dict[str, Any] | None = None) -> bytes:
    payload = {"action": action, "version": ANKI_CONNECT_API_VERSION, "params": params or {}}
    try:
        return json.dumps(payload).encode("utf-8")
    except (TypeError, ValueError, RecursionError) as exc:
        raise AnkiConnectError(f"Could not encode AnkiConnect request for '{action}'.") from exc


def validate_anki_names(value: object, action: str) -> list[str]:
    if not isinstance(value, list) or not all(
        isinstance(name, str) and name.strip() for name in value
    ):
        raise AnkiConnectError(unexpected_anki_response_message(action))
    return value


def _validate_batch_size(action: str, params: dict[str, Any]) -> None:
    key = _BATCH_KEYS.get(action)
    if key and isinstance(params.get(key), (list, tuple)) and len(params[key]) > MAX_BATCH_ITEMS:
        raise AnkiConnectError(f"'{action}' exceeds the limit of {MAX_BATCH_ITEMS} items.")


def _validate_actions(actions: object) -> None:
    if not isinstance(actions, list) or any(
        not isinstance(item, dict)
        or not isinstance(item.get("action"), str)
        or not item["action"].strip()
        or item["action"] == "multi"
        or not isinstance(item.get("params", {}), dict)
        for item in actions
    ):
        raise AnkiConnectError("Invalid or nested AnkiConnect 'multi' request.")
    for item in actions:
        _validate_batch_size(item["action"], item.get("params", {}))


def _has_writes(actions: Sequence[dict[str, Any]]) -> bool:
    return any(item["action"] in _WRITE_ACTIONS for item in actions)


def validate_write_result(
    action: str, result: object, *, params: dict[str, Any] | None = None
) -> None:
    """Validate the acknowledgement before counting a write or issuing its receipt."""
    if action in _NULL_WRITES:
        valid = result is None
    elif action in _ID_WRITES:
        valid = is_valid_anki_id(result)
    elif action in _BOOLEAN_WRITES:
        valid = result is True
    elif action == "createModel":
        expected_name = (params or {}).get("modelName")
        valid = (
            isinstance(result, dict)
            and is_valid_anki_id(result.get("id"))
            and isinstance(result.get("name"), str)
            and bool(result["name"].strip())
            and (expected_name is None or result["name"] == expected_name)
        )
    elif action == "addNotes":
        notes = (params or {}).get("notes")
        valid = isinstance(notes, list) and isinstance(result, list) and len(result) == len(notes)
        if valid:
            ids = [value for value in result if value is not None]
            valid = all(is_valid_anki_id(value) for value in ids) and len(set(ids)) == len(ids)
    else:
        raise AnkiConnectError(f"Cannot verify an unknown AnkiConnect write '{action}'.")
    if not valid:
        raise AnkiConnectError(unexpected_anki_response_message(action), uncertain=True)


def _validate_result(action: str, params: dict[str, Any], result: Any) -> None:
    if action in _WRITE_ACTIONS:
        validate_write_result(action, result, params=params)
    elif action in {"deckNames", "modelNames", "modelFieldNames"}:
        validate_anki_names(result, action)
    elif action == "multi":
        _validate_multi(params["actions"], result)


def _validate_multi(actions: Sequence[dict[str, Any]], results: object) -> list[object]:
    writing = _has_writes(actions)
    if not isinstance(results, list) or len(results) != len(actions):
        raise AnkiConnectError(unexpected_anki_response_message("multi"), uncertain=writing)
    for index, (item, result) in enumerate(zip(actions, results, strict=True), start=1):
        action = item["action"]
        try:
            if isinstance(result, dict) and result.get("error") is not None:
                raise AnkiConnectError(format_anki_error(result["error"]))
            _validate_result(action, item.get("params", {}), result)
        except AnkiConnectError as exc:
            raise AnkiConnectError(
                f"AnkiConnect did not confirm 'multi' action {index} ('{action}'). {exc.detail}",
                raw_error=result,
                uncertain=writing,
                multi_results=tuple(results),
            ) from exc
    return results


def invoke_anki_connect(url: str, action: str, params: dict[str, Any] | None = None) -> Any:
    normalized_url = normalize_anki_connect_url(url)
    params = params or {}
    # The sync engine splits requests before writing. Enforce the same limits
    # here for standalone actions and callers of the public transport.
    _validate_batch_size(action, params)
    if action == "multi":
        _validate_actions(params.get("actions"))
        writing = _has_writes(params["actions"])
    else:
        writing = action in _WRITE_ACTIONS
    data = encode_anki_request(action, params)
    if len(data) > MAX_REQUEST_BYTES:
        raise AnkiConnectError(
            f"'{action}' exceeds the request limit of {MAX_REQUEST_BYTES} bytes."
        )
    try:
        http_request = request.Request(
            normalized_url,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
    except ValueError as exc:
        raise AnkiConnectError(f"Invalid AnkiConnect URL for '{action}'.") from exc

    try:
        with request.urlopen(http_request, timeout=5) as response:
            body = json.loads(response.read().decode("utf-8"))
    except error.HTTPError as exc:
        exc.close()
        raise AnkiConnectError(
            f"AnkiConnect returned HTTP {exc.code} while running '{action}'.", uncertain=writing
        ) from exc
    except (OSError, HTTPException) as exc:
        raise AnkiConnectError(
            f"Couldn't reach AnkiConnect while running '{action}'. "
            "Open Anki and make sure the AnkiConnect add-on is installed.",
            uncertain=writing,
        ) from exc
    except (ValueError, RecursionError) as exc:
        raise AnkiConnectError(
            f"AnkiConnect returned invalid data while running '{action}'.", uncertain=writing
        ) from exc

    if (
        not isinstance(body, dict)
        or "result" not in body
        or "error" not in body
        or (body["result"] is not None and body["error"] is not None)
    ):
        raise AnkiConnectError(unexpected_anki_response_message(action), uncertain=writing)

    if body["error"] is not None:
        raise AnkiConnectError(
            f"AnkiConnect failed while running '{action}': {format_anki_error(body['error'])}",
            raw_error=body["error"],
            uncertain=action == "multi" and writing,
        )

    _validate_result(action, params, body["result"])
    return body["result"]


def invoke_anki_connect_multi(
    url: str,
    actions: Sequence[dict[str, object]],
    *,
    invoke_anki_connect_fn: Callable[[str, str, dict[str, object] | None], object] | None = None,
) -> list[object]:
    if not actions:
        return []
    items = list(actions)
    _validate_actions(items)
    invoke = invoke_anki_connect if invoke_anki_connect_fn is None else invoke_anki_connect_fn
    results = invoke(url, "multi", {"actions": items})
    return _validate_multi(items, results)

import io
import json
import unittest
from http.client import IncompleteRead
from unittest import mock
from urllib import error

from obsidian_to_anki import anki
from obsidian_to_anki.anki import connect_client as anki_connect_client
from obsidian_to_anki.anki.connect_client import (
    AnkiConnectError,
    format_anki_error,
    invoke_anki_connect,
    invoke_anki_connect_multi,
    is_duplicate_note_error,
    normalize_anki_connect_url,
)


class AnkiConnectClientTests(unittest.TestCase):
    def test_encoded_request_matches_bytes_sent(self) -> None:
        params = {"notes": [{"fields": {"Front": "µ"}}]}
        with mock.patch.object(
            anki_connect_client.request,
            "urlopen",
            return_value=io.BytesIO(b'{"result": [true], "error": null}'),
        ) as opened:
            self.assertEqual(anki.invoke_anki_connect("http://anki", "canAddNotes", params), [True])
        encoded = anki_connect_client.encode_anki_request("canAddNotes", params)
        self.assertEqual(opened.call_args.args[0].data, encoded)
        self.assertEqual(json.loads(encoded)["params"], params)

    def test_invalid_urls_never_start_a_request(self) -> None:
        for url in ("invalid", "http://", "ftp://anki", "http://[", "http://a b", "http://a:70000"):
            with (
                self.subTest(url=url),
                mock.patch.object(anki_connect_client.request, "urlopen") as opened,
            ):
                with self.assertRaisesRegex(AnkiConnectError, "URL") as caught:
                    anki.invoke_anki_connect(url, "addNote", {})
                self.assertFalse(caught.exception.uncertain)
                opened.assert_not_called()

    def test_transport_failures_identify_action_and_mark_only_writes_uncertain(self) -> None:
        for action, write in (("version", False), ("addNote", True)):
            for failure in (
                error.HTTPError("http://anki", 502, "Bad Gateway", {}, None),
                IncompleteRead(b"partial"),
                TimeoutError(),
            ):
                with (
                    self.subTest(action=action, failure=failure),
                    mock.patch.object(
                        anki_connect_client.request, "urlopen", side_effect=failure
                    ) as opened,
                ):
                    with self.assertRaisesRegex(AnkiConnectError, action) as caught:
                        anki.invoke_anki_connect("http://anki", action)
                    self.assertIs(caught.exception.__cause__, failure)
                    self.assertEqual(caught.exception.uncertain, write)
                    if isinstance(failure, error.HTTPError):
                        self.assertIn("502", str(caught.exception))
                        self.assertTrue(failure.closed)
                    opened.assert_called_once()

    def test_malformed_responses_are_contextual_and_never_retried(self) -> None:
        for action, write in (("version", False), ("updateNoteFields", True)):
            for response in (b"\xff", b"not json", b"[]", b'{"result": null}'):
                with (
                    self.subTest(action=action, response=response),
                    mock.patch.object(
                        anki_connect_client.request, "urlopen", return_value=io.BytesIO(response)
                    ) as opened,
                ):
                    with self.assertRaisesRegex(AnkiConnectError, action) as caught:
                        anki.invoke_anki_connect("http://anki", action)
                    self.assertEqual(caught.exception.uncertain, write)
                    if write:
                        self.assertIn("uncertain", str(caught.exception))
                    opened.assert_called_once()

    def test_malformed_write_results_cannot_be_reported_as_success(self) -> None:
        for action, result in (
            ("addNote", True),
            ("addNote", 0),
            ("addNote", 2**63),
            ("addNotes", [101, 101]),
            ("addNotes", [101]),
            ("addNotes", [True, None]),
            ("addNotes", [2**63, None]),
            ("updateNoteFields", False),
            ("addTags", {"error": "failed"}),
            ("deleteNotes", True),
            ("createModel", None),
            ("createModel", {"id": True, "name": "Term"}),
            ("createModel", {"id": 2**63, "name": "Term"}),
            ("createModel", {"id": 2}),
            ("modelTemplateAdd", True),
            ("updateModelTemplates", False),
            ("updateModelStyling", {}),
            ("cloneDeckConfigId", False),
            ("cloneDeckConfigId", -1),
            ("cloneDeckConfigId", 2**63),
            ("saveDeckConfig", None),
            ("setDeckConfigId", 1),
        ):
            response = json.dumps({"error": None, "result": result}).encode()
            with (
                self.subTest(action=action, result=result),
                mock.patch.object(
                    anki_connect_client.request, "urlopen", return_value=io.BytesIO(response)
                ),
            ):
                with self.assertRaisesRegex(AnkiConnectError, action) as caught:
                    anki.invoke_anki_connect("http://anki", action, {"notes": [{}, {}]})
                self.assertTrue(caught.exception.uncertain)

    def test_confirmed_model_and_preset_writes(self) -> None:
        for action, result in (
            ("createModel", {"id": 123, "name": "Term"}),
            ("modelTemplateAdd", None),
            ("updateModelTemplates", None),
            ("updateModelStyling", None),
            ("cloneDeckConfigId", 123),
            ("saveDeckConfig", True),
            ("setDeckConfigId", True),
        ):
            with self.subTest(action=action):
                anki_connect_client.validate_write_result(
                    action, result, params={"modelName": "Term"}
                )
        with self.assertRaisesRegex(AnkiConnectError, "createModel"):
            anki_connect_client.validate_write_result(
                "createModel", {"id": 123, "name": "Other"}, params={"modelName": "Term"}
            )

    def test_malformed_multi_request_stops_before_any_transport(self) -> None:
        for item in ({}, 5, {"action": "multi"}, {"action": "addTags", "params": 4}):
            with (
                self.subTest(item=item),
                mock.patch.object(anki_connect_client.request, "urlopen") as opened,
            ):
                with self.assertRaisesRegex(AnkiConnectError, "multi"):
                    anki.invoke_anki_connect("http://anki", "multi", {"actions": [item]})
                with self.assertRaisesRegex(AnkiConnectError, "multi"):
                    invoke_anki_connect_multi("http://anki", [item], invoke_anki_connect_fn=opened)
                opened.assert_not_called()

    def test_exact_multi_failure_preserves_ordered_results_for_reconciliation(self) -> None:
        actions = [{"action": "updateNoteFields"}, {"action": "addTags"}]
        failure = {"result": None, "error": "failed"}
        results = [None, failure]
        response = json.dumps({"error": None, "result": results}).encode()
        with mock.patch.object(
            anki_connect_client.request, "urlopen", return_value=io.BytesIO(response)
        ):
            with self.assertRaisesRegex(AnkiConnectError, "addTags") as caught:
                anki.invoke_anki_connect("http://anki", "multi", {"actions": actions})
        self.assertTrue(caught.exception.uncertain)
        self.assertEqual(caught.exception.raw_error, failure)
        self.assertEqual(caught.exception.multi_results, tuple(results))

    def test_injected_multi_checks_each_result_and_keeps_only_aligned_batches(self) -> None:
        actions = [{"action": "updateNoteFields"}, {"action": "addTags"}]
        for results in ([False, None], [None, {"error": "failed"}], [None], {}):
            with self.subTest(results=results):
                with self.assertRaisesRegex(AnkiConnectError, "multi") as caught:
                    invoke_anki_connect_multi(
                        "http://anki",
                        actions,
                        invoke_anki_connect_fn=mock.Mock(return_value=results),
                    )
                self.assertTrue(caught.exception.uncertain)
                expected = tuple(results) if len(results) == 2 else None
                self.assertEqual(caught.exception.multi_results, expected)

    def test_explicit_duplicate_response_keeps_original_error(self) -> None:
        duplicate = "cannot create note because it is a duplicate"
        response = json.dumps({"error": duplicate, "result": None}).encode()
        with mock.patch.object(
            anki_connect_client.request, "urlopen", return_value=io.BytesIO(response)
        ):
            with self.assertRaisesRegex(AnkiConnectError, "addNote") as caught:
                anki.invoke_anki_connect("http://anki", "addNote")
        self.assertFalse(caught.exception.uncertain)
        self.assertTrue(is_duplicate_note_error(caught.exception.raw_error))

    def test_mutually_inconsistent_write_reply_is_uncertain(self) -> None:
        response = {"result": [101], "error": "cannot create note because it is a duplicate"}
        with mock.patch.object(
            anki_connect_client.request,
            "urlopen",
            return_value=io.BytesIO(json.dumps(response).encode()),
        ):
            with self.assertRaisesRegex(AnkiConnectError, "addNotes") as caught:
                anki.invoke_anki_connect("http://anki", "addNotes", {"notes": [{}]})
        self.assertTrue(caught.exception.uncertain)
        self.assertFalse(is_duplicate_note_error(caught.exception.raw_error))
        self.assertNotIn("uncertain", caught.exception.detail)
        self.assertIn("uncertain", str(caught.exception))

    def test_duplicate_detection_requires_only_complete_duplicate_errors(self) -> None:
        duplicate = "cannot create note because it is a duplicate"
        empty = "cannot create note because it is empty"
        for encode in (str, json.dumps):
            with self.subTest(encode=encode):
                self.assertTrue(is_duplicate_note_error(encode([duplicate, duplicate.upper()])))
                self.assertFalse(is_duplicate_note_error(encode([duplicate, empty])))
                self.assertFalse(is_duplicate_note_error(encode([empty, duplicate])))
        self.assertFalse(is_duplicate_note_error(f"unknown error: {duplicate}"))
        self.assertFalse(is_duplicate_note_error(f"{duplicate}; another error"))
        self.assertFalse(is_duplicate_note_error(f"['{duplicate}',"))

    def test_invoke_anki_connect_wraps_connection_errors(self) -> None:
        with mock.patch.object(
            anki_connect_client.request, "urlopen", side_effect=error.URLError("refused")
        ):
            with self.assertRaises(AnkiConnectError) as context:
                invoke_anki_connect("http://127.0.0.1:8765", "deckNames")

        self.assertIn("Couldn't reach AnkiConnect", str(context.exception))
        self.assertIn("Open Anki", str(context.exception))

    def test_invoke_anki_connect_multi_returns_empty_list_for_no_actions(self) -> None:
        self.assertEqual(invoke_anki_connect_multi("http://127.0.0.1:8765", []), [])

    def test_invoke_anki_connect_multi_validates_result_length(self) -> None:
        with mock.patch.object(anki_connect_client, "invoke_anki_connect", return_value=[1]):
            with self.assertRaises(AnkiConnectError) as context:
                invoke_anki_connect_multi(
                    "http://127.0.0.1:8765",
                    [{"action": "deckNames"}, {"action": "modelNames"}],
                )

        self.assertEqual(
            str(context.exception),
            "AnkiConnect returned an unexpected response while running 'multi'.",
        )

    def test_duplicate_note_error_helper_handles_lists(self) -> None:
        self.assertTrue(
            is_duplicate_note_error(
                [
                    "cannot create note because it is a duplicate",
                    "Cannot create note because it is a duplicate",
                ]
            )
        )
        self.assertFalse(
            is_duplicate_note_error(["cannot create note because it is a duplicate", "other"])
        )

    def test_multi_uses_injected_transport_and_preserves_null_results(self) -> None:
        invoke = mock.Mock(return_value=[None, ["Default"]])
        actions = [{"action": "updateNoteFields"}, {"action": "deckNames"}]

        result = invoke_anki_connect_multi("http://anki", actions, invoke_anki_connect_fn=invoke)

        self.assertEqual(result, [None, ["Default"]])
        invoke.assert_called_once_with("http://anki", "multi", {"actions": actions})

    def test_multi_rejects_invalid_responses_from_injected_transport(self) -> None:
        for response in (None, {}, [], [None, None]):
            with self.subTest(response=response):
                with self.assertRaisesRegex(AnkiConnectError, "'multi'"):
                    invoke_anki_connect_multi(
                        "http://anki",
                        [{"action": "deckNames"}],
                        invoke_anki_connect_fn=mock.Mock(return_value=response),
                    )

    def test_empty_multi_does_not_call_injected_transport(self) -> None:
        invoke = mock.Mock()
        self.assertEqual(
            invoke_anki_connect_multi("http://anki", [], invoke_anki_connect_fn=invoke), []
        )
        invoke.assert_not_called()

    def test_format_and_normalize_helpers(self) -> None:
        self.assertEqual(format_anki_error(["one", "two"]), "one; two")
        self.assertEqual(
            normalize_anki_connect_url(" http://127.0.0.1:8765/ "), "http://127.0.0.1:8765"
        )


if __name__ == "__main__":
    unittest.main()

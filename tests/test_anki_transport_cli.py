import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

from obsidian_to_anki import cli
from obsidian_to_anki.anki import connect_client
from tests.test_anki_tracking import SyncAnki


class AnkiTransportCliTests(unittest.TestCase):
    def assert_cli_failure(self, failure: str, reply: bytes) -> str:
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        for front in ("term", "other"):
            (root / f"{front}.md").write_text("new\n#definition", encoding="utf-8")
        anki = SyncAnki()
        if failure in ("notesInfo", "multi"):
            anki.add(900, back="old")
        if failure == "multi":
            anki.add(901, front="other", back="old")
        writes = []

        def respond(request, timeout):
            payload = json.loads(request.data)
            action = payload["action"]
            if action in {"addNotes", "addNote", "multi", "deleteNotes"}:
                writes.append(action)
            if action == failure:
                if action == "multi":
                    first, second = payload["params"]["actions"]
                    self.assertEqual(first["params"]["note"]["id"], 901)
                    self.assertEqual(second["params"]["note"]["id"], 900)
                    anki(request.full_url, "multi", {"actions": [first]})
                return io.BytesIO(reply)
            value = anki(request.full_url, action, payload["params"])
            return io.BytesIO(json.dumps({"result": value, "error": None}).encode())

        url = "invalid" if failure == "URL" else "http://anki"
        args = [
            "--vault",
            str(root),
            "--anki",
            "--anki-existing-notes",
            "update",
            "--anki-connect-url",
            url,
        ]
        stderr = io.StringIO()
        with (
            patch("obsidian_to_anki.sync_record.DEFAULT_SYNC_RECORD_PATH", root / "record.json"),
            patch.object(connect_client.request, "urlopen", side_effect=respond),
            redirect_stderr(stderr),
        ):
            exit_code = cli.main(args)
        self.assertEqual(writes, [failure] if failure in ("addNotes", "multi") else [])
        self.assertEqual(exit_code, 1)
        self.assertIn(failure, stderr.getvalue())
        self.assertNotIn("Traceback", stderr.getvalue())
        self.assertFalse((root / "record.json").exists())
        self.assertFalse((root / "record.json.lock").exists())
        return stderr.getvalue()

    def test_missing_result_and_per_action_error_are_reconciled_through_cli(self):
        for reply in (
            {"error": None},
            {"result": [None, {"error": "field refused"}], "error": None},
        ):
            with self.subTest(reply=reply):
                output = self.assert_cli_failure("multi", json.dumps(reply).encode())
                self.assertIn("Completed 1 — updateNoteFields for note 901", output)
                self.assertIn("Failed 1 — updateNoteFields for note 900", output)
                if "result" in reply:
                    self.assertIn("field refused", output)

    def test_mixed_or_contradictory_batch_error_never_replays_writes(self) -> None:
        duplicate = "cannot create note because it is a duplicate"
        mixed = str([duplicate, "cannot create note because it is empty"])
        for result, failure, outcome in (
            (None, mixed, "Failed 2"),
            (None, [duplicate], "Unresolved 2"),
            (None, str([duplicate]), "Unresolved 2"),
            (None, duplicate, "Unresolved 2"),
            ([101, 102], duplicate, "Unresolved 2"),
        ):
            with self.subTest(result=result, failure=failure):
                reply = json.dumps({"result": result, "error": failure}).encode()
                self.assertIn(outcome, self.assert_cli_failure("addNotes", reply))

    def test_bad_url_bytes_catalog_and_wrong_id_fail_without_writes_or_traceback(self) -> None:
        anki = SyncAnki()
        anki.add(1, back="old")
        for failure, reply in (
            ("URL", b""),
            ("version", b"\xff"),
            ("deckNames", b'{"result": "Default", "error": null}'),
            ("notesInfo", json.dumps({"result": [anki.notes[1]], "error": None}).encode()),
        ):
            with self.subTest(failure=failure):
                self.assert_cli_failure(failure, reply)

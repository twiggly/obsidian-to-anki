import unittest
from pathlib import Path
from unittest import mock

from obsidian_to_anki.anki.catalog import (
    fetch_anki_catalog,
    fetch_note_type_fields,
    validate_anki_target,
)
from obsidian_to_anki.anki.connect_client import AnkiConnectError
from obsidian_to_anki.models import ExportOptions


def build_options() -> ExportOptions:
    return ExportOptions(
        vault_path=Path("/tmp/vault"),
        sync_to_anki=True,
        anki_connect_url="http://127.0.0.1:8765",
        anki_deck="Lexicon",
        anki_note_type="Basic",
        anki_front_field="Front",
        anki_back_field="Back",
    )


class AnkiCatalogTests(unittest.TestCase):
    def test_malformed_names_stop_catalog_and_target_before_the_next_request(self) -> None:
        for action, prefix, name in (
            ("deckNames", [5], "Lexicon"),
            ("modelNames", [5, ["Lexicon"]], "Basic"),
        ):
            for invalid in (None, False, name, {name: 1}, [name, None], [name, " "]):
                for operation in (fetch_anki_catalog, validate_anki_target):
                    with self.subTest(action=action, invalid=invalid, operation=operation):
                        invoke = mock.Mock(side_effect=[*prefix, invalid])
                        arg = (
                            build_options() if operation == validate_anki_target else "http://anki"
                        )
                        with self.assertRaisesRegex(AnkiConnectError, action):
                            operation(arg, invoke_anki_connect_fn=invoke)
                        self.assertEqual(invoke.call_count, len(prefix) + 1)

    def test_malformed_model_field_names_stop_target_validation(self) -> None:
        for invalid in ("FrontBack", ["Front", None], ["Front", "Back", ""]):
            with self.subTest(invalid=invalid):
                invoke = mock.Mock(side_effect=[5, ["Lexicon"], ["Basic"], invalid])
                with self.assertRaisesRegex(AnkiConnectError, "modelFieldNames"):
                    validate_anki_target(build_options(), invoke_anki_connect_fn=invoke)

    def test_fetch_anki_catalog_sorts_results(self) -> None:
        invoke = mock.Mock(side_effect=[5, ["lexicon", "Default"], ["basic", "Cloze"]])

        catalog = fetch_anki_catalog("http://127.0.0.1:8765", invoke_anki_connect_fn=invoke)

        self.assertEqual(catalog.deck_names, ("Default", "lexicon"))
        self.assertEqual(catalog.note_type_names, ("basic", "Cloze"))

    def test_fetch_note_type_fields_returns_field_catalog(self) -> None:
        invoke = mock.Mock(return_value=["Front", "Back", "Extra"])

        field_catalog = fetch_note_type_fields(
            "http://127.0.0.1:8765",
            "Basic",
            invoke_anki_connect_fn=invoke,
        )

        self.assertEqual(field_catalog.note_type_name, "Basic")
        self.assertEqual(field_catalog.field_names, ("Front", "Back", "Extra"))

    def test_validate_anki_target_raises_for_missing_fields(self) -> None:
        invoke = mock.Mock(side_effect=[5, ["Lexicon"], ["Basic"]])
        fetch_fields = mock.Mock(return_value=mock.Mock(field_names=("Front",)))

        with self.assertRaises(AnkiConnectError) as context:
            validate_anki_target(
                build_options(),
                invoke_anki_connect_fn=invoke,
                fetch_note_type_fields_fn=fetch_fields,
            )

        self.assertEqual(
            str(context.exception),
            "The Anki note type 'Basic' is missing these fields: Back. Choose another note type or change the selected fields.",
        )

    def test_validate_anki_target_raises_for_missing_deck(self) -> None:
        invoke = mock.Mock(side_effect=[5, ["Default"]])

        with self.assertRaises(AnkiConnectError) as context:
            validate_anki_target(
                build_options(),
                invoke_anki_connect_fn=invoke,
            )

        self.assertEqual(
            str(context.exception),
            "The Anki deck 'Lexicon' wasn't found. Create it in Anki or choose a different deck.",
        )

    def test_validate_anki_target_raises_for_missing_note_type(self) -> None:
        invoke = mock.Mock(side_effect=[5, ["Lexicon"], ["Cloze"]])

        with self.assertRaises(AnkiConnectError) as context:
            validate_anki_target(
                build_options(),
                invoke_anki_connect_fn=invoke,
            )

        self.assertEqual(
            str(context.exception),
            "The Anki note type 'Basic' wasn't found. Choose another note type in the app or create it in Anki.",
        )


if __name__ == "__main__":
    unittest.main()

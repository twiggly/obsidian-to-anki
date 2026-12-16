import csv
import errno
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from obsidian_to_anki.anki.existing_notes import ExistingAnkiNote, build_existing_note_update_plan
from obsidian_to_anki.anki.sync import build_anki_notes
from obsidian_to_anki.body_cleanup import clean_body
from obsidian_to_anki.exporting import run_export, write_tsv_to_handle
from obsidian_to_anki.models import DeliveryResult, ExportError, ExportOptions
from obsidian_to_anki.note_parser import extract_frontmatter_tags, extract_tags
from obsidian_to_anki.preview_render import preview_sections_for_card
from obsidian_to_anki.reporting import build_delivery_report
from obsidian_to_anki.scan_filters import iter_markdown_note_paths
from obsidian_to_anki.scanner_engine import scan_cards, scan_vault_tags


class ScanReadSafetyTests(unittest.TestCase):
    def scan(self, entrypoint, vault_path, include_folders=()):
        if entrypoint == "cards":
            return scan_cards(ExportOptions(vault_path=vault_path, include_folders=include_folders))
        return scan_vault_tags(vault_path, include_folders)

    def test_unreadable_vault_raises_instead_of_returning_empty_results(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            vault = Path(directory)
            for entrypoint in ("cards", "tags"):
                for code in (errno.EACCES, errno.EPERM, errno.EIO):
                    with self.subTest(entrypoint=entrypoint, errno=code):
                        error = OSError(code, os.strerror(code), str(vault))
                        with (
                            mock.patch(
                                "obsidian_to_anki.scan_filters.os.scandir", side_effect=error
                            ),
                            self.assertRaises(ExportError) as raised,
                        ):
                            self.scan(entrypoint, vault)
                        self.assertIn(f"Cannot read vault folder '{vault}'", str(raised.exception))
                        self.assertIn(os.strerror(code), str(raised.exception))
                        self.assertIs(raised.exception.__cause__, error)
                        if isinstance(error, PermissionError):
                            self.assertIn("Check access permissions", str(raised.exception))

    def test_directory_failure_after_a_read_does_not_return_partial_results(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            vault = Path(directory)
            included = vault / "Included"
            blocked = included / "Blocked"
            blocked.mkdir(parents=True)
            (included / "First.md").write_text("Body\n#definition", encoding="utf-8")
            real_scandir = os.scandir
            error = PermissionError(errno.EACCES, "Permission denied", str(blocked))

            def scandir(path):
                if Path(path) == blocked:
                    raise error
                return real_scandir(path)

            for entrypoint in ("cards", "tags"):
                with self.subTest(entrypoint=entrypoint):
                    with (
                        mock.patch("obsidian_to_anki.scan_filters.os.scandir", side_effect=scandir),
                        mock.patch(
                            "obsidian_to_anki.scanner_engine.extract_tags", wraps=extract_tags
                        ) as parse_tags,
                        self.assertRaises(ExportError) as raised,
                    ):
                        self.scan(entrypoint, vault, ("Included",))
                    parse_tags.assert_called_once()
                    self.assertIn(str(blocked), str(raised.exception))
                    self.assertIs(raised.exception.__cause__, error)

    def test_note_read_errors_include_path_reason_and_cause(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            vault = Path(directory)
            note = vault / "Broken.md"
            note.touch()
            for entrypoint in ("cards", "tags"):
                for code in (errno.EACCES, errno.ENOENT, errno.EIO):
                    with self.subTest(entrypoint=entrypoint, errno=code):
                        error = OSError(code, os.strerror(code), str(note))
                        with (
                            mock.patch.object(Path, "read_text", side_effect=error),
                            self.assertRaises(ExportError) as raised,
                        ):
                            self.scan(entrypoint, vault)
                        self.assertIn(f"Cannot read note '{note}'", str(raised.exception))
                        self.assertIn(os.strerror(code), str(raised.exception))
                        self.assertIs(raised.exception.__cause__, error)
                        if isinstance(error, PermissionError):
                            self.assertIn("Check access permissions", str(raised.exception))

    def test_invalid_utf8_stops_both_scans_even_after_valid_notes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            vault = Path(directory)
            (vault / "A.md").write_text("Body\n#definition", encoding="utf-8")
            invalid = vault / "Z.md"
            invalid.write_bytes(b"\xff\xfeInvalid text")
            for entrypoint in ("cards", "tags"):
                with self.subTest(entrypoint=entrypoint):
                    with self.assertRaises(ExportError) as raised:
                        self.scan(entrypoint, vault)
                    self.assertIn(str(invalid), str(raised.exception))
                    self.assertIn("UTF-8", str(raised.exception))
                    self.assertIsInstance(raised.exception.__cause__, UnicodeDecodeError)

    def test_unexpected_read_errors_are_not_relabelled_as_validation_errors(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            vault = Path(directory)
            (vault / "Note.md").touch()
            for entrypoint in ("cards", "tags"):
                with self.subTest(entrypoint=entrypoint):
                    with (
                        mock.patch.object(Path, "read_text", side_effect=RuntimeError("bug")),
                        self.assertRaisesRegex(RuntimeError, "bug"),
                    ):
                        self.scan(entrypoint, vault)

    def test_nested_scope_prunes_excluded_and_hidden_entries_before_reading(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            vault = Path(directory)
            for folder in (
                "Study/Topic/Sub",
                "Study/Topic2",
                "Other",
                ".trash",
                "Study/Topic/.hidden",
            ):
                (vault / folder).mkdir(parents=True)
                (vault / folder / "Ignored.md").write_bytes(b"\xff")
            expected = [vault / "Study/Topic/A.MD", vault / "Study/Topic/Sub/B.md"]
            (vault / "Study/Topic/Sub/Ignored.md").unlink()
            for path in expected:
                path.write_text("---\ntags: definition, study\n---\nBody", encoding="utf-8-sig")
            for name in (
                "Root.md",
                "Study/Ancestor.md",
                "Study/Topic/.Hidden.md",
                "Study/Topic/Ignore.txt",
            ):
                (vault / name).write_bytes(b"\xff")
            allowed_directories = {
                vault,
                vault / "Study",
                vault / "Study/Topic",
                vault / "Study/Topic/Sub",
            }
            real_scandir = os.scandir
            real_read_text = Path.read_text

            def scandir(path):
                if Path(path) not in allowed_directories:
                    raise PermissionError(errno.EACCES, "Permission denied", str(path))
                return real_scandir(path)

            def read_text(path, *args, **kwargs):
                self.assertIn(path, expected)
                return real_read_text(path, *args, **kwargs)

            for entrypoint in ("cards", "tags"):
                with self.subTest(entrypoint=entrypoint):
                    with (
                        mock.patch("obsidian_to_anki.scan_filters.os.scandir", side_effect=scandir),
                        mock.patch.object(
                            Path, "read_text", autospec=True, side_effect=read_text
                        ) as reads,
                    ):
                        result = self.scan(entrypoint, vault, ("Study/Topic",))
                    self.assertEqual([call.args[0] for call in reads.call_args_list], expected)
                    if entrypoint == "cards":
                        self.assertEqual([card.source_path for card in result.cards], expected)
                        self.assertTrue(all(card.back == "Body" for card in result.cards))
                    else:
                        self.assertEqual(result, ("definition", "study"))

    def test_multiple_and_overlapping_filters_keep_order_without_duplicates(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            vault = Path(directory)
            names = ("Z/Last.md", "A/Sub/Nested.md", "A/First.md", "Other/Ignore.md")
            for name in names:
                path = vault / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("Body\n#definition", encoding="utf-8")
            filters = ("Z", "A/Sub", "A", "A")
            expected = [vault / name for name in ("A/First.md", "A/Sub/Nested.md", "Z/Last.md")]
            self.assertEqual(
                list(iter_markdown_note_paths(vault, include_folders=filters)), expected
            )
            result = self.scan("cards", vault, filters)
            self.assertEqual([card.source_path for card in result.cards], expected)
            self.assertEqual(self.scan("tags", vault, filters), ("definition",))

    def test_directory_symlinks_are_not_followed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            vault = root / "vault"
            vault.mkdir()
            outside = root / "outside"
            outside.mkdir()
            (outside / "Ignored.md").write_bytes(b"\xff")
            (vault / "Linked").symlink_to(outside, target_is_directory=True)
            self.assertEqual(list(iter_markdown_note_paths(vault)), [])
            self.assertEqual(list(iter_markdown_note_paths(vault, include_folders=("Linked",))), [])

    def test_empty_and_nonmatching_vaults_still_succeed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            vault = Path(directory)
            self.assertEqual(self.scan("cards", vault).total_matches, 0)
            self.assertEqual(self.scan("tags", vault), ())
            (vault / "Other.md").write_text("Body\n#other", encoding="utf-8")
            self.assertEqual(self.scan("cards", vault).total_matches, 0)
            self.assertEqual(self.scan("tags", vault), ("other",))


class TagExtractionTests(unittest.TestCase):
    def test_extract_tags_ignores_html_comments(self) -> None:
        tags = extract_tags("", "<!-- #definition -->\nBody text")

        self.assertEqual(tags, set())

    def test_extract_tags_ignores_markdown_link_fragments(self) -> None:
        tags = extract_tags("", "[link](#definition)\nBody text")

        self.assertEqual(tags, set())

    def test_extract_tags_ignores_obsidian_wikilink_heading_fragments(self) -> None:
        tags = extract_tags("", "[[#definition|label]]\nBody text")

        self.assertEqual(tags, set())

    def test_extract_frontmatter_tags_splits_unquoted_comma_separated_values(self) -> None:
        tags = extract_frontmatter_tags("tags: definition, biology")

        self.assertEqual(tags, {"definition", "biology"})

    def test_extract_frontmatter_tags_keeps_quoted_commas_as_single_tag(self) -> None:
        tags = extract_frontmatter_tags('tags: "definition, biology"')

        self.assertEqual(tags, {"definition, biology"})

    def test_extract_frontmatter_tags_ignores_inline_comments_on_scalar_values(self) -> None:
        tags = extract_frontmatter_tags("tags: definition # note")

        self.assertEqual(tags, {"definition"})

    def test_extract_frontmatter_tags_ignores_inline_comments_on_list_items(self) -> None:
        tags = extract_frontmatter_tags("tags:\n  - definition # note\n  - biology")

        self.assertEqual(tags, {"definition", "biology"})

    def test_extract_frontmatter_tags_preserves_hashes_inside_quoted_values(self) -> None:
        tags = extract_frontmatter_tags('tags: "definition # note"')

        self.assertEqual(tags, {"definition # note"})

    def test_clean_body_flattens_markdown_links_while_removing_actual_tags(self) -> None:
        cleaned = clean_body("[link](#definition)\n\n#definition")

        self.assertEqual(cleaned, "link")

    def test_clean_body_flattens_obsidian_wikilink_heading_fragments_while_removing_actual_tags(
        self,
    ) -> None:
        cleaned = clean_body("[[#definition|label]]\n\n#definition")

        self.assertEqual(cleaned, "label")

    def test_clean_body_flattens_obsidian_wikilinks_to_alias_or_heading_text(self) -> None:
        cleaned = clean_body("[[Logic#Fallacies]]\n[[Stoicism|Stoic philosophy]]")

        self.assertEqual(cleaned, "Fallacies\nStoic philosophy")

    def test_clean_body_removes_obsidian_note_embeds(self) -> None:
        cleaned = clean_body("Before\n![[Other Note]]\nAfter")

        self.assertEqual(cleaned, "Before\nAfter")

    def test_clean_body_preserves_link_syntax_inside_code_spans(self) -> None:
        cleaned = clean_body("Use `[[Logic#Fallacies]]` here")

        self.assertEqual(cleaned, "Use `[[Logic#Fallacies]]` here")

    def test_clean_body_preserves_note_links_when_flattening_is_disabled(self) -> None:
        cleaned = clean_body(
            "[[Logic#Fallacies|common fallacies]]\n[term](Logic.md)\n![[Other Note]]",
            flatten_note_links=False,
        )

        self.assertEqual(
            cleaned,
            "[[Logic#Fallacies|common fallacies]]\n[term](Logic.md)\n![[Other Note]]",
        )


class ValidationTests(unittest.TestCase):
    def test_scan_vault_tags_collects_and_sorts_tags(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            vault_path = Path(temp_dir)
            (vault_path / "A.md").write_text("#definition\n#Biology", encoding="utf-8")
            (vault_path / "B.md").write_text(
                "---\ntags: lexicon, study\n---\nBody", encoding="utf-8"
            )

            tags = scan_vault_tags(vault_path)

            self.assertEqual(tags, ("biology", "definition", "lexicon", "study"))

    def test_scan_vault_tags_respects_folder_filters(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            vault_path = Path(temp_dir)
            (vault_path / "Included").mkdir()
            (vault_path / "Excluded").mkdir()
            (vault_path / "Included" / "A.md").write_text("#definition\n#biology", encoding="utf-8")
            (vault_path / "Excluded" / "B.md").write_text("#ignored", encoding="utf-8")

            tags = scan_vault_tags(vault_path, ("Included",))

            self.assertEqual(tags, ("biology", "definition"))

    def test_scan_vault_tags_ignores_hidden_obsidian_folders(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            vault_path = Path(temp_dir)
            (vault_path / ".trash").mkdir()
            (vault_path / ".trash" / "Deleted.md").write_text("#ignored", encoding="utf-8")
            (vault_path / "Kept.md").write_text("#definition", encoding="utf-8")

            tags = scan_vault_tags(vault_path)

            self.assertEqual(tags, ("definition",))

    def test_scan_cards_rejects_missing_vault(self) -> None:
        options = ExportOptions(
            vault_path=Path("/tmp/obsidian-to-anki-missing-vault"),
            output_path=Path("/tmp/out.tsv"),
        )

        with self.assertRaises(ExportError):
            scan_cards(options, preview_limit=0)

    def test_scan_cards_accepts_existing_vault(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            vault_path = Path(temp_dir)
            (vault_path / "Definition.md").write_text("#definition\nA body", encoding="utf-8")
            options = ExportOptions(vault_path=vault_path, output_path=vault_path / "out.tsv")

            result = scan_cards(options, preview_limit=10)

            self.assertEqual(result.total_matches, 1)
            self.assertEqual(len(result.cards), 1)
            self.assertEqual(result.preview_cards[0].front, "Definition")

    def test_scan_cards_matches_any_selected_target_tag(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            vault_path = Path(temp_dir)
            (vault_path / "Definition.md").write_text("#biology\nA body", encoding="utf-8")
            options = ExportOptions(
                vault_path=vault_path,
                output_path=vault_path / "out.tsv",
                target_tag="definition",
                additional_target_tags=("biology",),
            )

            result = scan_cards(options, preview_limit=10)

            self.assertEqual(result.total_matches, 1)
            self.assertEqual(result.preview_cards[0].front, "Definition")

    def test_scan_cards_preserves_note_links_when_option_is_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            vault_path = Path(temp_dir)
            (vault_path / "Definition.md").write_text(
                "#definition\nSee [[Logic#Fallacies|common fallacies]].",
                encoding="utf-8",
            )
            options = ExportOptions(
                vault_path=vault_path,
                output_path=vault_path / "out.tsv",
                flatten_note_links=False,
            )

            result = scan_cards(options, preview_limit=10)

            self.assertEqual(
                result.preview_cards[0].back,
                "See [[Logic#Fallacies|common fallacies]].",
            )

    def test_scan_cards_always_skips_empty_cleaned_bodies(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            vault_path = Path(temp_dir)
            (vault_path / "Empty.md").write_text("#definition", encoding="utf-8")
            options = ExportOptions(vault_path=vault_path, output_path=vault_path / "out.tsv")

            result = scan_cards(options, preview_limit=10)

            self.assertEqual(result.total_matches, 0)

    def test_html_label_survives_preview_tsv_and_anki_fields(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            vault = Path(directory)
            (vault / "Term.md").write_text("noun\n#definition", encoding="utf-8")
            options = ExportOptions(vault, html_output=True, anki_existing_notes="update")
            result = scan_cards(options)

        sections = preview_sections_for_card(result.preview_cards[0], html_output=True)
        self.assertIn(("Back:", "noun"), sections)
        tsv = io.StringIO()
        write_tsv_to_handle(tsv, result.cards)
        tsv.seek(0)
        self.assertEqual(next(csv.reader(tsv, delimiter="\t"))[1], "<div>noun</div>")
        note = build_anki_notes(options, result.cards)[0]
        existing = ExistingAnkiNote(1, {"Front": "Term", "Back": "previous"}, frozenset())
        plan = build_existing_note_update_plan(options, note, {"Term": [existing]})
        self.assertEqual(plan.fields_to_update, {"Front": "Term", "Back": "<div>noun</div>"})

    def test_scan_skips_an_empty_html_result(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            vault = Path(directory)
            (vault / "Term.md").write_text("meaning\n#definition", encoding="utf-8")
            with mock.patch(
                "obsidian_to_anki.scanner_engine.markdownish_to_html", return_value="  "
            ):
                result = scan_cards(ExportOptions(vault, html_output=True))
        self.assertEqual(result.cards, [])
        self.assertEqual(result.preview_cards, [])

    def test_format_controls_alone_cannot_replace_a_back(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            vault = Path(directory)
            (vault / "Invisible.md").write_text("\u200b\u200d\u00ad\n#definition", encoding="utf-8")
            (vault / "Visible.md").write_text("A\u200dB\n#definition", encoding="utf-8")
            for html in (True, False):
                result = scan_cards(ExportOptions(vault, html_output=html))
                self.assertEqual([card.front for card in result.cards], ["Visible"])
                self.assertIn("A\u200dB", result.cards[0].back)

    def test_html_skips_markup_only_backs_and_preserves_literal_markup(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            vault = Path(directory)
            for name, body in (
                ("Empty code", "```\n\n```"),
                ("Empty emphasis", "** **"),
                ("Literal", "<div>"),
            ):
                (vault / f"{name}.md").write_text(f"{body}\n#definition", encoding="utf-8")
            result = scan_cards(ExportOptions(vault, html_output=True))
            plain = scan_cards(ExportOptions(vault))

        self.assertEqual([card.front for card in result.cards], ["Literal"])
        self.assertEqual(result.cards[0].back, "<div>&lt;div&gt;</div>")
        self.assertEqual(plain.total_matches, 3)

    def test_iter_markdown_note_paths_is_case_insensitive(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            vault_path = Path(temp_dir)
            (vault_path / "Definition.MD").write_text("#definition\nA body", encoding="utf-8")
            (vault_path / "Ignore.txt").write_text("not markdown", encoding="utf-8")

            paths = list(iter_markdown_note_paths(vault_path))

            self.assertEqual(paths, [vault_path / "Definition.MD"])

    def test_iter_markdown_note_paths_ignores_hidden_entries(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            vault_path = Path(temp_dir)
            (vault_path / ".trash").mkdir()
            (vault_path / ".trash" / "Deleted.md").write_text(
                "#definition\nOld body", encoding="utf-8"
            )
            (vault_path / ".Hidden.md").write_text("#definition\nHidden body", encoding="utf-8")
            (vault_path / "Visible.md").write_text("#definition\nVisible body", encoding="utf-8")

            paths = list(iter_markdown_note_paths(vault_path))

            self.assertEqual(paths, [vault_path / "Visible.md"])

    def test_scan_cards_accepts_utf8_bom_frontmatter_notes(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            vault_path = Path(temp_dir)
            (vault_path / "Definition.md").write_text(
                "---\ntags:\n  - definition\n---\nA body",
                encoding="utf-8-sig",
            )
            options = ExportOptions(vault_path=vault_path, output_path=vault_path / "out.tsv")

            result = scan_cards(options, preview_limit=10)

            self.assertEqual(result.total_matches, 1)
            self.assertEqual(result.preview_cards[0].back, "A body")

    def test_scan_cards_accepts_uppercase_markdown_extensions(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            vault_path = Path(temp_dir)
            (vault_path / "Definition.MD").write_text("#definition\nA body", encoding="utf-8")
            options = ExportOptions(vault_path=vault_path, output_path=vault_path / "out.tsv")

            result = scan_cards(options, preview_limit=10)

            self.assertEqual(result.total_matches, 1)
            self.assertEqual(result.preview_cards[0].front, "Definition")

    def test_scan_cards_ignores_hidden_obsidian_folders(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            vault_path = Path(temp_dir)
            (vault_path / ".trash").mkdir()
            (vault_path / ".trash" / "Deleted.md").write_text(
                "#definition\nOld body", encoding="utf-8"
            )
            (vault_path / "Definition.md").write_text("#definition\nA body", encoding="utf-8")
            options = ExportOptions(vault_path=vault_path, output_path=vault_path / "out.tsv")

            result = scan_cards(options, preview_limit=10)

            self.assertEqual(result.total_matches, 1)
            self.assertEqual([card.front for card in result.cards], ["Definition"])

    def test_scan_cards_can_skip_duplicate_fronts(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            vault_path = Path(temp_dir)
            (vault_path / "A").mkdir(parents=True)
            (vault_path / "B").mkdir(parents=True)
            (vault_path / "A" / "Term.md").write_text("#definition\nFirst", encoding="utf-8")
            (vault_path / "B" / "Term.md").write_text("#definition\nSecond", encoding="utf-8")
            options = ExportOptions(
                vault_path=vault_path,
                output_path=vault_path / "out.tsv",
                duplicate_handling="skip",
            )

            result = scan_cards(options, preview_limit=10)

            self.assertEqual(result.total_matches, 1)
            self.assertEqual(len(result.cards), 1)
            self.assertEqual(len(result.duplicate_fronts), 1)
            self.assertEqual(result.duplicate_resolutions, {"Term": ("Term",)})

    def test_scan_cards_can_suffix_duplicate_fronts(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            vault_path = Path(temp_dir)
            (vault_path / "A").mkdir(parents=True)
            (vault_path / "B").mkdir(parents=True)
            (vault_path / "A" / "Term.md").write_text("#definition\nFirst", encoding="utf-8")
            (vault_path / "B" / "Term.md").write_text("#definition\nSecond", encoding="utf-8")
            options = ExportOptions(
                vault_path=vault_path,
                output_path=vault_path / "out.tsv",
                duplicate_handling="suffix",
            )

            result = scan_cards(options, preview_limit=10)

            self.assertEqual(result.total_matches, 2)
            self.assertEqual(
                [card.front for card in result.cards],
                ["Term (A)", "Term (B)"],
            )
            self.assertEqual(
                result.duplicate_resolutions,
                {"Term": ("Term (A)", "Term (B)")},
            )

    def test_suffix_reserves_natural_fronts_across_all_destinations(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            vault = Path(directory)
            options = ExportOptions(vault, duplicate_handling="suffix")
            for name in ("Term (A).md", "A/Term.md", "B/Term.md"):
                path = vault / name
                path.parent.mkdir(exist_ok=True)
                path.write_text("meaning\n#definition", encoding="utf-8")

            result = scan_cards(options)
            self.assertEqual(scan_cards(options).cards, result.cards)

        expected = ["Term (A)", "Term (A #2)", "Term (B)"]
        self.assertEqual([card.front for card in result.preview_cards], expected)
        self.assertEqual(result.duplicate_resolutions, {"Term": tuple(expected[1:])})
        tsv = io.StringIO()
        write_tsv_to_handle(tsv, result.cards)
        tsv.seek(0)
        self.assertEqual([row[0] for row in csv.reader(tsv, delimiter="\t")], expected)
        notes = build_anki_notes(options, result.cards)
        self.assertEqual([note["fields"]["Front"] for note in notes], expected)
        report = build_delivery_report(options, result, DeliveryResult())
        self.assertIn("resolved as: Term (A #2), Term (B)", report or "")

    def test_suffix_reserves_case_variants_and_other_groups_generated_fronts(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            vault = Path(directory)
            for name in (
                "A) (B/Term.md",
                "B/term (a).md",
                "C/Term.md",
                "D/Term (A).md",
                "Term (A) (B #2).md",
            ):
                path = vault / name
                path.parent.mkdir(exist_ok=True)
                path.write_text("meaning\n#definition", encoding="utf-8")

            result = scan_cards(ExportOptions(vault, duplicate_handling="suffix"))

        fronts = [card.front for card in result.cards]
        self.assertEqual(len({front.casefold() for front in fronts}), 5)
        self.assertIn("Term (A) (B)", fronts)
        self.assertIn("Term (A) (B #2)", fronts)
        self.assertIn("term (a) (B #3)", fronts)

    def test_scan_cards_can_error_on_duplicate_fronts(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            vault_path = Path(temp_dir)
            (vault_path / "A").mkdir(parents=True)
            (vault_path / "B").mkdir(parents=True)
            (vault_path / "A" / "Term.md").write_text("#definition\nFirst", encoding="utf-8")
            (vault_path / "B" / "Term.md").write_text("#definition\nSecond", encoding="utf-8")
            options = ExportOptions(
                vault_path=vault_path,
                output_path=vault_path / "out.tsv",
                duplicate_handling="error",
            )

            with self.assertRaises(ExportError) as context:
                scan_cards(options, preview_limit=10)

        self.assertIn("Detected 1 duplicate card fronts", str(context.exception))

    def test_run_export_uses_pre_scanned_cards_without_vault_still_existing(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir, tempfile.TemporaryDirectory() as output_dir:
            vault_path = Path(temp_dir)
            note_path = vault_path / "Definition.md"
            note_path.write_text("#definition\nOriginal body", encoding="utf-8")
            output_path = Path(output_dir) / "out.tsv"
            options = ExportOptions(vault_path=vault_path, output_path=output_path)

            result = scan_cards(options, preview_limit=10)
            note_path.unlink()
            vault_path.rmdir()

            count = run_export(options, result.cards)

            self.assertEqual(count, 1)
            content = output_path.read_text(encoding="utf-8-sig")
            self.assertIn("Definition\tOriginal body\tdefinition", content)

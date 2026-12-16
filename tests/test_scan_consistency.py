import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from obsidian_to_anki.body_cleanup import clean_body
from obsidian_to_anki.common import unmask_placeholders
from obsidian_to_anki.gui import app as gui
from obsidian_to_anki.gui import tasks
from obsidian_to_anki.gui.missing_notes import review_options
from obsidian_to_anki.html_render import markdownish_to_html, render_inline_text
from obsidian_to_anki.missing_notes import review_existing_notes
from obsidian_to_anki.models import ExportError, ExportOptions
from obsidian_to_anki.note_parser import extract_tags, split_frontmatter
from obsidian_to_anki.scan_filters import iter_markdown_note_paths, normalize_folder_filters
from obsidian_to_anki.scanner_engine import scan_cards, scan_vault_tags
from obsidian_to_anki.sync_record import SyncRecordStore, source_state
from tests.test_cli import run_cli
from tests.test_gui_controller import build_controller
from tests.test_missing_notes import FakeAnki


class VaultScanConsistencyTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.vault = self.root / "vault"
        self.vault.mkdir()
        self.options = ExportOptions(self.vault)

    def test_unsupported_paths_are_reported_without_opening_them(self):
        visible = self.vault / "Visible.md"
        visible.write_text("meaning\n#definition")
        outside = self.root / "External.md"
        hidden = self.vault / ".Secret.md"
        for path in (outside, hidden):
            path.write_text("unwanted\n#definition #other")
        (self.vault / "External.md").symlink_to(outside)
        (self.vault / "Secret.md").symlink_to(hidden)
        (self.vault / "Missing.md").symlink_to(self.root / "absent.md")
        (self.vault / "Linked").symlink_to(self.root, target_is_directory=True)
        os.mkfifo(self.vault / "Pipe.md")
        expected = {"External.md", "Secret.md", "Missing.md", "Pipe.md", "Linked"}
        original = Path.read_text

        def guarded_read(path, *args, **kwargs):
            self.assertEqual(path, visible)
            return original(path, *args, **kwargs)

        with mock.patch.object(Path, "read_text", guarded_read):
            with self.subTest("cards"):
                result = scan_cards(self.options)
                self.assertEqual([card.source_path for card in result.cards], [visible])
                self.assertEqual({path.name for path in result.excluded_paths}, expected)
            with self.subTest("tags"):
                self.assertEqual(scan_vault_tags(self.vault), ("definition",))
                exclusions = []
                scan_vault_tags(self.vault, on_excluded=exclusions.append)
                self.assertEqual({path.name for path in exclusions}, expected)
        self.assertEqual(list(iter_markdown_note_paths(self.vault)), [visible])
        for name in expected - {"Linked"}:
            self.assertEqual(source_state(self.vault, name), "unsupported")

    def test_metadata_errors_abort_both_scans(self):
        blocked = self.vault / "Blocked.md"
        blocked.touch()
        original = Path.lstat

        def inspect(path, *args, **kwargs):
            if path == blocked:
                raise PermissionError("denied")
            return original(path, *args, **kwargs)

        with mock.patch.object(Path, "lstat", inspect):
            for fn, arg in ((scan_cards, self.options), (scan_vault_tags, self.vault)):
                with self.subTest(scan=fn.__name__):
                    with self.assertRaises(ExportError) as caught:
                        fn(arg)
                    self.assertIn(str(blocked), str(caught.exception))
                    self.assertIn("denied", str(caught.exception))

    def test_cli_preview_and_find_tags_report_exclusions_even_without_matches(self):
        (self.vault / "Outside.md").symlink_to(self.root / "absent.md")
        output = self.root / "out.tsv"
        status, _, stderr = run_cli(["--vault", str(self.vault), "--output", str(output)])
        self.assertEqual(status, 0)
        self.assertIn("Excluded", stderr)
        self.assertIn("Outside.md", stderr)
        self.assertFalse(output.exists())
        for operation in ("preview", "tags"):
            app = build_controller()
            app.vault_var.set(str(self.vault))
            app.output_var.set(str(output))
            with (
                self.subTest(operation=operation),
                mock.patch.object(gui, "messagebox") as dialogs,
                mock.patch.object(tasks.threading, "Thread") as thread,
            ):
                if operation == "preview":
                    app.start_preview()
                else:
                    app.scan_vault_tags()
                thread.call_args.kwargs["target"]()
                app.root.after_calls[0][1]()
                dialogs.showerror.assert_not_called()
                log = "\n".join(call.args[0] for call in app.log.call_args_list)
                self.assertIn("Excluded", log)
                self.assertIn("Outside.md", log)
                self.assertFalse(app.is_busy)

    def test_linking_skips_unreadable_links_and_reports_only_in_scope_exclusions(self):
        folder = self.vault / "Study"
        folder.mkdir()
        (folder / "term.md").write_text("meaning\n#definition")
        link = folder / "Link.md"
        link.symlink_to(self.root / "absent.md")
        (self.vault / "Other.md").symlink_to(self.root / "other.md")
        anki = FakeAnki()
        anki.add(1)
        options = ExportOptions(self.vault, include_folders=("Study",))
        store = SyncRecordStore(self.root / "sync.json")
        review = review_existing_notes(options, store=store, invoke=anki)
        self.assertEqual([item.source for item in review.candidates], ["Study/term.md"])
        self.assertEqual(review.excluded_paths, (link,))

    def test_filter_spellings_match_in_discovery_export_and_linking(self):
        study = self.vault / "Study"
        study.mkdir()
        (study / "term.md").write_text("meaning\n#definition")
        (self.vault / "Other.md").write_text("other\n#other")
        anki = FakeAnki()
        anki.add(1)
        store = SyncRecordStore(self.root / "sync.json")
        for name in ("Study", "./Study", "Study/.", "./Study/./", str(study), "."):
            with self.subTest(name=name):
                filters = (name,)
                expected = () if name == "." else ("Study",)
                self.assertEqual(normalize_folder_filters(filters, self.vault), expected)
                options = ExportOptions(self.vault, include_folders=filters)
                tags = ("definition", "other") if name == "." else ("definition",)
                self.assertEqual(scan_vault_tags(self.vault, filters), tags)
                self.assertEqual([card.front for card in scan_cards(options).cards], ["term"])
                app = build_controller()
                app.vault_var.set(str(self.vault))
                app.get_folder_filters_from_listbox.return_value = list(filters)
                review = review_existing_notes(review_options(app), store=store, invoke=anki)
                self.assertEqual([item.source for item in review.candidates], ["Study/term.md"])

    def test_unicode_tags_are_kept_whole_for_matching_and_cleanup(self):
        (self.vault / "Term.md").write_text("meaning\n#definition東京 #CAFÉ #русский/язык")
        tags = ("café", "definition東京", "русский/язык")
        self.assertEqual(scan_vault_tags(self.vault), tags)
        self.assertEqual(scan_cards(self.options).cards, [])
        for tag in tags:
            with self.subTest(tag=tag):
                result = scan_cards(ExportOptions(self.vault, target_tag=tag))
                self.assertEqual(result.cards[0].back, "meaning")
                self.assertEqual(result.cards[0].tags, tags)

    def test_combining_marks_in_tags_do_not_leak_into_the_body(self):
        (self.vault / "Term.md").write_text("meaning\n#cafe\u0301 #हिंदी")
        self.assertEqual(scan_vault_tags(self.vault), ("café", "हिंदी"))
        result = scan_cards(ExportOptions(self.vault, target_tag="café"))
        self.assertEqual(result.cards[0].back, "meaning")


class ParserConsistencyTests(unittest.TestCase):
    def test_empty_frontmatter_ends_before_a_later_horizontal_rule(self):
        self.assertEqual(
            split_frontmatter("---\r\n---\r\nFirst\r\n---\r\nLast"),
            ("", "First\n---\nLast"),
        )
        self.assertEqual(split_frontmatter("---\n---"), ("", ""))
        self.assertEqual(split_frontmatter("---\nunfinished"), ("", "---\nunfinished"))

    def test_frontmatter_list_ignores_unquoted_comments_but_preserves_hashes(self):
        source = 'tags: # group\n  - definition\n  # more\n  - "#café" # comment\nname: value'
        self.assertEqual(extract_tags(source, ""), {"definition", "café"})

    def test_comments_in_code_and_the_fence_separator_survive_cleanup(self):
        source = (
            "Use `<!-- example -->` here.\n```html\n<!-- #private -->\n#also-private\n```\nAfter"
        )
        body = source + "\n<!-- #hidden -->\n#definition"
        self.assertEqual(extract_tags("", body), {"definition"})
        for flatten in (True, False):
            with self.subTest(flatten=flatten):
                cleaned = clean_body(body, flatten_note_links=flatten)
                self.assertEqual(cleaned, source)
                rendered = markdownish_to_html(cleaned)
                self.assertIn("<code>&lt;!-- example --&gt;</code>", rendered)
                self.assertIn(
                    "<pre><code>&lt;!-- #private --&gt;\n#also-private</code></pre>", rendered
                )

    def test_empty_and_space_terminated_fences_do_not_expose_code_tags(self):
        for fence in ("```", "~~~"):
            with self.subTest(fence=fence):
                source = f"{fence}\n{fence}\n#definition\n{fence}text\n#private\n<!-- literal -->\n{fence}  \nAfter"
                self.assertEqual(extract_tags("", source), {"definition"})
                cleaned = clean_body(source)
                self.assertIn("#private\n<!-- literal -->", cleaned)
                self.assertNotIn("#definition", cleaned)
                html = markdownish_to_html(cleaned)
                self.assertIn("<code>#private\n&lt;!-- literal --&gt;</code>", html)
                self.assertEqual(html.count("<pre>"), 2)

    def test_placeholder_restoration_does_not_rescan_inserted_text(self):
        text = "@@CODE_test_0@@ @@CODE_test_1@@ @@CODE_other_0@@ @@CODE_test_99@@"
        result = unmask_placeholders(text, "CODE", ["@@CODE_test_1@@", "東京"], "test")
        self.assertEqual(result, "@@CODE_test_1@@ 東京 @@CODE_other_0@@ @@CODE_test_99@@")

    def test_many_nested_code_and_link_masks_round_trip_in_order(self):
        source = " ".join(f"[`x{i}`](#item{i}) [[#target{i}|alias{i}]]" for i in range(100))
        self.assertEqual(clean_body(source, flatten_note_links=False), source)
        expected = " ".join(f"<code>x{i}</code> alias{i}" for i in range(100))
        self.assertEqual(render_inline_text(clean_body(source)), expected)

    def test_layered_masks_preserve_literals_unicode_quotes_and_escaping(self):
        source = "“東京” [`x`](#here) [[#topic|café]] `a < b` @@SPAN_fake_0@@"
        self.assertEqual(clean_body(source + " #tag", flatten_note_links=False), source)
        self.assertEqual(clean_body(source), "“東京” `x` café `a < b` @@SPAN_fake_0@@")
        self.assertEqual(
            render_inline_text(clean_body(source), italicize_quoted_text=True),
            "<em>“東京”</em> <code>x</code> café <code>a &lt; b</code> @@SPAN_fake_0@@",
        )
        blocks = "```\nA & B\n```\n\n```\na < b\n```"
        self.assertEqual(
            markdownish_to_html(blocks),
            "<pre><code>A &amp; B</code></pre>\n<pre><code>a &lt; b</code></pre>",
        )

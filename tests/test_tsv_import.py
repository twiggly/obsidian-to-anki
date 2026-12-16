import codecs
import csv
import io
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from obsidian_to_anki.exporting import run_export, write_tsv_to_handle
from obsidian_to_anki.models import ExportOptions, NoteCard


def special_cards(vault: Path) -> list[NoteCard]:
    return [
        NoteCard("#Term", 'line 1\nline "2"', ["definition", "topic"], vault / "hash.md"),
        NoteCard('A\t"B" 東京', "hello\tworld", ["café"], vault / "quotes.md"),
        NoteCard("<em>literal</em> & &lt;", "<b>bold</b>", ["definition"], vault / "markup.md"),
    ]


class TsvImportTests(unittest.TestCase):
    def test_golden_export_for_plain_and_html_import(self):
        vault = Path(self.enterContext(TemporaryDirectory()))
        cards = special_cards(vault)
        for html_output, literal in (
            (False, "<em>literal</em> & &lt;"),
            (True, "&lt;em&gt;literal&lt;/em&gt; &amp; &amp;lt;"),
        ):
            with self.subTest(html_output=html_output):
                path = vault / "notes.tsv"
                count = run_export(ExportOptions(vault, path, html_output=html_output), cards)
                expected = (
                    '"#Term"\t"line 1\nline ""2"""\t"definition topic"\r\n'
                    '"A\t""B"" 東京"\t"hello\tworld"\tcafé\r\n'
                    f"{literal}\t<b>bold</b>\tdefinition\r\n"
                )
                self.assertEqual(path.read_bytes(), codecs.BOM_UTF8 + expected.encode())
                self.assertEqual(count, 3)
                self.assertEqual(cards[2].front, "<em>literal</em> & &lt;")
                with path.open(encoding="utf-8-sig", newline="") as stream:
                    rows = list(csv.reader(stream, delimiter="\t"))
                self.assertEqual([row[0] for row in rows], ["#Term", 'A\t"B" 東京', literal])
                self.assertEqual([row[1] for row in rows], [card.back for card in cards])

    def test_comment_like_titles_on_later_rows_and_normal_minimal_quoting(self):
        stream = io.StringIO()
        fronts = ["plain", "#separator:tab", ' #Title "quoted"', "trailing#"]
        cards = [NoteCard(front, "back", [], Path("note.md")) for front in fronts]
        self.assertEqual(write_tsv_to_handle(stream, iter(cards)), len(fronts))
        lines = stream.getvalue().splitlines()
        self.assertEqual(lines[0], "plain\tback\t")
        self.assertTrue(lines[1].startswith('"#separator:tab"\t'))
        self.assertEqual(lines[-1], "trailing#\tback\t")
        stream.seek(0)
        self.assertEqual([row[0] for row in csv.reader(stream, delimiter="\t")], fronts)

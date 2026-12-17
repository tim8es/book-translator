"""Bounded standalone HTML ordinal superscript import and rendering."""
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import book
from workflow.source_coverage import audit_standalone_html, SourceCoverageError
from workflow.epub_output import render_markdown_xhtml


class StandaloneOrdinalSuperscriptTests(unittest.TestCase):
    def extract(self, body):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fixture.html"
            source = "<html><body>" + body + "</body></html>"
            path.write_text(source, encoding="utf-8")
            chapters, _ = book.extract_chapters(path, "html")
            self.assertEqual(path.read_text(encoding="utf-8"), source)
            return source, chapters

    def test_ordinals_and_literal_caret_roundtrip(self):
        source, chapters = self.extract(
            "<h1>Dates</h1><p>1<sup>st</sup>, 2<sup>nd</sup>, "
            "3<sup>rd</sup>, <em>4<sup>th</sup></em>. Literal ^th^.</p>"
        )
        text = chapters[0].content
        self.assertIn("1^st^, 2^nd^, 3^rd^, *4^th^*", text)
        self.assertIn(r"Literal \^th\^.", text)
        output = render_markdown_xhtml("Dates", text, language="en").decode("utf-8")
        self.assertIn("1<sup>st</sup>", output)
        self.assertIn("2<sup>nd</sup>", output)
        self.assertIn("3<sup>rd</sup>", output)
        self.assertIn("<em>4<sup>th</sup></em>", output)
        self.assertIn("Literal ^th^.", output)
        lossy = [book.Chapter(chapters[0].title, text.replace("1^st^", "1st"))]
        with self.assertRaisesRegex(SourceCoverageError, "coverage mismatch"):
            audit_standalone_html(source, "fixture.html", lossy)

    def test_reject_unsupported_superscript(self):
        for markup in ("<sup>2</sup>", "<sup class='note'>th</sup>",
                       "<sup><em>th</em></sup>", "<sup>th",
                       "<code><sup>th</sup></code>", "</sup>"):
            with self.subTest(markup=markup), self.assertRaises(book.BookError):
                self.extract("<p>4" + markup + "</p>")

    def test_epub_plain_extractor_stays_fail_closed(self):
        with self.assertRaisesRegex(book.BookError, "Unsupported semantic HTML"):
            book.split_html_document("<p>4<sup>th</sup></p>", "EPUB fixture")


if __name__ == "__main__":
    unittest.main()

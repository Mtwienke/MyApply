import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bs4 import BeautifulSoup
from pypdf import PdfReader

from examples.demo import PDFS, build_demo


class OfflineDemo(unittest.TestCase):
    def test_repeatable_rankings_and_fixture_documents(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("socket.socket.connect", side_effect=AssertionError),
        ):
            output = Path(tmp)
            build_demo(output)
            report = output / "shortlist.html"
            original = report.read_bytes()
            build_demo(output)
            self.assertEqual(original, report.read_bytes())
            self.assertEqual({p.name for p in output.iterdir()}, {"shortlist.html", *PDFS})
            page = BeautifulSoup(original, "html.parser")
            for mode in ("legacy", "enhanced"):
                rows = page.select(f"#{mode} li")
                self.assertEqual(len(rows), 8)
                self.assertEqual(rows[-1].code.text, "fulltime")
                self.assertIn("ineligible", rows[-1].aside.text)
            enhanced = {li.code.text: li for li in page.select("#enhanced li")}
            self.assertIn("activity fit: negative", enhanced["intake"].text)
            self.assertIn("development fit: positive", enhanced["guides"].text)
            self.assertIn("Technical handovers", enhanced["handover"].text)
            self.assertIn("Required competency to verify: sql", enhanced["warehouse"].text)
            self.assertIn("0% coverage", enhanced["sparse"].aside.text)
            self.assertNotIn("private-fixture", page.text)
            self.check_documents(output)

    def check_documents(self, output):
        for filename in PDFS:
            pdf = PdfReader(output / filename)
            self.assertEqual(pdf.metadata.author, "Erika Fiktiv")
            self.assertEqual(len(pdf.pages), 1)
            text = pdf.pages[0].extract_text()
            self.assertIn("Python", text)
            self.assertNotIn("[INTERN]", text)

    @unittest.skipUnless(shutil.which("typst"), "Typst not installed")
    def test_render_fixture(self):
        with tempfile.TemporaryDirectory() as tmp:
            build_demo(Path(tmp), render_documents=True)
            self.check_documents(Path(tmp))

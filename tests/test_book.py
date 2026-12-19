import importlib.util
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from docx import Document
from docx.shared import Mm
from papertrail import book
from papertrail.book_word import format_book
from papertrail.cli import build

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
BASIC = json.loads((EXAMPLES / "book/book.json").read_text(encoding="utf-8"))


class BookTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.project = self.root / "example"
        shutil.copytree(EXAMPLES / "citation-audit", self.project)
        cfg = self.project / "project.json"
        cfg.write_text(json.dumps(dict(json.loads(cfg.read_text(encoding="utf-8")), book=BASIC)),
                       encoding="utf-8")

    def test_no_unconfirmed_defaults(self):
        for spec in (dict(BASIC, printer="provided"), {}):
            resolved, issues = book.resolve(spec)
            self.assertIn("各邊出血", issues)
            self.assertNotIn("bleed_mm", resolved)

    def test_printer_priority(self):
        fields = dict(book.DEFAULTS, **BASIC)
        spec, missing = book.resolve(dict(fields, printer="provided", bleed_mm=4, multiple=8))
        self.assertFalse(missing)
        self.assertEqual((spec["bleed_mm"], spec["multiple"]), (4, 8))

    def test_binding(self):
        self.assertEqual(book.resolve(BASIC)[0]["multiple"], 2)
        self.assertEqual(book.resolve(dict(BASIC, binding="騎馬釘"))[0]["multiple"], 4)
        self.assertTrue(book.resolve(dict(BASIC, binding="線裝"))[1])
        self.assertFalse(book.resolve(dict(BASIC, binding="線裝", scope="chapter"))[1])

    def test_invalid(self):
        for override in (dict(font_pt=float("nan")), dict(multiple=0), dict(trim_mm=[20, 10]),
                         dict(bleed_mm=-1), dict(margins_mm=[1, 2, 3]), dict(ink="RGB")):
            with self.assertRaises(ValueError):
                book.resolve(dict(BASIC, **override))

    def test_automatic_book_and_footnotes(self):
        with patch.object(book, "render", side_effect=ValueError("缺少排版引擎")) as render:
            out = build(self.project, self.root / "out")
            self.assertEqual(render.call_count, 1)
        self.assertIn("缺少排版引擎", (out / "book-review.md").read_text(encoding="utf-8"))
        self.assertTrue((out / "evidence.csv").exists())
        with ZipFile(out / "book.docx") as proof, ZipFile(out / "draft.docx") as original:
            self.assertEqual(proof.read("word/footnotes.xml"), original.read("word/footnotes.xml"))
            self.assertIn("圖 3-1", proof.read("word/document.xml").decode())
        doc = Document(out / "book.docx")
        self.assertAlmostEqual(doc.sections[0].page_width.mm, 148, places=1)
        self.assertAlmostEqual(doc.sections[0].page_height.mm, 210, places=1)
        self.assertAlmostEqual(doc.styles["Normal"].font.size.pt, 10.5)
        self.assertGreater(len(doc.sections), 1)
        self.assertTrue(doc.settings.element.xpath("./w:mirrorMargins"))

    def test_journal_stays_separate(self):
        with self.assertRaisesRegex(ValueError, "分別輸出"):
            build(self.project, self.root / "out", journal="復興崗學報")

    def test_unresolved_records_only(self):
        cfg = self.root / "pending.json"
        cfg.write_text("{}", encoding="utf-8")
        path = self.root / "raw.docx"
        Document().save(path)
        h = book.digest(path)
        out = book.standalone(path, cfg, self.root / "out")
        self.assertEqual(h, book.digest(path))
        self.assertIn("待確認", (out / "book-review.md").read_text(encoding="utf-8"))
        self.assertFalse((out / "book.docx").exists())

    def test_table_and_preservation(self):
        doc = Document()
        doc.add_heading("第一章", 1)
        table = doc.add_table(2, 2)
        table.cell(1, 0).text = "資料"
        table.cell(1, 1).text = "123"
        path, dest = self.root / "source.docx", self.root / "new.docx"
        doc.save(path)
        spec = book.resolve(BASIC)[0]
        with self.assertRaises(ValueError):
            format_book(path, path, spec)
        format_book(path, dest, spec)
        tbl = Document(dest).tables[0]
        self.assertTrue(tbl._tbl.xpath("./w:tr[1]/w:trPr/w:tblHeader"))
        self.assertTrue(tbl._tbl.xpath('./w:tblPr/w:tblBorders/w:insideV[@w:val="nil"]'))
        self.assertEqual(tbl.cell(1, 1).text, "123")
        self.assertLessEqual(sum(col.width for col in tbl.columns), Mm(108.1))

    @unittest.skipUnless(all(importlib.util.find_spec(m) for m in ("pypdf", "pymupdf"))
                         and shutil.which("soffice"), "需要專書 PDF 套件及 LibreOffice")
    def test_chapter_and_complete_book(self):
        from pypdf import PdfReader
        doc = Document()
        doc.add_heading("第一章", 1)
        doc.add_paragraph("書稿內容。")
        source = self.root / "one.docx"
        doc.save(source)
        for scope, pages in [("chapter", 1), ("book", 4)]:
            dest = self.root / scope
            dest.mkdir()
            book.process(source, dest, dict(BASIC, scope=scope, binding="騎馬釘"))
            proof = PdfReader(str(dest / "book-proof.pdf"))
            self.assertEqual(len(proof.pages), pages)
            self.assertAlmostEqual(float(proof.pages[0].trimbox.width) * 25.4 / 72, 148, places=3)
            self.assertAlmostEqual(float(proof.pages[0].bleedbox.height) * 25.4 / 72, 216, places=3)
            for page in list(proof.pages)[1:]:
                self.assertFalse(page.extract_text().strip())
            self.assertIn("PDF 初檢", (dest / "book-review.md").read_text(encoding="utf-8"))

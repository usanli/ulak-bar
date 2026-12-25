"""The packed document reader with real files; skipped where it has not been built."""

from __future__ import annotations

import os
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from tests.support.tempdir import TemporaryDirectory
from ulak.core import documents

BUILT = Path(__file__).parents[2] / "build/Ulak Bar.app/Contents/Resources/documents"
READER = Path(os.environ.get("ULAK_DOCUMENTS") or BUILT)

_TYPES = (
    '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/'
    'content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package'
    '.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>{}</Types>'
)
_RELATIONS = (
    '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/'
    'relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/'
    'officeDocument/2006/relationships/{}" Target="{}"/></Relationships>'
)
_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_WORD = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def docx(path: Path) -> None:
    body = "".join(
        f"<w:p>{style}<w:r><w:t>{text}</w:t></w:r></w:p>"
        for style, text in (
            ('<w:pPr><w:pStyle w:val="Heading1"/></w:pPr>', "Ödeme ekranı"),
            ("", "Tutar girilince düğme açılır."),
        )
    )
    override = (
        '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-'
        'officedocument.wordprocessingml.document.main+xml"/>'
    )
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("[Content_Types].xml", _TYPES.format(override))
        archive.writestr("_rels/.rels", _RELATIONS.format("officeDocument", "word/document.xml"))
        archive.writestr(
            "word/document.xml", f'<w:document xmlns:w="{_WORD}"><w:body>{body}</w:body></w:document>'
        )


def xlsx(path: Path) -> None:
    rows = "".join(
        f"<row r=\"{n}\">" + "".join(
            f'<c r="{column}{n}" t="inlineStr"><is><t>{text}</t></is></c>'
            for column, text in zip("AB", row, strict=True)
        ) + "</row>"
        for n, row in enumerate((("Alan", "Tür"), ("tutar", "sayı")), 1)
    )  # fmt: skip
    kind = "application/vnd.openxmlformats-officedocument.spreadsheetml"
    overrides = (
        f'<Override PartName="/xl/workbook.xml" ContentType="{kind}.sheet.main+xml"/>'
        f'<Override PartName="/xl/worksheets/s1.xml" ContentType="{kind}.worksheet+xml"/>'
    )
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("[Content_Types].xml", _TYPES.format(overrides))
        archive.writestr("_rels/.rels", _RELATIONS.format("officeDocument", "xl/workbook.xml"))
        archive.writestr(
            "xl/workbook.xml",
            f'<workbook xmlns="{_MAIN}" xmlns:r="{_OFFICE}"><sheets>'
            '<sheet name="Alanlar" sheetId="1" r:id="rId1"/></sheets></workbook>',
        )
        archive.writestr(
            "xl/_rels/workbook.xml.rels", _RELATIONS.format("worksheet", "worksheets/s1.xml")
        )
        archive.writestr(
            "xl/worksheets/s1.xml",
            f'<worksheet xmlns="{_MAIN}"><sheetData>{rows}</sheetData></worksheet>',
        )


def pdf(path: Path) -> None:
    stream = b"BT /F1 12 Tf 72 720 Td (Payment screen) Tj ET"
    objects = (
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 595 842]/Contents 4 0 R"
        b"/Resources<</Font<</F1 5 0 R>>>>>>",
        b"<</Length %d>>stream\n%s\nendstream" % (len(stream), stream),
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
    )
    data, places = b"%PDF-1.4\n", []
    for number, content in enumerate(objects, 1):
        places.append(len(data))
        data += b"%d 0 obj%s\nendobj\n" % (number, content)
    table = b"".join(b"%010d 00000 n \n" % place for place in places)
    data += b"xref\n0 6\n0000000000 65535 f \n%strailer<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % (
        table, data.rindex(b"endobj\n") + 7,
    )  # fmt: skip
    path.write_bytes(data)


@unittest.skipUnless((READER / "read.py").is_file(), "the document reader has not been built")
class ReaderTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        patch = mock.patch.dict(os.environ, {"ULAK_DOCUMENTS": str(READER)})
        patch.start()
        self.addCleanup(patch.stop)

    def read(self, name: str) -> tuple[str, ...]:
        documents._kept.clear()
        return documents.read(self.folder / name, name)

    def lines(self, name: str) -> list[str]:
        return [line for line in self.read(name) if line]

    def test_word(self) -> None:
        docx(self.folder / "a.docx")
        self.assertEqual(self.lines("a.docx"), ["# Ödeme ekranı", "Tutar girilince düğme açılır."])

    def test_excel(self) -> None:
        xlsx(self.folder / "a.xlsx")
        self.assertEqual(
            self.lines("a.xlsx"),
            ["## Alanlar", "| Alan | Tür |", "| --- | --- |", "| tutar | sayı |"],
        )

    def test_pdf(self) -> None:
        pdf(self.folder / "a.pdf")
        self.assertEqual(self.lines("a.pdf"), ["<!-- Page 1 -->", "Payment screen"])

    def test_zip_with_a_document_inside(self) -> None:
        docx(self.folder / "a.docx")
        with zipfile.ZipFile(self.folder / "all.zip", "w") as archive:
            archive.write(self.folder / "a.docx", "in/a.docx")
        self.assertIn("## File: in/a.docx", self.lines("all.zip"))
        self.assertIn("# Ödeme ekranı", self.lines("all.zip"))

    def test_a_table_exported_as_xls(self) -> None:
        page = "<html><body><table><tr><td>Alan</td><td>Tür</td></tr></table></body></html>"
        (self.folder / "a.xls").write_text(page, encoding="utf-8")
        self.assertIn("Alan", "".join(self.lines("a.xls")))

    def test_a_damaged_file(self) -> None:
        (self.folder / "a.docx").write_bytes(b"PK\x03\x04 no archive")
        with self.assertRaisesRegex(documents.DocumentError, "the file is damaged"):
            self.lines("a.docx")


if __name__ == "__main__":
    unittest.main()

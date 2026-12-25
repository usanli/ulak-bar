"""Documents: the process that reads them, and how a chat gets to see them."""

from __future__ import annotations

import os
import re
import unittest
from pathlib import Path
from unittest import mock

from tests.support.machine import MachineTestCase, default_config, give, sizes
from tests.support.tempdir import TemporaryDirectory
from ulak.core import documents

# Stands in for engine/documents/read.py: the "document" holds what to do.
READER = r'''
import sys, time
text = open(sys.argv[1], encoding="utf-8").read()
if text.startswith("FAIL "):
    sys.exit(print(text[5:], file=sys.stderr) or 3)
if text.startswith("CRASH"):
    raise SystemExit(1)
if text.startswith("SLEEP"):
    time.sleep(30)
if text.startswith("WRITE "):
    open(text[6:].strip(), "w").write("x")
sys.stdout.buffer.write(text.encode())
'''


class DocumentTestCase(MachineTestCase):
    def setUp(self) -> None:
        super().setUp()
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.reader = Path(tmp.name).resolve()
        (self.reader / "read.py").write_text(READER, encoding="utf-8")
        patch = mock.patch.dict(os.environ, {"ULAK_DOCUMENTS": str(self.reader)})
        patch.start()
        self.addCleanup(patch.stop)
        documents._kept.clear()


class ReadingTests(DocumentTestCase):
    def test_a_document_comes_as_markdown(self) -> None:
        repo = self.repo(files={"docs/plan.docx": "# Plan\n\nPay first.\n", "a.pdf": "x\n"})
        machine = repo.start()
        self.assertIn("plan.docx", repo.text())
        give(machine, "@@ READ docs/plan.docx\n@@ READ docs/plan.docx 3-3\n")
        self.assertIn("READ docs/plan.docx: 3 lines of Markdown\n````\n# Plan", repo.text())
        give(machine, "@@ FIND docs/plan.docx [Pp]ay\n@@ FIND . Pay\n@@ TREE\n")
        self.assertIn("docs/plan.docx:3: Pay first.", repo.text())
        self.assertIn("2 documents such as PDFs not searched", repo.text())
        self.assertRegex(repo.text(), r"plan\.docx.*document")

    def test_a_long_document_begins_with_what_it_holds(self) -> None:
        pages = "\n".join(f"<!-- Page {n} -->\nTopic {n}\n" + "text\n" * 100 for n in range(1, 60))
        repo = self.repo(files={"a.pdf": pages}, config=sizes(default_config(), message=9000))
        machine = repo.start()
        give(machine, "@@ READ a.pdf\n")
        whole = repo.text()
        self.assertLessEqual(len(whole), 9000)
        self.assertIn("too long to send whole. It holds:\n````\n1-103 page 1: Topic 1\n", whole)
        self.assertIn("page 59: Topic 59", whole)
        self.assertRegex(whole, r"Go on with `@@ READ a\.pdf \d+-\d+`, or READ the part you need")
        give(machine, "@@ READ a.pdf page 30\n@@ READ a.pdf Topic 41\n")
        self.assertEqual(re.findall(r"^Topic \d+$", repo.text(), re.M), ["Topic 30", "Topic 41"])

    def test_a_secret_in_a_document_is_masked(self) -> None:
        repo = self.repo(files={"a.docx": "password = 'Xk29fjQ8sLw02mZp'\n"})
        give(repo.start(), "@@ READ a.docx\n")
        self.assertNotIn("Xk29fjQ8sLw02mZp", repo.text())
        self.assertIn("__REDACTED_", repo.text())

    def test_a_document_is_never_edited(self) -> None:
        repo = self.repo(files={"a.docx": b"\x00one\n"})
        machine = repo.start()
        machine.approval = "auto"
        give(machine, "@@ EDIT a.docx\n@@ SEARCH\none\n@@ REPLACE\ntwo\n@@ END\n")
        self.assertEqual((repo.root / "a.docx").read_bytes(), b"\x00one\n")
        self.assertIn("refused", repo.text())

    def test_what_cannot_be_read(self) -> None:
        repo = self.repo(
            files={"a.pdf": "FAIL it is protected with a password", "b.pdf": "CRASH", "c.pdf": "<!-- Page 1 -->\n"}
        )
        give(repo.start(), "@@ READ a.pdf\n@@ READ b.pdf\n@@ READ c.pdf\n")
        self.assertIn("a.pdf cannot be read: it is protected with a password", repo.text())
        self.assertIn("b.pdf cannot be read: the document reader failed", repo.text())
        self.assertIn("READ c.pdf: there is no text in it", repo.text())

    def test_without_the_reader_nothing_changes(self) -> None:
        (self.reader / "read.py").unlink()
        repo = self.repo(files={"a.pdf": b"%PDF\x00"})
        give(repo.start(), "@@ READ a.pdf\n")
        self.assertIn("a.pdf is a binary file", repo.text())


class ProcessTests(DocumentTestCase):
    def file(self, text: str) -> Path:
        path = self.reader / "x.docx"
        path.write_text(text, encoding="utf-8")
        return path

    def test_a_document_that_takes_too_long(self) -> None:
        with mock.patch.object(documents, "TIMEOUT_S", 1):
            with self.assertRaisesRegex(documents.DocumentError, "longer than 1 seconds"):
                documents.read(self.file("SLEEP"), "a")

    @unittest.skipUnless(os.path.exists(documents._SANDBOX), "needs macOS")
    def test_the_process_cannot_write_files(self) -> None:
        target = self.reader / "written"
        with self.assertRaises(documents.DocumentError):
            documents.read(self.file(f"WRITE {target}"), "b")
        self.assertFalse(target.exists())

    def test_long_paragraphs_are_wrapped_and_tables_are_not(self) -> None:
        row = "| " + "cell " * 400 + "|"
        lines = documents.read(self.file("word " * 900 + "\n" + row + "\n"), "c")
        self.assertEqual(lines[-1], row)
        self.assertTrue(all(len(line) <= documents.WRAP for line in lines[:-1]))
        self.assertEqual(" ".join(lines[:-1]).split(), ["word"] * 900)


if __name__ == "__main__":
    unittest.main()

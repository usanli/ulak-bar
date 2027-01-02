"""NOTE and REPORT, as a chat uses them."""

from __future__ import annotations

import os
import sys
import unittest

from tests.support.machine import MachineTestCase, give, raw
from ulak.core import notes
from ulak.core.loop import Finished, Prepared
from ulak.core.session import Session

EDIT = "@@ EDIT a.py\n@@ SEARCH\nx = 1\n@@ REPLACE\nx = 2\n@@ END\n"
WRONG = EDIT.replace("x = 1", "nowhere")


class NoteTests(MachineTestCase):
    """NOTE, the command before MEM: chats that began with it may still send it."""

    def kept(self) -> list[str]:
        path = self.home / "memory/projects/demo/project.md"
        lines = path.read_text("utf-8").split("\n") if path.exists() else []
        return [line[15:] for line in lines if line.startswith("- [")]

    def test_a_note_goes_to_memory_and_starts_the_next_chat(self) -> None:
        repo = self.repo(files={"a.py": "x = 1\n"}, project="demo")
        self.assertIsInstance(give(repo.start(), "@@ NOTE Leave legacy/ alone\n"), Finished)
        self.assertEqual(self.kept(), ["Leave legacy/ alone"])
        self.assertFalse((repo.root / ".ulak").exists())
        repo.session = Session.create(
            repo.root, mode="edit", backend="clipboard", task="next", max_iterations=5, max_turns=15
        )
        repo.start()
        self.assertIn("Leave legacy/ alone", repo.text())
        self.assertNotIn("## Notes\nWhat you noted", repo.text())

    def test_without_a_project_it_goes_to_the_inbox(self) -> None:
        repo = self.repo(files={"a.py": "x = 1\n"})
        self.assertIsInstance(give(repo.start(), "@@ NOTE one\n@@ READ a.py\n"), Prepared)
        self.assertIn("NOTE one: ok, kept in inbox.md#folder-", repo.text())
        self.assertIn("x = 1", repo.text())

    def test_forget(self) -> None:
        repo = self.repo(files={"a.py": "x = 1\n"}, project="demo")
        machine = repo.start()
        give(machine, "@@ NOTE Use tabs\n@@ NOTE Tests: make test\n@@ READ a.py\n")
        give(machine, "@@ NOTE forget make TEST\n@@ READ a.py\n")
        self.assertEqual(self.kept(), ["Use tabs"])
        give(machine, "@@ NOTE forget xyz\n")
        self.assertIn("no line has these words", repo.text())

    def test_the_ways_models_write_a_note(self) -> None:
        fence = "````"
        for block, kept in (
            ("@@ NOTE Use tabs\n@@ END\n````", ["Use tabs"]),
            ("@@ NOTE Use tabs\n````\n@@ END", ["Use tabs"]),
            ("@@ NOTE\nUse tabs\n@@ END\n````", ["Use tabs"]),
            ("@@ NOTE\nUse tabs\n````\nThat is all.", ["Use tabs"]),
            ("@@ NOTE\nUse tabs\n\nThat is all.", ["Use tabs"]),
            ("@@ NOTE Use tabs\nThat is all.", ["Use tabs"]),
            ("@@ NOTE Use tabs\nand no spaces\n@@ END\n````", ["Use tabs and no spaces"]),
            ("@@ NOTE\n- Use tabs\n- No spaces\n@@ END\n````", ["Use tabs; No spaces"]),
            ("@@ NOTE one\n@@ END\n@@ NOTE two\n@@ END\n````", ["one", "two"]),
            ("@@ NOTE one\n@@ NOTE two\n````", ["one", "two"]),
        ):
            with self.subTest(block=block):
                (self.home / "memory/projects/demo/project.md").unlink(missing_ok=True)
                repo = self.repo(files={"a.py": "x = 1\n"}, project="demo")
                raw(repo.start(), f"Noted.\n\n{fence}\n@@ REPLY t1\n{block}\n")
                self.assertEqual(self.kept(), kept)

    def test_other_commands_after_a_closed_note(self) -> None:
        repo = self.repo(files={"a.py": "x = 1\n"})
        give(repo.start(), "@@ NOTE one\n@@ END\n" + EDIT + "@@ REPORT\n@@ END\n@@ READ a.py\n")
        self.assertEqual(repo.read("a.py"), "x = 2\n")
        self.assertNotIn("malformed", repo.text())
        self.assertIn("REPORT: 1 reply so far", repo.text())

    def test_an_end_too_many_is_still_told(self) -> None:
        repo = self.repo(files={"a.py": "x = 1\n"})
        give(repo.start(), "@@ NOTE one\n@@ END\n@@ END\n")
        self.assertIn("`@@ END` with no open block", repo.text())

    def test_what_is_not_kept(self) -> None:
        repo = self.repo(files={"a.py": "x = 1\n"}, project="demo")
        machine = repo.start()
        give(machine, "@@ NOTE password = hunter2hunter2hunter2\n")
        self.assertRegex(repo.text(), r"NOTE .*: refused: ")
        give(machine, f"@@ NOTE {'long ' * 140}\n")
        self.assertIn("at most 300 characters", repo.text())
        self.assertEqual(self.kept(), [])


class OldNotesTests(MachineTestCase):
    """`.ulak/notes.md` of versions before the memory, which is only read."""

    def test_read(self) -> None:
        repo = self.repo(files={".ulak/notes.md": "# Mine\n\n- Use tabs\n* Tests: make\nplain\n"})
        self.assertEqual(notes.read(repo.root), ["Use tabs", "Tests: make", "plain"])

    @unittest.skipIf(sys.platform == "win32", "links need a right there")
    def test_a_link_is_not_followed(self) -> None:
        repo = self.repo(files={"other.txt": "private words\n"})
        (repo.root / ".ulak").mkdir(exist_ok=True)
        os.symlink(repo.root / "other.txt", repo.root / ".ulak" / "notes.md")
        self.assertEqual(notes.read(repo.root), [])


@unittest.skipIf(sys.platform == "win32", "the commands are for sh")
class ReportTests(MachineTestCase):
    def test_every_mode_can_report(self) -> None:
        for mode in ("ask", "plan", "edit", "auto"):
            for block in ("@@ REPORT\n", "@@ REPORT\n@@ END\n", "@@ REPORT\nwhat I tried\n@@ END\n"):
                with self.subTest(mode=mode, block=block):
                    repo = self.repo(files={"a.py": "x = 1\n"}, mode=mode)
                    give(repo.start(), block)
                    self.assertIn("Nothing was changed, refused or failed so far.", repo.text())

    def test_nothing_happened(self) -> None:
        repo = self.repo(files={"a.py": "x = 1\n"})
        give(repo.start(), "@@ REPORT\n")
        self.assertIn("REPORT: 1 reply so far", repo.text())
        self.assertIn("Nothing was changed, refused or failed so far.", repo.text())

    def test_what_was_tried(self) -> None:
        repo = self.repo(files={"a.py": "x = 1\n"})
        machine = repo.start()
        machine.approval = "auto"
        give(machine, WRONG)
        give(machine, WRONG)
        self.assertIn("REPORT lists what was tried", repo.text())
        give(machine, EDIT + "@@ RUN sh t.sh\n@@ CREATE b.py\ny = 1\n@@ END\n")
        give(machine, "@@ CREATE t.sh\necho boom; exit 3\n@@ END\n@@ RUN false\n")
        give(machine, "@@ UNDO b.py\n@@ RUN sh t.sh\n@@ RUN echo fine\n")
        give(machine, "@@ REPORT\n")
        whole = repo.text()
        self.assertIn("REPORT: 6 replies so far", whole)
        self.assertIn("Changed and not committed: a.py (t3), t.sh (t4)", whole)
        self.assertIn("Taken back: b.py (t3)", whole)
        self.assertRegex(whole, r"- EDIT a\.py: refused: not_found.* \(t1, t2\)")
        self.assertRegex(whole, r"- false: exit 1 \(t4\)\n- sh t\.sh: exit 3 \(t3, t5\)|- sh t\.sh: exit 3")
        self.assertIn("The end of the output of sh t.sh (t5):\nboom", whole)
        self.assertNotIn("echo fine", whole)
        self.assertNotIn("Tests that passed", whole)

    def test_a_command_that_passes_again(self) -> None:
        repo = self.repo(files={"t.sh": "exit 1\n"})
        machine = repo.start()
        machine.approval = "auto"
        give(machine, "@@ RUN sh t.sh\n")
        give(machine, "@@ REWRITE t.sh\nexit 0\n@@ END\n@@ RUN sh t.sh\n")
        give(machine, "@@ REPORT\n")
        self.assertIn("- sh t.sh: exit 1 (t1), passed since (t2)", repo.text())
        self.assertNotIn("The end of the output", repo.text())

    def test_the_tests_that_passed(self) -> None:
        repo = self.repo(files={"a.py": "x = 1\n", "Makefile": "test:\n\t@true\n"})
        machine = repo.start()
        machine.approval = "auto"
        give(machine, "@@ CHECK\n")
        give(machine, "@@ REPORT\n")
        self.assertIn("Tests that passed when they last ran:\n- make test (t1)\n", repo.text())
        give(machine, EDIT)
        give(machine, "@@ REPORT\n")
        self.assertIn("- make test (t1, files changed after that)", repo.text())

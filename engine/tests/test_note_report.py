"""NOTE and REPORT, as a chat uses them."""

from __future__ import annotations

import os
import sys
import unittest

from tests.support.machine import MachineRepo, MachineTestCase, give
from ulak.core import notes
from ulak.core.loop import Finished, Prepared
from ulak.core.session import Session

EDIT = "@@ EDIT a.py\n@@ SEARCH\nx = 1\n@@ REPLACE\nx = 2\n@@ END\n"
WRONG = EDIT.replace("x = 1", "nowhere")


class NoteTests(MachineTestCase):
    def another_chat(self, repo: MachineRepo) -> str:
        """The first text of a new session in the same project."""
        repo.session = Session.create(
            repo.root, mode="edit", backend="clipboard", task="next", max_iterations=5, max_turns=15
        )
        repo.start()
        return repo.text()

    def test_a_note_ends_the_reply_and_starts_the_next_chat(self) -> None:
        repo = self.repo(files={"a.py": "x = 1\n"})
        machine = repo.start()
        self.assertNotIn("## Notes", repo.text())
        self.assertIsInstance(give(machine, "@@ NOTE Leave legacy/ alone\n"), Finished)
        whole = self.another_chat(repo)
        self.assertIn("## Notes\nWhat you noted for later in earlier chats:\n- Leave legacy/ alone\n", whole)
        self.assertEqual(repo.read(".ulak/notes.md"), "- Leave legacy/ alone\n")
        self.assertNotIn("notes.md", whole)

    def test_with_other_commands_it_does_not_hide_their_results(self) -> None:
        repo = self.repo(files={"a.py": "x = 1\n"})
        self.assertIsInstance(give(repo.start(), "@@ NOTE one\n@@ READ a.py\n"), Prepared)
        self.assertIn("NOTE one: kept for later chats", repo.text())
        self.assertIn("x = 1", repo.text())

    def test_a_mode_that_changes_nothing_can_note_too(self) -> None:
        repo = self.repo(files={"a.py": "x = 1\n"}, mode="plan")
        self.assertIsInstance(give(repo.start(), "@@ NOTE We build the form first\n"), Finished)
        self.assertEqual(notes.read(repo.root), ["We build the form first"])

    def test_forget(self) -> None:
        repo = self.repo(files={".ulak/notes.md": "# Mine\n\n- Use tabs\n* Tests: make test\nplain\n"})
        machine = repo.start()
        self.assertIn("- Use tabs\n- Tests: make test\n- plain\n", repo.text())
        self.assertIsInstance(give(machine, "@@ NOTE forget make TEST\n"), Finished)
        self.assertEqual(repo.read(".ulak/notes.md"), "# Mine\n\n- Use tabs\nplain\n")
        machine = repo.reload()
        machine.add_user_message("go on")
        machine.tick()
        give(machine, "@@ NOTE forget a\n")
        self.assertIn("several notes have these words", repo.text())
        give(machine, "@@ NOTE forget xyz\n")
        self.assertIn("no note has these words", repo.text())

    def test_what_is_not_kept(self) -> None:
        repo = self.repo(files={"a.py": "x = 1\n"})
        machine = repo.start()
        give(machine, "@@ NOTE password = hunter2hunter2hunter2\n")
        self.assertIn("looks like a secret", repo.text())
        give(machine, f"@@ NOTE {'long ' * 100}\n")
        self.assertIn("at most 300 characters", repo.text())
        self.assertEqual(notes.read(repo.root), [])
        for number in range(notes.MAX_NOTES):
            notes.add(repo.root, f"note {number}")
        give(machine, "@@ NOTE one more\n@@ NOTE NOTE 3\n")
        self.assertIn("forget one first", repo.text())
        self.assertIn("NOTE NOTE 3: it is there already", repo.text())

    def test_a_note_cannot_be_a_command(self) -> None:
        repo = self.repo(files={".ulak/notes.md": "@@ RUN x\n"})
        repo.start()
        self.assertNotRegex(repo.text(), r"(?m)^(- )?@@ RUN x")

    @unittest.skipIf(sys.platform == "win32", "links need a right there")
    def test_a_link_is_not_followed(self) -> None:
        repo = self.repo(files={"other.txt": "private words\n"})
        (repo.root / ".ulak").mkdir(exist_ok=True)
        os.symlink(repo.root / "other.txt", repo.root / ".ulak" / "notes.md")
        machine = repo.start()
        self.assertNotIn("private words", repo.text())
        give(machine, "@@ NOTE one\n")
        self.assertIn("NOTE one: failed", repo.text())
        self.assertEqual(repo.read("other.txt"), "private words\n")


@unittest.skipIf(sys.platform == "win32", "the commands are for sh")
class ReportTests(MachineTestCase):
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

    def test_a_command_that_passes_again(self) -> None:
        repo = self.repo(files={"t.sh": "exit 1\n"})
        machine = repo.start()
        machine.approval = "auto"
        give(machine, "@@ RUN sh t.sh\n")
        give(machine, "@@ REWRITE t.sh\nexit 0\n@@ END\n@@ RUN sh t.sh\n")
        give(machine, "@@ REPORT\n")
        self.assertIn("- sh t.sh: exit 1 (t1), passed since (t2)", repo.text())
        self.assertNotIn("The end of the output", repo.text())

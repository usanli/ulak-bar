"""CHECK and UNDO, as a chat uses them."""

from __future__ import annotations

import sys
import unittest

from tests.support.machine import MachineTestCase, check, give
from ulak.core.loop import Finished, Prepared

EDIT = "@@ EDIT a.py\n@@ SEARCH\nx = 1\n@@ REPLACE\nx = 2\n@@ END\n"
MAKE = "test:\n\t@{}\n"
# The Makefile's tests: many lines, and one error that names a line of the code.
FAILING = (
    'i=0; while [ $$i -lt 300 ]; do echo "fine $$i"; i=$$((i+1)); done; '
    'echo "a.py:1: AssertionError: x is 1"; exit 1'
)


@unittest.skipIf(sys.platform == "win32", "the tests of these projects run with make")
class CheckTests(MachineTestCase):
    def test_one_line_when_the_tests_pass(self) -> None:
        repo = self.repo(files={"a.py": "x = 1\n", "Makefile": MAKE.format("echo all fine")})
        machine = repo.start()
        machine.approval = "auto"
        give(machine, "@@ CHECK\n")
        self.assertIn("\nCHECK: passed (`make test`)\n", repo.text())
        self.assertNotIn("all fine", repo.text())

    def test_how_many_tests_ran_is_told(self) -> None:
        for output, told in (
            ("TOTAL 90 7 92%\\n== 998 passed, 11 deselected in 3s ==", "998 passed, 11 deselected in 3s, TOTAL 90 7 92%"),
            ("Ran 0 tests in 0.0s\\n\\nOK", "Ran 0 tests in 0.0s"),
            ("Tests:       4 passed, 4 total\\nTime: 1 s", "Tests: 4 passed, 4 total"),
        ):
            with self.subTest(output=output):
                make = "test:\n\t@printf '" + output.replace("%", "%%") + "\\n'\n"
                repo = self.repo(files={"Makefile": make})
                machine = repo.start()
                machine.approval = "auto"
                give(machine, "@@ CHECK\n")
                self.assertIn(f"CHECK: passed (`make test`): {told}\n", repo.text())

    def test_only_the_errors_and_their_code_when_they_fail(self) -> None:
        repo = self.repo(files={"a.py": "x = 1\ny = 5\n", "Makefile": MAKE.format(FAILING)})
        machine = repo.start()
        machine.approval = "auto"
        outcome = give(machine, EDIT + "@@ CHECK\n@@ DONE\nSet x to 2\n@@ END\n")
        self.assertIsInstance(outcome, Prepared)
        whole = repo.text()
        self.assertIn("CHECK: failed, `make test` ended with exit 2", whole)
        self.assertIn("a.py:1: AssertionError: x is 1", whole)
        self.assertNotIn("fine 100\n", whole)

    def test_a_change_that_passes_needs_no_further_message(self) -> None:
        repo = self.repo(files={"a.py": "x = 1\n", "Makefile": MAKE.format("true")})
        machine = repo.start()
        machine.approval = "auto"
        outcome = give(machine, EDIT + "@@ CHECK\n@@ DONE\nSet x to 2\n@@ END\n")
        self.assertEqual(outcome, Finished("Set x to 2"))

    def test_it_is_asked_about_like_a_command(self) -> None:
        repo = self.repo(files={"Makefile": MAKE.format("true")})
        machine = repo.start()
        give(machine, "@@ CHECK\n")
        self.assertIn("CHECK: ", repo.text())
        self.assertNotIn("passed", repo.text())

    def test_a_project_without_tests(self) -> None:
        repo = self.repo(files={"a.py": "x = 1\n"})
        give(repo.start(), "@@ CHECK\n")
        self.assertIn("ulak finds no tests here; RUN the command", repo.text())

    def test_the_checks_of_the_configuration_run_once(self) -> None:
        repo = self.repo(files={"a.py": "x = 1\n"}, checks=(check("t", "echo ran >> log.txt"),))
        give(repo.start(), EDIT + "@@ CHECK\n")
        self.assertEqual((repo.root / "log.txt").read_text(encoding="utf-8"), "ran\n")
        self.assertIn("CHECK: passed (`echo ran >> log.txt`)", repo.text())


class UndoTests(MachineTestCase):
    def test_the_last_change_and_then_the_one_before(self) -> None:
        repo = self.repo(files={"a.py": "x = 1\n"})
        machine = repo.start()
        give(machine, EDIT)
        give(machine, EDIT.replace("x = 2", "x = 3").replace("x = 1", "x = 2"))
        give(machine, "@@ CREATE b.py\ny = 1\n@@ END\n")
        give(machine, "@@ UNDO\n")
        self.assertFalse((repo.root / "b.py").exists())
        self.assertIn("UNDO: undone; READ a file again", repo.text())
        give(machine, "@@ UNDO\n")
        self.assertEqual((repo.root / "a.py").read_text(encoding="utf-8"), "x = 2\n")
        give(machine, "@@ UNDO a.py\n")
        self.assertEqual((repo.root / "a.py").read_text(encoding="utf-8"), "x = 1\n")
        give(machine, "@@ UNDO\n")
        self.assertIn("there is no change of yours left to undo here", repo.text())

    def test_one_file_of_a_change(self) -> None:
        repo = self.repo(files={"a.py": "x = 1\n"})
        machine = repo.start()
        give(machine, EDIT + "@@ CREATE b.py\ny = 1\n@@ END\n")
        outcome = give(machine, "@@ UNDO b.py\n@@ DONE\nTake b.py back\n@@ END\n")
        self.assertEqual(outcome, Finished("Take b.py back"))
        self.assertFalse((repo.root / "b.py").exists())
        self.assertEqual((repo.root / "a.py").read_text(encoding="utf-8"), "x = 2\n")

    def test_a_file_changed_by_someone_else_is_left_alone(self) -> None:
        repo = self.repo(files={"a.py": "x = 1\n"})
        machine = repo.start()
        give(machine, EDIT)
        (repo.root / "a.py").write_text("x = 9\n", encoding="utf-8")
        give(machine, "@@ UNDO\n")
        self.assertEqual((repo.root / "a.py").read_text(encoding="utf-8"), "x = 9\n")
        self.assertIn("not everything could be undone", repo.text())


if __name__ == "__main__":
    unittest.main()

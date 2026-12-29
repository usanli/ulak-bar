"""What a RUN says it changed, and what does not run after a change that failed."""

from __future__ import annotations

import subprocess
import sys
import unittest

from tests.support.machine import MachineTestCase, ScriptedIO, give, raw
from ulak.core.config import load_config
from ulak.core.loop import Prepared

EDIT = "@@ EDIT a.py\n@@ SEARCH\nx = 1\n@@ REPLACE\nx = 2\n@@ END\n"
WRONG = EDIT.replace("x = 1", "nowhere")
GIT = ("git", "-c", "user.name=T", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false")


@unittest.skipIf(sys.platform == "win32", "the commands are for sh")
class ChangedFilesTests(MachineTestCase):
    def committed(self, files: dict[str, str]):
        config = load_config(None, global_dir=None, env={}, cli={}, confirm=None)
        repo = self.repo(files=files, config=config)
        for args in (("init", "-q"), ("add", "-A"), ("commit", "-q", "-m", "one")):
            subprocess.run([*GIT, *args], cwd=repo.root, check=True, capture_output=True)
        return repo

    def said(self, repo, machine, command: str) -> str:
        give(machine, f"@@ RUN {command}\n@@ END\n")
        return next(line for line in repo.text().splitlines() if line.startswith("RUN "))

    def test_files_a_command_changed_are_named(self) -> None:
        repo = self.committed({"a.py": "x = 1\n", "b.py": "y\n", "c.py": "z\n", ".gitignore": "*.log\n"})
        machine = repo.start()
        machine.approval = "auto"
        said = self.said(repo, machine, "echo 1 >> a.py; echo n > n.py; rm c.py")
        self.assertTrue(said.endswith("exit 0; changed: a.py, c.py (deleted), n.py (new)"), said)
        # What was changed before is not said again; a further change is.
        self.assertTrue(self.said(repo, machine, "echo hi").endswith("exit 0"))
        self.assertTrue(self.said(repo, machine, "echo 2 >> a.py").endswith("; changed: a.py"))
        self.assertTrue(self.said(repo, machine, "rm n.py").endswith("; changed: n.py (deleted)"))
        self.assertTrue(self.said(repo, machine, "git checkout -q c.py").endswith("; changed: c.py (new)"))
        # A commit changes no file, and what git ignores does not count.
        commit = " ".join(GIT)
        self.assertNotIn("changed: ", self.said(repo, machine, f"{commit} commit -q -a -m two"))
        nothing = "exit 0, no output; git shows no changed file in this folder"
        self.assertTrue(self.said(repo, machine, "echo x > x.log").endswith(nothing))
        self.assertTrue(self.said(repo, machine, "python3 -c 'pass'").endswith(nothing))

    def test_without_git_nothing_is_said(self) -> None:
        repo = self.repo(files={"a.py": "x = 1\n"})
        machine = repo.start()
        machine.approval = "auto"
        self.assertTrue(self.said(repo, machine, "echo 1 >> a.py").endswith(": exit 0"))


@unittest.skipIf(sys.platform == "win32", "the commands are for sh")
class AfterAFailedChangeTests(MachineTestCase):
    def test_what_follows_a_failed_change_does_not_run(self) -> None:
        for change, named in (
            (WRONG, "EDIT a.py"),
            ("@@ CREATE a.py\ny\n@@ END\n", "CREATE a.py"),
            ("@@ EDIT a.py\n@@ SEARCH\nx = 1\n@@ END\n", "EDIT a.py"),
        ):
            with self.subTest(change=change):
                repo = self.repo(files={"a.py": "x = 1\n"})
                machine = repo.start()
                machine.approval = "auto"
                outcome = give(
                    machine,
                    f"@@ RUN echo a > before\n{change}@@ RUN echo b > after\n@@ CHECK\n@@ READ a.py\n"
                    "@@ DONE\nAll done\n@@ END\n",
                )
                self.assertIsInstance(outcome, Prepared)
                whole = repo.text()
                self.assertTrue((repo.root / "before").exists())
                self.assertFalse((repo.root / "after").exists())
                why = f"skipped: {named} before it was not carried out; send this again with it"
                self.assertIn(f"RUN echo b > after: {why}", whole)
                self.assertIn(f"CHECK: {why}", whole)
                self.assertIn("x = 1", whole)

    def test_a_change_already_there_is_no_failure(self) -> None:
        repo = self.repo(files={"a.py": "x = 2\n"})
        machine = repo.start()
        machine.approval = "auto"
        give(machine, "@@ CREATE b.py\ny\n@@ END\n@@ RUN echo ran\n")
        self.assertIn("RUN echo ran: exit 0", repo.text())

    def test_a_change_the_user_refused_stops_nothing(self) -> None:
        repo = self.repo(files={"a.py": "x = 2\n"}, io=ScriptedIO([False], ["y"]))
        give(repo.start(), "@@ DELETE a.py\n@@ RUN echo ran\n")
        self.assertIn("RUN echo ran: exit 0", repo.text())

    def test_a_refused_read_or_note_stops_nothing(self) -> None:
        repo = self.repo(files={"a.py": "x = 2\n"})
        machine = repo.start()
        machine.approval = "auto"
        raw(machine, "````\n@@ REPLY t1\n@@ READ gone.py\n@@ NOTE\n@@ RUN echo ran\n````")
        self.assertIn("RUN echo ran: exit 0", repo.text())

    def test_another_folder_is_the_users_to_open(self) -> None:
        repo = self.repo(files={"a.py": "x = 2\n"})
        give(repo.start(), "@@ READ ../other/a.py\n")
        self.assertIn("ask me to open it in Ulak", repo.text())

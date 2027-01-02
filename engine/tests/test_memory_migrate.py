"""What older versions left in a project folder, and where it goes."""

from __future__ import annotations

import json
import os
import tomllib
from typing import Any

from tests.support.app import AppTestCase
from tests.support.memory import git
from ulak.app.session import AppSession
from ulak.core.config import load_config
from ulak.core.memory.settings import items, settings_path
from ulak.core.session import SESSIONS_DIR, Session, sessions_dir
from ulak.core.types import UlakError

NOTES = ".ulak/notes.md"
TOKEN = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
SETTINGS = """\
# For this repository
[core]
# nobody touches these
protected_paths = [".git", ".ulak", "ulak.toml", ".ulakignore", "keys/"]  # more

[context]
max_file_chars = 9000

[commands]
allow = ["make lint"]

[[checks]]
name = "all"
cmd = "make check"
"""


class MigrationTestCase(AppTestCase):
    def setUp(self) -> None:
        super().setUp()
        (self.root / "ulak.toml").unlink()

    def app(self) -> AppSession:
        def load(root: Any, confirm: Any, settings: Any) -> Any:
            return load_config(
                root, global_dir=self.global_dir, env={}, cli={}, confirm=confirm,
                settings=settings,
            )  # fmt: skip

        return self.make(load=load, needs_folder=True)

    def open(self, *answers: str) -> tuple[AppSession, dict[str, Any]]:
        session = self.app()
        session.submit("chat_new", {"root": str(self.root)})
        self.questions = [self.answer(session, value) for value in answers]
        data = self.idle(session)
        self.assertEqual(self.texts(data, "error"), [])
        return session, data

    def read(self, rel: str) -> str:
        return (self.global_dir / "memory" / rel).read_text(encoding="utf-8")

    def notes(self, *lines: str) -> None:
        path = self.root / NOTES
        path.parent.mkdir(exist_ok=True)
        path.write_text("".join(f"- {line}\n" for line in lines), encoding="utf-8")
        os.utime(path, (1_767_600_000, 1_767_600_000))  # 2026-01-05


class NotesTests(MigrationTestCase):
    def test_notes_move_once(self) -> None:
        lines = [f"Fact {n} " + "about the build " * 15 for n in range(6)]
        long = "A long one " + "that says much " * 45
        self.notes(*lines, f"token {TOKEN}", long, lines[0])
        before = (self.root / NOTES).read_bytes()
        session, data = self.open()
        notices = self.texts(data, "notice")
        self.assertIn("Made the project repo", notices[0])
        self.assertIn("Moved 7 notes to memory; 4 of them are in old-notes.md", notices[1])
        self.assertIn("1 old note in .ulak/notes.md may hold a secret", notices[2])
        project, old = self.read("projects/repo/project.md"), self.read("projects/repo/old-notes.md")
        self.assertLess(len(project), 1300)
        for n, line in enumerate(lines):
            self.assertIn(f"- [2026-01-05] {line.strip()}", project if n < 3 else old)
        self.assertIn(long.strip(), old)
        self.assertIn("description: Notes from before memory", old)
        self.assertNotIn(TOKEN, project + old)
        self.assertEqual((self.root / NOTES).read_bytes(), before)
        log = git(self.global_dir / "memory", "log", "-1", "--format=%B")
        self.assertIn("mem: import notes from ", log)
        self.assertIn("Ulak-By: migration", log)
        page = session.memory()
        self.assertEqual(page["old_ulak"]["withheld"], 1)
        self.assertEqual(page["recent"][0]["undoable"], False)
        session.close()
        _, data = self.open()
        self.assertEqual(self.texts(data, "notice"), [])
        self.assertEqual(self.read("projects/repo/project.md"), project)

    def test_the_old_folder_goes_when_the_user_says_so(self) -> None:
        self.notes("One fact.")
        (self.root / ".ulak/cache").mkdir()
        (self.root / ".ulak/mine.txt").write_bytes(b"x")
        session, data = self.open()
        self.assertFalse(any("no longer used" in text for text in self.texts(data, "notice")))
        self.assertEqual(session.memory()["old_ulak"]["unknown"], ["mine.txt"])
        with self.assertRaises(UlakError):
            session.memory_action({"action": "clean_old"})
        self.assertTrue((self.root / NOTES).exists())
        (self.root / ".ulak/mine.txt").unlink()
        session.close()
        session, data = self.open()
        self.assertIn("no longer used", self.texts(data, "notice")[0])
        session.memory_action({"action": "clean_old"})
        self.assertFalse((self.root / ".ulak").exists())
        self.assertIsNone(session.memory()["old_ulak"])
        self.assertIn("One fact.", self.read("projects/repo/project.md"))


class SessionsTests(MigrationTestCase):
    def test_an_old_chat_goes_on(self) -> None:
        session, _ = self.open("o")
        text = self.ask(session, "go")
        name = session.poll(0, -1, 0)["state"]["session"]["id"]
        session.close()
        old = self.root / ".ulak" / SESSIONS_DIR
        old.mkdir(parents=True)
        os.replace(sessions_dir(self.root) / name, old / name)
        again = self.app()
        again.submit("session", {"root": str(self.root), "id": name})
        self.assertEqual(self.idle(again)["state"]["phase"], "paused")
        again.submit("continue", {})
        self.assertEqual(self.request(again, "t1"), text)
        self.assertEqual(list(old.iterdir()), [])
        self.assertEqual(Session.load(self.root, name).id, name)


class SettingsTests(MigrationTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.file = self.root / "ulak.toml"
        self.file.write_text(SETTINGS, encoding="utf-8")

    def taken(self) -> tuple[str, dict[str, Any]]:
        text = settings_path(self.global_dir, "repo").read_text(encoding="utf-8")
        return text, tomllib.loads(text)

    def test_with_a_yes(self) -> None:
        session, _ = self.open("y")
        self.assertIn("make check", self.questions[0])
        text, data = self.taken()
        self.assertIn("# nobody touches these\nprotected_paths = [", text)
        self.assertIn('"keys/"]  # more\n', text)
        self.assertEqual(data["checks"], [{"name": "all", "cmd": "make check"}])
        self.assertEqual(data["commands"], {"allow": ["make lint"]})
        self.assertEqual(data["context"], {"max_file_chars": 9000})
        self.assertEqual(self.file.read_text(encoding="utf-8"), SETTINGS)
        self.assertEqual([check.name for check in session.config.checks], ["all"])
        session.close()
        session, data = self.open()
        self.assertEqual(self.texts(data, "warning"), [])
        self.assertEqual([check.name for check in session.config.checks], ["all"])
        session.set_size("file", "8000")
        self.assertEqual(self.taken()[1]["context"], {"max_file_chars": 8000})
        session.close()
        session, _ = self.open()
        self.assertEqual(session.config.context.max_file_chars, 8000)

    def test_with_a_no(self) -> None:
        session, _ = self.open("n")
        _, data = self.taken()
        self.assertEqual(data["core"]["protected_paths"][-1], "keys/")
        self.assertNotIn("checks", data)
        self.assertNotIn("commands", data)
        self.assertEqual(session.config.checks, ())
        session.close()
        self.open()  # not asked again

    def test_a_later_change_is_shown_and_taken_when_asked(self) -> None:
        session, _ = self.open("y")
        self.file.write_text("[context]\nmax_file_chars = 1\nmax_files = 77\n", encoding="utf-8")
        self.assertIn("ulak.toml changed", session.memory()["warnings"][0])
        session.memory_action({"action": "project", "what": "import"})
        data = self.taken()[1]
        self.assertEqual(data["context"], {"max_file_chars": 9000, "max_files": 77})
        self.assertEqual(session.config.context.max_files, 77)
        self.assertIn("the project's settings win", " ".join(session.memory()["warnings"]))

    def test_a_file_that_cannot_be_read_stays_out(self) -> None:
        self.file.write_text("[", encoding="utf-8")
        session, data = self.open()
        self.assertIn("ulak.toml was not taken over", self.texts(data, "warning")[0])
        self.assertIsNotNone(session.project)


class ItemsTests(MigrationTestCase):
    def test_every_line_is_in_one_item(self) -> None:
        for text in (SETTINGS, "", "a = 1", '[x]\ny = """\n[z]\n"""\n\n# end\n', "[a.b]\nc.d = 2\n"):
            with self.subTest(text=text):
                self.assertEqual("\n".join(line for i in items(text) for line in i.lines), text)
        self.assertEqual(
            [(i.table, i.key) for i in items("[a.b]\nc = 2\n")], [("a.b", ""), ("a.b", "c"), ("a.b", "")]
        )
        self.assertEqual(json.dumps([i.header for i in items("[[checks]]\n")][0]), '"[[checks]]"')

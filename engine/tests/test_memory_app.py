"""Memory in the app: what a chat shows, the Memory page and the command line."""

from __future__ import annotations

import contextlib
import datetime
import io
import os
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest import mock

from tests.support.app import AppTestCase
from tests.support.machine import default_config
from tests.support.memory import git
from tests.test_app import EDIT, ServerTests
from ulak.app.session import AppSession
from ulak.core.config import load_config
from ulak.core.memory.cli import main
from ulak.core.session import _claim_id
from ulak.core.types import UlakError

ADD = "@@ MEM ADD core/rules.md Never push to main.\n"
DONE = "@@ DONE\nDid it\n@@ END\n"


class MemoryAppTestCase(AppTestCase):
    def app(self, root: Path | None = None) -> AppSession:
        """The app with the folder open."""

        def load(root: Path, confirm: Any, settings: Any) -> Any:
            return load_config(
                root, global_dir=self.global_dir, env={}, cli={}, confirm=confirm,
                settings=settings,
            )  # fmt: skip

        session = self.make(load=load, needs_folder=True)
        session.submit("chat_new", {"root": str(root or self.root)})
        self.idle(session)
        session.submit("mode", {"mode": "edit"})
        self.idle(session)
        return session

    def read(self, rel: str) -> str:
        return (self.global_dir / "memory" / rel).read_text(encoding="utf-8")

    def ended(self, session: AppSession) -> dict[str, Any] | None:
        found: dict[str, Any] | None = self.idle(session)["state"]["ended"]
        return found

    def chat(self, session: AppSession, *replies: str, text: str = "go") -> dict[str, Any]:
        """A message and its replies; the state after them."""
        turn = session.machine.state.turn + 1 if session.machine else 1
        self.ask(session, text, f"t{turn}")
        for body in replies:
            self.give(session, f"t{turn}", body)
            data = self.idle(session)
            turn += 1
        return data


class ChatTests(MemoryAppTestCase):
    def test_how_a_message_ends(self) -> None:
        for mode, replies, how in (
            ("edit", ["Noted.\n" + ADD], "memory"),
            ("edit", ["@@ MEM CHANGE core/rules.md push to main\nNever force push.\n@@ END\n"], "memory"),
            ("ask", ["@@ READ util.py\n", "@@ MEM ADD tools/git.md Use rebase.\n"], "memory"),
            ("edit", ["@@ MEM ADD tools/git.md Sign commits.\n" + DONE], "done"),
            ("edit", ["@@ MEM ADD project/project.md#status Half way there.\n" + DONE], "done"),
        ):
            with self.subTest(replies=replies):
                session = self.app()
                session.submit("mode", {"mode": mode})
                state = self.chat(session, *replies)["state"]
                self.assertEqual(state["phase"], "ready")
                self.assertEqual(state["ended"], {"turn": f"t{len(replies)}", "how": how})
                session.close()

    def test_what_needs_another_text(self) -> None:
        for replies in (
            ["@@ READ util.py\n", ADD + "@@ MEM DROP tools/git.md rebase\n"],
            ["@@ MEM ADD core/rules.md token ghp_" + "a1B2c3D4e5F6g7H8i9J0" * 2 + "\n" + DONE],
            [ADD + "@@ MEM READ core/rules.md\n"],
        ):
            with self.subTest(replies=replies):
                session = self.app()
                state = self.chat(session, *replies)["state"]
                self.assertEqual((state["waiting"], state["ended"]), (True, None))
                session.close()

    def test_the_end_is_known_after_a_restart(self) -> None:
        session = self.app()
        name = self.chat(session, ADD)["state"]["session"]["id"]
        session.close()
        again = self.app()
        again.submit("session", {"root": str(self.root), "id": name})
        again.submit("continue", {})
        state = self.idle(again)["state"]
        self.assertEqual(state["ended"], {"turn": "t1", "how": "memory"})
        self.assertEqual(state["memory"]["writes"], 1)

    def test_what_changed_is_shown(self) -> None:
        session = self.app()
        data = self.chat(session, "Noted.\n" + ADD + "@@ MEM ADD tools/git.md Use rebase.\n")
        self.assertEqual(
            self.texts(data, "memory"),
            [
                "memory: 2 changes (core/rules.md, tools/git.md)\n"
                "core/rules.md: + Never push to main.\ntools/git.md: + Use rebase."
            ],
        )
        memory = data["state"]["memory"]
        self.assertEqual(memory["project"], {"slug": "repo", "name": "repo", "matched_by": "new"})
        self.assertEqual(memory["writes"], 2)
        data = self.chat(session, "Hello.\n" + DONE)
        self.assertEqual(len(self.texts(data, "memory")), 1)

    def test_what_a_chat_keeps_the_next_one_starts_with(self) -> None:
        first = self.app()
        self.chat(first, "@@ MEM ADD project/project.md#commands test: make check\n")
        first.close()
        text = self.ask(self.app(), "hello")
        self.assertIn("#### Commands\n- test: make check", text)

    def test_nothing_in_the_project_folder(self) -> None:
        git(self.root, "init", "-q")
        git(self.root, "add", "-A")
        git(self.root, "-c", "user.name=x", "-c", "user.email=x@example.org", "commit", "-qm", "x")
        session = self.app()
        session.submit("approval", {"approval": "auto"})
        self.ask(session, "go")
        self.give(session, "t1", EDIT + "@@ RUN echo hi\n@@ MEM ADD tools/git.md Use rebase.\n")
        self.request(session, "t2")
        session.review_action({"action": "undo", "what": "all"})
        self.give(session, "t2", DONE)
        self.idle(session)
        self.assertIn("Use rebase.", self.read("tools/git.md"))
        self.assertEqual(git(self.root, "status", "--porcelain", "--ignored"), "")

    def test_two_folders_of_one_project(self) -> None:
        other = self.root.parent / "other"
        other.mkdir()
        one = self.app()
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["link", "repo", str(other)]), 0)
        two = self.app(other)
        self.ask(one, "go")
        self.ask(two, "go")
        for session, name in ((one, "one"), (two, "two")):
            self.give(
                session, "t1",
                f"@@ MEM ADD inbox.md Fact of {name}.\n@@ MEM ADD core/profile.md I am {name}.\n",
            )  # fmt: skip
        for session, name, others in ((one, "one", "two"), (two, "two", "one")):
            self.idle(session)
            writes = session.memory()["chat_writes"]
            self.assertEqual(len(writes), 1)
            self.assertEqual(len(writes[0]["lines"]), 2)
            self.assertNotIn(others, " ".join(writes[0]["lines"]))
            self.assertIn(f"Fact of {name}.", self.read("inbox.md"))
        self.undo(one)
        self.assertNotIn("one.", self.read("inbox.md") + self.read("core/profile.md"))
        self.assertIn("I am two.", self.read("core/profile.md"))

    def test_no_two_folders_have_a_chat_of_one_id(self) -> None:
        now = datetime.datetime(2026, 1, 2, tzinfo=datetime.UTC)
        with mock.patch("ulak.core.session.secrets.randbelow", side_effect=[5, 5, 6]):
            made = []
            for name in ("one", "two"):
                base = self.global_dir / "state" / "folders" / name / "sessions"
                base.mkdir(parents=True)
                made.append(_claim_id(base, now))
        self.assertEqual(made, ["20260102T000000Z-0005", "20260102T000000Z-0006"])

    def undo(self, session: AppSession) -> Any:
        last = session.memory()["chat_writes"][0]
        return session.memory_action(
            {"action": "undo", "session": last["session"], "turn": last["turn"]}
        )["note"]

    def test_undo(self) -> None:
        session = self.app()
        self.chat(session, ADD)
        note = self.undo(session)
        self.assertIn("- gone from core/rules.md: Never push to main.", note)
        self.assertNotIn("Never push", self.read("core/rules.md"))
        page = session.memory()
        self.assertTrue(page["chat_writes"][0]["undone"])
        # Back again: the undo itself is taken back.
        redo = page["chat_writes"][0]["redo"]
        answer = session.memory_action({"action": "undo", "session": "", "turn": redo})
        self.assertIn("back in core/rules.md", answer["note"])
        self.assertIn("Never push", self.read("core/rules.md"))
        with self.assertRaises(UlakError):
            session.memory_action({"action": "undo", "session": "x", "turn": "t9"})

    def test_undo_of_another_chat(self) -> None:
        first = self.app()
        name = self.chat(first, ADD)["state"]["session"]["id"]
        first.close()
        second = self.app()
        self.ask(second, "hello")
        found = second.memory()["recent"][0]
        self.assertEqual(found["session"], name)
        answer = second.memory_action({"action": "undo", "session": name, "turn": "t1"})
        self.assertIsNone(answer["note"])
        second.close()
        again = self.app()
        again.submit("session", {"root": str(self.root), "id": name})
        again.submit("continue", {})
        self.idle(again)
        self.assertIn("gone from core/rules.md", self.ask(again, "and now", "t2"))
        self.give(again, "t2", DONE)
        self.assertNotIn("gone from core/rules.md", self.ask(again, "more", "t3"))


class PageTests(MemoryAppTestCase):
    def test_the_page(self) -> None:
        session = self.app()
        page = session.memory()
        self.assertEqual((page["enabled"], page["git"], page["files"]), (True, "ok", 4))
        self.assertEqual(page["home"], str(self.global_dir))
        self.assertEqual(len(page["upkeep"]), 2)
        self.assertEqual((page["warnings"], page["missing_paths"]), ([], []))
        text = session.memory_action({"action": "tidy"})["text"]
        self.assertTrue(text.startswith("Tidy memory now, and change nothing else:\n- "))
        path = session.memory_action({"action": "open", "what": "project"})["path"]
        self.assertEqual(path, str(self.global_dir / "memory/projects/repo/project.md"))
        with self.assertRaises(UlakError):
            session.memory_action({"action": "open", "what": "../config.toml"})
        (self.global_dir / "memory/tools/Odd Name.md").write_text("x\n", encoding="utf-8")
        (self.global_dir / "memory/tools/bad.md").write_text("---\nx: y\n", encoding="utf-8")
        found = " ".join(session.memory()["warnings"])
        self.assertIn("tools/Odd Name.md breaks the naming rule", found)
        self.assertIn("tools/bad.md has a broken header", found)

    def test_off_and_on(self) -> None:
        session = self.app()
        session.memory_action({"action": "settings", "enabled": False})
        self.assertFalse(session.memory()["enabled"])
        self.assertIn(
            "[memory]\nenabled = false", (self.global_dir / "config.toml").read_text("utf-8")
        )
        self.assertNotIn("MEM", self.ask(session, "hello"))
        session.close()
        again = self.app()
        self.assertFalse(again.memory()["enabled"])
        again.memory_action({"action": "settings", "enabled": True})
        self.assertIn("@@ MEM ADD", self.ask(again, "hello"))

    def test_off_asks_nothing_and_makes_nothing(self) -> None:
        (self.global_dir / "config.toml").write_text("[memory]\nenabled = false\n", "utf-8")
        config = load_config(
            self.root, global_dir=self.global_dir, env={}, cli={}, confirm=None
        )
        session = self.make(config, needs_folder=True)
        session.submit("chat_new", {"root": str(self.root)})
        self.assertFalse(self.idle(session)["state"]["needs_folder"])
        self.assertFalse((self.global_dir / "memory").exists())

    def test_the_project(self) -> None:
        session = self.app()
        session.memory_action({"action": "project", "what": "rename", "name": "My shop"})
        self.assertEqual(session.poll(0, -1, 0)["state"]["memory"]["project"]["slug"], "my-shop")
        session.set_size("file", "9000")
        self.assertEqual(
            [p.name for p in (self.global_dir / "project-settings").iterdir()], ["my-shop.toml"]
        )
        self.assertIn("### project/project.md: My shop", self.ask(session, "hello"))
        session.memory_action({"action": "project", "what": "forget"})
        self.assertIsNone(session.memory()["project"])
        for what in ("forget", "rename", "nonsense"):
            with self.assertRaises(UlakError):
                session.memory_action({"action": "project", "what": what, "name": "x"})
        session.memory_action({"action": "project", "what": "create", "name": "Shop two"})
        self.assertEqual(session.memory()["project"]["slug"], "shop-two")

    def test_nothing_changes_while_a_reply_is_carried_out(self) -> None:
        session = self.app()
        self.ask(session, "go")
        self.give(session, "t1", ADD + "@@ DELETE util.py\n")
        self.wait(session, lambda s: s["prompt"] is not None)
        self.assertEqual(len(session.memory()["chat_writes"]), 1)
        for payload in (
            {"action": "undo", "session": "x", "turn": "t1"},
            {"action": "settings", "enabled": False},
            {"action": "project", "what": "forget"},
            {"action": "clean_old"},
        ):
            with self.assertRaisesRegex(UlakError, "working|carried out|reply"):
                session.memory_action(payload)
        self.answer(session, "n")

    def test_a_question_has_titles(self) -> None:
        plain = self.root.parent / "plain"
        plain.mkdir()
        session = self.make(needs_folder=True)
        session.submit("chat_new", {"root": str(plain)})
        prompt = self.wait(session, lambda s: s["prompt"] is not None)["state"]["prompt"]
        self.assertEqual(prompt["letters"], ["o", "h"])
        self.assertEqual(prompt["titles"], {"o": "New project", "h": "No memory"})
        self.assertEqual(prompt["title"], "Project memory")
        session.answer(prompt["id"], "h")
        self.assertIsNone(self.idle(session)["state"]["memory"]["project"])
        self.assertIn("which has no project in memory", self.ask(session, "hello"))

    def test_a_home_that_cannot_be_written(self) -> None:
        if os.name == "nt" or os.geteuid() == 0:
            self.skipTest("needs a folder that refuses files")
        locked = self.root.parent / "locked"
        locked.mkdir()
        locked.chmod(0o500)
        self.addCleanup(locked.chmod, 0o700)
        with mock.patch.dict(os.environ, {"ULAK_HOME": str(locked / "ulak")}):
            session = self.make(needs_folder=True)
            session.submit("chat_new", {"root": str(self.root)})
            data = self.idle(session)
        self.assertIn("Memory is off", self.texts(data, "error")[0])
        self.assertFalse(data["state"]["needs_folder"])


class ApiTests(ServerTests):
    """The same over HTTP; the other tests of the server run again with it."""

    def test_memory(self) -> None:
        status, page = self.call("GET", "/api/memory")
        self.assertEqual((status, page["enabled"]), (200, default_config().memory.enabled))
        self.assertEqual(self.call("POST", "/api/memory", {"action": "nope"})[0], 409)
        status, answer = self.call("POST", "/api/memory", {"action": "open", "what": "folder"})
        self.assertEqual((status, answer["path"]), (200, str(self.global_dir / "memory")))
        self.session.pending += 1
        self.assertEqual(
            self.call("POST", "/api/memory", {"action": "settings", "enabled": False})[0], 409
        )
        self.session.pending -= 1


class CommandLineTests(MemoryAppTestCase):
    def run_it(self, *args: str, code: int = 0) -> str:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(main(args), code, err.getvalue())
        return out.getvalue() + err.getvalue()

    def test_log_and_undo(self) -> None:
        session = self.app()
        name = self.chat(session, ADD)["state"]["session"]["id"]
        session.close()
        found = self.run_it("log", "-n", "1")
        self.assertIn(f"{name} t1", found)
        self.assertIn("core/rules.md: + Never push to main.", found)
        self.assertIn("gone from core/rules.md", self.run_it("undo", name, "t1"))
        self.assertNotIn("Never push", self.read("core/rules.md"))
        self.assertIn("(taken back)", self.run_it("log"))
        self.assertIn("no such change", self.run_it("undo", name, "t1", code=1))

    def test_folders_and_names(self) -> None:
        self.app().close()
        self.assertIn("my-shop (My shop)", self.run_it("rename", "repo", "My", "shop"))
        self.assertIn("no project now", self.run_it("forget-folder", str(self.root)))
        self.assertIn("now part of My shop", self.run_it("link", "my-shop", str(self.root)))
        self.assertIn("ulak's own folder", self.run_it("link", "my-shop", str(self.global_dir), code=1))
        self.assertIn("no .ulak folder", self.run_it("clean", str(self.root), code=1))
        self.assertIn(str(self.global_dir / "memory"), self.run_it("path"))
        self.assertIn("forget-folder", self.run_it("nope", code=2))
        self.assertIn("wrong arguments", self.run_it("link", "x", code=1))
        self.assertIn("there is no", self.run_it("edit", "project", "../..", code=1))

    def test_as_a_program(self) -> None:
        done = subprocess.run(
            [sys.executable, "-m", "ulak", "memory", "path"], capture_output=True, text=True,
            cwd=Path(__file__).parent.parent, check=True,
        )  # fmt: skip
        self.assertEqual(done.stdout.strip(), str(self.global_dir / "memory"))


del ServerTests

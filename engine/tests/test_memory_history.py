"""What memory was: commits, taking changes back, and two chats at once."""

from __future__ import annotations

import multiprocessing
import os
import shutil
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.support.memory import MemoryTestCase, git
from tests.support.tempdir import TemporaryDirectory
from ulak.core import home as homes
from ulak.core.memory import render
from ulak.core.memory.history import History, note
from ulak.core.types import UlakError

WRITES = "@@ MEM ADD tools/a.md one fact\n@@ MEM ADD tools/b.md two facts\n"


class HistoryTests(MemoryTestCase):
    def subjects(self) -> list[str]:
        return git(self.mem, "log", "--format=%s").splitlines()

    def test_set_up(self) -> None:
        store = self.store()
        self.assertEqual(self.subjects(), ["mem: start"])
        self.assertEqual(self.told, [])
        self.assertEqual(git(self.mem, "config", "user.name").strip(), "Ulak")
        self.assertEqual(git(self.mem, "symbolic-ref", "HEAD").strip(), "refs/heads/main")
        self.assertEqual(store.history.state(), "ok")
        self.store()
        self.assertEqual(self.subjects(), ["mem: start"])

    def test_one_commit_per_group(self) -> None:
        store = self.store()
        self.reply(store, WRITES + "@@ MEM ADD tools/c.md three")
        self.assertEqual(len(self.subjects()), 2)
        body = git(self.mem, "log", "-1", "--format=%B")
        for part in (
            "mem: t1: ADD tools/a.md, ADD tools/b.md, ADD tools/c.md",
            "MEM ADD tools/a.md: + one fact",
            "Ulak-By: model", "Ulak-Session: s1", "Ulak-Turn: t1", "Ulak-Project: demo",
        ):  # fmt: skip
            self.assertIn(part, body)
        self.reply(store, "@@ MEM ADD tools/a.md later\n@@ RUN x\n@@ MEM ADD tools/b.md after it")
        self.assertEqual(len(self.subjects()), 4)
        with store.locked():
            lines = store.history.undo("s1", "t2")
        self.assertEqual(len(lines), 2)
        self.assertEqual(self.facts("tools/a.md"), ["one fact"])
        self.assertEqual(self.facts("tools/b.md"), ["two facts"])

    def test_by_hand(self) -> None:
        store = self.store()
        self.write("tools/mine.md", "- by hand\n")
        (self.mem / "tools/x.md.ulak-tmp").write_text("half")
        self.reply(store, WRITES)
        self.assertEqual(self.subjects()[1], "mem: changes made outside ulak")
        self.assertIn("Ulak-By: unknown", git(self.mem, "log", "-1", "--skip=1", "--format=%B"))
        self.assertNotIn("ulak-tmp", git(self.mem, "ls-files"))

    def undo(self, store: object, turn: str, session: str = "s1") -> str:
        with store.locked():  # type: ignore[attr-defined]
            return note(store.history.undo(session, turn))  # type: ignore[attr-defined]

    def test_what_the_model_is_told(self) -> None:
        store = self.store()
        self.reply(store, "@@ MEM ADD tools/a.md one fact")
        self.reply(store, "@@ MEM CHANGE tools/a.md one\ntwo facts")
        self.reply(store, "@@ MEM DROP tools/a.md two")
        told = self.undo(store, "t3")
        self.assertIn('back in tools/a.md: two facts', told)
        self.assertNotIn("gone from", told)
        told = self.undo(store, "t2")
        self.assertIn('gone from tools/a.md: two facts', told)
        self.assertIn('back in tools/a.md: one fact', told)
        # To take back an undo does the change again.
        sha = git(self.mem, "rev-parse", "HEAD").strip()
        told = self.undo(store, sha, "")
        self.assertIn('back in tools/a.md: two facts', told)
        self.assertEqual(self.facts("tools/a.md"), ["two facts"])
        changes = store.history.changes()
        self.assertTrue(any(c.to_json().get("undone") for c in changes))

    def test_a_clash_goes_by_the_text(self) -> None:
        store = self.store()
        for n in range(3):
            self.reply(store, f"@@ MEM ADD project/project.md#status step {n} went well today")
        self.reply(store, "@@ MEM ADD project/project.md#decisions Use tabs")
        for n in "abcd":
            self.reply(store, f"@@ MEM ADD project/project.md#status {n * 5} went well today")
            self.reply(store, f"@@ MEM ADD project/project.md#decisions Also {n * 4}")
        told = self.undo(store, "t4")
        self.assertIn("gone from projects/demo/project.md: Use tabs", told)
        self.assertNotIn("Use tabs", self.read("projects/demo/project.md"))
        self.assertIn("Also dddd", self.read("projects/demo/project.md"))
        self.assertEqual(git(self.mem, "status", "--porcelain"), "")

    def test_a_clash_with_a_rewrite(self) -> None:
        store = self.store()
        self.reply(store, "@@ MEM ADD tools/a.md one fact\nother things\n@@ END")
        self.reply(store, "@@ MEM REWRITE tools/a.md\n- a new fact\n@@ END")
        self.reply(store, "@@ MEM REWRITE tools/a.md\n- a newer fact\n@@ END")
        before = self.read("tools/a.md")
        with self.assertRaises(UlakError) as caught:
            self.undo(store, "t2")
        self.assertIn("clashes with later ones", str(caught.exception))
        self.assertEqual(self.read("tools/a.md"), before)
        self.assertEqual(git(self.mem, "status", "--porcelain"), "")

    def test_a_note_for_another_chat(self) -> None:
        store = self.store()
        self.reply(store, "@@ MEM ADD tools/a.md one fact")
        with store.locked():
            render.keep_note(store, "s1", store.history.undo("s1", "t1"))
        self.assertEqual(render.take_note(self.store(session="s2")), [])
        self.assertTrue(render.take_note(store))
        self.assertEqual(render.take_note(store), [])

    def test_a_folder_git_cannot_use(self) -> None:
        store = self.store()
        lock = self.mem / ".git/index.lock"
        lock.touch()
        os.utime(lock, (time.time() - 100,) * 2)
        self.reply(store, WRITES)
        self.assertEqual(len(self.subjects()), 2)
        (self.mem / ".git/MERGE_HEAD").write_text("x")
        self.reply(store, "@@ MEM ADD tools/c.md in the middle of it")
        self.assertEqual(len(self.subjects()), 2)
        self.assertEqual(self.facts("tools/c.md"), ["in the middle of it"])
        (self.mem / ".git/MERGE_HEAD").unlink()
        self.reply(store, "@@ MEM ADD tools/d.md later on")
        self.assertEqual(self.subjects()[1], "mem: changes made outside ulak")
        shutil.rmtree(self.mem / ".git")
        self.reply(store, "@@ MEM ADD tools/d.md once more")
        self.assertEqual(self.subjects(), ["mem: history restarted"])
        self.assertEqual(self.facts("tools/d.md"), ["later on", "once more"])

    @unittest.skipIf(os.name == "nt", "a hook for sh")
    def test_the_environment_of_git_does_not_matter(self) -> None:
        with TemporaryDirectory() as tmp:
            hooks = Path(tmp) / "hooks"
            hooks.mkdir()
            for name in ("pre-commit", "post-commit", "commit-msg"):
                (hooks / name).write_text(f"#!/bin/sh\ntouch {tmp}/ran\nexit 1\n")
                (hooks / name).chmod(0o755)
            settings = Path(tmp) / "gitconfig"
            settings.write_text(f"[core]\n\thooksPath = {hooks}\n")
            env = {"GIT_DIR": str(Path(tmp) / "nowhere"), "GIT_CONFIG_GLOBAL": str(settings)}
            with mock.patch.dict(os.environ, env):
                self.reply(self.store(), WRITES)
            self.assertEqual(len(self.subjects()), 2)
            self.assertFalse((Path(tmp) / "ran").exists())

    def test_without_git(self) -> None:
        with mock.patch("ulak.core.memory.history.find_git", return_value=None):
            store = self.store()
            store.history = History(self.home)
            self.reply(store, WRITES)
        self.assertEqual(self.facts("tools/a.md"), ["one fact"])
        self.assertEqual(len([t for t in self.told if "git" in t.lower()]), 1)


def _write(home: str, session: str, count: int) -> None:
    os.environ["ULAK_HOME"] = home
    case = MemoryTestCase()
    case.home, case.mem = Path(home), Path(home) / "memory"
    case.turn, case.told = 0, []
    store = case.store(session=session)
    for n in range(count):
        case.reply(store, f"@@ MEM ADD tools/{session}.md number {n} of {session}\n"
                          f"@@ MEM ADD tools/both.md {session} wrote {n}")


def _hold(home: str, ready: str) -> None:
    lock = homes.memory_lock(Path(home))
    lock.acquire(5)
    Path(ready).touch()
    time.sleep(60)


class LockTests(MemoryTestCase):
    def test_two_processes(self) -> None:
        spawn = multiprocessing.get_context("spawn")
        both = [spawn.Process(target=_write, args=(str(self.home), s, 15)) for s in ("one", "two")]
        for process in both:
            process.start()
        for process in both:
            process.join(120)
            self.assertEqual(process.exitcode, 0)
        self.assertEqual(len(self.facts("tools/both.md")), 30)
        self.assertEqual(git(self.mem, "log", "--format=%s").splitlines().count("mem: start"), 1)
        self.assertEqual(git(self.mem, "status", "--porcelain"), "")
        found = git(self.mem, "log", "--format=%(trailers:key=Ulak-Session,valueonly)", "--", "tools/one.md")
        self.assertEqual(set(found.split()), {"one"})
        store = self.store()
        with store.locked():
            store.history.undo("one", "t15")
        self.assertEqual(len(self.facts("tools/both.md")), 29)
        self.assertEqual(sum("two wrote" in f for f in self.facts("tools/both.md")), 15)

    def test_a_dead_process_does_not_hold_it(self) -> None:
        store = self.store()
        ready = self.home / "ready"
        process = multiprocessing.get_context("spawn").Process(
            target=_hold, args=(str(self.home), str(ready))
        )
        process.start()
        until = time.monotonic() + 30
        while not ready.exists() and time.monotonic() < until:
            time.sleep(0.02)
        with mock.patch("ulak.core.home.LOCK_TIMEOUT_S", 0.2), mock.patch(
            "ulak.core.memory.store.LOCK_TIMEOUT_S", 0.2, create=True
        ):
            self.refused(store, "@@ MEM ADD tools/a.md one fact", "F-BUSY")
        process.kill()
        process.join()
        started = time.monotonic()
        self.ok(store, "@@ MEM ADD tools/a.md one fact")
        self.assertLess(time.monotonic() - started, 5)


if __name__ == "__main__":
    unittest.main()

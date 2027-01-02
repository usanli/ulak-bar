"""A memory folder for tests, and replies with memory commands for it."""

from __future__ import annotations

import subprocess
import unittest
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from tests.support.tempdir import TemporaryDirectory
from ulak.core import home as homes
from ulak.core.memory.store import Limits, MemoryStore, Project
from ulak.core.protocol import Protocol
from ulak.core.redact.redactor import Redactor
from ulak.core.types import ActionResult, MemoryCommand, SaveNote
from ulak.tools import ToolRegistry

__all__ = ["MemoryTestCase", "git"]

PROTOCOL = Protocol(ToolRegistry.discover().all())


def git(folder: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", *args], cwd=folder, capture_output=True, text=True, encoding="utf-8", check=True
    )
    return done.stdout


class MemoryTestCase(unittest.TestCase):
    """Two projects in memory, `demo` (this chat's) and `other`."""

    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.mem = self.home / "memory"
        (self.home / "project-settings").mkdir()
        for slug in ("demo", "other"):
            (self.home / "project-settings" / f"{slug}.toml").write_bytes(b"")
        self.turn = 0
        self.told: list[str] = []

    def store(
        self, *, project: str | None = "demo", session: str = "s1", set_up: bool = True,
        heading: str = "folder-plain", **limits: Any,
    ) -> MemoryStore:  # fmt: skip
        redactor = Redactor(
            enabled=True, mode="placeholder", disabled=(), allow_paths=(), entropy=False,
            map_path=None,
        )  # fmt: skip
        store = MemoryStore(
            self.home,
            redactor,
            Limits(**limits),
            project=Project(project, project.title()) if project else None,
            heading=heading,
            session=session,
            notify=self.told.append,
        )
        if set_up:
            with store.locked():
                homes.no_hooks(self.home).mkdir(parents=True, exist_ok=True)
                self.told += store.history.set_up()
        return store

    def reply(
        self, store: MemoryStore, body: str, *, raw: bool = False
    ) -> tuple[list[ActionResult], str]:
        """Carry out the memory commands of a reply; the results and the summary."""
        self.turn += 1
        text = body if raw else f"Fine <ok>.\n\n````\n@@ REPLY t{self.turn}\n{body}\n````\n"
        reply = PROTOCOL.parse(text)
        self.problems = reply.problems
        store.begin_reply(f"t{self.turn}", reply.actions, reply.problems, unfenced=reply.unfenced)
        results = []
        for action in reply.actions:
            if isinstance(action, SaveNote):
                results.append(store.note(action))
            elif isinstance(action, MemoryCommand):
                results.append(store.run(action))
            else:
                store.close_group()
        return results, store.end_reply()

    def one(self, store: MemoryStore, command: str) -> ActionResult:
        results, _ = self.reply(store, command)
        self.assertEqual(len(results), 1, self.problems)
        return results[0]

    def ok(self, store: MemoryStore, command: str) -> str:
        result = self.one(store, command)
        self.assertEqual(result.status, "ok", result.detail)
        return result.summary

    def refused(self, store: MemoryStore, command: str, code: str) -> str:
        result = self.one(store, command)
        self.assertEqual(result.code, code, (result.summary, result.detail))
        self.assertEqual(
            result.status, {"R": "refused", "S": "skipped", "F": "failed"}[code[0]]
        )
        return result.detail

    def write(self, rel: str, lines: Sequence[str] | str) -> None:
        path = self.mem / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        text = lines if isinstance(lines, str) else "\n".join(lines) + "\n"
        path.write_bytes(text.encode("utf-8"))

    def read(self, rel: str) -> str:
        return (self.mem / rel).read_bytes().decode("utf-8")

    def facts(self, rel: str) -> list[str]:
        """The facts of a file without bullet and date."""
        lines = self.read(rel).split("\n") if (self.mem / rel).exists() else []
        return [line[15:] for line in lines if line.startswith("- [")]

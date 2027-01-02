"""An `AppSession` in a temporary folder, for tests of the app layer."""

from __future__ import annotations

import os
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

from tests.support.machine import default_config
from tests.support.tempdir import TemporaryDirectory
from ulak.app.session import AppSession
from ulak.core.config import Config

__all__ = ["AppTestCase"]

State = dict[str, Any]


class AppTestCase(unittest.TestCase):
    """A folder with `util.py`, and a global directory next to it."""

    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.root = base / "repo"
        self.root.mkdir()
        self.global_dir = base / "config"
        self.global_dir.mkdir()
        env = mock.patch.dict(os.environ, {"ULAK_HOME": str(self.global_dir)})
        env.start()
        self.addCleanup(env.stop)
        (self.root / "ulak.toml").write_bytes(b"")
        (self.root / "util.py").write_bytes(b"def helper(x):\n    return x + 1\n")

    def make(self, config: Config | None = None, **options: Any) -> AppSession:
        session = AppSession(
            self.root, config or default_config(), global_dir=self.global_dir, **options
        )
        session.start()
        self.addCleanup(session.close)
        return session

    def wait(self, session: AppSession, done: Callable[[State], bool]) -> dict[str, Any]:
        """Poll until `done(state)`; the poll that shows it."""
        deadline = time.monotonic() + 15
        version = -1
        while time.monotonic() < deadline:
            data = session.poll(0, version, 0.5)
            version = data["version"]
            if done(data["state"]):
                return data
        self.fail(f"timed out; {session.poll(0, -1, 0)}")

    def idle(self, session: AppSession) -> dict[str, Any]:
        return self.wait(session, lambda s: not s["busy"])

    def request(self, session: AppSession, turn: str) -> str:
        """The text of `turn` once it waits for its reply."""
        data = self.wait(session, lambda s: s["waiting"] and s["relay"]["turn_id"] == turn)
        return str(data["state"]["request"])

    def ask(self, session: AppSession, text: str, turn: str = "t1") -> str:
        """Send a message; the text that carries it."""
        session.submit("message", {"text": text})
        return self.request(session, turn)

    def give(self, session: AppSession, turn: str, body: str) -> None:
        """Give the reply `body` to `turn`."""
        session.submit("reply", {"text": f"@@ REPLY {turn}\n{body}"})

    def answer(self, session: AppSession, value: str) -> str:
        """Answer the question that comes; its text."""
        prompt = self.wait(session, lambda s: s["prompt"] is not None)["state"]["prompt"]
        self.assertTrue(session.answer(prompt["id"], value))
        return str(prompt["text"])

    @staticmethod
    def texts(data: dict[str, Any], kind: str) -> list[str]:
        return [block["text"] for block in data["blocks"] if block["kind"] == kind]

"""A temporary repository with a chat, for tests of the step machine.

`MachineRepo.machine()` builds the machine the way the app does, and
`reload()` builds a new one from what is on disk, as a fresh process would.
`reply()` gives the machine a reply and ticks. Nothing here reads the global
configuration, the home folder, git or the network.
"""

from __future__ import annotations

import dataclasses
import os
import unittest
from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any
from unittest import mock

from tests.support.tempdir import TemporaryDirectory
from ulak.core.config import CheckConfig, Config, load_config
from ulak.core.home import ulak_home
from ulak.core.loop import StepMachine, TickOutcome, make_machine
from ulak.core.memory.store import Project
from ulak.core.session import Session
from ulak.core.types import Mode

__all__ = ["MachineRepo", "MachineTestCase", "ScriptedIO", "check", "default_config"]


class ScriptedIO:
    """UserIO with scripted answers; an empty queue means nobody can be asked."""

    def __init__(
        self, confirms: Iterable[bool | None] = (), answers: Iterable[str | None] = ()
    ) -> None:
        self.confirms: deque[bool | None] = deque(confirms)
        self.answers: deque[str | None] = deque(answers)
        self.confirm_prompts: list[str] = []
        self.ask_prompts: list[str] = []
        self.notes: list[str] = []

    def confirm(self, prompt: str) -> bool | None:
        self.confirm_prompts.append(prompt)
        return self.confirms.popleft() if self.confirms else None

    def ask(self, prompt: str) -> str | None:
        self.ask_prompts.append(prompt)
        return self.answers.popleft() if self.answers else None

    def notify(self, text: str) -> None:
        self.notes.append(text)


def default_config(**cli: Any) -> Config:
    """Defaults plus `cli` dotted keys, without git and without any file."""
    config = load_config(None, global_dir=None, env={}, cli=dict(cli), confirm=None)
    return dataclasses.replace(
        config, context=dataclasses.replace(config.context, include_git_status=False)
    )


def sizes(config: Config, *, message: int = 128_000, reply: int = 57_600) -> Config:
    """`config` with these sizes of a message and a reply."""
    table = {"max_message_chars": message, "max_reply_chars": reply}
    return dataclasses.replace(config, backends={"clipboard": table})


def check(name: str, cmd: str, *, timeout: int | None = None) -> CheckConfig:
    """One `[[checks]]` entry."""
    return CheckConfig(name=name, cmd=cmd, timeout=timeout, filter="", origin="cli")


class MachineRepo:
    """A temporary repository, a session and what a machine is built from."""

    def __init__(
        self,
        root: Path,
        *,
        mode: Mode = "edit",
        task: str = "do the task",
        config: Config | None = None,
        checks: Sequence[CheckConfig] = (),
        max_iterations: int = 5,
        max_turns: int = 15,
        io: ScriptedIO | None = None,
        files: Mapping[str, str | bytes] | None = None,
        project: str | None = None,
    ) -> None:
        self.root = root
        self.project = Project(project, project) if project is not None else None
        if project is not None:
            settings = ulak_home() / "project-settings" / f"{project}.toml"
            settings.parent.mkdir(parents=True, exist_ok=True)
            settings.touch()
        if files:
            self.write(files)
        base = config if config is not None else default_config()
        if checks:
            base = dataclasses.replace(base, checks=tuple(checks))
        self.config = base
        self.io = io if io is not None else ScriptedIO()
        self.session = Session.create(
            root,
            mode=mode,
            backend="clipboard",
            task=task,
            max_iterations=max_iterations,
            max_turns=max_turns,
        )

    def write(self, files: Mapping[str, str | bytes]) -> None:
        for rel, content in files.items():
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content.encode("utf-8") if isinstance(content, str) else content)

    def read(self, rel: str) -> str:
        return (self.root / rel).read_bytes().decode("utf-8")

    def machine(self) -> StepMachine:
        return make_machine(
            self.root, self.session, self.config, self.io, project=self.project
        )

    def start(self) -> StepMachine:
        """A machine that has made its first text."""
        machine = self.machine()
        machine.tick()
        return machine

    def reload(self, *, io: ScriptedIO | None = None) -> StepMachine:
        """A new machine on the session as stored on disk (a fresh process)."""
        if io is not None:
            self.io = io
        self.session = self.load()
        return self.machine()

    def load(self) -> Session:
        return Session.load(self.root, self.session.id)

    def events(self) -> list[dict[str, Any]]:
        return list(self.load().events())

    def event_types(self) -> list[str]:
        return [event["type"] for event in self.events()]

    def text(self, turn: int | None = None) -> str:
        """The whole text of `turn` (default: the newest one), as stored."""
        number = self.session.state.turn if turn is None else turn
        path = self.session.dir / "turns" / f"t{number}" / "request.txt"
        return path.read_bytes().decode("utf-8")

    def session_files_text(self) -> str:
        """Everything under the session directory except objects/ and the map, as text."""
        texts: list[str] = []
        for path in sorted(self.session.dir.rglob("*")):
            rel = path.relative_to(self.session.dir).as_posix()
            if not path.is_file() or rel.startswith("objects/") or rel == "redaction-map.json":
                continue
            texts.append(path.read_bytes().decode("utf-8", "replace"))
        return "\n".join(texts)


def give(machine: StepMachine, *blocks: str, turn: int | None = None) -> TickOutcome:
    """Give the reply made of `blocks` for the open text (or `turn`) and tick."""
    number = machine.state.turn if turn is None else turn
    machine.relay.give(f"@@ REPLY t{number}\n" + "".join(blocks))
    return machine.tick()


def raw(machine: StepMachine, text: str) -> TickOutcome:
    """Give `text` as it is and tick."""
    machine.relay.give(text)
    return machine.tick()


class MachineTestCase(unittest.TestCase):
    """Gives each test a temporary directory and a `repo(...)` factory."""

    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        home = TemporaryDirectory()
        self.addCleanup(home.cleanup)
        # ulak's own folder, with the memory of this test.
        self.home = Path(home.name).resolve()
        env = mock.patch.dict(os.environ, {"ULAK_HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)

    def repo(self, **kwargs: Any) -> MachineRepo:
        return MachineRepo(self.root, **kwargs)

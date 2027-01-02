"""One chat of the menu bar app: the step machine, driven over the local API.

The app sends commands (`submit`) and reads the state and the new blocks
with a long poll (`poll`). One worker thread carries the commands out in
order, because a command may ask the user something and wait for the answer
(`answer`). What must not mix with a reply that is being carried out (a
size that changes, an undo, a commit) runs on the caller's thread under
`work`, the lock the worker holds while it works.

The state is the step machine's own, stored in the session: `waiting` is
true while a text is open and its reply has not come. A session opened again
is `paused` until the app says `continue`.
"""

from __future__ import annotations

import contextlib
import dataclasses
import queue
import re
import threading
import time
import typing
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from ulak.app import review, sizes
from ulak.core.baseline import record_baseline
from ulak.core.config import ApprovalMode, Config
from ulak.core.gitinfo import GitInfo
from ulak.core.home import memory_lock, read_folder, set_up, ulak_home, update_folder
from ulak.core.loop import (
    Finished,
    StepMachine,
    Stopped,
    TickOutcome,
    WaitingForReply,
    make_machine,
    open_memory,
)
from ulak.core.memory import messages, migrate, paths, projects, render, settings
from ulak.core.memory.history import History
from ulak.core.memory.history import note as undo_note
from ulak.core.memory.settings import Settings
from ulak.core.memory.store import MemoryStore, Project
from ulak.core.project import refused_folder
from ulak.core.redact import Redactor
from ulak.core.redact.rules import SECRET_FILE_PATTERNS
from ulak.core.relay import NAME
from ulak.core.session import FINISHED_STATES, Session, prune
from ulak.core.types import Mode, ModelReply, UlakError
from ulak.platform import fileops

# How many blocks are kept; the oldest go first.
MAX_BLOCKS = 1000
COMMANDS = frozenset(
    {
        "chat_new", "session", "approval", "mode", "message", "continue", "reply", "new_chat",
    }
)  # fmt: skip
_CHOICE = re.compile(r"\[([A-Za-z](?:/[A-Za-z])+)\]\s*$")
_WORKING = "ulak is working on a reply; try again when it is done"


@dataclasses.dataclass(frozen=True)
class Block:
    """Something to show: `prose` of the model, or a `notice`, `warning` or `error` of ulak.

    `memory` is what a reply changed in memory, a line each below the first.
    """

    seq: int
    kind: str
    text: str


@dataclasses.dataclass
class Prompt:
    """An open question, answered with one of `letters`."""

    id: int
    text: str
    letters: tuple[str, ...]
    answer: str | None = None
    answered: bool = False
    # What the buttons say, and the window, when it is not about a command.
    titles: Mapping[str, str] = dataclasses.field(default_factory=dict)
    title: str = ""


class _IO:
    """The step machine's questions and notes (`UserIO`)."""

    def __init__(self, session: AppSession) -> None:
        self.session = session

    def confirm(self, prompt: str) -> bool | None:
        answer = self._choose(prompt)
        return None if answer is None else answer == "y"

    def ask(self, prompt: str) -> str | None:
        return self._choose(prompt)

    def notify(self, text: str) -> None:
        self.session.add("notice", text)

    def _choose(self, prompt: str) -> str | None:
        found = _CHOICE.search(prompt)
        letters = tuple(found.group(1).lower().split("/")) if found else ("y", "n")
        self.session.show_prose()
        answer = self.session.ask_app(prompt, letters)
        if answer is None:
            return None
        letter = answer.strip().lower()[:1]
        return letter if letter in letters else "n"


class AppSession:
    """The open folder with its chat.

    `load` reads the configuration of a folder, with the settings of its
    project in memory when it has one; it may ask whether a project
    file is trusted. `needs_folder` is true until a folder was opened.
    """

    def __init__(
        self,
        root: Path,
        config: Config,
        *,
        global_dir: Path | None = None,
        load: Callable[[Path, Callable[[str], bool | None], Path | None], Config] | None = None,
        needs_folder: bool = False,
    ) -> None:
        self.root = root
        self.config = config
        self.global_dir = global_dir
        self.needs_folder = needs_folder
        self.mode: Mode = config.core.default_mode
        self.machine: StepMachine | None = None
        self.io = _IO(self)
        self._load = load
        # The folder's project in memory, and how it was found.
        self.project: Settings | None = None
        self.matched_by: projects.By = "none"
        # How the last message ended, while no text is open.
        self.ended: dict[str, str] | None = None
        self._writes = 0
        self._upkeep = 0
        # Held while something changes files or the machine.
        self.work = threading.Lock()
        # Guards everything below; notified at every change.
        self.cond = threading.Condition()
        self.blocks: list[Block] = []
        self.seq = 0
        self.version = 0
        self.prompt: Prompt | None = None
        self.pending = 0
        self.paused = False
        self.closed = False
        self._prompts = 0
        # The turn whose reply is being carried out, until its prose was shown.
        self._unsaid: tuple[str, int] | None = None
        self._commands: queue.Queue[tuple[str, Mapping[str, Any]] | None] = queue.Queue()
        self._worker = threading.Thread(target=self._loop, name="ulak-worker", daemon=True)

    def start(self) -> None:
        self._worker.start()

    def close(self) -> None:
        with self.cond:
            self.closed = True
            self.cond.notify_all()
        self._commands.put(None)
        if self._worker.is_alive():
            self._worker.join(5)

    # What the app sees

    @property
    def waiting(self) -> bool:
        machine = self.machine
        return (
            machine is not None
            and machine.state.state == "AWAITING_REPLY"
            and not self.pending
            and not self.paused
        )

    @property
    def phase(self) -> str:
        if self.prompt is not None:
            return "awaiting_approval"
        if self.pending:
            return "processing"
        name = self.machine.state.state if self.machine is not None else "NEW"
        if name == "AWAITING_REPLY":
            return "paused" if self.paused else "waiting"
        return "results_pending" if name == "APPLIED" else "ready"

    def poll(self, after: int, version: int, wait: float) -> dict[str, Any]:
        """The blocks after `after` and the state, once something changed since `version`."""
        deadline = time.monotonic() + wait
        with self.cond:
            while self.version <= version and not self.closed:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self.cond.wait(left)
            return {
                "version": self.version,
                "blocks": [dataclasses.asdict(b) for b in self.blocks if b.seq > after],
                "state": self._state(),
            }

    def _state(self) -> dict[str, Any]:
        machine = self.machine
        session = relay = request = None
        if machine is not None:
            session = {"id": machine.session.id, "mode": machine.state.mode}
            open_text = machine.state.submission
            if open_text is not None and open_text.parts:
                part = min(max(open_text.part_index, 1), len(open_text.parts))
                relay = {
                    "turn_id": open_text.turn_id, "part": part, "parts": len(open_text.parts),
                }  # fmt: skip
                request = open_text.parts[part - 1]
        prompt = self.prompt
        return {
            "root": str(self.root),
            "needs_folder": self.needs_folder,
            "phase": self.phase,
            "busy": self.pending > 0,
            "waiting": self.waiting,
            "session": session,
            "relay": relay,
            "request": request,
            "prompt": None
            if prompt is None
            else {
                "id": prompt.id,
                "kind": "choice",
                "text": prompt.text,
                "letters": list(prompt.letters),
                "titles": dict(prompt.titles),
                "title": prompt.title,
            },
            "ended": self.ended if self.phase == "ready" else None,
            "memory": {
                "project": self._project_json(),
                "writes": self._writes,
                "upkeep": self._upkeep,
            },
        }

    def add(self, kind: str, text: str) -> None:
        text = text.strip()
        if not text:
            return
        with self.cond:
            self.seq += 1
            self.blocks.append(Block(self.seq, kind, text))
            del self.blocks[:-MAX_BLOCKS]
            self._changed()

    def _changed(self) -> None:
        # Called with `cond` held.
        self.version += 1
        self.cond.notify_all()

    def printable(self, error: BaseException) -> str:
        """An error's message without secrets."""
        text = str(error)
        if isinstance(error, OSError) and not isinstance(error, UlakError):
            where = f" ({error.filename})" if error.filename else ""
            text = f"{error.strerror or error}{where}"
        redactor = Redactor(
            enabled=True, mode="placeholder", disabled=self.config.redact.disable,
            allow_paths=(), entropy=False, map_path=None,
        )  # fmt: skip
        return redactor.redact(text, "/<error>").text

    # Questions

    def ask_app(
        self,
        text: str,
        letters: tuple[str, ...],
        titles: Mapping[str, str] | None = None,
        title: str = "",
    ) -> str | None:
        """Show a question and wait for its answer; None when the session closes."""
        with self.cond:
            if self.closed:
                return None
            self._prompts += 1
            prompt = self.prompt = Prompt(
                self._prompts, text, letters, titles=titles or {}, title=title
            )
            self._changed()
            self.cond.wait_for(lambda: prompt.answered or self.closed)
            self.prompt = None
            self._changed()
            return prompt.answer

    def answer(self, prompt_id: int, value: str | None) -> bool:
        with self.cond:
            prompt = self.prompt
            if prompt is None or prompt.id != prompt_id or prompt.answered:
                return False
            prompt.answer, prompt.answered = value, True
            self.prompt = None
            self._changed()
            return True

    # Commands

    def submit(self, name: str, payload: Mapping[str, Any]) -> None:
        """Queue a command. `approval` applies at once, within the reply being carried out too."""
        if name not in COMMANDS:
            raise UlakError(f"unknown command {name!r}")
        with self.cond:
            if self.closed:
                raise UlakError("ulak is closing")
            if name == "approval":
                self._set_approval(str(payload.get("approval", "")))
                return
            if name in ("chat_new", "session") and (self.pending or self.waiting):
                raise UlakError(_WORKING)
            self.pending += 1
            self._changed()
            self._commands.put((name, payload))

    def _set_approval(self, wanted: str) -> None:
        if wanted not in typing.get_args(ApprovalMode):
            raise UlakError(f"unknown approval {wanted!r}")
        approval = typing.cast(ApprovalMode, wanted)
        commands = dataclasses.replace(self.config.commands, approval=approval)
        self.config = dataclasses.replace(self.config, commands=commands)
        if self.machine is not None:
            self.machine.approval = approval
        self._changed()

    def _loop(self) -> None:
        while (item := self._commands.get()) is not None and not self.closed:
            name, payload = item
            try:
                with self.work:
                    getattr(self, f"_do_{name}")(payload)
            except (UlakError, OSError) as error:
                self.add("error", self.printable(error))
                self._reload()
            except Exception as error:  # noqa: BLE001 - the worker must survive
                self.add("error", self.printable(UlakError(f"internal error: {error!r}")))
                self._reload()
            finally:
                self._look()
                with self.cond:
                    self.pending -= 1
                    self._changed()

    def _reload(self) -> None:
        """The machine again as its session is stored, after an error or a new setting."""
        if self.machine is None:
            return
        try:
            self.machine = self._make(Session.load(self.root, self.machine.session.id))
        except (UlakError, OSError) as error:
            self.machine = None
            self.add("error", self.printable(error))

    def _make(self, session: Session) -> StepMachine:
        return make_machine(
            self.root, session, self.config, self.io, project=self._memory_project()
        )

    # Opening a folder

    def _do_chat_new(self, payload: Mapping[str, Any]) -> None:
        self._open(str(payload.get("root", "")))

    def _do_session(self, payload: Mapping[str, Any]) -> None:
        wanted = str(payload.get("id", ""))
        self._open(str(payload.get("root", "")), keep=wanted)
        session = Session.load(self.root, wanted)
        if session.state.state in FINISHED_STATES:
            raise UlakError("that chat has ended")
        self.machine = self._make(session)
        self.mode = session.state.mode
        self.paused = True
        self._writes = self._written(session.id)

    def _open(self, folder: str, keep: str = "") -> None:
        root = Path(folder).expanduser().absolute().resolve()
        if not folder or not root.is_dir():
            raise UlakError(f"{folder or 'the folder'} is not a folder")
        refused = refused_folder(root)
        if refused:
            raise UlakError(refused)
        found = self._find_project(root)
        project = found.project
        if self._load is not None:
            approval = self.config.commands.approval
            enabled = self.config.memory.enabled
            path = settings.settings_path(ulak_home(), project.slug) if project else None
            self.config = self._load(root, self.io.confirm, path)
            if not enabled:
                self._memory_off()
            with self.cond:
                self._set_approval(approval)
            for warning in self.config.warnings:
                self.add("warning", warning)
        with self.cond:
            self.root = root
            self.needs_folder = False
            self.machine = None
            self.paused = False
            self.ended = None
            self.project, self.matched_by = project, found.by
            self._writes = 0
            self._changed()
        self._arrived(root, keep)

    # Memory

    def _memory_off(self) -> None:
        memory = dataclasses.replace(self.config.memory, enabled=False)
        self.config = dataclasses.replace(self.config, memory=memory)

    def _set_up_memory(self, root: Path | None) -> History | None:
        """Make ulak's folder and the memory; None when that cannot be written."""
        home = ulak_home()
        try:
            home.mkdir(parents=True, exist_ok=True)
            with self._locked():
                told = set_up()
                if root is not None:
                    migrate.move_sessions(root)
                history = History(home)
                if self.config.memory.enabled:
                    told += history.set_up()
        except (OSError, fileops.FileOpError) as error:
            self.add("error", f"Memory is off: {home} cannot be written ({error}).")
            self._memory_off()
            return None
        for text in told:
            self.add("notice", text)
        return history

    @contextlib.contextmanager
    def _locked(self) -> typing.Iterator[None]:
        """The memory lock, for what happens outside a reply."""
        lock = memory_lock()
        if not lock.acquire(15):
            raise UlakError("Memory is busy; try again.")
        try:
            yield
        finally:
            lock.release()

    def _find_project(self, root: Path) -> projects.Found:
        """The folder's project in memory; the user may be asked."""
        home = ulak_home()
        history = self._set_up_memory(root)
        if history is None:
            return projects.Found(None, "none")
        if not self.config.memory.enabled:
            # The settings of a project count all the same.
            found = projects.find(home, root)
        else:
            found, told = projects.attach(
                home, root, projects.Projects(home, history), self.ask_app, lock=self._locked
            )
            for text in told:
                self.add("notice", text)
        for text in found.warnings:
            self.add("warning", text)
        if found.project is None or not self.config.memory.enabled:
            return found
        project, told = migrate.import_settings(
            home, root, found.project, self.io.confirm, self._locked
        )
        for text in told:
            self.add("warning", text)
        return dataclasses.replace(found, project=project)

    def _arrived(self, root: Path, keep: str) -> None:
        """What is done once the folder is open: old notes, old sessions, its dates."""
        home = ulak_home()
        try:
            told: list[str] = []
            with self._locked():
                now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                first = read_folder(root).get("first_opened", now)
                update_folder(root, first_opened=first, last_opened=now)
                if self.config.memory.enabled and self.project is not None:
                    told = migrate.import_notes(self._store(), root)
                    told += migrate.tell_old(home, root)
            prune(root, keep)
        except (OSError, UlakError) as error:
            self.add("warning", self.printable(error))
            return
        for text in told:
            self.add("notice", text)

    def _memory_project(self) -> Project | None:
        project = self.project
        return Project(project.slug, project.name) if project is not None else None

    def _project_json(self) -> dict[str, str] | None:
        project = self.project
        if project is None:
            return None
        return {"slug": project.slug, "name": project.name, "matched_by": self.matched_by}

    def _store(self) -> MemoryStore:
        """The memory as this chat sees it, for what the user does."""
        redactor = Redactor(
            enabled=self.config.redact.enabled, mode=self.config.redact.mode,
            disabled=self.config.redact.disable, allow_paths=(), entropy=False, map_path=None,
        )  # fmt: skip
        session = self.machine.session.id if self.machine is not None else ""
        return open_memory(
            self.root, self.config, redactor, project=self._memory_project(), session=session
        )

    def _written(self, session: str) -> int:
        """How many changes the chat made in memory."""
        if not self.config.memory.enabled:
            return 0
        changes = self._store().history.changes()
        return sum(len(c.to_json()["lines"]) for c in changes if c.session == session)  # type: ignore[arg-type]

    def _look(self) -> None:
        """What the state says about memory and the last message, after a command."""
        machine = self.machine
        ended = None
        upkeep = 0
        try:
            if machine is not None and machine.state.state == "IDLE":
                last = machine.tick() if not machine.state.message_pending else None
                if isinstance(last, (Finished, Stopped)):
                    how = last.by if isinstance(last, Finished) else "stopped"
                    ended = {"turn": f"t{machine.state.turn}", "how": how}
            if self.config.memory.enabled and not self.needs_folder:
                upkeep = len(render.upkeep(self._store()))
        except Exception as error:  # noqa: BLE001 - the worker must survive
            self.add("warning", self.printable(UlakError(f"cannot look at memory: {error}")))
        with self.cond:
            self.ended, self._upkeep = ended, upkeep

    def memory(self) -> dict[str, Any]:
        """What the Memory page shows."""
        home = ulak_home()
        on = self.config.memory.enabled
        data: dict[str, Any] = {
            "enabled": on, "home": str(home), "git": "ok", "project": self._project_json(),
            "files": 0, "chars": 0, "upkeep": [], "warnings": [], "missing_paths": [],
            "chat_writes": [], "recent": [], "old_ulak": None, "projects": [],
            "toml_changed": False,
        }  # fmt: skip
        data["projects"] = [
            {"slug": p.slug, "name": p.name}
            for p in projects.by_last_use(home)
            if self.project is None or p.slug != self.project.slug
        ]
        if self.project is not None:
            data["missing_paths"] = projects.missing_paths(self.project)
        if not self.needs_folder:
            data["old_ulak"] = migrate.old_state(home, self.root)
            data["warnings"] = migrate.warnings(home, self.root, self.project)
            data["toml_changed"] = messages.TOML_CHANGED in data["warnings"]
        if not on or not (home / "memory").is_dir():
            return data
        store = self._store()
        files = store.files()
        held = render.holds(store)
        changes = store.history.changes()
        mine = store.session
        data["git"] = store.history.state()
        data["files"] = len(files)
        data["chars"] = len(held.text)
        data["upkeep"] = [item.removeprefix("- ") for item in render.upkeep(store, files)]
        data["warnings"] += held.warnings
        for file in files:
            if file.doc.broken:
                data["warnings"].append(messages.BROKEN_FILE.format(path=file.rel))
            elif not paths.is_plain(file.rel):
                data["warnings"].append(messages.ODD_NAME.format(path=file.rel))
        if store.is_full():
            data["warnings"].append(messages.FULL)
        data["chat_writes"] = [c.to_json() for c in changes if mine and c.session == mine]
        data["recent"] = [c.to_json() for c in changes[:20]]
        return data

    def memory_action(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """What the user does on the Memory page."""
        action = payload.get("action")
        home = ulak_home()
        if action == "open":
            return {"path": str(self._memory_path(str(payload.get("what", "folder"))))}
        if action == "tidy":
            items = render.upkeep(self._store())
            if not items:
                raise UlakError("there is nothing to tidy")
            return {"text": render.TIDY.format(items="\n".join(items))}
        with self._quiet():
            if action == "undo":
                return {"note": self._undo(payload)}
            if action == "settings":
                self._switch_memory(payload.get("enabled"))
            elif action == "clean_old":
                migrate.clean(home, self.root)
            elif action == "project":
                self._change_project(payload)
            else:
                raise UlakError(f"unknown memory action {action!r}")
            self._look()
            with self.cond:
                self._changed()
        return {"ok": True}

    def _memory_path(self, what: str) -> Path:
        base = ulak_home() / "memory"
        known = {"folder": base, "profile": base / paths.PROFILE, "rules": base / paths.RULES}
        if self.project is not None:
            known["project"] = base / "projects" / self.project.slug / paths.PROJECT_FILE
        if what not in known:
            raise UlakError(f"there is no memory file {what!r} here")
        return known[what]

    def _undo(self, payload: Mapping[str, Any]) -> str | None:
        """Take a change back; what the open chat has to know, None when it was another's."""
        store = self._store()
        session, turn = str(payload.get("session", "")), str(payload.get("turn", ""))
        machine = self.machine
        with store.locked():
            chat = store.history.chat_of(session, turn)
            lines = store.history.undo(session, turn)
            if machine is None or chat != machine.session.id:
                if chat:
                    render.keep_note(store, chat, lines)
                return None
        machine.state.memory_undone += lines
        machine.session.save_state()
        return undo_note(machine.state.memory_undone)

    def _switch_memory(self, enabled: object) -> None:
        if not isinstance(enabled, bool):
            raise UlakError("enabled must be true or false")
        origin = self.config.origins.get("memory.enabled", "default")
        sizes.write_setting(self.config, self.global_dir, self.root, "memory.enabled", enabled)
        if origin.startswith(("env", "cli")):
            self.add("warning", f"memory.enabled is also set by {origin}, which wins")
            return
        memory = dataclasses.replace(self.config.memory, enabled=enabled)
        self.config = dataclasses.replace(self.config, memory=memory)
        if enabled:
            self._set_up_memory(None)
        self._reload()

    def _change_project(self, payload: Mapping[str, Any]) -> None:
        home = ulak_home()
        what = payload.get("what")
        if self.needs_folder:
            raise UlakError("no folder is open")
        work = projects.Projects(home, History(home))
        project = self.project
        if what in ("rename", "clean_paths", "forget", "import") and project is None:
            raise UlakError("this folder has no project in memory")
        name = str(payload.get("name", ""))
        origin = projects.remotes(self.root).get("origin", "")
        if what == "import" and project is not None:
            # No question can be asked here: what needs one stays out and is named.
            self.project, told = migrate.import_settings(
                home, self.root, project, lambda _: False, self._locked, again=True
            )
            for text in told:
                self.add("warning", text)
            self._settings_again()
            return
        with self._locked():
            if what == "create":
                if project is not None:
                    raise UlakError("this folder has a project already")
                self.project = work.create(self.root, name=name, origin=origin)
                self.matched_by = "new"
            elif what == "link":
                self.project = work.link(self.root, str(payload.get("slug", "")), origin=origin)
                self.matched_by = "path"
            elif what == "rename" and project is not None:
                self.project = work.rename(project.slug, name)
            elif what == "clean_paths" and project is not None:
                work.clean_paths(project.slug)
                self.project = settings.read(home, project.slug)
            elif what == "forget":
                work.forget_folder(self.root)
                self.project, self.matched_by = None, "none"
            else:
                raise UlakError(f"unknown project action {what!r}")
        self._settings_again()

    def _settings_again(self) -> None:
        """The configuration of the folder, after another project or name decides about it."""
        if self._load is not None:
            path = settings.settings_path(ulak_home(), self.project.slug) if self.project else None
            # Nobody can be asked now; what needs a yes waits for the next time it is opened.
            config = self._load(self.root, lambda _: None, path)
            with self.cond:
                approval = self.config.commands.approval
                self.config = dataclasses.replace(config, memory=self.config.memory)
                self._set_approval(approval)
            for warning in config.warnings:
                self.add("warning", warning)
        self._reload()

    # The conversation

    def _do_mode(self, payload: Mapping[str, Any]) -> None:
        wanted = str(payload.get("mode", ""))
        if wanted not in typing.get_args(Mode):
            raise UlakError(f"unknown mode {wanted!r}")
        self.mode = typing.cast(Mode, wanted)
        machine = self.machine
        if payload.get("now") and machine is not None and machine.state.state == "AWAITING_REPLY":
            machine.switch_mode(self.mode)
            self._tick(machine)

    def _do_message(self, payload: Mapping[str, Any]) -> None:
        if self.needs_folder:
            raise UlakError("no folder is open")
        text = str(payload.get("text", ""))
        machine = self.machine or self._begin()
        state = machine.state.state
        if state == "AWAITING_REPLY":
            raise UlakError(f"{_turn(machine)} is still open")
        if state != "APPLIED":
            machine.add_user_message(text, mode=self.mode)
        self._tick(machine)

    def _do_continue(self, _payload: Mapping[str, Any]) -> None:
        self.paused = False
        machine = self.machine
        if machine is None:
            return
        state = machine.state
        if state.state in ("NEW", "APPLIED") or (state.state == "IDLE" and state.message_pending):
            self._tick(machine)

    def _do_reply(self, payload: Mapping[str, Any]) -> None:
        machine = self.machine
        if machine is None or machine.state.state != "AWAITING_REPLY":
            raise UlakError("no text is waiting for a reply")
        self.paused = False
        machine.relay.give(str(payload.get("text", "")))
        machine.foreign_replies = foreign_replies(self.root, machine.session)
        self._tick(machine)

    def _do_new_chat(self, _payload: Mapping[str, Any]) -> None:
        machine = self.machine
        if machine is None:
            return
        was_open = machine.state.state == "AWAITING_REPLY"
        machine.new_chat()
        if was_open:
            self.paused = False
            self._tick(machine)

    def _begin(self) -> StepMachine:
        session = Session.create(
            self.root,
            mode=self.mode,
            backend=NAME,
            task="",
            max_iterations=self.config.auto.max_iterations,
            max_turns=self.config.auto.max_turns,
        )
        patterns = (*SECRET_FILE_PATTERNS, *self.config.redact.extra_secret_files)
        record_baseline(session, GitInfo(self.root, secret_patterns=patterns))
        self.machine = self._make(session)
        return self.machine

    def _tick(self, machine: StepMachine) -> None:
        before, applied = machine.state.state, machine.applied
        self._unsaid = (_turn(machine), _last_seq(machine)) if before == "AWAITING_REPLY" else None
        outcome = machine.tick()
        self.show_prose()
        done = machine.applied
        if done is not None and done is not applied:
            self._writes += len(machine.memory.entries)
            self.add("memory", done.memory)
        self._show(machine, outcome)

    def _show(self, machine: StepMachine, outcome: TickOutcome) -> None:
        if isinstance(outcome, WaitingForReply):
            self.add("notice", outcome.message)
        elif isinstance(outcome, Stopped):
            self.add("error", f"stopped: {outcome.reason}")

    def show_prose(self) -> None:
        """What the model said around its commands, once: before a question or after the tick."""
        machine, unsaid = self.machine, self._unsaid
        if machine is None or unsaid is None:
            return
        reply = _logged_reply(machine, *unsaid)
        if reply is not None:
            self._unsaid = None
            self.add("prose", reply.prose)

    # Sizes

    def settings(self) -> dict[str, Any]:
        return {"limits": {"values": sizes.current(self.config), "other": sizes.other(self.config)}}

    def set_size(self, what: str, value: str) -> None:
        with self._quiet():
            self.config, warning = sizes.save(
                self.config, self.global_dir, self.root, what, sizes.resolve_value(value)
            )
            if warning is not None:
                self.add("warning", warning)
            self._reload()

    # Review

    def review(self) -> dict[str, Any]:
        """What the open chat changed since the last commit (`Review.overview`)."""
        machine = self.machine
        if machine is None:
            return {"session": None, "git": None, "files": [], "others": [], "others_more": 0}
        return review.Review(machine.session, self.root, self.config).overview()

    def review_action(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Undo, bring back or commit; or read one diff."""
        machine = self.machine
        if machine is None:
            raise review.ReviewError("no chat is open", 409)
        action = payload.get("action")
        found = review.Review(machine.session, self.root, self.config)
        if action == "diff":
            return found.diff(str(payload.get("path", "")))
        with self._quiet():
            return review.act(found, payload, machine._redact)

    @contextlib.contextmanager
    def _quiet(self) -> typing.Iterator[None]:
        """`work`, unless a reply is being carried out: that may wait for the user."""
        if self.pending or not self.work.acquire(timeout=5):
            raise UlakError(_WORKING)
        try:
            yield
        finally:
            self.work.release()


def _turn(machine: StepMachine) -> str:
    submission = machine.state.submission
    return submission.turn_id if submission is not None else f"t{machine.state.turn}"


def _last_seq(machine: StepMachine) -> int:
    found = (event.get("seq") for event in machine.session.events())
    return max((seq for seq in found if isinstance(seq, int)), default=0)


def _logged_reply(machine: StepMachine, turn: str, after: int) -> ModelReply | None:
    """The reply to `turn` as logged (redacted) after event `after`, parsed again."""
    for event in machine.session.events():
        if (
            event.get("type") == "reply_received"
            and event.get("turn") == turn
            and event.get("seq", 0) > after
        ):
            text = (machine.session.dir / str(event["reply"])).read_bytes().decode("utf-8")
            return machine.relay.protocol.parse(text)
    return None


def foreign_replies(root: Path, session: Session) -> dict[str, str]:
    """Hashes of the replies other sessions took after this one's open text was made.

    Every session starts at t1, so the reply of another chat could name the
    open turn. Times have whole seconds; within one second a newer session's
    reply counts.
    """
    submission = session.state.submission
    placed = ""
    for event in session.events():
        if (
            event.get("type") in ("part_placed", "turn_prepared")
            and submission is not None
            and event.get("turn") == submission.turn_id
        ):
            placed = str(event.get("ts", ""))
    found: dict[str, str] = {}
    for summary in Session.list_sessions(root):
        if summary.id == session.id:
            continue
        try:
            events = list(Session.load(root, summary.id).events())
        except (UlakError, OSError):
            continue
        for event in events:
            digest, ts = event.get("sha256"), str(event.get("ts", ""))
            if event.get("type") != "reply_received" or not isinstance(digest, str):
                continue
            if ts > placed or (ts == placed and summary.id > session.id):
                found[digest] = f"another chat of this folder (at {event.get('turn')})"
    return found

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
from ulak.core.loop import StepMachine, Stopped, TickOutcome, WaitingForReply, make_machine
from ulak.core.project import refused_folder
from ulak.core.redact import Redactor
from ulak.core.redact.rules import SECRET_FILE_PATTERNS
from ulak.core.relay import NAME
from ulak.core.session import FINISHED_STATES, Session
from ulak.core.types import Mode, ModelReply, UlakError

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
    """Something to show: `prose` of the model, or a `notice`, `warning` or `error` of ulak."""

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

    `load` reads the configuration of a folder; it may ask whether a project
    file is trusted. `needs_folder` is true until a folder was opened.
    """

    def __init__(
        self,
        root: Path,
        config: Config,
        *,
        global_dir: Path | None = None,
        load: Callable[[Path, Callable[[str], bool | None]], Config] | None = None,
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

    def ask_app(self, text: str, letters: tuple[str, ...]) -> str | None:
        """Show a question and wait for its answer; None when the session closes."""
        with self.cond:
            if self.closed:
                return None
            self._prompts += 1
            prompt = self.prompt = Prompt(self._prompts, text, letters)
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
        return make_machine(self.root, session, self.config, self.io)

    # Opening a folder

    def _do_chat_new(self, payload: Mapping[str, Any]) -> None:
        self._open(str(payload.get("root", "")))

    def _do_session(self, payload: Mapping[str, Any]) -> None:
        self._open(str(payload.get("root", "")))
        session = Session.load(self.root, str(payload.get("id", "")))
        if session.state.state in FINISHED_STATES:
            raise UlakError("that chat has ended")
        self.machine = self._make(session)
        self.mode = session.state.mode
        self.paused = True

    def _open(self, folder: str) -> None:
        root = Path(folder).expanduser().absolute().resolve()
        if not folder or not root.is_dir():
            raise UlakError(f"{folder or 'the folder'} is not a folder")
        if refused_folder(root):
            raise UlakError(f"{root} is not a project folder; choose the project's own folder")
        if self._load is not None:
            approval = self.config.commands.approval
            self.config = self._load(root, self.io.confirm)
            with self.cond:
                self._set_approval(approval)
            for warning in self.config.warnings:
                self.add("warning", warning)
        with self.cond:
            self.root = root
            self.needs_folder = False
            self.machine = None
            self.paused = False
            self._changed()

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
        before = machine.state.state
        self._unsaid = (_turn(machine), _last_seq(machine)) if before == "AWAITING_REPLY" else None
        outcome = machine.tick()
        self.show_prose()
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

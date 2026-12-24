"""Shared parts of the gui session (decision 0038): blocks, questions, state, output.

`SessionCore` declares the state of `ulak.web.engine.WebSession` and holds
what every mixin uses: appending transcript blocks, waking the long
polls, asking the page a question, and loading or ending the open
conversation's step machine. `WebIO` is the UserIO that sends the step
machine's questions to the page.
"""

from __future__ import annotations

import dataclasses
import queue
import re
import threading
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ulak.backends.base import Backend
from ulak.cli import i18n
from ulak.cli.commands_session import ClipboardPoller, printable_error
from ulak.cli.commands_setup import NO_ROOT_HINT
from ulak.cli.onboard import UiStore
from ulak.cli.render import Renderer
from ulak.cli.session_terminal import blockless_hint
from ulak.cli.shell import _error_text
from ulak.core.config import Config
from ulak.core.loop import StepMachine, TickOverrides, load_session, make_machine
from ulak.core.session import FINISHED_STATES, Session
from ulak.core.types import Mode, ModelReply, UlakError
from ulak.platform.clipboard import Clipboard, ClipboardError
from ulak.tools import ToolRegistry

if TYPE_CHECKING:
    from ulak.web.engine import WebSession


# The kinds of transcript blocks the page knows how to show.
BLOCK_KINDS = (
    "user",  # the accepted user message (Markdown is not rendered)
    "prose",  # the model's text outside blocks (Markdown)
    "tools",  # tool calls with their results, as plain text lines
    "answer",  # the final answer (Markdown)
    "plan",  # a plan (Markdown)
    "question",  # the model's question (Markdown)
    "decision",  # an approval decision
    "notice",  # a note from ulak
    "warning",
    "error",
    "command",  # a command the user gave and its result
    "summary",  # the summary line after a message
)

# Width of the plain text the renderer writes for tool calls; the page
# wraps longer rows itself.
TOOL_WIDTH = 110
# How long a long poll waits for something new.
POLL_SECONDS = 20.0
# How many blocks are kept; the oldest go first.
MAX_BLOCKS = 5000
NEEDS_FOLDER = "choose a folder for this chat first: New chat asks for one"
# R3 in the gui (G4): the home folder or a drive root without `ulak.toml`
# or `.git` is refused as a chat folder, and ulak init does not run in
# either; `{folder}` is the folder. A folder that got here is allowed
# (`--root`, or it holds `.git`), so the starter-file note only states
# the fact, once per folder in a gui run.
NOT_A_CHAT_FOLDER = "cannot use {folder} for a chat: it has no ulak.toml or .git; " + NO_ROOT_HINT
NO_STARTER_FILES = (
    "ulak init does not run in the home folder or at a drive root; "
    "no starter files were written in {folder}"
)
# Commands that leave the open chat; refused while a request is in flight.
SWITCHES = frozenset({"session", "chat_new", "chat_delete", "new", "rewind"})
# R2: they use the clipboard or change the backend, so not while a
# request is in flight.
LIMIT_COMMANDS = frozenset({"limit_set", "measure", "measure_check"})
IN_FLIGHT = "a request is in progress in this chat: wait for it to finish or press Cancel"
CANCELLED = "stopped after the current step; Continue goes on"


@dataclasses.dataclass(frozen=True)
class Loaded:
    """The configuration and backend `ulak gui` loaded, as `rebuild` returns them."""

    config: Config
    backend: Backend
    clipboard: Clipboard | None = None
    poll_ms: int = 700
    notes: Sequence[str] = ()


@dataclasses.dataclass(frozen=True)
class Block:
    seq: int
    kind: str
    text: str
    meta: Mapping[str, Any] = dataclasses.field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        data: dict[str, Any] = {"seq": self.seq, "kind": self.kind, "text": self.text}
        if self.meta:
            data["meta"] = dict(self.meta)
        return data


@dataclasses.dataclass
class Prompt:
    """A question of the step machine the page has to answer."""

    id: int
    kind: str  # "choice" (one of `letters`) or "text"
    text: str
    letters: tuple[str, ...] = ()
    default: str = "n"
    answer: str | None = None
    answered: bool = False

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "text": self.text,
            "letters": list(self.letters),
            "default": self.default,
        }


@dataclasses.dataclass(frozen=True)
class Relay:
    turn_id: str
    parts: int
    part: int
    again: bool = False
    # Opened from a stored session: the request may not be on the clipboard.
    restored: bool = False


class Closed(Exception):
    """The session was closed while the worker waited."""


class WebIO:
    """The UserIO of the web session (DESIGN.md 6.2): questions go to the page."""

    def __init__(self, session: WebSession) -> None:
        self.web = session
        self.answers: list[str] = []
        self.buffering = False
        self.notes: list[str] = []
        # The ADR 0025 hint was shown in this tick (`RelayMixin._tick` clears it).
        self.hint_shown = False

    def confirm(self, prompt: str) -> bool | None:
        self.show_hint(prompt)
        answer = self.choose(prompt)
        if answer is None:
            return None
        return answer == "y"

    def ask(self, prompt: str) -> str | None:
        pending = self.web.pending_question()
        if pending is not None and prompt == pending:
            return self.answers.pop(0) if self.answers else None
        if _ends_in_choice(prompt):
            return self.choose(prompt)
        self.web.show_prose_early()
        self.flush_notes()
        return self.web.ask_page("text", prompt)

    def notify(self, text: str) -> None:
        if self.buffering:
            self.notes.append(text)
            return
        self.web.add("notice", text)

    def confirm_text(self, prompt: str) -> bool | None:
        answer = self.choose(prompt.rstrip() + " [y/N]")
        if answer is None:
            return None
        return answer == "y"

    def show_hint(self, text: str) -> None:
        """The ADR 0025 hint for a reply without blocks, in the gui's words, once per tick.

        `text` is the step machine's question or message about the reply;
        the subcommands and the shell show the same hint (`blockless_hint`).
        """
        machine = self.web.machine
        if machine is None or self.hint_shown:
            return
        hint = blockless_hint(text, machine.backend.spec.asynchronous, "gui")
        if hint is None:
            return
        self.hint_shown = True
        self.notify(hint)

    def flush_notes(self, drop: Callable[[str], bool] | None = None) -> None:
        notes, self.notes = self.notes, []
        for note in notes:
            if drop is None or not drop(note):
                self.web.add("notice", note)

    def choose(self, prompt: str) -> str | None:
        web = self.web
        renderer = web.renderer()
        letters = tuple(renderer.approval_choices(prompt)) or ("y", "n")
        if not web.show_applied_early():
            web.show_prose_early()
        self.flush_notes()
        answer = web.ask_page("choice", prompt, letters=letters)
        if answer is not None:
            answer = answer.strip().lower()[:1]
            if answer not in letters:
                answer = "n"
        decision = renderer.approval_decision(prompt, answer)
        web.add("decision", "\n".join(decision).strip())
        return answer


def _ends_in_choice(prompt: str) -> bool:
    return re.search(r"\[[A-Za-z](?:/[A-Za-z])+\]\s*$", prompt) is not None


class SessionCore:
    """What every part of `WebSession` shares: its state and the output primitives.

    The attributes are set in `WebSession.__init__`. Everything after
    `cond` is shared with the HTTP threads and guarded by it.
    """

    root: Path
    load_root: Callable[[Path], Loaded] | None
    needs_folder: bool
    config: Config
    backend: Backend
    global_dir: Path | None
    _ui: UiStore
    rebuild: Callable[[], Loaded] | None
    _folders: list[str]
    registry: ToolRegistry
    io: WebIO
    mode: Mode
    machine: StepMachine | None
    clipboard: Clipboard | None
    poll_ms: int
    _watch_wanted: bool
    watch_clipboard: bool
    first_run: bool
    profile: str | None
    read_error: str | None
    poller: ClipboardPoller | None
    cond: threading.Condition
    blocks: list[Block]
    seq: int
    version: int
    epoch: int
    phase: str | None
    relay: Relay | None
    note: str | None
    prompt: Prompt | None
    _prompt_ids: int
    waiting: bool
    busy: bool
    closed: bool
    cancelling: bool
    chats_version: int
    _listing: dict[str, tuple[tuple[int, ...], str, str]]
    _listing_lock: threading.Lock
    last_session: str | None
    commands: queue.Queue[tuple[str, Mapping[str, Any]]]
    _start_seq: int
    _start_turns: int
    _checks: bool | None
    _tick_turn: str | None
    _tick_seq: int
    _prose_shown: str | None
    _shown_reply: ModelReply | None
    _baseline_notes: list[str]
    _no_init_noted: set[Path]
    _worker: threading.Thread | None
    _measure: dict[str, Any] | None
    settings_version: int
    _suggested_for: str | None
    draft: dict[str, Any] | None
    _draft_id: int

    if TYPE_CHECKING:
        # Defined by the mixins; declared here for the type checker only.

        def _skip_connection(self) -> None:  # ConnectionsMixin
            raise NotImplementedError

        def _switch_in_place(self, name: str) -> bool:  # ConnectionsMixin
            raise NotImplementedError

        def _apply(self, loaded: Loaded) -> None:  # ConnectionsMixin
            raise NotImplementedError

        def _model_reply(  # RelayMixin
            self, machine: StepMachine, turn_id: str, *, after: int = 0
        ) -> ModelReply:
            raise NotImplementedError

        def _select(self, session_id: str, *, again: bool = False) -> None:  # HistoryMixin
            raise NotImplementedError

    # Output

    def renderer(self) -> Renderer:
        return Renderer(None, TOOL_WIDTH, unicode=True)

    def add(self, kind: str, text: str, **meta: Any) -> None:
        """Append one transcript block; ulak's own notes in the language in effect."""
        text = text.rstrip()
        if kind in ("notice", "warning", "error"):
            text = i18n.tr(text)
        if not text and kind not in ("user",):
            return
        with self.cond:
            self.seq += 1
            self.blocks.append(Block(self.seq, kind, text, meta))
            if len(self.blocks) > MAX_BLOCKS:
                del self.blocks[: len(self.blocks) - MAX_BLOCKS]
            self._changed()

    def _changed(self) -> None:
        # Called with `cond` held.
        self.version += 1
        self.cond.notify_all()

    def _give_back(self, text: str) -> None:
        """Put `text` back into the page's message box (the `draft` of the state)."""
        with self.cond:
            self._draft_id += 1
            self.draft = {"id": self._draft_id, "text": text}
            self._changed()

    def touch(self) -> None:
        with self.cond:
            self._changed()

    def ask_page(self, kind: str, text: str, *, letters: Sequence[str] = ()) -> str | None:
        """Show a question on the page and wait for its answer (None: closed).

        After Cancel, a later question of the same step (the second command
        of one reply) gets the default answer at once, as the open one did.
        """
        with self.cond:
            if self.closed:
                return None
            if self.cancelling:
                return Prompt(0, kind, text).default if kind == "choice" else None
            self._prompt_ids += 1
            prompt = Prompt(self._prompt_ids, kind, text, tuple(letters))
            self.prompt = prompt
            self._changed()
            while not prompt.answered and not self.closed:
                self.cond.wait(0.5)
            self.prompt = None
            self._changed()
            return prompt.answer if prompt.answered else None

    def pending_question(self) -> str | None:
        machine = self.machine
        if machine is None:
            return None
        return machine.state.pending_question

    def _read_failed(self, error: ClipboardError) -> None:
        self.read_error = "cannot read the clipboard; trying again: " + printable_error(
            str(error), self.config
        )
        self.touch()

    # The open conversation

    def _active(self) -> StepMachine | None:
        machine = self.machine
        if machine is None or machine.state.state in FINISHED_STATES:
            return None
        return machine

    def _make_machine(self, session: Session) -> StepMachine:
        return make_machine(
            self.root,
            session,
            self.config,
            self.backend,
            self.io,
            TickOverrides(),
            global_dir=self.global_dir,
        )

    def _reload(self) -> None:
        machine = self.machine
        if machine is None:
            return
        try:
            session = load_session(self.root, machine.session.id, self.registry)
            self.machine = self._make_machine(session)
        except (UlakError, OSError) as error:
            self.add("error", printable_error(_error_text(error), self.config))
            self.machine = None

    def _end(self, reason: str) -> None:
        machine = self._active()
        if machine is not None:
            try:
                machine.end_conversation(reason)
            except (UlakError, OSError) as error:
                self.add("error", printable_error(_error_text(error), self.config))
        self.machine = None
        self.relay = None
        self._chats_changed()

    def _chats_changed(self) -> None:
        with self.cond:
            self.chats_version += 1
            self._changed()

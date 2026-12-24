"""The interactive shell: `ulak` with no subcommand (tasks U1 and U2, DESIGN.md 20, ADR 0027, 0030).

The user types a question or a task in the composer. The shell keeps one
conversation session (ADR 0029) for as long as the user goes on: the first
message creates it, every later one is added with
`StepMachine.add_user_message`, so the model keeps its context in the same
chat until `/new`. A request is placed on the clipboard by the step
machine as for `ulak go`; the shell then watches the clipboard with the
rules of `ulak watch` (DESIGN.md 6.3, 8.2): text without any `@@` line,
ulak's own request and a copy of it are ignored without a word and never
stored. Everything else goes through the step machine.

The screen (ADR 0030): `ulak.cli.screen.Screen` is the only writer to the
terminal. What happened goes into the permanent transcript once
(`Screen.print_block`): the accepted user message, the model's prose, a
tool call per action with its result, approval decisions, the final
answer, a plan or the model's question, real errors, and a completion
summary when it says something. What is going on now lives in the
ephemeral activity region above the composer (`Screen.set_activity`) and
never reaches the scrollback: `Preparing request`, the part counter of a
relay request, `Waiting for clipboard reply`, `Processing copied reply`,
`Paused`, results not sent yet. The live footer under the composer says
`Work mode: X · Approval: Y`, or `Current: edit · Next: auto · Approval:
ask` while a turn of another mode is open.

The UI state (spec 13, `Shell.ui_state`) is derived from the machine's
state and the phase the shell is in, never stored: ready, preparing,
sending, processing, relay_part, relay_final, paused, results_pending,
awaiting_user and awaiting_approval. The part counter comes from
`Prepared.parts` and `Prepared.part` (and the re-placed `Submission` of
`/copy`) only; the second part of t1 is `Part 2/2` of request t1, never a
next request, and `/copy` places the current part again without moving.

Questions come from the step machine through `ShellIO`: a confirmation is
an approval panel in the activity region, drawn after the prose of the
reply it is about, answered with one key; keys typed before it appeared
are dropped, never taken as its answer. The decision is one permanent
line. Nothing is approved for the user unless `[commands] approval =
"auto"` or `--auto-approve` is in effect.

Waiting: the poll interval is also the timeout of `read_key`, so Esc (or
Ctrl+C) pauses at once and returns to the composer; the turn stays in
AWAITING_REPLY on disk. `/copy` places the current part again and
watches again, as does an empty line.

The inspection commands (`/status`, `/log`, `/cost`, `/diff`, `/undo`,
`/init`) run the subcommand in process with `--no-input` and show its
output; after one that can change the session the machine is rebuilt from
disk, as a new `ulak go` process would build it. `/mode`, `/approval`,
`/theme`, `/undo` and `/rewind` without an argument open a selector
(`ulak.cli.selector`; `/theme` the picker of `ulak.cli.onboard`).
`/rewind` (G5) asks in the approval panel, calls `StepMachine.rewind`
and puts the message back into the composer; the history replay of
`/session` hides the rewound events (`rewound_seqs`).

First run: the language and theme pickers and the safety note of
`ulak.cli.onboard`, once; the language, the theme and the "note seen"
mark are kept in the `ui` object of the global `state.json` (ADR 0030,
ADR 0042). They grant nothing. `/language` changes the language.

The clipboard backend is reached by duck typing (`transport.clipboard`,
`transport.place_again`, `backend.consumed`, `backend.options`), because
nothing outside ulak/backends may import a backend package (DESIGN.md 4).
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import io
import os
import re
import signal
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any, Protocol

from ulak import __version__
from ulak.backends import load
from ulak.backends.base import Backend, RawReply
from ulak.cli import connect, i18n, limits, onboard, selector, slash
from ulak.cli.commands_session import (
    AUTO_APPROVAL_WARNING,
    EXIT_ERROR,
    EXIT_OK,
    ClipboardPoller,
    _check_readable,
    _poll_ms,
    approval_values,
    chat_damaged,
    commands_named,
    commands_ran,
    foreign_replies,
    left_out_line,
    net_change_report,
    own_message,
    printable_error,
    reading_snapshot,
    record_placed,
    reply_candidate,
    reply_hints,
    start_baseline,
    unmarked_reply,
    unmarked_reply_question,
    watch_poll_ms,
)
from ulak.cli.lineedit import LineEditor
from ulak.cli.render import Renderer
from ulak.cli.screen import Screen
from ulak.cli.session_terminal import blockless_hint
from ulak.cli.session_watch import NOTHING_TO_PASTE, reply_left_on_clipboard
from ulak.cli.term import Key, install_close_handler, open_terminal
from ulak.cli.theme import Palette, depth_for_terminal
from ulak.core import config as config_module
from ulak.core.config import ApprovalMode, Config
from ulak.core.context.builder import is_check_result
from ulak.core.images import ImageError, looks_like_image_path
from ulak.core.images import describe as describe_image
from ulak.core.images import from_bytes as image_from_bytes
from ulak.core.images import load as load_image
from ulak.core.images import sniff as image_sniff
from ulak.core.loop import (
    PLAN_FILE,
    REFUSALS_TO_STOP,
    REPEATED_REFUSAL,
    Applied,
    BackendFailed,
    Finished,
    NeedsUser,
    Prepared,
    StepMachine,
    Stopped,
    TickOutcome,
    TickOverrides,
    WaitingForReply,
    load_session,
    make_machine,
    rewound_seqs,
    turn_limits,
)
from ulak.core.profiles import CLIPBOARD, ProfileError, ProfileStore
from ulak.core.session import FINISHED_STATES, Session
from ulak.core.types import AskUser, ImageAttachment, Mode, ModelReply, PlanText, UlakError
from ulak.platform.clipboard import Clipboard, ClipboardError
from ulak.platform.clipimage import ImageClipboard, system_image_clipboard
from ulak.tools import ToolRegistry

# Decision 0031 (R1): the ways on after the same block was refused
# REFUSALS_TO_STOP times in a row.
# The conversation is IDLE; the results of the last reply go with the next
# message.
REPEATED_REFUSAL_SHELL = (
    f"the model sent a block that was refused for the same reason in {REFUSALS_TO_STOP} "
    "replies in a row, so ulak stopped instead of asking again. Look at that block in the chat: if it shows "
    "the same gap, the chat changed the text. Then type /new-chat to go on in a new chat, "
    "ask the model to resend the block inside a four-backtick fence, narrow the change to "
    "fewer lines or one file, or make the change by hand"
)
# The same without the chat steps: a synchronous backend, or a block the
# chat did not damage (a matcher refusal, say).
REPEATED_REFUSAL_SHELL_PLAIN = (
    f"the model sent a block that was refused for the same reason in {REFUSALS_TO_STOP} "
    "replies in a row, so ulak stopped instead of asking again. Ask for a narrower change, fewer lines or one "
    "file, or make the change by hand"
)

__all__ = ["UI_STATES", "Shell", "ShellIO", "ShellTerminal", "load_backend", "run_shell"]

MODES: tuple[Mode, ...] = ("ask", "plan", "edit", "auto")

UI_STATES = (
    "ready",
    "preparing",
    "sending",
    "processing",
    "relay_part",
    "relay_final",
    "paused",
    "results_pending",
    "awaiting_user",
    "awaiting_approval",
)
"""The presentation states of spec 13 the shell derives (`Shell.ui_state`)."""

# A single word after a slash that `slash.parse` does not know: a mistyped
# command. A pasted path (`/usr/bin/python is broken`) is a message.
_UNKNOWN_COMMAND = re.compile(r"/[A-Za-z][A-Za-z0-9_-]*")

# Rejections the shell does not report: a duplicate of a consumed reply
# (the user may copy the same answer twice) and a copy of a request.
_SILENT_REJECTIONS = frozenset({"duplicate", "request_copy"})

# What the step machine's messages tell a subcommand user to run, and what
# the shell user does instead. The clipboard poller sees no change when the
# same text is copied twice in a row (only its hash is kept), so a rejected
# text is offered again only after other text was copied in between.
_SHELL_WORDS = (
    ("run `ulak next` to place its request again", "type /copy to place its request again"),
    ("run `ulak next` to re-place the final part", "type /copy to place the final part again"),
    (
        "run `ulak go` in a terminal and answer y",
        "copy some other text, then copy it again and answer y",
    ),
)

# States in which a turn of the conversation is open: the mode it runs in
# stays until the next user message.
_OPEN_TURN = frozenset({"NEW", "AWAITING_REPLY", "APPLIED", "NEEDS_USER"})
# What `Shell._setup` replaces; put back when a /backend switch fails.
_SETUP_STATE = (
    "clipboard",
    "poller",
    "poll_ms",
    "_setup_notes",
    "global_dir",
    "store",
    "config",
    "mode",
    "registry",
    "_backend",
)

# The net diff line of a session that changed nothing (ulak.core.baseline).
_NO_NET_CHANGES = "net changes of this session: none"


# The terminal


class ShellKey(Protocol):
    """What the shell needs from `ulak.cli.term.Key`."""

    @property
    def name(self) -> str: ...

    @property
    def char(self) -> str: ...


class ShellTerminal(Protocol):
    """What the shell needs from `ulak.cli.term.Terminal` (tests pass a FakeTerminal)."""

    @property
    def interactive(self) -> bool: ...

    @property
    def color(self) -> bool: ...

    def width(self) -> int: ...

    def height(self) -> int: ...

    def write(self, text: str) -> None: ...

    def flush(self) -> None: ...

    @property
    def animates(self) -> bool:
        """Whether a poll interval may be split into short key reads (ADR 0032)."""
        ...

    def can_encode(self, text: str) -> bool: ...

    def stdout_is_terminal(self) -> bool: ...

    def read_key(self, timeout: float | None) -> ShellKey | None: ...

    def raw(self) -> AbstractContextManager[object]: ...

    def read_line(self, prompt: str) -> str | None: ...


def load_backend(name: str, config: Config) -> Backend:
    """The backend `name` (`ulak.backends.load`); tests replace it."""
    return load(name, config)


def run_shell(
    root: Path,
    args: argparse.Namespace,
    io_factory: Callable[[], ShellTerminal] | None = None,
) -> int:
    """Run the shell in `root` until the user leaves; returns the exit code.

    `io_factory` builds the terminal (default `ulak.cli.term.open_terminal`).
    Whatever opening the terminal changed is restored on the way out.
    """
    term: ShellTerminal = io_factory() if io_factory is not None else open_terminal()
    try:
        shell = Shell(root, args, term)
        restore = shell.install_exit_handlers()
        try:
            return shell.run()
        finally:
            restore()
    finally:
        close = getattr(term, "close", None)
        if callable(close):
            close()


@dataclasses.dataclass(frozen=True)
class _Relay:
    """The request on the clipboard: its turn and the part placed last (1 based)."""

    turn_id: str
    parts: int
    part: int
    again: bool = False
    placed_at: float = dataclasses.field(default_factory=time.monotonic, compare=False)


# The user


class ShellIO:
    """The UserIO of the shell (DESIGN.md 6.2, 20.5, spec 16).

    `confirm` and the prompts of the step machine that end in a choice
    (`[y/N/a]`, `[y/n/a/q]`) are shown as an approval panel and answered
    with one key; Enter, Esc and Ctrl+C give the default (no), and the end
    of input gives None (nobody can be asked). Only a question with a
    capital Y (`[Y/n]`, the send question of OPEN_QUESTIONS 14) takes
    Enter as yes. The model's own question
    (the session's pending question) takes the first of `answers`, the
    user's next message; with none it returns None, so the machine waits
    in NEEDS_USER and the shell returns to the composer.

    While `buffering` is on (inside a tick), notifications are kept and
    shown after the reply they belong to, or before the next question.
    """

    def __init__(self, shell: Shell) -> None:
        self.shell = shell
        self.answers: list[str] = []
        self.buffering = False
        self.notes: list[str] = []
        # The ADR 0025 hint was shown in this tick (`Shell._tick` clears it).
        self.hint_shown = False

    # UserIO

    def confirm(self, prompt: str) -> bool | None:
        self.show_hint(prompt)
        answer = self.choose(prompt)
        if answer is None:
            return None
        return answer == "y"

    def ask(self, prompt: str) -> str | None:
        pending = self.shell.pending_question()
        if pending is not None and prompt == pending:
            return self.answers.pop(0) if self.answers else None
        if re.search(r"\[[A-Za-z](?:/[A-Za-z])+\]\s*$", prompt) is not None:
            return self.choose(prompt)
        shell = self.shell
        shell.show_prose_early()
        self.flush_notes()
        shell.bell()
        question = shell.renderer().confirm_question(prompt)
        try:
            with shell.screen.suspended():
                return shell.term.read_line(question)
        except KeyboardInterrupt:
            shell.term.write("\n")
            return None

    def notify(self, text: str) -> None:
        if self.buffering:
            self.notes.append(text)
            return
        self.shell.notice(text)

    def confirm_text(self, prompt: str) -> bool | None:
        """A question whose lines ulak wrote (the approval of the project file, D 14.1)."""
        answer = self.choose(prompt.rstrip() + " [y/N]")
        if answer is None:
            return None
        return answer == "y"

    def show_hint(self, text: str) -> None:
        """The ADR 0025 hint for a reply without blocks, in the shell's words, once per tick.

        `text` is the step machine's question or message about the reply;
        the subcommands show the same hint (`blockless_hint`).
        """
        machine = self.shell.machine
        if machine is None or self.hint_shown:
            return
        hint = blockless_hint(text, machine.backend.spec.asynchronous, "shell")
        if hint is None:
            return
        self.hint_shown = True
        self.notify(hint)

    # Notes

    def flush_notes(self, drop: Callable[[str], bool] | None = None) -> None:
        notes, self.notes = self.notes, []
        renderer = self.shell.renderer()
        lines: list[str] = []
        for note in notes:
            if drop is None or not drop(note):
                lines += renderer.notice(note)
        self.shell.out(lines)

    # One key

    def choose(self, prompt: str) -> str | None:
        """The letter the user chose for `prompt`, its default, or None (no input)."""
        shell = self.shell
        renderer = shell.renderer()
        letters = list(renderer.approval_choices(prompt))
        default = "n"
        enter = renderer.approval_enter(prompt)
        if not shell.show_applied_early():
            shell.show_prose_early()
        self.flush_notes()
        shell.bell()
        term = shell.term
        answer: str | None
        if not term.interactive:
            try:
                line = term.read_line(renderer.confirm_question(prompt))
            except KeyboardInterrupt:
                # As Ctrl+C at a raw-mode question: the default.
                term.write("\n")
                line = default
            if line is None:
                answer = None
            else:
                word = line.strip().lower()[:1]
                if not word:
                    answer = enter
                else:
                    answer = word if word in letters else default
        else:
            answer = shell.approval_panel(prompt, letters, default, enter=enter)
        shell.out(renderer.approval_decision(prompt, answer))
        shell.refresh()
        return answer


# Backends that take no images (ADR 0034): the Chat API has no image input.
NO_IMAGE_BACKENDS = frozenset({"m365copilot"})

# OPEN_QUESTIONS 14 (decided 2026-10-26): a backend whose spec allows
# `turns_per_invocation` requests per user action (m365copilot: one Chat
# API call per user command) asks before each later request of the same
# typed message, in the shell and in `ulak gui`. Enter (the capital Y)
# sends; n, Esc or Ctrl+C leave the request prepared on disk.
SEND_QUESTION_ONE = (
    "{turn} is prepared; the {backend} backend sends one request per message; send it now? [Y/n]"
)
SEND_QUESTION_MANY = (
    "{turn} is prepared; the {backend} backend sends at most {count} requests per message; "
    "send it now? [Y/n]"
)
NOT_SENT_SHELL = "{turn} was not sent and stays prepared; press Enter on an empty line to send it"
NOT_SENT_GUI = "{turn} was not sent and stays prepared; Continue sends it"
NOT_SENT_FIRST = "not sent: request {turn} is open and is sent first; Up brings your text back"
# The gui has no Up recall: the text goes back to the message box.
NOT_SENT_FIRST_GUI = (
    "not sent: request {turn} is open and is sent first; your text is back in the box"
)


def send_limit(machine: StepMachine) -> int | None:
    """Requests one user action may send without a question; None for no limit.

    The backend's `spec.turns_per_invocation` (m365copilot: 1 unless
    `allow_auto_mode` is true). A relay backend is not limited here: the
    user carries every request to the chat by hand.
    """
    spec = machine.backend.spec
    if spec.asynchronous:
        return None
    return spec.turns_per_invocation


def send_question(machine: StepMachine) -> str:
    """The question before a request past `send_limit`, in the language in effect."""
    spec = machine.backend.spec
    count = spec.turns_per_invocation or 1
    turn = _turn(machine)
    if count == 1:
        return i18n.tr(SEND_QUESTION_ONE, turn=turn, backend=spec.name)
    return i18n.tr(SEND_QUESTION_MANY, turn=turn, backend=spec.name, count=count)


def _without_image_line(text: str) -> str:
    """The message without the line the machine added about its images."""
    head, sep, tail = text.rpartition("\n\n")
    if sep and tail.startswith(("[Attached image", "[The user pastes")):
        return head
    return text


# Verbs whose result a reopened session shows as text (the answer, the
# plan, the question), not as a result line.
_SHOWN_AS_TEXT = frozenset({"DONE", "PLAN", "ASK"})


def _history_line(verb: object, event: Mapping[str, Any]) -> str:
    """One stored result in a reopened session: verb, status and the summary when given."""
    parts = [str(verb), str(event.get("status", ""))]
    for key in ("summary", "detail"):
        text = " ".join(str(event.get(key) or "").split())
        if text:
            parts.append(text)
            break
    return ": ".join(part for part in parts if part)


# Below this terminal height the identity shows the small mascot.
IDENTITY_TALL_ROWS = 20
# Below this many rows for the bottom region the relay is the plain rows,
# not the five-row card.
RELAY_CARD_ROWS = 16
# About how long one frame of the relay card lasts while watching: a
# poll interval is split into key reads of about this length (ADR 0032).
FRAME_SECONDS = 0.15


# The shell


class Shell:
    """The shell loop of DESIGN.md 20.3; see the module docstring.

    `config` and `backend_factory` are for tests: a configuration built
    in memory (the global directory is then not used for templates) and a
    backend that does not touch the system clipboard. `global_dir` is the
    global configuration directory whose `state.json` keeps the theme and
    the first-run mark; with a `config` given and no `global_dir` there is
    no first run and the theme is not saved.
    """

    def __init__(
        self,
        root: Path,
        args: argparse.Namespace,
        term: ShellTerminal,
        *,
        config: Config | None = None,
        backend_factory: Callable[[str, Config], Backend] | None = None,
        global_dir: Path | None = None,
    ) -> None:
        self.root = Path(root)
        self.args = args
        self.term = term
        self.io = ShellIO(self)
        self.history: list[str] = []
        self.machine: StepMachine | None = None
        self.verbose = bool(getattr(args, "verbose", False))
        self._given_config = config
        self._backend_factory = backend_factory
        self.global_dir: Path | None = global_dir
        self.config: Config | None = config
        self._backend: Backend | None = None
        self.registry: ToolRegistry | None = None
        self.mode: Mode = "edit"
        self.poll_ms = 700
        self.clipboard: Clipboard | None = None
        self.poller: ClipboardPoller | None = None
        self._recommended = False
        # The look (ADR 0030): theme, colour depth, palette and the screen.
        self.theme = onboard.DEFAULT_THEME
        self.depth = depth_for_terminal(bool(getattr(term, "color", False)), os.environ)
        self.palette = Palette(self.theme, self.depth)
        self.screen = Screen(term, self.palette)
        self.store = onboard.UiStore.in_global_dir(global_dir)
        # The UI state (spec 13): the phase of a tick, the relay request,
        # whether the clipboard is being watched or the watch was paused.
        self._phase: str | None = None
        self._relay: _Relay | None = None
        self._watching = False
        self._in_turn = False
        self._frame = 0
        self._note: str | None = None
        self._read_error: str | None = None
        self._sending: str | None = None
        # Per user message, for the summary line.
        self._start_seq = 0
        self._start_turns = 0
        self._checks: bool | None = None
        # Within one tick: the turn whose reply is being applied, the last
        # event before the tick, and the turn whose prose was shown already
        # (before a question the machine asked while applying it).
        self._tick_turn: str | None = None
        self._tick_seq = 0
        self._prose_shown: str | None = None
        self._shown_reply: ModelReply | None = None
        # The session of the open conversation, kept after it ended for /undo.
        self._last_session: str | None = None
        # Configuration warnings and backend notes, shown under the identity.
        self._setup_notes: list[str] = []
        # Images for the next message (ADR 0034), and why the last one was not
        # attached; the image clipboard is made when first used.
        self._attachments: list[ImageAttachment] = []
        self._image_note: str | None = None
        self._images_clip: ImageClipboard | None = None
        # The images of the open relay request already put on the clipboard.
        self._images_placed = 0
        self._images_turn: str | None = None
        # The baseline line of a new conversation (decision 0028), shown
        # after the first message the machine accepted.
        self._baseline_notes: list[str] = []
        # The message `/rewind` gave back, for the next composer (G5).
        self._draft = ""

    # Output

    def renderer(self) -> Renderer:
        # One column less than the terminal (Screen.columns): a line that
        # fills the last column is followed by an empty row on the Windows
        # console, which wraps at once there.
        return Renderer(self.palette, self.screen.columns(), unicode=self.screen.unicode)

    def out(self, lines: Sequence[str]) -> None:
        """Append permanent transcript lines.

        A row the screen has to wrap (the terminal got narrower after the
        lines were laid out) goes on indented: nothing reaches column 0
        by wrapping, where ulak's own tool calls and records start.
        """
        if lines:
            self.screen.print_block(list(lines), indent="  ")

    def notice(self, text: str) -> None:
        self.out(self.renderer().notice(text))

    def warning(self, text: str) -> None:
        self.out(self.renderer().warning(text))

    def error(self, text: str) -> None:
        self.out(self.renderer().error(text))

    # The live parts: activity region, composer, footer

    @property
    def ui_state(self) -> str:
        """The presentation state of spec 13, derived from the machine and the phase."""
        if self._phase is not None:
            return self._phase
        machine = self._active()
        if machine is None:
            return "ready"
        state = machine.state.state
        if state == "AWAITING_REPLY":
            if self._in_turn and not self._relayed():
                return "sending"
            if not (self._watching or self._in_turn):
                return "paused"
            _turn_id, part, parts, _again = self._relay_facts()
            return "relay_part" if part < parts else "relay_final"
        if state == "APPLIED":
            return "results_pending"
        if state == "NEEDS_USER":
            return "awaiting_user"
        return "ready"

    def _relay_facts(self) -> tuple[str, int, int, bool]:
        """(turn, part, parts, again) of the open request for the activity region."""
        relay = self._relay
        machine = self._active()
        if machine is not None and machine.state.state == "AWAITING_REPLY":
            submission = machine.state.submission
            if submission is not None and (relay is None or relay.turn_id != submission.turn_id):
                parts = max(len(submission.parts), 1)
                part = min(max(submission.part_index, 1), parts)
                return submission.turn_id, part, parts, False
        if relay is not None:
            return relay.turn_id, relay.part, relay.parts, relay.again
        turn = _turn(machine) if machine is not None else ""
        return turn, 1, 1, False

    def activity_lines(self) -> tuple[list[str], str]:
        """The activity region for the current state, and its key without the spinner frame."""
        state = self.ui_state
        renderer = self.renderer()
        turn, part, parts, again = self._relay_facts()
        # The relay card (ADR 0032) when the window keeps room for the
        # conversation above it; the plain rows otherwise.
        card = self.term.interactive and self.screen.rows() >= RELAY_CARD_ROWS
        lines: list[str] = []
        if state in ("relay_part", "relay_final"):
            # The real time since this part went onto the clipboard; nothing
            # is said about what the browser or the model does meanwhile.
            relay = self._relay
            elapsed = time.monotonic() - relay.placed_at if relay is not None else None
            images = len(self._relay_images()) if state == "relay_final" else 0
            lines = renderer.activity(
                state,
                turn_id=turn,
                part=part,
                parts=parts,
                frame=self._frame,
                again=again,
                elapsed=elapsed,
                card=card,
                images=images,
                images_placed=min(self._images_placed, images),
            )
        elif state == "paused":
            lines = renderer.activity(
                "paused",
                turn_id=turn,
                part=part,
                parts=parts,
                card=card,
                clipboard=self._relayed(),
            )
        elif state == "results_pending":
            lines = renderer.activity("results_pending", turn_id=turn)
        elif state == "sending":
            backend = self._backend.spec.name if self._backend is not None else ""
            lines = renderer.activity(
                "sending", turn_id=self._sending or turn, backend=backend, frame=self._frame
            )
        elif state in ("preparing", "processing"):
            lines = renderer.activity(
                state, turn_id=turn, frame=self._frame, clipboard=self._relayed()
            )
        if self._read_error is not None and state in ("relay_part", "relay_final"):
            lines = [*lines, *renderer.activity("error", text=self._read_error)]
        if self._note is not None and lines:
            lines = [*lines, *renderer.notice(self._note)]
        if state in ("ready", "awaiting_user"):
            lines = [*lines, *self._attachment_lines()]
        attached = ",".join(image.name for image in self._attachments)
        key = (
            f"{state}|{turn}|{part}/{parts}|{again}|{self._note}|{self._read_error}"
            f"|{attached}|{self._image_note}|{self._images_placed}"
        )
        return lines, key

    def footer_text(self) -> str:
        """The live footer: work mode (Current and Next while a turn is open) and approval."""
        machine = self._active()
        approval = machine.approval if machine is not None else self.cfg_approval()
        current: str = self.mode
        next_mode: str | None = None
        open_turn = machine is not None and machine.state.state in _OPEN_TURN
        if open_turn and machine is not None and machine.state.mode != self.mode:
            current = machine.state.mode
            next_mode = self.mode
        hints: tuple[str, ...] = ()
        if self.term.interactive:
            state = self.ui_state
            if state in ("relay_part", "relay_final"):
                hints = ("Esc pause",)
            elif state in ("ready", "paused", "awaiting_user", "results_pending"):
                hints = ("/ commands",)
        return self.renderer().footer(current, approval, next_mode=next_mode, hints=hints)

    def cfg_approval(self) -> str:
        config = self.config
        return config.commands.approval if config is not None else "ask"

    def refresh(self) -> None:
        """Draw the activity region and the footer for the current state."""
        lines, key = self.activity_lines()
        self.screen.set_activity(lines or None, key=key)
        self.screen.set_footer(self.footer_text())

    def _placeholder(self, text: str) -> None:
        """A composer that takes no input now: the prompt mark and `text`, no cursor."""
        prompt = "❯" if self.screen.unicode else ">"
        line = self.palette.paint(prompt, "text_secondary", bold=True)
        if text:
            line += " " + self.palette.paint(text, "text_secondary")
        self.refresh()
        self.screen.draw_bottom([line], None, None, [])

    def _relayed(self) -> bool:
        backend = self._backend
        return backend is not None and backend.spec.asynchronous and self.poller is not None

    # Accessors

    @property
    def backend(self) -> Backend:
        assert self._backend is not None, "the shell is not set up"
        return self._backend

    @property
    def cfg(self) -> Config:
        assert self.config is not None, "the shell is not set up"
        return self.config

    def pending_question(self) -> str | None:
        machine = self.machine
        return machine.state.pending_question if machine is not None else None

    def _active(self) -> StepMachine | None:
        """The machine of the open conversation, or None."""
        machine = self.machine
        if machine is None or machine.state.state in FINISHED_STATES:
            return None
        return machine

    # Leaving

    def end_quietly(self, reason: str) -> None:
        """End the open conversation without writing to the terminal (it may be gone)."""
        machine = self._active()
        self.machine = None
        if machine is not None:
            with contextlib.suppress(Exception):
                machine.end_conversation(reason)

    def install_exit_handlers(self) -> Callable[[], None]:
        """End the conversation when the terminal goes away; returns the restorer.

        A closed terminal sends SIGHUP on POSIX, `kill` sends SIGTERM, and
        Ctrl+Break sends SIGBREAK on Windows: each ends the conversation
        (Session.finish deletes the redaction map) and leaves with
        128 + the signal number. Closing the Windows console window is
        caught with a console control handler (term.install_close_handler).
        """
        previous: dict[int, Any] = {}
        for name in ("SIGHUP", "SIGTERM", "SIGBREAK"):
            number = getattr(signal, name, None)
            if not isinstance(number, int):
                continue
            try:
                previous[number] = signal.signal(number, self._hang_up)
            except (ValueError, OSError):
                pass  # not the main thread
        remove_console = install_close_handler(
            lambda: self.end_quietly("the console window was closed")
        )

        def restore() -> None:
            remove_console()
            for number, handler in previous.items():
                with contextlib.suppress(ValueError, OSError, TypeError):
                    signal.signal(number, handler)

        return restore

    def _hang_up(self, signum: int, frame: object) -> None:
        self.end_quietly("the terminal was closed")
        raise SystemExit(128 + signum)

    # Start

    def run(self) -> int:
        """Run the shell; the open conversation ends however this returns or raises.

        The screen is closed on every path: the live region is erased and
        the cursor shown again, so the terminal is usable afterwards.
        """
        try:
            self.screen.set_alternate(getattr(self.args, "screen", "normal") == "alternate")
            return self._run()
        except BaseException as error:
            self.end_quietly(f"the shell stopped: {type(error).__name__}")
            raise
        finally:
            self._phase = None
            self._watching = False
            self._in_turn = False
            with contextlib.suppress(Exception):
                self.screen.close()

    def _run(self) -> int:
        try:
            self._setup()
        except UlakError as error:
            self.error(printable_error(str(error), self.config))
            return EXIT_ERROR
        if not self._onboard():
            return EXIT_OK
        self._start_screen()
        while True:
            try:
                text = self._read_line()
            except KeyboardInterrupt:
                text = None
            if text is None:
                self._end("the shell was closed")
                return EXIT_OK
            try:
                if not self._handle(text):
                    return EXIT_OK
            except KeyboardInterrupt:
                self._phase = None
                self._watching = False
                self.notice("interrupted; the session state on disk is kept")
                self._reload()
            except (UlakError, OSError) as error:
                self._phase = None
                self._watching = False
                self.io.flush_notes()
                self.error(printable_error(_error_text(error), self.config))
                self._reload()

    def _setup(self) -> None:
        # Called again when /backend changes the connection: nothing of the
        # previous backend's clipboard watch stays.
        self.clipboard = None
        self.poller = None
        self._setup_notes = []
        if self._given_config is None:
            self.global_dir = config_module.global_config_dir(os.environ, sys.platform)
            self.store = onboard.UiStore.in_global_dir(self.global_dir)
            values: dict[str, Any] = {}
            clipboard_file = getattr(self.args, "clipboard_file", None)
            if clipboard_file:
                values["backends.clipboard.file"] = clipboard_file
            backend_name = getattr(self.args, "backend", None)
            if backend_name:
                values["core.backend"] = backend_name
            values.update(approval_values(self.args))
            # The stored theme and language are used from the start (also for
            # the trust panel).
            self._apply_prefs()
            loaded = config_module.load_config(
                self.root,
                global_dir=self.global_dir,
                env=os.environ,
                cli=values,
                confirm=self.io.confirm_text,
            )
            self._setup_notes = [f"warning: {warning}" for warning in loaded.warnings]
            self.config = loaded
        elif self.global_dir is not None:
            self._apply_prefs()
            self.config = config_module.with_profile(self._given_config, self.global_dir)
        config = self.cfg
        self.mode = config.core.default_mode
        self.registry = ToolRegistry.discover(config.core.plugins)
        factory = self._backend_factory or load_backend
        backend = factory(config.core.backend, config)
        spec = backend.spec
        if spec.experimental and spec.banner:
            self._setup_notes.append(spec.banner)
        self._backend = backend
        if not spec.asynchronous:
            return
        clipboard = getattr(backend.transport, "clipboard", None)
        if clipboard is None:
            return
        _check_readable(clipboard)
        explicit = config.origins.get(f"backends.{spec.name}.poll_ms", "default")
        self.poll_ms, note = watch_poll_ms(
            clipboard, _poll_ms(backend), explicit=explicit != "default"
        )
        if note is not None:
            self._setup_notes.append(note)
        self.clipboard = clipboard

        def read_failed(error: ClipboardError) -> None:
            # Shown in the activity region while it lasts, never in the
            # transcript: a held clipboard must not fill the history (T13).
            self._read_error = "cannot read the clipboard; trying again: " + printable_error(
                str(error), self.config
            )

        self.poller = ClipboardPoller(clipboard, read_failed)

    def _onboard(self) -> bool:
        """The first run (theme and safety note); False when the user left there."""
        if self.global_dir is None:
            return True
        with self.term.raw():
            result = onboard.run_onboarding(
                self._onboard_ui(),
                self.store,
                identity=lambda palette, width, tall: onboard.identity_lines(
                    palette,
                    version=__version__,
                    backend=self._backend_label(),
                    project=self.root.name,
                    location=str(self.root),
                    width=width,
                    unicode=self.screen.unicode,
                    tall=tall,
                ),
            )
        self._apply_theme(result.theme)
        if not result.proceed:
            return False
        return self._ask_connection()

    def _ask_connection(self) -> bool:
        """The first-run question of ADR 0033: how to reach the model; False to leave.

        Asked until a choice is stored (Esc keeps the clipboard relay for
        this session). An API choice is set up and the backend loaded.
        """
        profiles = ProfileStore(self.global_dir)
        if self.global_dir is None or profiles.exists():
            return True
        if self.global_dir.exists() and not self.global_dir.is_dir():
            # Nothing could be stored there: the configured backend stays.
            return True
        ui = self._onboard_ui()
        try:
            with self.term.raw():
                choice = connect.first_run(ui, profiles, models=self._list_models)
        except ProfileError as error:
            self.error(str(error))
            return True
        if choice == connect.CANCEL:
            return False
        if isinstance(choice, connect.Choice) and choice.name != CLIPBOARD:
            self._reload_backend(choice, profiles, previous=None)
        return True

    def _onboard_ui(self, *, composer: bool = False) -> onboard.OnboardUI:
        """How onboarding and `/theme` reach the screen.

        The overlay may use the rows the bottom region leaves: the footer,
        and with a `composer` its row and two separators.
        """
        term = self.term
        reserved = 4 if composer else 1

        def read_key() -> Key | None:
            if term.interactive:
                # The caller holds raw mode (`_onboard`, `_cmd_theme`).
                found = term.read_key(None)
                if found is None or isinstance(found, Key):
                    return found
                return Key(found.name, found.char)
            try:
                line = term.read_line("")
            except KeyboardInterrupt:
                return Key("ctrl_c")
            return None if line is None else Key("paste", line)

        def size() -> tuple[int, int]:
            return self.screen.columns(), max(self.screen.rows() - reserved, 3)

        return onboard.OnboardUI(
            screen=self.screen,
            read_key=read_key,
            make_palette=onboard.palette_factory(self.depth),
            size=size,
            unicode=self.screen.unicode,
            on_theme=self._apply_theme,
            line_input=not term.interactive,
            theme=self.theme,
        )

    def _apply_prefs(self) -> None:
        """Use the stored theme and language (English when none is stored)."""
        prefs = self.store.load()
        i18n.set_language(prefs.language or i18n.DEFAULT_LANGUAGE)
        self._apply_theme(prefs.theme or self.theme)

    def _apply_theme(self, theme: str) -> None:
        """Use `theme` for everything drawn from now on (the transcript keeps its colours)."""
        try:
            palette = Palette(theme, self.depth)
        except ValueError:
            return
        self.theme = theme
        self.palette = palette
        self.screen.palette = palette
        # The edition's themes colour the whole window, ANSI gives it back (ADR 0032).
        self.screen.set_terminal_colors(palette.terminal)
        if self.config is not None and self._backend is not None:
            self.refresh()

    def _backend_label(self) -> str:
        backend = self._backend
        if backend is None:
            return ""
        spec = backend.spec
        return f"{spec.name} relay" if spec.asynchronous else spec.name

    def _start_screen(self) -> None:
        renderer = self.renderer()
        # The large mascot when the window is tall enough to keep room
        # for the conversation under it, the small one otherwise.
        tall = self.screen.height() >= IDENTITY_TALL_ROWS
        lines = renderer.identity(__version__, self._backend_label(), self.root, tall=tall)
        for note in self._setup_notes:
            lines += renderer.notice(note)
        if self.cfg.commands.approval == "auto" and not getattr(self.args, "auto_approve", False):
            # --auto-approve was warned about by `ulak.cli.main` already.
            lines += renderer.warning(AUTO_APPROVAL_WARNING)
        self.out(lines)
        self.refresh()

    # The composer

    def _read_line(self) -> str | None:
        """One submitted line from the composer, or None to leave."""
        self.refresh()
        if not self.term.interactive:
            # A plain terminal prints the footer when it changed (Screen).
            self.screen.draw_bottom([], None, None, [])
        editor = LineEditor(
            self.term,
            self._prompt(),
            slash.complete,
            self.history,
            screen=self.screen,
            pickers=self.picker_for,
            placeholder=self._composer_hint(),
            on_key=self._composer_key,
            draft=self._draft,
        )
        self._draft = ""
        return editor.read_line()

    # Images (ADR 0034)

    def _composer_key(self, key: ShellKey, draft: str) -> bool:
        """Handle transcript navigation and image keys without taking draft-editing keys."""
        if key.name in ("page_up", "page_down") or (not draft and key.name in ("home", "end")):
            return self.screen.navigate_history(key.name)
        if key.name == "alt_v":
            self._paste_image()
            return True
        if key.name == "paste":
            path = looks_like_image_path(key.char)
            if path is None:
                return False
            try:
                self._attach_image(load_image(path))
            except ImageError as error:
                self._image_problem(str(error))
            return True
        if key.name == "backspace" and not draft and self._attachments:
            self._attachments.pop()
            self._image_note = None
            self.refresh()
            return True
        return False

    def _relay_images(self) -> list[Path]:
        """The images of the open relay request, for the second paste (ADR 0034)."""
        machine = self._active()
        if machine is None or not self._relayed():
            return []
        turn = self._relay_facts()[0]
        if turn != self._images_turn:
            self._images_turn = turn
            self._images_placed = 0
        return machine.turn_images(turn)

    def _place_next_image(self, machine: StepMachine) -> None:
        """Put the next image of the open request on the clipboard; say so in the region."""
        from ulak.core.licensing import get_license_gate

        images = self._relay_images()
        if self.ui_state != "relay_final" or self._images_placed >= len(images):
            return
        try:
            get_license_gate().require_backend("clipboard")
            path = images[self._images_placed]
            kind = image_sniff(path.read_bytes()[:16]) or "image/png"
            self._image_clipboard().write_image(path, kind)
        except UlakError as error:
            self._read_error = "the image could not be copied: " + str(error)
            return
        self._images_placed += 1

    def _image_clipboard(self) -> ImageClipboard:
        if self._images_clip is None:
            self._images_clip = system_image_clipboard()
        return self._images_clip

    def _paste_image(self) -> None:
        """Alt+V: the image on the clipboard becomes an attachment of the next message."""
        from ulak.core.licensing import get_license_gate

        try:
            backend = (
                self._backend.spec.name if self._backend is not None else self.cfg.core.backend
            )
            get_license_gate().require_backend(backend)
            found = self._image_clipboard().read_image()
        except UlakError as error:
            self._image_problem(str(error))
            return
        if found is None:
            self._image_problem(
                "no image on the clipboard; copy one, or paste or drag an image file's path"
            )
            return
        data, name = found
        if name == "clipboard.png":
            name = f"clipboard-{len(self._attachments) + 1}.png"
        try:
            self._attach_image(image_from_bytes(data, name))
        except ImageError as error:
            self._image_problem(str(error))

    def _attach_image(self, image: ImageAttachment) -> None:
        backend = self._backend
        if backend is not None and backend.spec.name in NO_IMAGE_BACKENDS:
            self._image_problem(f"the {backend.spec.name} backend does not take images")
            return
        self._attachments.append(image)
        self._image_note = None
        self.refresh()

    def _image_problem(self, text: str) -> None:
        """Why an image was not attached: in the region above the composer until the next key."""
        self._image_note = text
        self.refresh()

    def _attachment_lines(self) -> list[str]:
        """The pending images above the composer and the redaction note (ADR 0034)."""
        renderer = self.renderer()
        lines: list[str] = []
        if self._attachments:
            lines += renderer.attachments(
                [(image.name, describe_image(image)) for image in self._attachments]
            )
            relay = self._relayed()
            lines += renderer.notice(
                "Images are sent as they are: redaction does not apply to them. "
                + ("You paste each into the chat after the request. " if relay else "")
                + "Backspace on an empty line removes the last one."
            )
        if self._image_note is not None:
            lines += renderer.warning(self._image_note)
        return lines

    def _prompt(self) -> str:
        mark = "❯" if self.screen.unicode else ">"
        return self.palette.paint(mark, "accent", bold=True) + " "

    def _composer_hint(self) -> str:
        if self.ui_state == "awaiting_user":
            return i18n.tr("Type your answer to the question")
        if self.ui_state == "paused":
            return i18n.tr("Enter watches again")
        if self.ui_state == "results_pending":
            return i18n.tr("Enter sends the results")
        return i18n.tr("Ask about this repository or describe a change")

    def picker_for(self, name: str) -> selector.Picker | None:
        """The sub-selector of `/name` with the live values, for the editor and the shell."""
        machine = self._active()
        if name in ("session", "resume"):
            sessions = Session.list_sessions(self.root)
            return selector.Picker(
                name,
                "Sessions",
                tuple(
                    selector.Option(
                        item.id, item.id, f"{item.state}: {item.mode}, turn {item.turn}"
                    )
                    for item in sessions
                ),
                current=machine.session.id if machine else None,
            )
        if name == "mode":
            open_mode = None
            if machine is not None and machine.state.state in _OPEN_TURN:
                open_mode = machine.state.mode
            return selector.mode_picker(self.mode, open_mode=open_mode)
        if name == "approval":
            origin = self.cfg.origins.get("commands.approval", "default")
            current = machine.approval if machine is not None else self.cfg_approval()
            return selector.approval_picker(current, origin=origin)
        if name == "undo":
            return selector.undo_picker()
        if name == "rewind":
            messages = _rewind_messages(machine) if machine is not None else []
            if not messages:
                return None
            return selector.Picker(
                "rewind",
                "Rewind",
                (
                    selector.Option("", "Keep everything", "close without going back"),
                    *(
                        selector.Option(
                            str(seq), _first_line(text), i18n.tr("message {number}", number=number)
                        )
                        for number, (seq, text) in reversed(list(enumerate(messages, 1)))
                    ),
                ),
                description=(
                    "Rewind goes back to before the message you choose: the files ulak "
                    "changed after it are put back."
                ),
                drain=True,
            )
        # `/theme` has no picker here: the shell opens the picker of
        # ulak.cli.onboard, with the live preview, when it gets `/theme`.
        return None

    def _run_picker(self, picker: selector.Picker) -> str | None:
        """Run `picker` over the composer; the command line it gives, or None."""
        self.refresh()
        with self.term.raw():
            return selector.run_picker(
                self.screen,
                self.term.read_key,
                picker,
                composer_lines=[self._prompt()],
                cursor=(0, 2),
                unicode=self.screen.unicode,
                palette=self.palette,
            )

    # The prompt

    def _handle(self, text: str) -> bool:
        """Handle one submitted line; False to leave the shell."""
        self._note = None
        if not text.strip() and self._attachments:
            # Images alone are a message (the machine gives it a short text).
            self._message("")
            return True
        if not text.strip():
            machine = self._active()
            if machine is not None and machine.state.state in ("AWAITING_REPLY", "APPLIED"):
                self._continue(first=False)
            return True
        if text.strip() == "/":
            self.error("type a command name after /; /help lists the commands")
            return True
        parsed = slash.parse(text)
        if parsed is not None:
            command, arguments = parsed
            return self._command(command.name, arguments)
        if _UNKNOWN_COMMAND.fullmatch(text.strip()):
            self.error(f"unknown command {text.strip()}; /help lists the commands")
            return True
        self._message(text)
        return True

    def _message(self, text: str) -> None:
        machine = self._active()
        if machine is None:
            machine = self._start_conversation()
        state = machine.state
        if state.state == "NEEDS_USER":
            # The model asked (ASK): this message is the answer.
            self._user_block(text)
            self.io.answers = [text]
            self._begin_message()
            try:
                self._continue(first=False)
            finally:
                # An answer the machine did not take must not answer a later question.
                self.io.answers = []
            return
        if state.state == "AWAITING_REPLY":
            # Not sent and not shown as a sent message (spec 12.5, T15):
            # the reason stays in the activity region while watching again.
            if self._relayed():
                self._note = (
                    f"Not sent: request {_turn(machine)} is still open. Copy the model's reply; "
                    "Up brings your text back later."
                )
            else:
                # An API backend: the open request (one the user did not
                # send, OPEN_QUESTIONS 14, or one that failed) goes first.
                self.notice(i18n.tr(NOT_SENT_FIRST, turn=_turn(machine)))
            self._continue(first=False)
            return
        if state.state == "APPLIED":
            self.notice(
                "not sent: the results of the last reply have not gone to the model yet; "
                "press Enter on an empty line to send them, or /undo, or /new"
            )
            return
        mode = self.mode if self.mode != state.mode else None
        images = tuple(self._attachments)
        if mode is None and not images:
            machine.add_user_message(text)
        else:
            machine.add_user_message(text, mode=mode, images=images)
        self._attachments = []
        self._image_note = None
        # Shown once the machine accepted it, redacted as it was recorded.
        self._user_block(_without_image_line(_recorded_message(machine) or text), images)
        self._flush_baseline()
        self.io.flush_notes()
        self._begin_message()
        self._continue(first=True)

    def _user_block(self, text: str, images: Sequence[ImageAttachment] = ()) -> None:
        """The accepted message as a user block, once (spec 10.1), and its images.

        A plain terminal echoed the line as it was typed after the prompt
        mark already; a second copy is not printed there.
        """
        renderer = self.renderer()
        lines = renderer.user_message(text) if self.term.interactive else []
        if images:
            lines += renderer.attachments([(image.name, describe_image(image)) for image in images])
        self.out(lines)

    def _begin_message(self) -> None:
        machine = self.machine
        assert machine is not None
        self._start_seq = _last_seq(machine.session)
        self._start_turns = machine.state.turns_total
        self._checks = None

    def _start_conversation(self) -> StepMachine:
        config = self.cfg
        max_iterations, max_turns = turn_limits(config, None, None)
        session = Session.create(
            self.root,
            mode=self.mode,
            backend=self.backend.spec.name,
            task="",
            max_iterations=max_iterations,
            max_turns=max_turns,
            dry_run=False,
            conversation=True,
        )
        self._recommended = False
        self._relay = None
        self.machine = self._make_machine(session)
        self._last_session = session.id
        # Decision 0028: the baseline is recorded now; its line (or the note
        # outside git) is shown once, under the first accepted message.
        self._baseline_notes = []
        start_baseline(self.root, config, session, self._baseline_notes.append)
        return self.machine

    def _flush_baseline(self) -> None:
        notes, self._baseline_notes = self._baseline_notes, []
        for note in notes:
            self.notice(note)

    def _make_machine(self, session: Session) -> StepMachine:
        return make_machine(
            self.root,
            session,
            self.cfg,
            self.backend,
            self.io,
            TickOverrides(),
            global_dir=self.global_dir,
        )

    def _reload(self) -> None:
        """Rebuild the machine from disk (after an interrupt, an error or an undo)."""
        machine = self.machine
        if machine is None:
            return
        registry = self.registry or ToolRegistry.discover(self.cfg.core.plugins)
        try:
            session = load_session(self.root, machine.session.id, registry)
            self.machine = self._make_machine(session)
        except (UlakError, OSError) as error:
            self.error(printable_error(_error_text(error), self.config))
            self.machine = None

    def _end(self, reason: str) -> None:
        """End the open conversation (Session.finish deletes the redaction map)."""
        machine = self._active()
        if machine is not None:
            try:
                machine.end_conversation(reason)
            except (UlakError, OSError) as error:
                self.error(printable_error(_error_text(error), self.config))
        self.machine = None
        self._relay = None

    # The turn loop

    def _continue(self, *, first: bool) -> None:
        """Tick and watch until the model finished the message or the user is needed."""
        self._in_turn = True
        try:
            self._turn_loop()
        finally:
            self._in_turn = False
        self.refresh()

    def _turn_loop(self) -> None:
        """Tick until the model finished, asked or the user is needed.

        One call is one user action (a typed message, an answer, Enter on
        an empty line). A backend that allows `turns_per_invocation`
        requests per action (m365copilot: 1, OPEN_QUESTIONS 14) sends that
        many without a question; each later request of the same action is
        sent only when the user answers yes to `send_question`.
        """
        machine = self.machine
        assert machine is not None
        watching = self._relayed()
        sent = 0
        while True:
            state = machine.state
            name = state.state
            if name == "AWAITING_REPLY":
                if watching:
                    text = self._watch(machine)
                    if text is None:
                        return
                    self._note = None
                    with reading_snapshot(machine.backend.transport, text):
                        if own_message(machine):
                            continue
                        outcome = self._tick(machine, "processing")
                else:
                    limit = send_limit(machine)
                    if limit is not None and sent >= limit:
                        if self.io.choose(send_question(machine)) != "y":
                            self.notice(i18n.tr(NOT_SENT_SHELL, turn=_turn(machine)))
                            return
                        sent = 0
                    sent += 1
                    self._sending = _turn(machine)
                    outcome = self._tick(machine, "sending")
            elif name in ("NEW", "APPLIED", "NEEDS_USER") or (
                name == "IDLE" and getattr(state, "message_pending", False)
            ):
                outcome = self._tick(machine, "preparing")
            else:
                return
            self._show(machine, outcome)
            if isinstance(outcome, Prepared):
                continue
            if isinstance(outcome, WaitingForReply) and watching:
                continue
            return

    def _tick(self, machine: StepMachine, phase: str) -> TickOutcome:
        self._tick_turn = _turn(machine) if machine.state.state == "AWAITING_REPLY" else None
        self._tick_seq = _last_seq(machine.session)
        self._prose_shown = None
        self._shown_reply = None
        self._phase = phase
        self._frame = 0
        self._placeholder("")
        self.io.hint_shown = False
        self.io.buffering = True
        try:
            outcome = machine.tick()
        finally:
            self.io.buffering = False
            self._tick_turn = None
            self._phase = None
            self._sending = None
        applied = machine.applied
        if applied is not None and not isinstance(outcome, Prepared):
            consumed = getattr(machine.backend, "consumed", None)
            if callable(consumed) and machine.backend.spec.asynchronous:
                consumed(None)
        return outcome

    def _watch(self, machine: StepMachine) -> str | None:
        """Poll the clipboard until a candidate reply appears; None when the user paused."""
        poller = self.poller
        assert poller is not None
        turn = _turn(machine)
        if machine.backend.spec.asynchronous:
            # A relay channel is shared by every session (M1.F audit).
            assert self.registry is not None
            machine.foreign_replies = foreign_replies(
                self.root, self.registry, machine.session, verbose=self.verbose
            )
        self._watching = True
        self._frame = 0
        found: str | None = None
        stopped = False
        try:
            self._placeholder("Waiting for clipboard reply")
            # A poll interval is split into short key reads on a real
            # terminal, so the card animates between polls; the clipboard
            # is still read once per interval.
            interval = self.poll_ms / 1000
            frames = max(1, round(interval / FRAME_SECONDS)) if self.term.animates else 1
            with self.term.raw():
                while True:
                    key = None
                    for step in range(frames):
                        key = self.term.read_key(interval / frames)
                        if key is not None:
                            break
                        if step < frames - 1:
                            self._frame += 1
                            self.refresh()
                    if key is not None and self.screen.navigate_history(key.name):
                        continue
                    if key is not None and key.name in ("esc", "ctrl_c"):
                        stopped = True
                        break
                    if key is not None and key.name == "char" and key.char == " ":
                        # Space: the next image of the request (ADR 0034).
                        self._place_next_image(machine)
                        self.refresh()
                        continue
                    text = poller.poll()
                    if not poller.read_failed:
                        self._read_error = None
                    if (
                        text is not None
                        and reply_candidate(machine, text)
                        and not _other_turn(machine, text, turn)
                        and (
                            not unmarked_reply(machine, text)
                            or self.io.choose(unmarked_reply_question(turn)) == "y"
                        )
                    ):
                        found = text
                        break
                    if key is None:
                        self._frame += 1
                        self.refresh()
        except KeyboardInterrupt:
            stopped = True
        finally:
            self._watching = False
            self._read_error = None
        if stopped:
            self._note = None
            return None
        return found

    # Showing what happened

    def show_prose_early(self) -> None:
        """Show the prose of the reply being applied before the machine asks about it.

        The step machine asks (RUN, DELETE, REWRITE, preview) while it
        applies a reply, before the tick returns and `_show` renders the
        reply; the user reads the model's reasoning first, then the
        approval panel. The tool call lines follow after the tick, with
        their results; `_show` then leaves the prose out.
        """
        machine = self.machine
        turn = self._tick_turn
        if machine is None or turn is None or self._prose_shown == turn:
            return
        reply = self._model_reply(machine, turn, after=self._tick_seq)
        if not reply.raw:
            # Not consumed yet: a question about the reply itself (a
            # duplicate, text without blocks); its prose comes with it.
            return
        self._prose_shown = turn
        if reply.prose.strip():
            self.out(self.renderer().prose(reply.prose))

    def show_applied_early(self) -> bool:
        """Show the reply applied in this tick before the machine asks about it.

        The edit-mode question after failed checks comes after the reply
        was applied but before the tick returns: the user sees the prose,
        the tool calls, the diff and the failing check first, then the
        panel (spec 10.2, 16). True when the reply was shown now or before.
        """
        machine = self.machine
        turn = self._tick_turn
        if machine is None or turn is None:
            return False
        applied = machine.applied
        if applied is None or applied.turn_id != turn:
            return False
        if self._shown_reply is None:
            self._shown_reply = self._show_applied(machine)
        return True

    def _show_applied(self, machine: StepMachine) -> ModelReply | None:
        """The transcript lines of the applied reply and the notes of the tick; the reply."""
        applied = machine.applied
        problems: list[str] = []
        reply: ModelReply | None = None
        if applied is not None:
            reply = self._model_reply(machine, applied.turn_id)
            shown = reply
            if self._prose_shown == applied.turn_id:
                shown = dataclasses.replace(reply, prose="")
            problems = [" ".join(problem.message.split()) for problem in reply.problems]
            results = [*applied.results, *applied.checks]
            next_request, hint = reply_hints(machine, problems)
            self.out(
                self.renderer().reply(
                    shown,
                    results,
                    detail_root=machine.session.dir,
                    next_request=next_request,
                    relay_hint=hint,
                )
            )
            if any(is_check_result(result) for result in applied.checks):
                self._checks = machine.state.last_check_passed
            self._prose_shown = applied.turn_id
        prefix = f"{applied.turn_id}: " if applied is not None else ""

        def duplicate(note: str) -> bool:
            # The renderer showed the reply's parse problems already.
            return bool(prefix) and note.startswith(prefix) and note[len(prefix) :] in problems

        self.io.flush_notes(duplicate)
        return reply

    def _show(self, machine: StepMachine, outcome: TickOutcome) -> None:
        """Transcript lines for what the tick did, then the live parts for the new state."""
        renderer = self.renderer()
        reply = self._shown_reply
        if reply is None:
            reply = self._show_applied(machine)
        else:
            self.io.flush_notes()
        self._prose_shown = None
        self._shown_reply = None
        state = machine.state
        if isinstance(outcome, Prepared):
            if machine.backend.spec.asynchronous:
                self._relay = _Relay(outcome.turn_id, max(outcome.parts, 1), max(outcome.part, 1))
            if outcome.part <= 1:
                # Once per request, not again for each later part.
                left_out = left_out_line(machine.session, outcome.turn_id)
                if left_out is not None:
                    self.notice(left_out)
            self._recommend_new_chat(machine)
        elif isinstance(outcome, WaitingForReply):
            reason = _rejected_reason(machine)
            if reason == "waiting":
                # The model answered WAITING to the final part: say so where
                # the request is shown, not as an answer (T09).
                self._note = _shell_text(outcome.message)
            elif reason not in _SILENT_REJECTIONS:
                self.notice(_shell_text(outcome.message))
                self.io.show_hint(outcome.message)
        elif isinstance(outcome, Applied):
            pass  # APPLIED: the activity region says the results are not sent yet.
        elif isinstance(outcome, NeedsUser):
            self._relay = None
            self.out(renderer.question(outcome.question))
            self.bell()
        elif isinstance(outcome, Finished):
            self._relay = None
            plan = machine.session.dir / PLAN_FILE
            if state.mode == "plan" and plan.is_file() and _has_plan(reply):
                self.out(renderer.plan(outcome.summary, saved_to=str(plan)))
            else:
                self.out(renderer.final_answer(outcome.summary))
            self._summary(machine)
            self._commands_ran(machine)
            # Decision 0028: what the session changed, next to the claim.
            self._net_changes(machine)
            self._nothing_to_paste(machine)
        elif isinstance(outcome, Stopped):
            self._relay = None
            self.error(f"stopped: {outcome.reason}")
            self._summary(machine, always=True)
            self._commands_ran(machine)
            self._nothing_to_paste(machine)
            if outcome.reason.startswith(REPEATED_REFUSAL):
                chat = chat_damaged(machine.session, machine.backend.spec.asynchronous)
                self.notice(REPEATED_REFUSAL_SHELL if chat else REPEATED_REFUSAL_SHELL_PLAIN)
            if state.state in FINISHED_STATES:
                self.machine = None
                self.notice("the conversation ended; the next message starts a new one")
            else:
                self.notice("type a message to go on")
        elif isinstance(outcome, BackendFailed):
            self.error(printable_error(str(outcome.error), self.config))
        self.refresh()

    def _nothing_to_paste(self, machine: StepMachine) -> None:
        """PLAN.md M1.T14: after DONE or STOPPED the model's reply is still on the clipboard."""
        if self._in_turn and self._relayed() and reply_left_on_clipboard(machine.backend):
            self.notice(NOTHING_TO_PASTE)

    def bell(self) -> None:
        """One BEL when the shell stops for a question or an approval while it relays.

        ADR 0027 open point 2 (decided 2026-10-26): while a relay turn is
        in progress the user is in the browser, so a question of the model
        or an approval panel rings the terminal bell once, so that a
        terminal can mark its tab or window. Only when stdout is a
        terminal; no new key, no notification API of the system.
        """
        if not (self._in_turn and self._relayed()):
            return
        if not self.term.stdout_is_terminal():
            return
        self.term.write("\a")
        self.term.flush()

    def _changed_paths(self, machine: StepMachine) -> set[str]:
        """The paths ulak wrote or deleted since the current user message."""
        return {
            str(event.get("path"))
            for event in machine.session.events()
            if isinstance(event.get("seq"), int)
            and event["seq"] > self._start_seq
            and event.get("type") in ("file_written", "file_deleted")
        }

    def _net_changes(self, machine: StepMachine) -> None:
        """The session's net diff after DONE in edit and auto mode (decision 0028).

        One permanent note block after the summary. A plain answer (this
        message wrote nothing and the session has no net change) stays
        quiet, as its summary does (spec 10.3).
        """
        if machine.state.mode not in ("edit", "auto"):
            return
        lines = net_change_report(self.root, self.cfg, machine.session)
        if lines == [_NO_NET_CHANGES] and not self._changed_paths(machine):
            return
        if lines:
            self.notice("\n".join(lines))

    def _commands_ran(self, machine: StepMachine) -> None:
        """The RUN commands and checks of this message's turns, which /undo leaves (M1.T16)."""
        ran = commands_ran(machine.session, after=self._start_seq)
        if ran:
            self.notice(
                i18n.tr(
                    "commands that ran: {commands}; /undo does not restore files they changed",
                    commands=commands_named(ran, with_turns=True),
                )
            )

    def _summary(self, machine: StepMachine, *, always: bool = False) -> None:
        changed = self._changed_paths(machine)
        turns = machine.state.turns_total - self._start_turns
        lines = self.renderer().summary(len(changed), self._checks, turns)
        if not lines and always:
            lines = self.renderer().notice(f"{turns} model turn{'s' if turns != 1 else ''}")
        self.out(lines)

    def _model_reply(self, machine: StepMachine, turn_id: str, *, after: int = 0) -> ModelReply:
        """The reply consumed for `turn_id`, parsed again from its log (redacted) for display.

        Only events with a sequence number above `after` count.
        """
        empty = ModelReply(
            raw="", prose="", actions=(), problems=(), reply_to=None, has_sentinels=True
        )
        if getattr(machine.backend.codec, "name", None) != "text":
            return empty
        ref: str | None = None
        for event in machine.session.events():
            if (
                event.get("type") == "reply_received"
                and event.get("turn") == turn_id
                and event.get("dry_run") is not True
                and isinstance(event.get("reply"), str)
                and (not after or (isinstance(event.get("seq"), int) and event["seq"] > after))
            ):
                ref = event["reply"]
        if ref is None:
            return empty
        try:
            text = (machine.session.dir / ref).read_bytes().decode("utf-8")
            return machine.backend.codec.parse(RawReply(text=text, message=None, usage=None), None)
        except (OSError, UnicodeDecodeError, UlakError):
            return empty

    def _recommend_new_chat(self, machine: StepMachine) -> None:
        """DESIGN.md 8.5: once the chat had `turns_per_chat` requests, suggest /new-chat."""
        if self._recommended:
            return
        options = getattr(machine.backend, "options", None)
        if not isinstance(options, Mapping):
            return
        limit = options.get("turns_per_chat")
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
            return
        if machine.state.chat_turns < limit:
            return
        self._recommended = True
        self.notice(
            f"this chat has had {machine.state.chat_turns} requests (turns_per_chat = "
            f"{limit}); consider /new-chat and a new chat in the browser"
        )

    # The approval panel

    def approval_panel(
        self, prompt: str, letters: Sequence[str], default: str, *, enter: str | None = None
    ) -> str | None:
        """Show the panel for `prompt` and read one answer key.

        The spinner and the relay lines go away while the panel is open;
        the panel is the overlay of the bottom region. When the whole
        panel does not fit on the screen (a long command, a trust question
        with many lines, a short terminal), it is printed once to the
        permanent transcript first, so every character of it is on the
        screen or in the scrollback, and the overlay is the compact panel
        with the choices and the default (spec 16, 18.3). No answer key is
        read while part of the question is hidden. Keys typed before the
        panel appeared are dropped (T25). Esc and Ctrl+C give `default`,
        Enter gives `enter` (`default` when None); Ctrl+D or the end of
        input gives None.
        """
        renderer = self.renderer()
        phase = self._phase
        self._phase = "awaiting_approval"
        term = self.term
        answer: str | None = None
        try:
            self.screen.set_activity(None)
            self.screen.set_footer(self.footer_text())
            mark = "\u276f" if self.screen.unicode else ">"
            hint = "Press " + " or ".join(letters)
            self.screen.draw_bottom(
                [
                    self.palette.paint(mark, "text_secondary", bold=True)
                    + " "
                    + self.palette.paint(hint, "text_secondary")
                ],
                None,
                None,
                [],
            )
            panel = renderer.approval_panel(prompt)
            if not self.screen.overlay_fits(panel):
                self.out(panel)
                panel = renderer.approval_panel(prompt, compact=True)
            self.screen.set_overlay(panel)
            with term.raw():
                while term.read_key(0) is not None:
                    pass
                while True:
                    key = term.read_key(None)
                    if key is None or key.name == "ctrl_d":
                        answer = None
                        break
                    if key.name == "char" and key.char.lower() in letters:
                        answer = key.char.lower()
                        break
                    if key.name == "enter":
                        answer = enter or default
                        break
                    if key.name in ("esc", "ctrl_c"):
                        answer = default
                        break
        finally:
            self._phase = phase
            self.screen.set_overlay(None)
        return answer

    # Slash commands

    def _command(self, name: str, arguments: list[str]) -> bool:
        if name == "quit":
            self._end("ended with /quit")
            return False
        handler = {
            "session": self._cmd_session,
            "sessions": self._cmd_sessions,
            "resume": self._cmd_session,
            "screen": self._cmd_screen,
            "new": self._cmd_new,
            "new-chat": self._cmd_new_chat,
            "mode": self._cmd_mode,
            "undo": self._cmd_undo,
            "rewind": self._cmd_rewind,
            "diff": lambda args: self._subcommand(["show", "--diff"]),
            "status": lambda args: self._subcommand(["status"]),
            "log": lambda args: self._subcommand(["log"]),
            "cost": lambda args: self._subcommand(["cost"]),
            "stats": lambda args: self._subcommand(["stats"]),
            "copy": self._cmd_copy,
            "approval": self._cmd_approval,
            "theme": self._cmd_theme,
            "language": self._cmd_language,
            "backend": self._cmd_backend,
            "init": self._cmd_init,
            "limits": self._cmd_limits,
            "help": self._cmd_help,
        }.get(name)
        if handler is None:
            self.error(f"unknown command /{name}; /help lists the commands")
        else:
            handler(arguments)
        self.refresh()
        return True

    def _picked(self, picker: selector.Picker | None) -> bool:
        """Run a selector for a bare command and handle the line it gives; False when none."""
        if picker is None or not self.term.interactive:
            return False
        line = self._run_picker(picker)
        if line is not None:
            parsed = slash.parse(line)
            if parsed is not None:
                self._command(parsed[0].name, parsed[1])
        return True

    def _cmd_screen(self, arguments: list[str]) -> None:
        """Choose owned alternate viewport or normal terminal scrollback."""
        if arguments not in (["alternate"], ["normal"]):
            self.notice("/screen alternate or /screen normal")
            return
        self.screen.set_alternate(arguments == ["alternate"])

    def _cmd_sessions(self, arguments: list[str]) -> None:
        """List stored sessions without opening or advancing them."""
        for item in Session.list_sessions(self.root):
            self.notice(f"{item.id}  {item.state}  {item.mode}  turn {item.turn}")
        self.notice("/session ID switches; /session opens the picker")

    def _cmd_session(self, arguments: list[str]) -> None:
        """Select persisted state; switching never consumes replies or sends a request."""
        if not arguments:
            if not self._picked(self.picker_for("session")):
                self._cmd_sessions([])
            return
        if len(arguments) != 1:
            self.error("/session ID: choose exactly one session")
            return
        registry = self.registry or ToolRegistry.discover(self.cfg.core.plugins)
        session = load_session(self.root, arguments[0], registry)
        if session.state.backend != self.backend.spec.name:
            self.error("session backend differs; select its backend first")
            return
        if self._attachments:
            self.error("unsent image draft: send or remove the attachments before switching")
            return
        if self.machine is not None and self.machine.session.id == session.id:
            self.notice("already in this session; Enter resumes an open request")
            return
        # Build before changing the active pointer. The previous request and
        # its redaction map stay on disk, even while it is awaiting a reply.
        machine = self._make_machine(session)
        previous = self._active()
        self.screen.reset_transcript()
        if previous is not None and previous.state.state in _OPEN_TURN:
            self.notice(
                f"request {_turn(previous)} saved, not abandoned; /session "
                f"{previous.session.id} returns to it"
            )
        self.machine = machine
        self._last_session = session.id
        self.mode = session.state.mode
        self._relay = None
        self._images_turn = None
        self._images_placed = 0
        self._image_note = None
        self._note = None
        self._read_error = None
        self._checks = None
        self._sending = None
        self._phase = None
        self._watching = False
        self._recommended = False
        self._prose_shown = None
        self._shown_reply = None
        self._start_seq = _last_seq(session)
        self._start_turns = session.state.turns_total
        self.notice(f"session {session.id}: {session.state.state}")
        renderer = self.renderer()
        events = list(session.events())
        hidden = rewound_seqs(events)
        for event in events:
            if event.get("seq") in hidden:
                continue
            kind = event.get("type")
            if kind == "rewound":
                self.notice("the conversation was rewound to here")
            elif kind == "user_message":
                self.out(renderer.user_message(_without_image_line(str(event.get("text", "")))))
            elif kind == "reply_received" and not event.get("dry_run"):
                turn = event.get("turn")
                if isinstance(turn, str):
                    reply = self._model_reply(machine, turn)
                    prose = reply.prose
                    if getattr(machine.backend.codec, "name", None) != "text":
                        # Native replies are persisted assistant messages. Read
                        # only their prose, never feed tool calls into the loop.
                        try:
                            import json

                            text = (session.dir / "turns" / turn / "reply.txt").read_text(
                                encoding="utf-8"
                            )
                            message = json.loads(text)
                            if isinstance(message, dict) and isinstance(
                                message.get("content"), str
                            ):
                                prose = message["content"]
                        except (OSError, UnicodeError, ValueError):
                            pass
                    if prose:
                        self.out(renderer.prose(prose))
                    self._replay_reply(reply, renderer)
            elif kind == "action_result" and event.get("verb") not in _SHOWN_AS_TEXT:
                self.notice(_history_line(event.get("verb", "Tool"), event))
            elif kind == "undo":
                self.notice(_history_line(f"UNDO {event.get('path', '')}", event))
            elif kind == "state_changed" and event.get("summary"):
                self.out(renderer.final_answer(str(event["summary"])))
            elif (
                kind == "state_changed"
                and event.get("to") in ("STOPPED", "IDLE")
                and event.get("reason")
            ):
                self.error(f"stopped: {event['reason']}")
            elif kind == "user_answer":
                self.out(renderer.user_message(str(event.get("answer", ""))))
        if self.backend.spec.asynchronous:
            self.notice(
                "choose the matching browser chat yourself before continuing; "
                "switching does not copy, send or consume a reply"
            )
        if session.state.state in FINISHED_STATES:
            self.notice("finished session: history only; the next message starts a new session")
        elif session.state.state in _OPEN_TURN:
            self.notice("saved request is paused; Enter resumes it, /copy copies it again")

    def _replay_reply(self, reply: ModelReply, renderer: Renderer) -> None:
        """A stored reply's refused blocks and question, as the gui shows them (F1 item 9)."""
        if reply.problems:
            shown = dataclasses.replace(reply, prose="")
            lines = renderer.reply(shown, [], next_request=False)
            if "".join(lines).strip():
                self.out(lines)
        for action in reply.actions:
            if isinstance(action, AskUser):
                self.out(renderer.question(action.question))

    def _cmd_new(self, arguments: list[str]) -> None:
        machine = self._active()
        if machine is not None and machine.state.state in _OPEN_TURN:
            # Spec 12.5: /new abandons the open request; say so and ask.
            question = (
                f"request {_turn(machine)} is still open; /new ends this conversation and "
                "leaves it unanswered; start a new conversation? [y/N]"
            )
            if self.io.choose(question) != "y":
                return
        self._end("ended with /new")
        self.out(
            self.renderer().command_record(
                "/new",
                "new conversation: open a new chat in the browser; your next message starts it",
            )
        )

    def _cmd_new_chat(self, arguments: list[str]) -> None:
        machine = self._active()
        if machine is None:
            self.notice("no conversation yet; the next message starts one in a new chat")
            return
        waiting = machine.state.state == "AWAITING_REPLY"
        machine.new_chat()
        self._recommended = False
        self.out(
            self.renderer().command_record(
                "/new-chat",
                "same conversation, new chat: open a new chat in the browser; the next "
                "request is a bootstrap with the progress so far",
            )
        )
        if waiting:
            self._continue(first=True)

    def _cmd_mode(self, arguments: list[str]) -> None:
        if not arguments:
            if self._picked(self.picker_for("mode")):
                return
            self.notice(f"Work mode: {self.mode}")
            return
        wanted = arguments[0].lower()
        if wanted not in MODES or len(arguments) > 1:
            self.error(f"unknown mode {' '.join(arguments)}; one of {', '.join(MODES)}")
            return
        self.mode = wanted
        machine = self._active()
        result = f"Work mode: {self.mode}"
        if machine is not None and machine.state.state in _OPEN_TURN:
            if machine.state.mode != self.mode:
                result += f" from your next message; the open request stays in {machine.state.mode}"
        elif machine is not None:
            result += " from your next message"
        self.out(self.renderer().command_record(f"/mode {self.mode}", result))

    def _cmd_undo(self, arguments: list[str]) -> None:
        """`ulak undo` limited to this shell's conversation (the open one or the last one)."""
        machine = self.machine
        session_id = machine.session.id if machine is not None else self._last_session
        if session_id is None:
            self.notice("nothing to undo in this conversation: no conversation yet")
            return
        if not arguments:
            if self._picked(self.picker_for("undo")):
                return
            if self.io.choose("undo the last step of this conversation? [y/N]") != "y":
                return
        argv = ["undo"]
        if arguments:
            what = arguments[0]
            if what == "session":
                argv.append("--session")
            elif what != "step":
                argv += ["--step", what]
        self._subcommand(argv, only_session=session_id)
        self._reload()

    def _cmd_rewind(self, arguments: list[str]) -> None:
        """Go back to before one of your messages of the open conversation (G5)."""
        machine = self._active()
        messages = _rewind_messages(machine) if machine is not None else []
        if machine is None or not messages:
            self.notice("nothing to rewind: no message in an open conversation")
            return
        if not arguments:
            if self._picked(self.picker_for("rewind")):
                return
            for number, text in reversed(messages):
                self.notice(f"/rewind {number}  {_first_line(text)}")
            return
        texts = dict(messages)
        seq = int(arguments[0]) if len(arguments) == 1 and arguments[0].isdigit() else None
        if seq is None or seq not in texts:
            self.error(
                f"/rewind {' '.join(arguments)}: not one of your messages; /rewind lists them"
            )
            return
        question = (
            f'rewind to before your message "{_first_line(texts[seq])}"? The files ulak '
            "changed after it are put back [y/N]"
        )
        if self.io.choose(question) != "y":
            return
        try:
            result = machine.rewind(seq)
        except UlakError as error:
            self.error(str(error))
            return
        self._relay = None
        self._images_turn = None
        self._images_placed = 0
        self._sending = None
        self._recommended = False
        self._prose_shown = None
        self._shown_reply = None
        self._start_seq = _last_seq(machine.session)
        self._start_turns = machine.state.turns_total
        restored = sum(1 for o in result.outcomes if o.status in ("restored", "deleted"))
        text = _without_image_line(result.text)
        where = (
            "the message is back in the input line to edit and send again"
            if self.term.interactive
            else "send the message again to go on"
        )
        self.out(
            self.renderer().command_record(
                "/rewind",
                f"rewound to before your message: {restored} "
                f"file{'' if restored == 1 else 's'} restored; {where}",
            )
        )
        for outcome in result.outcomes:
            if outcome.status in ("conflict", "missing"):
                self.warning(f"{outcome.path} not restored: {outcome.detail}")
        if self.backend.spec.asynchronous:
            self.notice(
                "the next request starts a new browser chat: open a new chat in the browser "
                "before you paste it"
            )
        if self.term.interactive:
            self._draft = text
        else:
            self.out(self.renderer().user_message(text))

    def _cmd_copy(self, arguments: list[str]) -> None:
        machine = self._active()
        if machine is None or machine.state.state != "AWAITING_REPLY":
            self.notice("no request is waiting for its reply")
            return
        submission = machine.state.submission
        place_again = getattr(machine.backend.transport, "place_again", None)
        if submission is None or not callable(place_again):
            self.notice("the backend has no clipboard to place the request on")
            return
        placed = place_again(submission)
        record_placed(machine.session, placed)
        # The same part again: the counter does not move (T08).
        parts = max(len(placed.parts), 1)
        self._relay = _Relay(placed.turn_id, parts, min(max(placed.part_index, 1), parts), True)
        self._continue(first=False)

    def _cmd_approval(self, arguments: list[str]) -> None:
        config = self.cfg
        origin = config.origins.get("commands.approval", "default")
        machine = self.machine
        current = machine.approval if machine is not None else config.commands.approval
        if not arguments:
            if self._picked(self.picker_for("approval")):
                return
            where = "" if origin == "default" else f" ({origin})"
            self.notice(f"Approval: {current}{where}")
            return
        wanted = arguments[0].lower()
        if wanted == "ask":
            if machine is not None:
                machine.approval = "ask"
            self.config = _with_approval(config, "ask")
            self.out(
                self.renderer().command_record(
                    "/approval ask", "Approval: ask; every confirmation is asked from now on"
                )
            )
        elif wanted == "auto":
            self.error(
                "approval auto is set only when ulak starts: run ulak --auto-approve, or set "
                '[commands] approval = "auto" in the global configuration file'
            )
        else:
            self.error(f"unknown approval mode {wanted}; ask or auto")

    def _cmd_backend(self, arguments: list[str]) -> None:
        """`/backend`: how ulak reaches the model (ADR 0033)."""
        profiles = ProfileStore(self.global_dir)
        if self.global_dir is None:
            self.error("no global configuration directory: connections cannot be saved")
            return
        previous = profiles.active()
        if not arguments:
            if not self.term.interactive:
                names = ", ".join([CLIPBOARD, *(item.name for item in profiles.profiles())])
                self.notice(
                    f"Backend: {connect.describe(profiles, previous or CLIPBOARD)}; "
                    f"/backend NAME with one of {names}"
                )
                return
            self.refresh()
            ui = self._onboard_ui(composer=True)
            ui.composer = ([self._prompt()], 0, 2)
            try:
                with self.term.raw():
                    choice = connect.choose_backend(ui, profiles, models=self._list_models)
            except ProfileError as error:
                self.error(str(error))
                return
            if not isinstance(choice, connect.Choice):
                return
            if choice.name == previous and not choice.new:
                self.notice(f"Backend: {connect.describe(profiles, choice.name)}")
                return
        else:
            name = arguments[0].lower()
            known = [CLIPBOARD, *(item.name for item in profiles.profiles())]
            if len(arguments) > 1 or name not in known:
                self.error(f"unknown backend {' '.join(arguments)}; one of {', '.join(known)}")
                return
            if name == (previous or CLIPBOARD):
                self.notice(f"Backend: {connect.describe(profiles, name)}")
                return
            choice = connect.Choice(name)
        if not self._may_leave_conversation("/backend"):
            # Nothing changes: the previous choice is put back.
            if previous is not None:
                with contextlib.suppress(ProfileError):
                    profiles.activate(previous)
            return
        if not choice.new:
            try:
                profiles.activate(choice.name)
            except ProfileError as error:
                self.error(str(error))
                return
        self._reload_backend(choice, profiles, previous=previous)

    def _may_leave_conversation(self, command: str) -> bool:
        """Whether the conversation may end for `command`; asks while a request is open."""
        machine = self._active()
        if machine is None or machine.state.state not in _OPEN_TURN:
            return True
        question = (
            f"request {_turn(machine)} is still open; {command} ends this conversation and "
            "leaves it unanswered; go on? [y/N]"
        )
        return self.io.choose(question) == "y"

    def _reload_backend(
        self, choice: connect.Choice, profiles: ProfileStore, *, previous: str | None
    ) -> None:
        """Load the configuration and backend of the profile just chosen; say what changed.

        The new backend is built first. When it cannot be built, the
        previous choice is put back, the backend in use and its open
        conversation stay as they are, and the error is shown. Otherwise
        the open conversation ends (its backend is gone).
        """
        kept = {name: getattr(self, name) for name in _SETUP_STATE if hasattr(self, name)}
        try:
            self._setup()
        except UlakError as error:
            for name, value in kept.items():
                setattr(self, name, value)
            self.error(printable_error(str(error), self.config))
            if previous is not None and previous != choice.name:
                with contextlib.suppress(ProfileError):
                    profiles.activate(previous)
                self.notice(f"kept {connect.describe(profiles, previous)}")
            return
        self.mode = kept.get("mode", self.mode)
        if self._active() is not None:
            self._end("the backend changed")
        lines = self.renderer().command_record(
            "/backend", "now using " + connect.describe(profiles, choice.name)
        )
        for note in self._setup_notes:
            lines += self.renderer().notice(note)
        self.out(lines)
        profile = profiles.get(choice.name)
        if profile is not None and profile.kind == "m365copilot":
            self.notice(
                "sign in once with `ulak auth login` in a terminal before the first message"
            )
        if choice.new and profile is not None and profile.backend == "openai":
            self._offer_probe()

    def _list_models(self, kind: str, settings: Mapping[str, str], key: str) -> list[str] | str:
        """The chat models the API being set up lists, or why it cannot be read (ADR 0033).

        Builds the openai backend for the URL being set up (nothing is
        stored yet) and asks its model list once with the key just typed.
        """
        base = self.cfg
        table = {**base.backends.get("openai", {}), **settings}
        config = dataclasses.replace(
            base,
            core=dataclasses.replace(base.core, backend="openai"),
            backends={**base.backends, "openai": table},
            profile=None,
        )
        factory = self._backend_factory or load_backend
        try:
            backend = factory("openai", config)
            names = getattr(backend, "model_names", None)
            if not callable(names):
                return "this backend has no model list"
            found = names(api_key=key)
        except (UlakError, OSError) as error:
            return printable_error(_error_text(error), self.config)
        return [str(name) for name in found]

    def _offer_probe(self) -> None:
        """Offer one short test request to the API just set up (nothing is sent without yes)."""
        backend = self._backend
        probe = getattr(backend, "probe", None)
        describe = getattr(backend, "probe_description", None)
        if not callable(probe) or not callable(describe) or not self.term.interactive:
            return
        question = f"send one short test request now? {describe()} [y/N]"
        if self.io.choose(question) != "y":
            return
        try:
            result = probe()
        except (UlakError, OSError) as error:
            self.error("test request failed: " + printable_error(str(error), self.config))
            self.notice("/backend sets it up again")
            return
        self.notice(f"test request: {result}")

    def _cmd_theme(self, arguments: list[str]) -> None:
        if not arguments:
            if self.term.interactive:
                self.refresh()
                ui = self._onboard_ui(composer=True)
                ui.composer = ([self._prompt()], 0, 2)
                with self.term.raw():
                    result = onboard.theme_command(ui, self.store, current=self.theme)
                self._apply_theme(result.theme)
                return
            names = ", ".join(onboard.THEME_NAMES)
            self.notice(
                f"Theme: {onboard.theme_label(self.theme)}; /theme NAME with one of {names}"
            )
            return
        wanted = arguments[0].lower()
        if wanted not in onboard.THEME_NAMES or len(arguments) > 1:
            names = ", ".join(onboard.THEME_NAMES)
            self.error(f"unknown theme {' '.join(arguments)}; one of {names}")
            return
        self._apply_theme(wanted)
        self.store.save(theme=wanted)
        lines = self.renderer().command_record(
            f"/theme {wanted}", f"Theme: {onboard.theme_label(wanted)}"
        )
        failed = self.store.failure_notice()
        if failed is not None:
            lines += self.renderer().warning(failed)
        self.out(lines)

    def _cmd_language(self, arguments: list[str]) -> None:
        """`/language`: the language of ulak's screens (owner request I1)."""
        names = ", ".join(i18n.LANGUAGE_NAMES)
        if not arguments:
            if self.term.interactive:
                self.refresh()
                ui = self._onboard_ui(composer=True)
                ui.composer = ([self._prompt()], 0, 2)
                with self.term.raw():
                    onboard.language_command(ui, self.store, current=i18n.language())
                return
            self.notice(
                i18n.tr(
                    "Language: {name}; /language NAME with one of {names}",
                    name=i18n.language_label(i18n.language()),
                    names=names,
                )
            )
            return
        wanted = arguments[0].lower()
        if wanted not in i18n.LANGUAGE_NAMES or len(arguments) > 1:
            self.error(
                i18n.tr(
                    "unknown language {name}; one of {names}", name=" ".join(arguments), names=names
                )
            )
            return
        i18n.set_language(wanted)
        self.store.save(language=wanted)
        lines = self.renderer().command_record(
            f"/language {wanted}",
            i18n.tr("Language: {name}", name=i18n.language_label(wanted)),
        )
        failed = self.store.failure_notice()
        if failed is not None:
            lines += self.renderer().warning(failed)
        self.out(lines)

    def _cmd_limits(self, arguments: list[str]) -> None:
        """`/limits`: the message sizes of the clipboard relay (R2)."""
        if not arguments:
            for line in limits.describe(limits.current(self.cfg)):
                self.notice(line)
            return
        what = arguments[0].lower()
        if what == "measure":
            self._measure_limit(arguments[1:])
            return
        if what not in limits.KEYS:
            self.error(
                "usage: /limits [request|reply VALUE] or /limits measure request|reply [SIZE]"
            )
            return
        if len(arguments) < 2:
            item = limits.current(self.cfg)[what]
            self.notice(f"{item['label']}: {item['value']:,} characters, set by {item['origin']}")
            return
        try:
            value = limits.resolve_value(arguments[1])
        except UlakError as error:
            self.error(str(error))
            return
        self._set_limit(what, value)

    def _set_limit(self, what: str, value: int) -> None:
        try:
            config, path, warning = limits.apply_setting(
                self.cfg, self.backend, self.global_dir, self.root, what, value
            )
        except UlakError as error:
            self.error(printable_error(str(error), self.config))
            return
        self.config = config
        self._reload()
        label = limits.LABELS[what]
        self.out(
            self.renderer().command_record(
                f"/limits {what}", f"{label}: {value:,} characters, saved in {path}"
            )
        )
        if warning is not None:
            self.warning(f"warning: {warning}")

    def _measure_limit(self, arguments: list[str]) -> None:
        """`/limits measure request|reply [SIZE]`: carry a size check to the chat once."""
        what = arguments[0].lower() if arguments else ""
        if what not in limits.KEYS:
            self.error("usage: /limits measure request|reply [SIZE]")
            return
        clipboard = getattr(self.backend, "clipboard", None)
        if self.backend.spec.name != "clipboard" or clipboard is None:
            self.error("the size check goes through the clipboard relay; /backend clipboard first")
            return
        machine = self._active()
        if machine is not None and machine.state.state == "AWAITING_REPLY":
            self.error("a request is waiting for its reply on the clipboard; answer or /new first")
            return
        size: int | None = None
        if len(arguments) > 1:
            try:
                size = limits.resolve_value(arguments[1])
            except UlakError as error:
                self.error(str(error))
                return
        check, amount = limits.build_check(what, size)
        try:
            clipboard.write_text(check)
        except ClipboardError as error:
            self.error(f"cannot write the clipboard: {error}")
            return
        self.notice(
            f"the size check ({len(check):,} characters) is on the clipboard: paste it into the "
            "model's chat as a new message and send it, then copy the model's whole reply"
        )
        while True:
            answer = self.io.ask("press Enter when the reply is copied, or type q to cancel")
            if answer is None or answer.strip().lower().startswith("q"):
                self.notice("size check cancelled; nothing changed")
                return
            try:
                result = limits.measure_result(what, check, amount, clipboard.read_text())
            except (UlakError, ClipboardError) as error:
                self.error(str(error))
                continue
            break
        key = limits.KEYS[what]
        self.notice(f"{result.message}; suggested {key} = {result.suggested:,}")
        if self.io.choose(f"use {result.suggested:,} for the {limits.LABELS[what]}? [y/N]") == "y":
            self._set_limit(what, result.suggested)

    def _cmd_init(self, arguments: list[str]) -> None:
        self._subcommand(["init"])
        self.notice("restart ulak to use a new ulak.toml")

    def _cmd_help(self, arguments: list[str]) -> None:
        lines: list[str] = []
        for command in slash.COMMANDS:
            head = f"/{command.name}" + (f" {command.args}" if command.args else "")
            lines.append(f"  {head:<36} {i18n.tr(command.help)}")
        lines.append("")
        lines += [
            "  " + i18n.tr(line)
            for line in (
                "Type a question or a task and press Enter to send it.",
                "/ opens the command list; Tab completes, Esc closes it and keeps your text.",
                "While a request waits: Esc pauses, Enter on an empty line watches again.",
                "Ctrl+D on an empty line or Ctrl+C twice leaves.",
                "Work mode (/mode) and Approval (/approval) are separate settings.",
            )
        ]
        self.out(lines)

    def _subcommand(self, argv: list[str], *, only_session: str | None = None) -> None:
        """Run `ulak <argv>` in process with --no-input and show what it printed.

        `only_session` limits `undo` to that session (not a command-line
        option: the shell sets it on the parsed arguments).
        """
        from ulak.cli import build_parser

        config = self.cfg
        prefix = ["--root", str(self.root), "--no-input"]
        clipboard_file = getattr(self.args, "clipboard_file", None)
        if clipboard_file:
            prefix += ["--clipboard-file", str(clipboard_file)]
        if self.verbose:
            prefix.append("--verbose")
        captured = io.StringIO()
        with contextlib.redirect_stdout(captured), contextlib.redirect_stderr(captured):
            try:
                parser = build_parser(config.core.plugins)
                parsed = parser.parse_args([*prefix, *argv])
                if only_session is not None:
                    parsed.only_session = only_session
                handler = getattr(parsed, "handler", None)
                if callable(handler):
                    handler(parsed)
            except SystemExit:
                pass
        lines = [line for line in captured.getvalue().splitlines() if line != AUTO_APPROVAL_WARNING]
        self.out(lines)


# Helpers


def _turn(machine: StepMachine) -> str:
    submission = machine.state.submission
    return submission.turn_id if submission is not None else f"t{machine.state.turn}"


def _rewind_messages(machine: StepMachine) -> list[tuple[int, str]]:
    """(seq, text) of the user messages `/rewind` can go back to, oldest first."""
    if not machine.state.conversation:
        return []
    events = list(machine.session.events())
    hidden = rewound_seqs(events)
    return [
        (event["seq"], _without_image_line(str(event.get("text", ""))))
        for event in events
        if event.get("type") == "user_message"
        and isinstance(event.get("seq"), int)
        and event["seq"] not in hidden
    ]


def _first_line(text: str, width: int = 60) -> str:
    """The first non-empty line of `text`, cut to `width` characters."""
    line = next((part.strip() for part in text.splitlines() if part.strip()), "")
    if not line:
        return "(images only)"
    return line if len(line) <= width else line[: width - 3].rstrip() + "..."


def _last_seq(session: Session) -> int:
    seq = 0
    for event in session.events():
        value = event.get("seq")
        if isinstance(value, int):
            seq = max(seq, value)
    return seq


def _recorded_message(machine: StepMachine) -> str | None:
    """The user's message as the machine recorded it (redacted), or None."""
    state = machine.state
    if state.state == "NEW":
        return state.task or None
    message = getattr(state, "user_message", None)
    return message if isinstance(message, str) and message else None


def _has_plan(reply: ModelReply | None) -> bool:
    return reply is not None and any(isinstance(action, PlanText) for action in reply.actions)


def _other_turn(machine: StepMachine, text: str, turn: str) -> bool:
    """`text` is a reply that names another turn (`@@ REPLY t5` while t3 waits).

    The shell ignores it without a word and without an event (the owner's
    decision for U1: like ulak's own request, it is not the reply the user
    is about to copy).
    """
    codec = machine.backend.codec
    if getattr(codec, "name", None) != "text":
        return False
    try:
        reply = codec.parse(RawReply(text=text, message=None, usage=None), None)
    except UlakError:
        return False
    return reply.reply_to is not None and reply.reply_to != turn


def _rejected_reason(machine: StepMachine) -> str | None:
    """The reason of the last event when it is a `reply_rejected`, else None."""
    last: dict[str, Any] | None = None
    for event in machine.session.events():
        last = event
    if last is None or last.get("type") != "reply_rejected":
        return None
    reason = last.get("reason")
    return reason if isinstance(reason, str) else None


def _shell_text(message: str) -> str:
    for old, new in _SHELL_WORDS:
        message = message.replace(old, new)
    return message


def _error_text(error: BaseException) -> str:
    if isinstance(error, OSError) and not isinstance(error, UlakError):
        where = f" ({error.filename})" if error.filename else ""
        return f"{error.strerror or error}{where}"
    return str(error)


def _with_approval(config: Config, approval: ApprovalMode) -> Config:
    commands = dataclasses.replace(config.commands, approval=approval)
    return dataclasses.replace(config, commands=commands)

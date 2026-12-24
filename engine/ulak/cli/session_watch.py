"""`ulak watch`: the clipboard poller and the checks for a reply.

DESIGN.md 6.3, 8.1, 8.2 and PLAN.md task M1.14. The poller and the reply
checks are shared with the terminal shell and the web interface. Split
out of ulak/cli/commands_session.py.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import os
import re
import sys
import time
from collections.abc import Callable, Iterator, Mapping
from typing import Any, TextIO

from ulak.backends.base import Backend
from ulak.cli import output
from ulak.cli.session_context import (
    EXIT_WAITING,
    UsageError,
    _backend,
    _Context,
    _open,
    _require_session,
)
from ulak.cli.session_driver import (
    _WRITE_ONLY_CLIPBOARDS,
    THEN_WATCH,
    _Driver,
    _machine,
    _overrides,
)
from ulak.cli.session_terminal import TerminalIO, printable_error
from ulak.cli.term import MsvcrtLike, _load_msvcrt
from ulak.core import config as config_module
from ulak.core.loop import StepMachine, request_copy
from ulak.core.session import FINISHED_STATES
from ulak.core.types import UlakError
from ulak.platform.clipboard import Clipboard, ClipboardError, ClipboardUnavailable

# `[backends.clipboard] poll_ms` (DESIGN.md 14), for a backend that has no
# such option.
DEFAULT_POLL_MS = 700

# The closing line after a final answer read from the clipboard (PLAN.md
# M1.T14): the reply stays there unless `clear_after_consume` is on, and the
# M1.R trial saw a finished reply pasted into the chat again.
NOTHING_TO_PASTE = (
    "nothing to paste: the clipboard still holds the model's reply; do not paste it into the chat"
)


def reply_left_on_clipboard(backend: Backend) -> bool:
    """A consumed reply stays on the clipboard: a relay backend without `clear_after_consume`.

    The transport attributes are duck typed (DESIGN.md 4): a transport
    without a `clipboard` keeps no reply there.
    """
    if not backend.spec.asynchronous:
        return False
    transport = backend.transport
    return hasattr(transport, "clipboard") and not getattr(transport, "clear_after_consume", False)


# Watch (DESIGN.md 6.3, 8.1, 8.2)

# docs/protocol.md 1.6 steps 1 to 3, as the codec applies them: zero-width
# characters and the byte order mark removed anywhere, no-break spaces made
# ordinary spaces.
_PROTOCOL_CHARS = str.maketrans(
    {"\u200b": None, "\u200c": None, "\u200d": None, "\ufeff": None, "\u00a0": " "}
)


# A line whose first non-blank characters are `@@` (docs/protocol.md 1.1).
_AT_LINE = re.compile(r"[ \t]*@@")


# A `@@ REPLY` line (docs/protocol.md 1.2): a request has none.
_REPLY_LINE = re.compile(r"[ \t]*@@[ \t]+REPLY\b")
# A `@@ WAITING` line: the acknowledgement of one part (docs/protocol.md 2.3).
_WAITING_LINE = re.compile(r"[ \t]*@@[ \t]+WAITING\b")


def _protocol_lines(text: str) -> list[str]:
    """The lines of `text` after the docs/protocol.md 1.6 normalisation."""
    return text.replace("\r\n", "\n").replace("\r", "\n").translate(_PROTOCOL_CHARS).split("\n")


def has_at_line(text: str) -> bool:
    """True when some line of `text` starts with `@@` (after blanks).

    The line is checked after the normalisation the codec applies
    (docs/protocol.md 1.6), so `@@ DONE` with U+200B between the two `@`
    counts, as it does for `go`.
    """
    return any(_AT_LINE.match(line) for line in _protocol_lines(text))


def _request_copy(machine: StepMachine, text: str) -> bool:
    """`text` is a changed copy of ulak's own request alone (watch only).

    `watch` acts without a command from the user, so it ignores such a copy
    silently (`loop.request_copy`: the title line of a request of this
    session, a part header, or only lines of the placed parts). The request
    of another session, or a request together with a reply, goes through
    the `go` logic, which refuses it once with a message, so that the user
    learns what is wrong.
    """
    has_reply = any(_REPLY_LINE.match(line) for line in _protocol_lines(text))
    found = request_copy(text, machine.session.id, machine.state.submission, has_reply_id=has_reply)
    return found is not None and found.kind == "own"


def _digest(text: str) -> str:
    # surrogatepass: Windows clipboard text can hold a lone UTF-16 surrogate.
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


class _Snapshot(Clipboard):
    """The clipboard as `watch` read it: reads give that text, writes go through.

    Installed as the relay transport's clipboard while `watch` handles one
    change, so the transport and the step machine see exactly the text that
    was checked for `@@` lines: text the user copies in between (a
    password) is never read as a reply.
    """

    def __init__(self, inner: Clipboard, text: str) -> None:
        self.inner = inner
        self.text = text
        self.name = inner.name

    def read_text(self) -> str:
        return self.text

    def write_text(self, text: str) -> None:
        self.inner.write_text(text)
        self.text = text

    def clear(self) -> None:
        self.inner.clear()
        self.text = ""

    def sequence(self) -> int | None:
        return self.inner.sequence()


@contextlib.contextmanager
def reading_snapshot(transport: Any, text: str) -> Iterator[None]:
    """`transport.clipboard` (duck typed, DESIGN.md 4) as a snapshot of `text`."""
    inner = getattr(transport, "clipboard", None)
    if inner is None:
        yield
        return
    transport.clipboard = _Snapshot(inner, text)
    try:
        yield
    finally:
        transport.clipboard = inner


def own_message(machine: StepMachine) -> bool:
    """The text on the (snapshot) clipboard is ulak's own request (D 8.2)."""
    submission = machine.state.submission
    if submission is None:
        return False
    return machine.backend.transport.collect(submission) is None


def _watch_context(machine: StepMachine, out: TextIO, verbose: bool) -> _Context:
    io = machine.io
    if not isinstance(io, TerminalIO):
        # A machine built with another UserIO (tests): the driver's hooks and
        # the ADR 0025 hint need a TerminalIO; it never asks anything.
        io = TerminalIO(sys.stdin, out=out, prompts=sys.stderr, interactive=False)
    return _Context(
        root=machine.builder.root,
        global_dir=config_module.global_config_dir(os.environ, sys.platform),
        config=machine.builder.config,
        io=io,
        out=out,
        registry=machine.tools,
        verbose=verbose,
    )


def watch(
    machine: StepMachine,
    clipboard: Clipboard,
    poll_ms: int,
    stop: Callable[[], bool],
    *,
    out: TextIO | None = None,
    verbose: bool = False,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Poll `clipboard` and run the `go` logic when a reply appears (DESIGN.md 6.3, 8.1).

    While the session waits for a reply, every `poll_ms` milliseconds:
    when `clipboard.sequence()` gives a number (Windows), the clipboard is
    read only after that number changed; otherwise it is read and its
    SHA-256 compared with the last one. Changed text without any `@@` line
    is ignored without a word and never stored (D 8.2: the clipboard may
    hold a password), and so is ulak's own request, also in a changed
    copy (`_request_copy`). Text with blocks but no `@@ REPLY` line is
    applied only after the user says yes (`unmarked_reply`). Any other
    changed text goes through the `go` logic once, which prints what `go`
    prints. In
    the states NEW and APPLIED the `go` logic prepares and places the next
    request first.

    Returns the exit code `go` would give for everything done while
    watching, when the session is DONE or STOPPED, when `stop()` returns
    True (checked before every poll), when the session needs the user (a
    question nobody answered) or when the backend failed. When a reply
    finished the session (DONE or STOPPED) and the clipboard still holds
    it, `NOTHING_TO_PASTE` is the last line (PLAN.md M1.T14). A clipboard that
    cannot be read is warned about once and polled again. `out` defaults to
    stdout; `sleep` is for tests.
    """
    driver = _Driver(_watch_context(machine, out or sys.stdout, verbose), machine)
    driver.then = THEN_WATCH
    transport = machine.backend.transport

    def read_failed(error: ClipboardError) -> None:
        output.warn(
            "warning: cannot read the clipboard; trying again: "
            + printable_error(str(error), machine.builder.config)
        )

    poller = ClipboardPoller(clipboard, read_failed)
    while True:
        state = machine.state.state
        if state in FINISHED_STATES or stop():
            return driver.exit_code()
        if state != "AWAITING_REPLY":
            # NEW, APPLIED, NEEDS_USER: prepare and place the next request.
            driver.go(None)
            if driver.failed or machine.state.state != "AWAITING_REPLY":
                return driver.exit_code()
            continue
        text = poller.poll()
        if text is not None and reply_candidate(machine, text):
            submission = machine.state.submission
            turn = submission.turn_id if submission is not None else "the open request"
            if unmarked_reply(machine, text) and (
                machine.io.confirm(unmarked_reply_question(turn)) is not True
            ):
                sleep(poll_ms / 1000)
                continue
            with reading_snapshot(transport, text):
                if not own_message(machine):
                    driver.go(None)
            if machine.state.state in FINISHED_STATES and reply_left_on_clipboard(machine.backend):
                driver.ctx.say(NOTHING_TO_PASTE)
            # Finished, a question nobody answered, or a failure.
            if driver.failed or machine.state.state != "AWAITING_REPLY":
                return driver.exit_code()
        sleep(poll_ms / 1000)


class ClipboardPoller:
    """The change detection of `watch` (DESIGN.md 8.1), shared with the shell.

    `poll()` returns the clipboard text when it changed since the last
    poll, else None. When `clipboard.sequence()` gives a number (Windows),
    the clipboard is read only after that number changed; otherwise it is
    read and its SHA-256 compared with the last one. Only the hash is
    kept, never the text. A ClipboardError (another program holds the
    clipboard) calls `on_error` once until a read succeeds again;
    ClipboardUnavailable is raised.
    """

    def __init__(self, clipboard: Clipboard, on_error: Callable[[ClipboardError], None]) -> None:
        self.clipboard = clipboard
        self.on_error = on_error
        self.last_sequence: int | None = None
        self.last_digest: str | None = None
        self.read_failed = False

    def poll(self) -> str | None:
        from ulak.core.licensing import get_license_gate

        # Check even when the sequence is unchanged: an idle relay can expire.
        # Keep licensing outside the transient clipboard-error retry path.
        get_license_gate().require("clipboard")
        sequence = self.clipboard.sequence()
        if sequence is not None and sequence == self.last_sequence:
            return None
        try:
            text = self.clipboard.read_text()
        except ClipboardUnavailable:
            raise
        except ClipboardError as error:
            # Another program may hold the clipboard (Windows); poll again.
            if not self.read_failed:
                self.on_error(error)
            self.read_failed = True
            return None
        self.read_failed = False
        self.last_sequence = sequence
        digest = _digest(text)
        if digest == self.last_digest:
            return None
        self.last_digest = digest
        return text


def unmarked_reply(machine: StepMachine, text: str) -> bool:
    """Watched text with ulak blocks but no `@@ REPLY` line (docs/protocol.md 1.2).

    Watching acts without a command from the user, so such text, which may
    be a part of a reply copied by mistake, is applied only when the user
    says so (ADR 0027 open point 1, decided 2026-10-25). `ulak go`,
    `ulak apply` and a reply pasted into `ulak gui` take it as before.
    False while parts of the request remain (a reply with a sentinel line
    is then a WAITING, and text without one gets the step machine's
    parts-left question, docs/protocol.md 2.3) and for text whose only
    `@@` lines are WAITING.
    """
    submission = machine.state.submission
    if submission is not None and submission.part_index < len(submission.parts):
        return False
    lines = [line for line in _protocol_lines(text) if _AT_LINE.match(line)]
    if any(_REPLY_LINE.match(line) for line in lines):
        return False
    return not all(_WAITING_LINE.match(line) for line in lines)


def unmarked_reply_question(turn: str) -> str:
    """The question about text that `unmarked_reply` holds; it shows none of the text."""
    return (
        f"the clipboard holds ulak blocks but no `@@ REPLY {turn}` line, so it may be only "
        f"a part of a reply; apply it as the reply to {turn}? [y/N]"
    )


def reply_candidate(machine: StepMachine, text: str) -> bool:
    """Changed clipboard text that goes through the `go` logic (D 8.2).

    False for text without any `@@` line (it may be a password: ignored
    without a word and never stored) and for a copy of ulak's own request
    (`_request_copy`).
    """
    return has_at_line(text) and not _request_copy(machine, text)


class _KeyStop:
    """The stop callback of `ulak watch`: true once the user typed q.

    Windows console: the q key alone (msvcrt). POSIX terminal: a line
    holding q (select on stdin, so the poll never blocks). Standard input
    that is not a terminal is never read; Ctrl+C stops watching anywhere.
    `msvcrt_module` selects the console branch with that module (tests
    pass a scripted one on every platform); by default Windows loads
    msvcrt and other platforms read lines.
    """

    def __init__(self, stdin: TextIO, *, msvcrt_module: MsvcrtLike | None = None) -> None:
        self.stdin = stdin
        self.stopped = False
        self._msvcrt = msvcrt_module
        self._console = msvcrt_module is not None or sys.platform == "win32"
        try:
            self.enabled = stdin.isatty()
        except (OSError, ValueError, AttributeError):
            self.enabled = False

    @property
    def hint(self) -> str:
        if not self.enabled:
            return "press Ctrl+C to stop"
        if self._console:
            return "press q or Ctrl+C to stop"
        return "type q and Enter, or press Ctrl+C, to stop"

    def __call__(self) -> bool:
        if self.enabled and self._typed_q():
            self.stopped = True
        return self.stopped

    def _typed_q(self) -> bool:
        if self._console:
            if self._msvcrt is None:
                self._msvcrt = _load_msvcrt()
            typed = False
            while self._msvcrt.kbhit():
                typed = self._msvcrt.getwch() in ("q", "Q") or typed
            return typed
        import select

        try:
            ready, _, _ = select.select([self.stdin], [], [], 0)
        except (OSError, ValueError):
            self.enabled = False
            return False
        if not ready:
            return False
        line = self.stdin.readline()
        if not line:
            self.enabled = False  # end of input: nothing more to read
            return False
        return line.strip().casefold() == "q"


def _poll_ms(backend: Backend) -> int:
    options = getattr(backend, "options", None)
    value = options.get("poll_ms") if isinstance(options, Mapping) else None
    if isinstance(value, int) and not isinstance(value, bool) and value >= 1:
        return value
    return DEFAULT_POLL_MS


# The slowest poll of `ulak watch` when every poll starts powershell.exe.
POWERSHELL_POLL_MS = 2000


def watch_poll_ms(
    clipboard: Clipboard, poll_ms: int, *, explicit: bool = False
) -> tuple[int, str | None]:
    """The poll interval for `clipboard` and a warning to print, if any (M1.F audit).

    The PowerShell fallback (DESIGN.md 8.8) has no sequence number, so
    every poll starts powershell.exe; while `poll_ms` is the default it is
    polled every `POWERSHELL_POLL_MS` instead, and the user is told why. A
    `poll_ms` the user set (`explicit`) is kept, with the same warning.
    """
    resolve = getattr(clipboard, "resolve", None)
    try:
        actual = resolve() if callable(resolve) else clipboard
    except UlakError:
        return poll_ms, None
    if getattr(actual, "name", None) != "powershell":
        return poll_ms, None
    interval = poll_ms if explicit else max(poll_ms, POWERSHELL_POLL_MS)
    why = "as `poll_ms` sets" if explicit else "unless `poll_ms` is set"
    return interval, (
        f"warning: the clipboard is read through powershell.exe (the fallback), which watch "
        f"starts for every poll; it polls every {interval} ms ({why}); `ulak go` after each "
        "copy starts it once per reply"
    )


def _check_readable(clipboard: Clipboard) -> None:
    """Refuse a clipboard that `watch` could never read.

    A write-only clipboard raises ClipboardError on every read, which
    `watch` would take for a clipboard held by another program and poll
    forever. The system clipboard of the clipboard backend is chosen on
    first use; `resolve()` (duck typed, DESIGN.md 4) chooses it here, and
    raises ClipboardUnavailable as `go` would.
    """
    resolve = getattr(clipboard, "resolve", None)
    actual = resolve() if callable(resolve) else clipboard
    if getattr(actual, "name", None) in _WRITE_ONLY_CLIPBOARDS:
        raise UsageError(
            f"ulak watch needs a clipboard it can read; the {actual.name} clipboard can only "
            "be written; use --clipboard-file PATH (or [backends.clipboard] file), or "
            "`ulak apply --stdin` for each reply"
        )


def run_watch(args: argparse.Namespace) -> int:
    """`ulak watch`: `go` whenever a reply appears on the clipboard (DESIGN.md 6.3, 8.1)."""
    ctx = _open(args)
    session = _require_session(ctx, args)
    if session is None:
        return EXIT_WAITING
    backend = _backend(ctx, session.state.backend)
    clipboard = getattr(backend.transport, "clipboard", None)
    if clipboard is None:
        raise UsageError(
            f"ulak watch needs a relay backend such as clipboard; session {session.id} uses "
            f"{session.state.backend}; run `ulak go`"
        )
    _check_readable(clipboard)
    explicit = ctx.config.origins.get(f"backends.{backend.spec.name}.poll_ms", "default")
    poll_ms, note = watch_poll_ms(clipboard, _poll_ms(backend), explicit=explicit != "default")
    if note is not None:
        output.warn(note)
    machine = _machine(ctx, session, backend, _overrides(args))
    key = _KeyStop(sys.stdin)
    ctx.say(f"watching the clipboard every {poll_ms} ms for session {session.id}; {key.hint}")
    code = watch(machine, clipboard, poll_ms, key, out=ctx.out, verbose=ctx.verbose)
    if key.stopped:
        ctx.say("stopped watching; the session state is kept; run `ulak watch` or `ulak go`")
    return code

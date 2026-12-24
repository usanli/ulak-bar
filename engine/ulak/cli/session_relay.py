"""The relay commands: ask, plan, edit, auto, go, apply, next and answer.

They start or continue a session, consume a reply, and prepare and
place the next request (DESIGN.md 8.1 to 8.3, 11.2). Split out of
ulak/cli/commands_session.py.
"""

from __future__ import annotations

import argparse
import dataclasses
import os
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ulak.backends import available, load
from ulak.backends.base import Backend, RenderedRequest, Submission
from ulak.cli import output
from ulak.cli.session_context import (
    EXIT_OK,
    EXIT_WAITING,
    UsageError,
    _backend,
    _Context,
    _open,
    _require_session,
    _task_excerpt,
    start_baseline,
)
from ulak.cli.session_driver import (
    THEN_APPLY,
    _Driver,
    _machine,
    _overrides,
    _part_size,
    _state_text,
    _write_only,
    request_line,
)
from ulak.cli.session_terminal import left_out_line, terminal_line
from ulak.core.context.builder import OUTLINE_PARTIAL
from ulak.core.context.ledger import Ledger
from ulak.core.loop import Prepared, TickOverrides, action_types, turn_limits
from ulak.core.policy import PathPolicy
from ulak.core.redact.rules import SECRET_FILE_PATTERNS
from ulak.core.session import FINISHED_STATES, Session
from ulak.core.types import ConfigError, Mode, PolicyRefusal, UlakError
from ulak.platform import fileops
from ulak.platform.clipboard import MemoryClipboard

# The codec's hint in a part that holds a file's outline instead of the
# file (ulak/codecs/text_protocol.py, ADR 0023). The step machine reads the
# same text (ulak/core/loop.py) when it records such a file in the ledger.
_OUTLINE_HINT = "This file is too large for one part of this message"


_HTML = str.maketrans({"&": "&amp;", "<": "&lt;", ">": "&gt;"})


_FENCE = re.compile(r"^[ \t]*(?P<marks>`{3,}|~{3,})(?P<info>.*)$")


def _note_unfinished(ctx: _Context, new_id: str) -> None:
    """At the start of a session: name another session that is still unfinished."""
    types = action_types(ctx.registry)
    for summary in Session.list_sessions(ctx.root, action_types=types):
        if summary.id == new_id or summary.state in FINISHED_STATES:
            continue
        try:
            other = Session.load(ctx.root, summary.id, action_types=types)
        except UlakError:
            continue
        ctx.say(
            terminal_line(
                f"note: session {other.id} ({other.state.mode}) is unfinished ("
                f"{_state_text(other)}; task: {_task_excerpt(other.state.task)}); `ulak go` "
                f"continues the new session from now on; `ulak resume {other.id}` returns to "
                "the other one"
            )
        )
        return


def _replace_clipboard(backend: Backend, text: str = "") -> MemoryClipboard | None:
    """Give the relay transport an in-memory clipboard for this invocation.

    For `apply --from-file`, `apply --stdin`, `next --print` and `next
    --to-file`: the system clipboard is neither read nor written. None
    when the backend has no clipboard.
    """
    transport = backend.transport
    if not hasattr(transport, "clipboard"):
        return None
    memory = MemoryClipboard(text)
    transport.clipboard = memory
    return memory


# Commands


def _cli_values(args: argparse.Namespace) -> dict[str, Any]:
    values: dict[str, Any] = {}
    if args.backend:
        values["core.backend"] = args.backend
    if getattr(args, "script", None):
        values["backends.fake.script"] = args.script
    if getattr(args, "record", None):
        values["backends.fake.record"] = args.record
    return values


def _read_task_file(path: str) -> str:
    try:
        data = Path(path).read_bytes()
    except OSError as error:
        raise UlakError(f"cannot read the plan file {path}: {error.strerror or error}") from None
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise UlakError(
            f"the plan file {path} is not UTF-8 ({error.reason} at byte {error.start})"
        ) from None


def _session_pins(ctx: _Context, raw_pins: Sequence[str]) -> list[str]:
    """`--pin` values as paths relative to the repository root.

    A value is read relative to the current directory, as every other
    path on the command line, and must name a file inside the root that
    the path policy lets ulak read (D 11.1: not protected, not on the
    never-send list); anything else is a usage error. A file that does not
    exist yet is kept with a warning: once it exists it goes out as a pin.
    """
    if not raw_pins:
        return []
    secrets = (*SECRET_FILE_PATTERNS, *ctx.config.redact.extra_secret_files)
    policy = PathPolicy(ctx.root, ctx.config.core.protected_paths, secrets)
    root = Path(os.path.realpath(ctx.root))
    cwd = Path.cwd()
    pins: list[str] = []
    for raw in raw_pins:
        given = Path(os.path.abspath(cwd / raw))
        # The directory is resolved, the last segment is kept, so that a
        # pinned link is judged by the policy and not by where it points.
        where = Path(os.path.realpath(given.parent)) / given.name
        try:
            rel = where.relative_to(root)
        except ValueError:
            raise UsageError(f"--pin {raw}: not inside the repository root {ctx.root}") from None
        try:
            resolved = policy.resolve(rel.as_posix())
        except PolicyRefusal as refusal:
            raise UsageError(f"--pin {raw}: {refusal}") from None
        if resolved.rel == "." or os.path.isdir(resolved.abs):
            raise UsageError(f"--pin {raw}: is a directory; pin files")
        if not os.path.lexists(resolved.abs):
            output.warn(terminal_line(f"warning: pinned file {resolved.rel} does not exist (yet)"))
        if resolved.rel not in pins:
            pins.append(resolved.rel)
    return pins


def run_start(args: argparse.Namespace) -> int:
    """ask, plan, edit, auto: create the session and run `go` (DESIGN.md 6.3, 8.1)."""
    mode: Mode = args.start_mode
    if (args.task is None) == (args.from_plan is None):
        raise UsageError(f"ulak {mode} needs exactly one of TASK or --from-plan PATH")
    ctx = _open(args, cli=_cli_values(args))
    task = args.task if args.task is not None else _read_task_file(args.from_plan)
    if not task.strip():
        raise UsageError("the task is empty")
    pinned = _session_pins(ctx, args.pin)
    name = ctx.config.core.backend
    if args.backend and all(spec.name != name for spec in available(ctx.config.core.plugins)):
        # A name on the command line is a usage error (exit 2); load says why.
        try:
            load(name, ctx.config)
        except ConfigError as error:
            raise UsageError(str(error)) from None
    backend = _backend(ctx, name)
    max_iterations, max_turns = turn_limits(ctx.config, args.max_iterations, args.max_turns)
    session = Session.create(
        ctx.root,
        mode=mode,
        backend=name,
        task=task,
        max_iterations=max_iterations,
        max_turns=max_turns,
        dry_run=args.dry_run,
        pinned=pinned,
    )
    ctx.say(f"session {session.id} mode {mode} backend {name}")
    start_baseline(ctx.root, ctx.config, session, ctx.say)
    _note_unfinished(ctx, session.id)
    machine = _machine(ctx, session, backend, _overrides(args))
    driver = _Driver(ctx, machine)
    # `--max-turns` of a start command is the session's turn limit (D 6.5,
    # replies), not the per-run bound of `ulak go --max-turns`.
    driver.go(None)
    return driver.exit_code()


def run_go(args: argparse.Namespace) -> int:
    ctx = _open(args)
    session = _require_session(ctx, args)
    if session is None:
        return EXIT_WAITING
    backend = _backend(ctx, session.state.backend)
    driver = _Driver(ctx, _machine(ctx, session, backend, _overrides(args)))
    driver.go(args.max_turns)
    return driver.exit_code()


def _read_reply(args: argparse.Namespace) -> str | None:
    if args.from_file:
        try:
            data = Path(args.from_file).read_bytes()
        except OSError as error:
            raise UlakError(
                f"cannot read the reply file {args.from_file}: {error.strerror or error}"
            ) from None
        where = f"the reply file {args.from_file}"
    elif args.stdin:
        data = sys.stdin.buffer.read()
        where = "the reply on standard input"
    else:
        return None
    try:
        # User-supplied: a byte order mark from an editor or PowerShell is dropped.
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise UlakError(f"{where} is not UTF-8 ({error.reason} at byte {error.start})") from None


def run_apply(args: argparse.Namespace) -> int:
    """Consume and apply only; the machine stops in APPLIED (DESIGN.md 6.3, 19 item 28).

    With `--stdin` the reply is on stdin, so stdin answers no question: not
    the approval of the project file (D 14.1), not a confirmation (DESIGN.md
    19 item 10). Text the model wrote must never answer a safety prompt.
    """
    ctx = _open(args, prompts=not args.stdin)
    session = _require_session(ctx, args)
    if session is None:
        return EXIT_WAITING
    if session.state.state == "NEW":
        ctx.say(
            f"session {session.id} has not sent a request yet, so there is no reply to "
            "apply; run `ulak next` or `ulak go`"
        )
        return EXIT_WAITING
    backend = _backend(ctx, session.state.backend)
    text = _read_reply(args)
    if text is not None and _replace_clipboard(backend, text) is None:
        raise UsageError(
            f"--from-file and --stdin need a relay backend such as clipboard; session "
            f"{session.id} uses {session.state.backend}"
        )
    if text is not None and session.state.state == "APPLIED":
        # The reply of the last request is applied and no next request was
        # prepared, so there is nothing this text can answer yet. Said after
        # the relay check, so that an API session gets only the usage error.
        ctx.say(
            "the reply given was not read: the last reply was applied and the next request "
            "is not prepared yet; run `ulak next` first"
        )
    driver = _Driver(
        ctx, _machine(ctx, session, backend, _overrides(args)), from_clipboard=text is None
    )
    outcome = driver.tick(prepare_next=False)
    if text is not None and isinstance(outcome, Prepared):
        ctx.say(
            "that part went to no clipboard because the reply came from "
            + ("standard input" if args.stdin else "a file")
            + "; run `ulak next` (or `ulak next --print`) to get it"
        )
    return driver.exit_code()


def _emit(ctx: _Context, args: argparse.Namespace, submission: Submission | None) -> None:
    """`next --print` and `next --to-file`: the part just placed, instead of the clipboard."""
    if submission is None or not submission.parts:
        return
    index = min(max(submission.part_index, 1), len(submission.parts)) - 1
    text = submission.parts[index]
    if args.print_request:
        sys.stdout.write(text if text.endswith("\n") else text + "\n")
        sys.stdout.flush()
    if args.to_file:
        path = Path(args.to_file)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fileops.atomic_write_bytes(path, text.encode("utf-8", "backslashreplace"))
        except OSError as error:
            raise UlakError(f"cannot write {path}: {error.strerror or error}") from None
        ctx.say(f"request written to {path}")


def run_next(args: argparse.Namespace) -> int:
    """Prepare the next request, or place the current one again (DESIGN.md 6.2 step 6, 8.3)."""
    to_terminal = bool(args.print_request)
    ctx = _open(args, out=sys.stderr if to_terminal else None)
    session = _require_session(ctx, args)
    if session is None:
        return EXIT_WAITING
    backend = _backend(ctx, session.state.backend)
    transport = backend.transport
    if args.max_chars is not None:
        if not hasattr(transport, "max_chars"):
            raise UsageError(
                f"--max-chars needs a relay backend such as clipboard; session {session.id} "
                f"uses {session.state.backend}"
            )
        transport.max_chars = args.max_chars
    elsewhere = bool(args.print_request or args.to_file)
    if elsewhere:
        _replace_clipboard(backend)
    if session.state.state == "AWAITING_REPLY":
        return _place_again(ctx, args, session, backend)
    driver = _Driver(ctx, _machine(ctx, session, backend, TickOverrides()))
    if elsewhere:
        driver.then = THEN_APPLY
    outcome = driver.tick()
    if isinstance(outcome, Prepared) and elsewhere:
        _emit(ctx, args, driver.machine.state.submission)
    return driver.exit_code()


def _place_again(
    ctx: _Context, args: argparse.Namespace, session: Session, backend: Backend
) -> int:
    """`ulak next` while waiting: the current request again, re-split with --max-chars.

    The parts are rebuilt from the turn's `request.txt` (the rendered,
    redacted text that was placed), not rendered again: the ledger already
    counts the request as sent, so a new rendering would differ.
    """
    state = session.state
    submission = state.submission
    if submission is None:
        raise UlakError(
            f"session {session.id}: state AWAITING_REPLY has no submission; run "
            "`ulak new-chat` to start over in a new chat"
        )
    turn = submission.turn_id
    transport = backend.transport
    place_again = getattr(transport, "place_again", None)
    if not callable(place_again):
        if args.print_request or args.to_file:
            _emit(ctx, args, submission)
            return EXIT_OK
        ctx.say(f"the request for {turn} is prepared; run `ulak go` to send it")
        return EXIT_WAITING
    size = _part_size(session, turn)
    on_clipboard = submission.fingerprint
    if args.max_chars is not None:
        submission = _resplit(session, transport, submission, size)
    placed = place_again(submission)
    assert isinstance(placed, Submission)
    if args.print_request or args.to_file:
        # The system clipboard was not written and still holds the part
        # placed before; keep its fingerprint, so that `go` still sees
        # ulak's own message there (D 8.2), whatever the new split is. A
        # part of the new split copied there is recognised as well
        # (`collect` also checks the parts placed so far).
        placed = dataclasses.replace(placed, fingerprint=on_clipboard)
    record_placed(session, placed)
    number = placed.part_index
    if args.print_request or args.to_file:
        _emit(ctx, args, placed)
    then = (
        THEN_APPLY
        if args.print_request or args.to_file or _write_only(backend)
        else "then run: ulak go"
    )
    ctx.say(request_line(Prepared(turn, len(placed.parts), size, number), backend.spec.unit, then))
    left_out = left_out_line(session, turn)
    if left_out is not None and number <= 1:
        ctx.say(left_out)
    return EXIT_OK


def record_placed(session: Session, placed: Submission) -> None:
    """A part placed again: the state, its part file and a `part_placed` event, saved."""
    turn = placed.turn_id
    session.state.submission = placed
    number = placed.part_index
    ref = session.write_text_artifact(turn, f"part-{number}.txt", placed.parts[number - 1])
    session.append_event("part_placed", turn=turn, part=number, of=len(placed.parts), file=ref)
    session.save_state()


def request_sections(text: str) -> list[str]:
    """The sections of a rendered request, cut at blank lines outside fences.

    `"\\n\\n".join(sections) + "\\n"` gives `text` back (for a text that ends
    with one line end). A file's content stays in one section with its
    header, so the splitter can replace a file that does not fit in a part
    by its outline (ADR 0023).
    """
    body = text.removesuffix("\n")
    sections: list[str] = []
    current: list[str] = []
    fence: str | None = None
    for line in body.split("\n"):
        match = _FENCE.match(line)
        if fence is None:
            if match is not None:
                fence = match.group("marks")
            elif line == "" and current:
                sections.append("\n".join(current))
                current = []
                continue
        elif (
            match is not None
            and match.group("marks")[0] == fence[0]
            and len(match.group("marks")) >= len(fence)
            and not match.group("info").strip()
        ):
            fence = None
        current.append(line)
    if current:
        sections.append("\n".join(current))
    return sections


def _resplit(session: Session, transport: Any, submission: Submission, size: int) -> Submission:
    """The current request split under the transport's (new) `max_chars`."""
    turn = submission.turn_id
    path = session.turn_dir(turn) / "request.txt"
    try:
        text = path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise UlakError(f"cannot read the request of {turn} ({path}): {error}") from None
    rendered = RenderedRequest(
        text=text, sections=tuple(request_sections(text)), messages=None, tools=None, size=size
    )
    parts = transport.parts_for(rendered, turn)
    resplit = dataclasses.replace(submission, parts=tuple(parts), part_index=1, fingerprint="")
    _record_outlines(session, turn, resplit.parts)
    return resplit


def _record_outlines(session: Session, turn: str, parts: Sequence[str]) -> None:
    """A file the new parts carry only as an outline is not in the ledger whole (ADR 0023)."""
    if len(parts) < 2:
        return
    ledger = Ledger(session.state.ledger)
    for path, entry in list(session.state.ledger.items()):
        if entry.turn_id != turn or entry.partial is not None:
            continue
        ask = f"`READ {path} <start>-<end>`"
        asks = (ask, ask.translate(_HTML))
        if any(_OUTLINE_HINT in part and any(a in part for a in asks) for part in parts):
            ledger.record(path, entry.sha256, turn, OUTLINE_PARTIAL)


def run_answer(args: argparse.Namespace) -> int:
    """Answer the model's question (ASK) and continue as `go` does."""
    ctx = _open(args, answers=[args.text])
    session = _require_session(ctx, args)
    if session is None:
        return EXIT_WAITING
    state = session.state
    if state.state != "NEEDS_USER" and not (
        state.state == "APPLIED" and state.pending_question is not None
    ):
        ctx.say(f"session {session.id} is not waiting for an answer (state {state.state})")
        return EXIT_WAITING
    backend = _backend(ctx, session.state.backend)
    driver = _Driver(ctx, _machine(ctx, session, backend, TickOverrides()))
    driver.go(None)
    return driver.exit_code()

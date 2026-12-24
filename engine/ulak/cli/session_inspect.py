"""The inspection commands: status, show, log, stats and cost.

DESIGN.md 12.2 to 12.4 and PLAN.md task M1.12. They read the session
directory and run nothing. Split out of ulak/cli/commands_session.py.
"""

from __future__ import annotations

import argparse
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from ulak.backends import load
from ulak.cli import output
from ulak.cli.session_context import (
    EXIT_OK,
    EXIT_WAITING,
    _Context,
    _git,
    _open,
    approval_line,
    net_change_report,
)
from ulak.cli.session_driver import _last_reply, _plural, _result_line, _state_text
from ulak.cli.session_terminal import terminal_line, terminal_text
from ulak.core.context.estimate import CalibrationStore, state_path
from ulak.core.edit.applier import BY_USER, DRY_RUN
from ulak.core.loop import action_types
from ulak.core.session import FINISHED_STATES, Session
from ulak.core.stats import SessionStats
from ulak.core.stats import collect as collect_stats
from ulak.core.stats import summary_lines as stats_lines
from ulak.core.types import UlakError


def run_status(args: argparse.Namespace) -> int:
    """DESIGN.md 12.2: state, turn, pending results, chat turns, git status."""
    ctx = _open(args, trust=False)
    session = _shown_session(ctx)
    if session is None:
        return EXIT_WAITING
    state = session.state
    say = ctx.say
    say(f"session {session.id} (mode {state.mode}, backend {state.backend})")
    summaries = Session.list_sessions(ctx.root, action_types=action_types(ctx.registry))
    if summaries and summaries[0].id != session.id:
        # The session `go` continues is not the newest one (M1.F audit).
        say(
            f"note: the newer session {summaries[0].id} is {summaries[0].state.lower()}; "
            "this is the one `ulak go` continues"
        )
    first = state.task.strip().split("\n", 1)[0]
    say(terminal_line(f"task: {first[:100]}"))
    say(f"state: {state.state} ({_state_text(session)})")
    say(
        f"turn: t{state.turn} (iteration {state.iteration} of {state.max_iterations}, "
        f"turns {state.turns_total} of {state.max_turns})"
    )
    say(f"chat turns: {state.chat_turns}")
    say(approval_line(ctx.config))
    partial = _partial_step(session)
    if partial is not None:
        say(partial)
    if state.dry_run:
        say("dry run: on for this session")
    if state.pending_question is not None:
        say(terminal_line(f"question: {state.pending_question}"))
    last = _last_reply(session)
    turn = last[0] if last is not None else f"t{state.turn}"
    problems = last[1] if last is not None else []
    if state.pending_results or problems:
        # The results belong to the turn the reply answered, as `go` printed them.
        say(f"results of the last reply ({turn}):")
        for problem in problems:
            say("  " + terminal_line(f"{turn}: {problem}"))
        for result in state.pending_results:
            say("  " + _result_line(ctx.registry, turn, result, state.mode))
    baseline = state.baseline
    if baseline is not None:
        if baseline.note:
            say(terminal_line(f"baseline: none recorded ({baseline.note})"))
        else:
            count = len(baseline.files) + baseline.more
            names = ", ".join(entry.path for entry in baseline.files[:5])
            more = ", ..." if count > 5 else ""
            say(
                terminal_line(
                    f"baseline: {_plural(count, 'file')} changed before this session"
                    + (f" ({names}{more})" if count else "")
                )
            )
    for line in net_change_report(ctx.root, ctx.config, session):
        say(line)
    summary = _git(ctx.root, ctx.config).status_summary()
    if summary is not None:
        say("git:")
        for line in summary.split("\n"):
            say("  " + terminal_line(line))
    return EXIT_OK


def _partial_step(session: Session) -> str | None:
    """DESIGN.md 12.2: the files a reply changed before its application was interrupted.

    The step machine saves the state only after every action of a reply
    (ulak/core/loop.py); a process that stops in between leaves the session
    in AWAITING_REPLY with `file_written` or `file_deleted` events of that
    turn after its last `reply_received` event. The reply's action count
    comes from that event; how many of its actions write files is not
    logged.
    """
    state = session.state
    if state.state != "AWAITING_REPLY":
        return None
    submission = state.submission
    turn = submission.turn_id if submission is not None else f"t{state.turn}"
    actions: int | None = None
    received = False
    paths: list[str] = []
    for event in session.events():
        if event.get("turn") != turn:
            continue
        kind = event.get("type")
        if kind == "reply_received" and event.get("dry_run") is not True:
            count = event.get("actions")
            actions = count if isinstance(count, int) and not isinstance(count, bool) else None
            received = True
            paths = []
        elif received and kind in ("file_written", "file_deleted"):
            path = event.get("path")
            if isinstance(path, str) and path not in paths:
                paths.append(path)
    if not paths:
        return None
    text = (
        f"partial step: {turn} changed {_plural(len(paths), 'file')} ({', '.join(paths)}) "
        "before it was interrupted"
    )
    if actions is not None:
        text += f"; the reply has {_plural(actions, 'action')}"
    text += (
        "; `ulak go` with the same reply applies the rest (finished edits report already "
        f"applied), `ulak undo --step {turn}` reverses what was written"
    )
    return terminal_line(text)


# Inspection and session management (PLAN.md task M1.12)

_TURN_ID = re.compile(r"t[0-9]+")


_STEP_ID = re.compile(r"[tu][0-9]+")


_DIFF_REF = re.compile(r"turns/t[0-9]+/diff-[0-9]+\.patch")


_SHOW_SECTIONS = ("request", "reply", "results", "diff")


def _shown_session(ctx: _Context) -> Session | None:
    """The session `status`, `show`, `log` and `cost` describe: the latest unfinished
    one, else the newest. None (after saying so) when there is none."""
    types = action_types(ctx.registry)
    summaries = Session.list_sessions(ctx.root, action_types=types)
    if not summaries:
        ctx.say(f"no session in {ctx.root}; start one with `ulak edit TASK`")
        return None
    chosen = next((s for s in summaries if s.state not in FINISHED_STATES), summaries[0])
    return Session.load(ctx.root, chosen.id, action_types=types)


def _event_turn(event: Mapping[str, Any]) -> str | None:
    turn = event.get("turn")
    return turn if isinstance(turn, str) and _TURN_ID.fullmatch(turn) else None


def _turn_key(turn: str) -> int:
    return int(turn[1:])


def _read_artifact(session: Session, ref: str) -> str | None:
    """A file of the session's `turns/`, decoded; None when it is missing."""
    try:
        data = (session.dir / ref).read_bytes()
    except (FileNotFoundError, NotADirectoryError):
        return None
    return data.decode("utf-8", "replace")


# show


def _diff_refs(events: Sequence[Mapping[str, Any]], turn: str) -> list[str]:
    """The diff files of the files `turn` wrote or deleted, in the order written."""
    refs: list[str] = []
    for event in events:
        if event.get("type") not in ("file_written", "file_deleted"):
            continue
        ref = event.get("diff_ref")
        if (
            _event_turn(event) == turn
            and isinstance(ref, str)
            and _DIFF_REF.fullmatch(ref)
            and ref not in refs
        ):
            refs.append(ref)
    return refs


def _status_text(status: str, summary: str) -> str:
    """The text after the colon of a result line, as `result_text` writes it."""
    text = status.replace("_", " ")
    if not summary:
        return text
    if summary.startswith((DRY_RUN, BY_USER)):
        return f"{text} {summary}"
    return f"{text}, {summary}"


def _result_lines(events: Sequence[Mapping[str, Any]], turn: str) -> list[str]:
    lines: list[str] = []
    for event in events:
        if _event_turn(event) != turn:
            continue
        kind = event.get("type")
        if kind == "reply_received" and event.get("dry_run") is not True:
            # The parser's problems (docs/protocol.md 1.7) come first, as `go` prints them.
            problems = event.get("problems")
            if isinstance(problems, list):
                lines.extend(f"{turn}: {problem}" for problem in problems)
        elif kind == "action_result":
            block = event.get("block")
            verb = event.get("verb")
            status = event.get("status")
            summary = event.get("summary")
            where = f"block {block} " if isinstance(block, int) else ""
            lines.append(
                f"{turn}: {where}{verb if isinstance(verb, str) else '?'}: "
                + _status_text(
                    status if isinstance(status, str) else "?",
                    summary if isinstance(summary, str) else "",
                )
            )
        elif kind == "check_run":
            name = event.get("name")
            passed = "passed" if event.get("passed") is True else "failed"
            code = event.get("exit_code")
            exit_text = f" (exit {code})" if isinstance(code, int) else ""
            lines.append(f"{turn}: check {name}: {passed}{exit_text}")
    return [terminal_line(line) for line in lines]


def run_show(args: argparse.Namespace) -> int:
    """DESIGN.md 12.2: the request, the reply, the results and the diffs of one turn."""
    ctx = _open(args, trust=False)
    session = _shown_session(ctx)
    if session is None:
        return EXIT_WAITING
    chosen = [name for name in _SHOW_SECTIONS if getattr(args, name, False)]
    sections = chosen or list(_SHOW_SECTIONS)
    events = list(session.events())
    last = session.state.turn
    if args.turn is not None:
        turn = f"t{args.turn}"
        if args.turn > last:
            ctx.say(
                f"session {session.id} has no turn {turn}"
                + (f" (turns t1 to t{last})" if last else " (no request sent yet)")
            )
            return EXIT_WAITING
    elif sections == ["diff"]:
        turns = {turn for turn in map(_event_turn, events) if turn is not None}
        with_diffs = sorted((t for t in turns if _diff_refs(events, t)), key=_turn_key)
        if not with_diffs:
            ctx.say(f"no diffs: no turn of session {session.id} changed files")
            return EXIT_WAITING
        turn = with_diffs[-1]
    else:
        if last == 0:
            ctx.say(f"session {session.id} has no turn yet; run `ulak go`")
            return EXIT_WAITING
        turn = f"t{last}"

    if len(sections) == 1:
        return _show_one(ctx, session, events, turn, sections[0])
    ctx.say(f"session {session.id} turn {turn}")
    for name in sections:
        if name == "results":
            lines = _result_lines(events, turn)
            ctx.say("== results" if lines else "== results: none")
            for line in lines:
                ctx.say(line)
        elif name == "diff":
            refs = _diff_refs(events, turn)
            if not refs:
                ctx.say("== diff: none")
            for ref in refs:
                ctx.say(f"== diff ({ref})")
                _print_text(ctx, _read_artifact(session, ref) or "")
        else:
            ref = f"turns/{turn}/{name}.txt"
            text = _read_artifact(session, ref)
            if text is None:
                ctx.say(f"== {name}: none")
            else:
                ctx.say(f"== {name} ({ref})")
                _print_text(ctx, text)
    return EXIT_OK


def _show_one(
    ctx: _Context,
    session: Session,
    events: Sequence[Mapping[str, Any]],
    turn: str,
    name: str,
) -> int:
    """One section of a turn as it is: no header, so that it can be piped."""
    if name == "results":
        lines = _result_lines(events, turn)
        for line in lines:
            ctx.say(line)
        if not lines:
            ctx.say(f"{turn} has no results")
            return EXIT_WAITING
        return EXIT_OK
    if name == "diff":
        refs = _diff_refs(events, turn)
        if not refs:
            ctx.say(f"no diffs: {turn} changed no files")
            return EXIT_WAITING
        for ref in refs:
            _print_text(ctx, _read_artifact(session, ref) or "")
        return EXIT_OK
    text = _read_artifact(session, f"turns/{turn}/{name}.txt")
    if text is None:
        ctx.say(f"{turn} has no {name}" + (" yet" if name == "reply" else ""))
        return EXIT_WAITING
    _print_text(ctx, text)
    return EXIT_OK


def _print_text(ctx: _Context, text: str) -> None:
    """Text from the session (model or file content) with control characters escaped."""
    if not text:
        return
    shown = terminal_text(text)
    ctx.out.write(shown if shown.endswith("\n") else shown + "\n")
    ctx.out.flush()


# log


_SHA256 = re.compile(r"[0-9a-f]{64}")


_PLAIN_VALUE = re.compile(r"[^\s\"=]+")


def _log_value(value: Any, verbose: bool) -> str:
    if isinstance(value, str):
        if not verbose and _SHA256.fullmatch(value):
            return value[:12]
        if _PLAIN_VALUE.fullmatch(value):
            return value
    return json.dumps(value, ensure_ascii=False)


def event_line(event: Mapping[str, Any], *, verbose: bool = False) -> str:
    """One event as `seq ts turn type key=value ...` on one escaped line.

    `turn` is `-` for an event without one. Strings without spaces, quotes
    or `=` are written as they are, other values as JSON; SHA-256 hashes are
    cut to 12 characters unless `verbose`.
    """
    seq = event.get("seq")
    ts = event.get("ts")
    turn = event.get("turn")
    kind = event.get("type")
    head = [
        f"{seq:>4}" if isinstance(seq, int) else "   ?",
        ts if isinstance(ts, str) else "?",
        turn if isinstance(turn, str) and turn else "-",
        kind if isinstance(kind, str) else "?",
    ]
    fields = [
        f"{key}={_log_value(value, verbose)}"
        for key, value in event.items()
        if key not in ("seq", "ts", "turn", "type")
    ]
    return terminal_line(" ".join(head + fields))


def run_log(args: argparse.Namespace) -> int:
    """DESIGN.md 12.2: the events of the latest session in order."""
    ctx = _open(args, trust=False)
    session = _shown_session(ctx)
    if session is None:
        return EXIT_WAITING
    events = list(session.events())
    if args.tail is not None:
        events = events[-args.tail :]
    for event in events:
        ctx.say(event_line(event, verbose=ctx.verbose))
    return EXIT_OK


# cost


@dataclass
class _TurnUsage:
    input_tokens: int | None = None
    output_tokens: int | None = None
    input_chars: int = 0
    output_chars: int = 0
    cost: float | None = None
    reported: bool = False


def _number(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _add_opt(a: int | None, b: int | None) -> int | None:
    if a is None:
        return b
    return a if b is None else a + b


def _turn_usage(session: Session) -> dict[str, _TurnUsage]:
    """Usage per turn: `usage` events, else the sizes of request.txt and reply.txt.

    A backend that reports no usage (clipboard, fake) logs no `usage`
    event; its characters are those of the turn files, which hold the
    request and the reply as they were placed and consumed (redacted).
    """
    turns: dict[str, _TurnUsage] = {}
    for event in session.events():
        turn = _event_turn(event)
        if turn is None:
            continue
        kind = event.get("type")
        if kind == "turn_prepared":
            turns.setdefault(turn, _TurnUsage())
        elif kind == "usage":
            usage = turns.setdefault(turn, _TurnUsage())
            usage.reported = True
            usage.input_tokens = _add_opt(usage.input_tokens, _number(event.get("input_tokens")))
            usage.output_tokens = _add_opt(usage.output_tokens, _number(event.get("output_tokens")))
            usage.input_chars += _number(event.get("input_chars")) or 0
            usage.output_chars += _number(event.get("output_chars")) or 0
            cost = event.get("cost")
            if isinstance(cost, (int, float)) and not isinstance(cost, bool):
                usage.cost = (usage.cost or 0.0) + float(cost)
    for turn, usage in turns.items():
        if not usage.input_chars:
            usage.input_chars = len(_read_artifact(session, f"turns/{turn}/request.txt") or "")
        if not usage.output_chars:
            usage.output_chars = len(_read_artifact(session, f"turns/{turn}/reply.txt") or "")
    return dict(sorted(turns.items(), key=lambda item: _turn_key(item[0])))


def _thousands(value: int | None) -> str:
    return "-" if value is None else f"{value:,}"


def _calibrated_ratio(ctx: _Context, name: str) -> tuple[float, str] | None:
    """The stored calibrated ratio of the backend's `calibration_key()` (DESIGN.md 12.4).

    Read from the global state file as the backend reads it: a ratio
    calibrated from another `chars_per_token` than the configured one is
    not used by the backend, so it is not printed either. None when the
    backend cannot be built with the current configuration, has no
    calibration key, or no usable ratio is stored for it. Building a
    backend makes no network request.
    """
    try:
        backend = load(name, ctx.config)
        key = backend.calibration_key()
    except (UlakError, OSError):
        return None
    if not key:
        return None
    start = getattr(backend, "start_ratio", None)
    if isinstance(start, bool) or not isinstance(start, int | float):
        start = None
    ratio = CalibrationStore(state_path(ctx.global_dir)).load(key, start=start)
    if ratio is None:
        return None
    return ratio, key


def _currency(ctx: _Context, name: str) -> str:
    """The backend's `currency` label (DESIGN.md 12.4), escaped; "" when it has none.

    Read from the current configuration, as the calibrated ratio is: the
    usage events hold the cost as a number only.
    """
    try:
        backend = load(name, ctx.config)
    except (UlakError, OSError):
        return ""
    label = getattr(backend, "currency", None)
    return terminal_line(label).strip() if isinstance(label, str) else ""


def run_stats(args: argparse.Namespace) -> int:
    """G9: the counts of `ulak.core.stats` over the sessions, newest first."""
    ctx = _open(args, trust=False)
    types = action_types(ctx.registry)
    summaries = Session.list_sessions(ctx.root, action_types=types)
    if args.last is not None:
        summaries = summaries[: args.last]
    total = SessionStats()
    for summary in summaries:
        try:
            session = Session.load(ctx.root, summary.id, action_types=types)
            total = total + collect_stats(session.events())
        except UlakError as error:
            ctx.say(terminal_line(f"warning: session {summary.id} is skipped: {error}"))
    if args.json:
        ctx.say(json.dumps(total.to_json(), ensure_ascii=False, sort_keys=True))
        return 0
    for line in stats_lines(total):
        ctx.say(terminal_line(line))
    return 0


def run_cost(args: argparse.Namespace) -> int:
    """DESIGN.md 12.4: per-turn and total tokens or characters, and cost."""
    ctx = _open(args, trust=False)
    session = _shown_session(ctx)
    if session is None:
        return EXIT_WAITING
    turns = _turn_usage(session)
    if not turns:
        ctx.say(f"session {session.id} has sent no request yet")
        return EXIT_WAITING
    total = _TurnUsage()
    for usage in turns.values():
        total.input_tokens = _add_opt(total.input_tokens, usage.input_tokens)
        total.output_tokens = _add_opt(total.output_tokens, usage.output_tokens)
        total.input_chars += usage.input_chars
        total.output_chars += usage.output_chars
        if usage.cost is not None:
            total.cost = (total.cost or 0.0) + usage.cost
    tokens = total.input_tokens is not None or total.output_tokens is not None
    rows: list[list[str]] = []
    if tokens:
        # The cost column names the currency once there is a cost to show.
        currency = _currency(ctx, session.state.backend) if total.cost is not None else ""
        rows.append(
            ["turn", "input tokens", "output tokens", f"cost ({currency})" if currency else "cost"]
        )
        for turn, usage in [*turns.items(), ("total", total)]:
            cost = "-" if usage.cost is None else f"{usage.cost:.4f}"
            rows.append(
                [turn, _thousands(usage.input_tokens), _thousands(usage.output_tokens), cost]
            )
    else:
        rows.append(["turn", "input chars", "output chars"])
        for turn, usage in [*turns.items(), ("total", total)]:
            rows.append([turn, f"{usage.input_chars:,}", f"{usage.output_chars:,}"])
    for line in output.format_table(rows):
        ctx.say(line)
    backend = session.state.backend
    if tokens:
        calibrated = _calibrated_ratio(ctx, backend)
        sent = [u for u in turns.values() if u.input_tokens and u.reported and u.input_chars]
        chars = sum(u.input_chars for u in sent)
        count = sum(u.input_tokens or 0 for u in sent)
        if calibrated is not None:
            ratio, key = calibrated
            ctx.say(terminal_line(f"calibrated chars per token: {ratio:.1f} ({key})"))
        elif count:
            ctx.say(f"chars per token: {chars / count:.1f} (measured in this session, {backend})")
    else:
        ctx.say(
            f"the {backend} backend reports characters only (of the request and the "
            "reply as logged)"
        )
    return EXIT_OK

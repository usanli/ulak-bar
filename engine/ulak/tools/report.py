"""REPORT: what was tried in this session, for a model that is stuck.

`@@ REPORT` takes no argument; text with it is ignored. The report comes from the session's log: the
changes that stand and those that were taken back, the commands that were
refused with their reasons, the commands and checks that failed, and the last
lines of the latest failure, and the tests that passed. It covers the chats before a move too.
"""

from __future__ import annotations

import platform
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from ulak.core.project import test_commands
from ulak.core.types import Action, ActionResult, Hunk, ReportProgress, ToolSpec
from ulak.core.undo import UndoStore
from ulak.tools.context import ToolContext

# The latest of each kind that are listed, and the end of an output.
MAX_LISTED = 12
MAX_LINE_CHARS = 300
OUTPUT_LINES = 25
OUTPUT_CHARS = 2_500
# Commands that test something, besides those ulak finds in the project.
_TEST = re.compile(r"\b(?:py|unit|jest|vi|c)?tests?\b|\bcheck\b|\blint\b", re.IGNORECASE)
_FINE = ("ok", "applied", "already_applied")


@dataclass
class _Failure:
    turns: list[str] = field(default_factory=list)
    how: str = ""
    output: str = ""
    passed: str = ""  # the turn it passed in after that


def parse_args(argument: str, body: str, hunks: tuple[Hunk, ...]) -> ReportProgress:
    return ReportProgress()


def handle(action: Action, ctx: ToolContext) -> ActionResult:
    if not isinstance(action, ReportProgress):
        raise TypeError(f"REPORT handler got {type(action).__name__}")
    events = list(ctx.session.events())
    lines = [_system(ctx)]
    lines += _changes(ctx, events)
    lines += _refusals(events)
    lines += _failures(ctx, events)
    lines += _passed(ctx, events)
    if len(lines) == 1:
        lines.append("Nothing was changed, refused or failed so far.")
    replies = sum(event.get("type") == "reply_received" for event in events)
    summary = f"{replies} {'reply' if replies == 1 else 'replies'} so far"
    return ctx.result(action, "ok", summary, "\n".join(lines))


def _system(ctx: ToolContext) -> str:
    mac = platform.mac_ver()[0]
    system = f"macOS {mac}" if mac else f"{platform.system()} {platform.release()}"
    line = f"System: {system}, {platform.machine()}"
    head = ctx.git.head() if ctx.git is not None else None
    if head is not None:
        line += f"; git branch {head[0] or 'none (detached)'}" + (", merging" if head[1] else "")
    return line


def _changes(ctx: ToolContext, events: Iterable[Mapping[str, Any]]) -> list[str]:
    stand: dict[str, list[str]] = {}
    for change in UndoStore(ctx.session, ctx.files).open_changes():
        _once(stand.setdefault(change.path, []), change.step)
    back: dict[str, list[str]] = {}
    for event in events:
        done = event.get("status") in ("restored", "deleted")
        undone = str(event.get("undone", ""))
        if event.get("type") == "undo" and done and undone.startswith("t"):
            _once(back.setdefault(str(event.get("path")), []), undone)
    lines = []
    for title, found in (("Changed and not committed", stand), ("Taken back", back)):
        if found:
            named = [f"{path} ({', '.join(turns)})" for path, turns in found.items()]
            lines.append(f"{title}: {_latest(named, ', ')}")
    return lines


def _refusals(events: Iterable[Mapping[str, Any]]) -> list[str]:
    found: dict[str, list[str]] = {}
    for event in events:
        turn = str(event.get("turn", ""))
        texts: list[str] = []
        if event.get("type") == "reply_received":
            texts = [str(problem) for problem in event.get("problems") or ()]
        elif event.get("type") == "action_result" and event.get("status") not in _FINE:
            head = f"{event.get('verb', '')} {event.get('target', '')}".strip()
            status = str(event.get("status", "")).replace("_", " ")
            texts = [": ".join(p for p in (head, status, str(event.get("summary", ""))) if p)]
        for text in texts:
            # The latest last, also when it happened before.
            turns = found.pop(text, [])
            _once(turns, turn)
            found[text] = turns
    if not found:
        return []
    listed = [f"- {_cut(text)} ({', '.join(turns)})" for text, turns in found.items()]
    return ["Not carried out:", _latest(listed, "\n")]


def _failures(ctx: ToolContext, events: Iterable[Mapping[str, Any]]) -> list[str]:
    found: dict[str, _Failure] = {}
    for event in events:
        if event.get("type") not in ("command_run", "check_run"):
            continue
        command, turn = str(event.get("command", "")), str(event.get("turn", ""))
        code = event.get("exit_code")
        if code == 0:
            if command in found:
                found[command].passed = turn
            continue
        failure = found.pop(command, _Failure())
        _once(failure.turns, turn)
        failure.how = "no exit code" if code is None else f"exit {code}"
        failure.output, failure.passed = str(event.get("output") or ""), ""
        found[command] = failure
    if not found:
        return []
    listed = []
    for command, failure in found.items():
        line = f"- {_cut(command)}: {failure.how} ({', '.join(failure.turns)})"
        listed.append(line + (f", passed since ({failure.passed})" if failure.passed else ""))
    lines = ["Commands that failed:", _latest(listed, "\n")]
    still = [(c, f) for c, f in found.items() if not f.passed and f.output]
    if still:
        command, failure = still[-1]
        end = _end_of(ctx, failure.output)
        if end:
            lines.append(f"The end of the output of {_cut(command)} ({failure.turns[-1]}):\n{end}")
    return lines


def _passed(ctx: ToolContext, events: Iterable[Mapping[str, Any]]) -> list[str]:
    """The tests and checks whose latest run passed, and whether files changed after it."""
    tests = test_commands(ctx.root)
    found: dict[str, tuple[str, bool]] = {}
    for event in events:
        kind = event.get("type")
        if kind in ("file_written", "file_deleted", "undo"):
            found = {command: (turn, True) for command, (turn, _) in found.items()}
        elif kind in ("command_run", "check_run"):
            command = str(event.get("command", ""))
            if kind == "command_run" and command not in tests and not _TEST.search(command):
                continue
            found.pop(command, None)
            if event.get("exit_code") == 0:
                found[command] = (str(event.get("turn", "")), False)
    if not found:
        return []
    listed = [
        f"- {_cut(command)} ({turn}{', files changed after that' if stale else ''})"
        for command, (turn, stale) in found.items()
    ]
    return ["Tests that passed when they last ran:", _latest(listed, "\n")]


def _end_of(ctx: ToolContext, ref: str) -> str:
    """The last lines of a stored output, which was redacted when it was written."""
    try:
        text = (ctx.session.dir / ref).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    end = "\n".join(text.rstrip().splitlines()[-OUTPUT_LINES:])
    return end if len(end) <= OUTPUT_CHARS else "..." + end[-OUTPUT_CHARS:]


def _once(items: list[str], item: str) -> None:
    if item and item not in items:
        items.append(item)


def _latest(items: list[str], between: str) -> str:
    left = len(items) - MAX_LISTED
    more = [f"({left} earlier)"] if left > 0 else []
    return between.join([*more, *items[-MAX_LISTED:]])


def _cut(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= MAX_LINE_CHARS else text[:MAX_LINE_CHARS] + "..."


SPEC = ToolSpec(
    verb="REPORT",
    kind="open_line",
    action_type=ReportProgress,
    modes=frozenset({"ask", "plan", "edit", "auto"}),
    usage="REPORT",
    description=(
        "what was tried so far: the changes that stand, what was refused and why, what failed; "
        "for when you go round in circles or I ask for it"
    ),
    parse_args=parse_args,
    handle=handle,
)

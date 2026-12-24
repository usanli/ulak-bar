"""Local statistics of a repository's sessions (G9, ADR 0044).

`collect(events)` reads one session's event log (DESIGN.md 12) into a
`SessionStats`; `+` adds two of them, so the sessions of a repository
sum up. `summary_lines` writes the totals for the terminal. The numbers
show where the clipboard round trips go: model turns per message, turns
that only fetched context (READ, FIND, TREE), requests sent in parts,
edits that did not match, replies that were rejected.

Nothing here reads anything but the event logs, and nothing is sent
anywhere: there is no telemetry (DESIGN.md 11).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

__all__ = ["FETCH_VERBS", "SessionStats", "collect", "summary_lines"]

# Verbs that only bring context to the model.
FETCH_VERBS = frozenset({"READ", "FIND", "TREE"})
# Verbs that change files.
_FILE_VERBS = frozenset({"EDIT", "CREATE", "REWRITE", "DELETE"})
_APPLIED = frozenset({"applied", "ok", "already_applied"})
_REFUSED = frozenset({"refused", "not_allowed_in_mode"})
_FINAL_STATES = frozenset({"DONE", "STOPPED"})


@dataclass
class SessionStats:
    """Counts over one or more sessions; every field adds up with `+`."""

    sessions: int = 0
    messages: int = 0
    model_turns: int = 0
    fetch_turns: int = 0
    requests: int = 0
    request_chars: int = 0
    largest_request: int = 0
    split_requests: int = 0
    edits_applied: int = 0
    edits_failed: int = 0
    refused: int = 0
    rejected_replies: int = 0
    parse_problems: int = 0
    commands: int = 0
    checks_passed: int = 0
    checks_failed: int = 0
    finished: dict[str, int] = field(default_factory=dict)

    def __add__(self, other: SessionStats) -> SessionStats:
        values: dict[str, Any] = {}
        for item in dataclasses.fields(self):
            mine = getattr(self, item.name)
            theirs = getattr(other, item.name)
            if item.name == "largest_request":
                values[item.name] = max(mine, theirs)
            elif item.name == "finished":
                merged = dict(mine)
                for state, count in theirs.items():
                    merged[state] = merged.get(state, 0) + count
                values[item.name] = merged
            else:
                values[item.name] = mine + theirs
        return SessionStats(**values)

    def to_json(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def collect(events: Iterable[Mapping[str, Any]]) -> SessionStats:
    """The counts of one session's events; events of an unexpected shape are skipped."""
    stats = SessionStats()
    verbs: dict[str, set[str]] = {}
    final: str | None = None
    for event in events:
        kind = event.get("type")
        turn = event.get("turn")
        if kind == "session_created":
            stats.sessions += 1
            stats.messages += 1
        elif kind == "user_message":
            stats.messages += 1
        elif kind == "turn_prepared":
            size = _int(event.get("size"))
            if size is None:
                continue
            stats.requests += 1
            stats.request_chars += size
            stats.largest_request = max(stats.largest_request, size)
            parts = _int(event.get("parts"))
            if parts is not None and parts > 1:
                stats.split_requests += 1
        elif kind == "reply_received":
            if not isinstance(turn, str) or event.get("dry_run") is True:
                continue
            stats.model_turns += 1
            problems = event.get("problems")
            if isinstance(problems, list):
                stats.parse_problems += len(problems)
        elif kind == "reply_rejected":
            stats.rejected_replies += 1
        elif kind == "action_result":
            verb = event.get("verb")
            status = event.get("status")
            if not isinstance(turn, str) or not isinstance(verb, str):
                continue
            verbs.setdefault(turn, set()).add(verb)
            if status in _REFUSED:
                stats.refused += 1
            elif verb in _FILE_VERBS and status in _APPLIED:
                stats.edits_applied += 1
            elif verb in _FILE_VERBS and status == "failed":
                stats.edits_failed += 1
        elif kind == "command_run":
            stats.commands += 1
        elif kind == "check_run":
            passed = event.get("passed")
            if passed is True:
                stats.checks_passed += 1
            elif passed is False:
                stats.checks_failed += 1
        elif kind == "state_changed":
            to = event.get("to")
            final = to if to in _FINAL_STATES else None
    stats.fetch_turns = sum(1 for used in verbs.values() if used and used <= FETCH_VERBS)
    if final is not None:
        stats.finished[final] = 1
    elif stats.sessions:
        stats.finished["open"] = stats.sessions
    return stats


def _share(part: int, whole: int) -> str:
    return f" ({part * 100 // whole}%)" if whole else ""


def summary_lines(stats: SessionStats) -> list[str]:
    """The totals for the terminal, one fact per line."""
    if not stats.sessions:
        return ["no sessions yet"]
    states = ", ".join(f"{state} {count}" for state, count in sorted(stats.finished.items()))
    per_message = stats.model_turns / stats.messages if stats.messages else 0.0
    average = stats.request_chars // stats.requests if stats.requests else 0
    return [
        f"sessions: {stats.sessions} ({states})",
        (
            f"messages: {stats.messages}, model turns: {stats.model_turns}, "
            f"turns per message: {per_message:.1f}"
        ),
        (
            f"turns that only read (READ, FIND, TREE): {stats.fetch_turns}"
            + _share(stats.fetch_turns, stats.model_turns)
        ),
        (
            f"requests: {stats.requests}, average {average:,} chars, largest "
            f"{stats.largest_request:,}, sent in parts: {stats.split_requests}"
        ),
        (
            f"edits: {stats.edits_applied} applied, {stats.edits_failed} failed; "
            f"refused actions: {stats.refused}"
        ),
        f"replies rejected: {stats.rejected_replies}, parse problems: {stats.parse_problems}",
        (
            f"commands: {stats.commands}, checks: {stats.checks_passed} passed, "
            f"{stats.checks_failed} failed"
        ),
    ]

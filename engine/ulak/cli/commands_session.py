"""Session commands: ask, plan, edit, auto, go, next, apply, watch, answer, status,
and the inspection and session management commands show, log, cost, undo,
sessions, resume, new-chat and redact purge.

DESIGN.md sections 6.3 (drivers), 8.1 to 8.3 (the clipboard round trip,
its messages and the request line), 8.5 (new chats), 11.2 (dry run), 11.5
(purge), 12.2 to 12.4 (status, show, log, resume, cost) and decision
0010 (undo); PLAN.md tasks M1.11, M1.12 and M1.14 (watch). The step
machine (ulak/core/loop.py) decides what happens to a reply; this module
builds it for the current repository,
asks the user the questions the machine hands it, prints what happened
and turns it into an exit code:

- 0: the session progressed (a request was placed or sent, a reply was
  consumed, the session finished or stopped);
- 1: an error (configuration, backend, file);
- 2: a usage error;
- 3: waiting, or nothing to do (the clipboard still holds the request, a
  reply for another turn, a question nobody answered, no session);
- 4: the session progressed, but some blocks were refused, skipped, not
  confirmed or not allowed;
- 130: interrupted with Ctrl+C (the session state on disk is kept).

Everything the model wrote that reaches the terminal (commands and paths in
confirmation prompts, result lines, diffs) has its control characters
escaped, so that a carriage return or an ANSI sequence cannot hide or fake
a line. `--no-input` only makes every question unanswerable, which skips
the action. Confirmations are answered on the user's behalf only when the
user asked for it (decision 0026): `--auto-approve` for one invocation, or
`[commands] approval = "auto"` in the global file or the environment,
never in a project file. Every invocation in that mode prints
`AUTO_APPROVAL_WARNING` once on stderr.

The clipboard backend is reached by duck typing (`transport.clipboard`,
`transport.place_again`, `transport.max_chars`, `backend.consumed`,
`backend.options`), because nothing outside ulak/backends may import a
backend package (DESIGN.md 4).

The code is split into modules; this one registers the parsers and keeps
the names other modules and the tests import from it:

- session_terminal.py: terminal safety, reply hints, TerminalIO, printable errors;
- session_context.py: exit codes, the error wrapper, `_open` and the approval helpers;
- session_driver.py: the driver of the step machine and the result helpers;
- session_relay.py: ask, plan, edit, auto, go, apply, next and answer;
- session_watch.py: watch, the clipboard poller and the reply checks;
- session_inspect.py: status, show, log, stats and cost;
- session_manage.py: undo, sessions, resume, new-chat and redact purge.

The parsers look the handlers up in this module, so a test that patches
`commands_session.run_status` before the parser is built still takes effect.
"""

from __future__ import annotations

import argparse

from ulak.cli.session_context import (
    AUTO_APPROVAL_WARNING,
    EXIT_ERROR,
    EXIT_OK,
    EXIT_WAITING,
    UsageError,
    _guarded,
    approval_line,
    approval_values,
    commands_named,
    commands_ran,
    invocation,
    net_change_report,
    start_baseline,
    warn_approval,
    warn_auto_approval,
)
from ulak.cli.session_driver import _Driver, chat_damaged, foreign_replies, reply_hints
from ulak.cli.session_inspect import run_cost, run_log, run_show, run_stats, run_status
from ulak.cli.session_manage import (
    _delete_session_dir,
    _is_junction,
    run_new_chat,
    run_redact_purge,
    run_resume,
    run_sessions,
    run_undo,
)
from ulak.cli.session_relay import (
    record_placed,
    request_sections,
    run_answer,
    run_apply,
    run_go,
    run_next,
    run_start,
)
from ulak.cli.session_terminal import (
    TerminalIO,
    chat_damage,
    left_out_line,
    printable_error,
    refusal_kind,
    terminal_line,
    terminal_text,
)
from ulak.cli.session_watch import (
    POWERSHELL_POLL_MS,
    ClipboardPoller,
    _check_readable,
    _KeyStop,
    _poll_ms,
    has_at_line,
    own_message,
    reading_snapshot,
    reply_candidate,
    run_watch,
    unmarked_reply,
    unmarked_reply_question,
    watch,
    watch_poll_ms,
)
from ulak.core.config import default_value
from ulak.core.loop import Prepared, TickOverrides
from ulak.core.types import Mode

__all__ = [
    "AUTO_APPROVAL_WARNING",
    "EXIT_ERROR",
    "EXIT_OK",
    "EXIT_WAITING",
    "POWERSHELL_POLL_MS",
    "ClipboardPoller",
    "Prepared",
    "TerminalIO",
    "TickOverrides",
    "UsageError",
    "_Driver",
    "_KeyStop",
    "_check_readable",
    "_delete_session_dir",
    "_guarded",
    "_is_junction",
    "_poll_ms",
    "add_inspect_parsers",
    "add_session_parsers",
    "approval_line",
    "approval_values",
    "chat_damage",
    "chat_damaged",
    "commands_named",
    "commands_ran",
    "foreign_replies",
    "has_at_line",
    "invocation",
    "left_out_line",
    "net_change_report",
    "own_message",
    "printable_error",
    "reading_snapshot",
    "record_placed",
    "refusal_kind",
    "reply_candidate",
    "reply_hints",
    "request_sections",
    "run_answer",
    "run_apply",
    "run_cost",
    "run_go",
    "run_log",
    "run_new_chat",
    "run_next",
    "run_redact_purge",
    "run_resume",
    "run_sessions",
    "run_show",
    "run_start",
    "run_stats",
    "run_status",
    "run_undo",
    "run_watch",
    "start_baseline",
    "terminal_line",
    "terminal_text",
    "unmarked_reply",
    "unmarked_reply_question",
    "warn_approval",
    "warn_auto_approval",
    "watch",
    "watch_poll_ms",
]


MODES: tuple[Mode, ...] = ("ask", "plan", "edit", "auto")


# Command line


def _positive(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {text!r}") from None
    if value < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1, not {value}")
    return value


def _apply_options(parser: argparse.ArgumentParser, *, dry_run_pair: bool) -> None:
    if dry_run_pair:
        group = parser.add_mutually_exclusive_group()
        group.add_argument(
            "--dry-run",
            dest="dry_run",
            action="store_const",
            const=True,
            default=None,
            help="plan and show the changes, write nothing, run nothing",
        )
        group.add_argument(
            "--no-dry-run",
            dest="dry_run",
            action="store_const",
            const=False,
            help="apply for real although the session was started with --dry-run",
        )
    else:
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="dry run for the whole session: show the changes, write nothing, run nothing",
        )
    parser.add_argument(
        "--preview", action="store_true", help="show each diff and ask before writing it"
    )
    parser.add_argument(
        "--strict", action="store_true", help="write nothing when any block is refused"
    )


def add_session_parsers(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    parents: list[argparse.ArgumentParser],
) -> None:
    """Register the session commands; `parents` carry the global options."""
    descriptions = {
        "ask": (
            "Start a session that answers a question about the repository; the model's "
            "write actions and commands are not allowed in this mode."
        ),
        "plan": (
            "Start a session that writes a plan to the session's plan.md; the model's write "
            "actions and commands are not allowed in this mode."
        ),
        "edit": "Start a session that changes files; failing checks ask before continuing.",
        "auto": "Start a session that changes files and feeds failing checks back on its own.",
    }
    for mode in MODES:
        parser = subparsers.add_parser(
            mode,
            parents=parents,
            help=f"start a session in {mode} mode",
            description=descriptions[mode],
        )
        parser.add_argument("task", nargs="?", metavar="TASK", help="what to do")
        parser.add_argument(
            "--from-plan",
            metavar="PATH",
            help="use this plan file (from a plan session) as the task",
        )
        parser.add_argument(
            "--pin",
            metavar="PATH",
            action="append",
            default=[],
            help=(
                "pin this file for the whole session, after the files of [context] pinned "
                "(repeatable)"
            ),
        )
        parser.add_argument(
            "--max-iterations",
            type=_positive,
            metavar="N",
            help=(
                "stop after N replies with write actions, applied or refused (default "
                f"[auto] max_iterations, {default_value('auto.max_iterations')})"
            ),
        )
        parser.add_argument(
            "--max-turns",
            type=_positive,
            metavar="N",
            help=(
                "stop after N consumed replies (default [auto] max_turns, "
                f"{default_value('auto.max_turns')}; with --max-iterations N alone, 3 * N)"
            ),
        )
        _apply_options(parser, dry_run_pair=False)
        parser.add_argument("--script", metavar="DIR", help="fake backend: scripted replies")
        parser.add_argument("--record", metavar="DIR", help="fake backend: write requests here")
        parser.set_defaults(handler=_guarded(run_start), start_mode=mode)

    go = subparsers.add_parser(
        "go",
        parents=parents,
        help="consume the reply, apply it and prepare the next request",
        description=(
            "Continue the latest unfinished session: consume and apply the reply, run "
            "checks, prepare and place the next request."
        ),
    )
    go.add_argument(
        "--max-turns",
        type=_positive,
        metavar="N",
        help=(
            "stop after N requests prepared in this run (default: the session's turn "
            "limit, counted in requests sent)"
        ),
    )
    _apply_options(go, dry_run_pair=True)
    go.set_defaults(handler=_guarded(run_go))

    nxt = subparsers.add_parser(
        "next",
        parents=parents,
        help="prepare the next request, or place the current one again",
        description=(
            "Prepare and place the next request after `ulak apply`, or place the current "
            "request again while waiting for its reply (optionally split under --max-chars)."
        ),
    )
    nxt.add_argument(
        "--print",
        dest="print_request",
        action="store_true",
        help="print the request instead of placing it",
    )
    nxt.add_argument("--to-file", metavar="PATH", help="write the request to PATH instead")
    nxt.add_argument(
        "--max-chars",
        type=_positive,
        metavar="N",
        help="split the request into parts of N characters",
    )
    nxt.set_defaults(handler=_guarded(run_next))

    apply = subparsers.add_parser(
        "apply",
        parents=parents,
        help="consume and apply the reply only",
        description="Consume and apply the reply; do not prepare the next request.",
    )
    source = apply.add_mutually_exclusive_group()
    source.add_argument("--from-file", metavar="PATH", help="read the reply from PATH")
    source.add_argument("--stdin", action="store_true", help="read the reply from standard input")
    _apply_options(apply, dry_run_pair=True)
    apply.set_defaults(handler=_guarded(run_apply))

    watch = subparsers.add_parser(
        "watch",
        parents=parents,
        help="poll the clipboard and run go when a reply appears",
        description=(
            "Poll the clipboard and run `ulak go` whenever a reply appears. Type q (and "
            "Enter outside Windows) or press Ctrl+C to stop; the session state is kept."
        ),
    )
    _apply_options(watch, dry_run_pair=True)
    watch.set_defaults(handler=_guarded(run_watch))

    answer = subparsers.add_parser(
        "answer",
        parents=parents,
        help="answer the model's question and continue",
        description="Answer the question the model asked (ASK) and continue the session.",
    )
    answer.add_argument("text", metavar="TEXT", help="the answer, sent to the model as written")
    answer.set_defaults(handler=_guarded(run_answer))

    status = subparsers.add_parser(
        "status",
        parents=parents,
        help="show the session state",
        description="Show the state of the latest session and the git status.",
    )
    status.set_defaults(handler=_guarded(run_status))
    add_inspect_parsers(subparsers, parents)


def add_inspect_parsers(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    parents: list[argparse.ArgumentParser],
) -> None:
    """Register show, log, cost, undo, sessions, resume, new-chat and redact purge."""
    show = subparsers.add_parser(
        "show",
        parents=parents,
        help="show the request, reply, results and diffs of a turn",
        description=(
            "Show the request, the reply, the results and the diffs of one turn of the "
            "latest session (the one `ulak status` shows). Without --turn: the last turn; "
            "--diff alone: the last turn that changed files. One section alone is printed "
            "as it is, without a header."
        ),
    )
    show.add_argument("--turn", type=_turn_number, metavar="N", help="the turn (N or tN)")
    show.add_argument("--diff", action="store_true", help="the diffs of the files written")
    show.add_argument("--request", action="store_true", help="the request as it was placed")
    show.add_argument("--reply", action="store_true", help="the reply as it was consumed")
    show.set_defaults(handler=_guarded(run_show))

    log = subparsers.add_parser(
        "log",
        parents=parents,
        help="print the events of the latest session",
        description="Print the events of the latest session in order, one per line.",
    )
    log.add_argument("--tail", type=_positive, metavar="N", help="only the last N events")
    log.set_defaults(handler=_guarded(run_log))

    cost = subparsers.add_parser(
        "cost",
        parents=parents,
        help="print characters, tokens and cost per turn",
        description=(
            "Print per turn and in total the characters, or the tokens and the cost when "
            "the backend reports usage, of the latest session, and the calibrated "
            "characters per token of a token backend."
        ),
    )
    cost.set_defaults(handler=_guarded(run_cost))

    stats = subparsers.add_parser(
        "stats",
        parents=parents,
        help="count turns, reads, edits and rejected replies over the sessions",
        description=(
            "Count, from the event logs of this repository's sessions, the model turns per "
            "message, the turns that only read files, the requests sent in parts, the edits "
            "that failed and the replies that were rejected. Nothing is sent anywhere."
        ),
    )
    stats.add_argument("--last", type=_positive, metavar="N", help="only the newest N sessions")
    stats.add_argument("--json", action="store_true", help="print the counts as JSON")
    stats.set_defaults(handler=_guarded(run_stats))

    undo = subparsers.add_parser(
        "undo",
        parents=parents,
        help="reverse the latest step that changed files",
        description=(
            "Reverse the latest step that changed files and is not undone yet, in the "
            "newest session that changed files. A file changed since that step is left "
            "alone unless --force is given. An undo is itself a step (u1, u2, ...) and "
            "can be reversed with --step uK."
        ),
    )
    which = undo.add_mutually_exclusive_group()
    which.add_argument(
        "--step", metavar="N", help="reverse step N (N or tN; uK reverses an undo step)"
    )
    which.add_argument("--session", action="store_true", help="reverse every step of the session")
    undo.add_argument(
        "--force", action="store_true", help="overwrite files that changed since the step"
    )
    undo.set_defaults(handler=_guarded(run_undo))

    sessions = subparsers.add_parser(
        "sessions",
        parents=parents,
        help="list the sessions, or prune old ones",
        description=(
            "List the sessions of this repository, newest first; * marks the one "
            "`ulak go` continues."
        ),
    )
    session_commands = sessions.add_subparsers(dest="sessions_command", metavar="COMMAND")
    prune = session_commands.add_parser(
        "prune",
        parents=parents,
        help="delete all but the newest N sessions",
        description=(
            "Delete every session except the newest N, with their snapshots: their "
            "steps can no longer be undone."
        ),
    )
    prune.add_argument(
        "--keep", type=_count, metavar="N", required=True, help="how many newest sessions to keep"
    )
    sessions.set_defaults(handler=_guarded(run_sessions))

    resume = subparsers.add_parser(
        "resume",
        parents=parents,
        help="continue a session (the latest unfinished one by default)",
        description=(
            "Continue a session as `ulak go` does: the latest unfinished one, or the one "
            "with the given id. A session inactive for longer than [session] "
            "stale_after_hours starts a new chat first."
        ),
    )
    resume.add_argument("session_id", nargs="?", metavar="ID")
    resume.set_defaults(handler=_guarded(run_resume))

    new_chat = subparsers.add_parser(
        "new-chat",
        parents=parents,
        help="make the next request a bootstrap for a new chat",
        description=(
            "Reset the ledger and the chat turn count of the latest unfinished session: "
            "the next request is a bootstrap with the progress so far, for a new chat."
        ),
    )
    new_chat.set_defaults(handler=_guarded(run_new_chat))

    redact = subparsers.add_parser(
        "redact",
        parents=parents,
        help="manage redaction data",
        description="Manage the redaction data of the sessions.",
    )
    redact_commands = redact.add_subparsers(dest="redact_command", metavar="COMMAND")
    redact_commands.required = True
    purge = redact_commands.add_parser(
        "purge",
        parents=parents,
        help="delete the redaction maps of finished sessions",
        description=(
            "Delete the redaction maps (placeholder to secret) of finished sessions that "
            "were not removed when the session finished."
        ),
    )
    purge.set_defaults(handler=_guarded(run_redact_purge))


def _turn_number(text: str) -> int:
    value = text[1:] if text[:1] in ("t", "T") else text
    if not value.isascii() or not value.isdigit() or int(value) < 1:
        raise argparse.ArgumentTypeError(f"not a turn: {text!r} (use N or tN, N at least 1)")
    return int(value)


def _count(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {text!r}") from None
    if value < 0:
        raise argparse.ArgumentTypeError(f"must be 0 or more, not {value}")
    return value

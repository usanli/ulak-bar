"""Session management: undo, sessions, resume, new-chat and redact purge.

DESIGN.md 8.5, 8.6, 11.5, 12.4 and decision 0010 (undo). Split out of
ulak/cli/commands_session.py.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import re
import shutil
import stat
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from ulak.cli import output
from ulak.cli.session_context import (
    EXIT_ERROR,
    EXIT_OK,
    EXIT_REFUSED,
    EXIT_WAITING,
    UsageError,
    _backend,
    _Context,
    _open,
    _require_session,
    commands_line,
    session_steps,
)
from ulak.cli.session_driver import _Driver, _machine, _plural
from ulak.cli.session_inspect import _STEP_ID, _event_turn
from ulak.cli.session_terminal import terminal_line
from ulak.core.context.builder import is_check_result
from ulak.core.loop import (
    Applied,
    Finished,
    StepMachine,
    Stopped,
    TickOutcome,
    TickOverrides,
    action_types,
)
from ulak.core.policy import PathPolicy
from ulak.core.redact.rules import SECRET_FILE_PATTERNS
from ulak.core.session import FINISHED_STATES, REDACTION_MAP_FILE, STATE_FILE, Session, sessions_dir
from ulak.core.textfile import TextFileStore
from ulak.core.types import Finish, UlakError
from ulak.core.undo import UndoOutcome, UndoStore

# undo


_STEP_ARG = re.compile(r"([tu]?)([0-9]+)")


_UNDONE_STATUSES = ("restored", "deleted")


@dataclass
class _StepLog:
    """The steps of a session that changed files, read from its events.

    Kept per (step, path): an undo that restored one file of a step and
    left another as a conflict reversed only that file, so the step still
    stands for the other one and a plain `ulak undo --force` must take it
    again (ADR 0010).
    """

    # (step id, path) -> seq of the step's last change of that path
    last_change: dict[tuple[str, str], int]
    # (step id, path) -> (seq, undo step id) of every undo that reversed it
    reversals: dict[tuple[str, str], list[tuple[int, str]]]

    def steps(self) -> dict[str, int]:
        """Step id -> seq of its last change, for every step that changed files."""
        found: dict[str, int] = {}
        for (step, _path), seq in self.last_change.items():
            found[step] = max(found.get(step, 0), seq)
        return found

    def path_undone(self, step: str, path: str) -> bool:
        """True when the latest undo of `path` by `step` came after the change and stands."""
        after = self.last_change.get((step, path), 0)
        latest = max(self.reversals.get((step, path), ()), default=None)
        if latest is None or latest[0] < after:
            return False
        return not self.path_undone(latest[1], path)

    def undone(self, step: str) -> bool:
        """True when every file the step changed is reversed by an undo that stands."""
        paths = [path for (owner, path) in self.last_change if owner == step]
        return bool(paths) and all(self.path_undone(step, path) for path in paths)

    def turns(self) -> list[str]:
        """The `t<N>` steps that changed files, latest change first."""
        steps = self.steps()
        turns = [s for s in steps if s.startswith("t")]
        return sorted(turns, key=steps.__getitem__, reverse=True)


def _step_log(session: Session) -> _StepLog:
    """Which steps changed which files and which undo steps reversed them (ADR 0010).

    Counts what `UndoStore` counts: a `file_written` or `file_deleted` event
    of a `t<N>` step, and an `undo` event that restored or deleted a file,
    whose before and after hashes differ. An `undo` event with the status
    restored or deleted reverses that one path of the step it names, also
    when the file already had its earlier content.
    """
    last: dict[tuple[str, str], int] = {}
    reversals: dict[tuple[str, str], list[tuple[int, str]]] = {}
    for event in session.events():
        seq = event.get("seq")
        path = event.get("path")
        if not isinstance(seq, int) or not isinstance(path, str) or not path:
            continue
        kind = event.get("type")
        changed = event.get("before") != event.get("after")
        if kind in ("file_written", "file_deleted"):
            turn = _event_turn(event)
            if turn is not None and changed:
                last[(turn, path)] = seq
        elif kind == "undo" and event.get("status") in _UNDONE_STATUSES:
            step = event.get("step")
            undone = event.get("undone")
            if not isinstance(step, str) or not _STEP_ID.fullmatch(step):
                continue
            if isinstance(undone, str) and _STEP_ID.fullmatch(undone):
                reversals.setdefault((undone, path), []).append((seq, step))
            if changed:
                last[(step, path)] = seq
    return _StepLog(last, reversals)


def _undo_target(ctx: _Context, only: str | None = None) -> tuple[Session, _StepLog] | None:
    """The newest session in which a `t<N>` step changed files (`only`: that session)."""
    types = action_types(ctx.registry)
    if only is not None:
        session = Session.load(ctx.root, only, action_types=types)
        log = _step_log(session)
        return (session, log) if log.turns() else None
    for summary in Session.list_sessions(ctx.root, action_types=types):
        session = Session.load(ctx.root, summary.id, action_types=types)
        log = _step_log(session)
        if log.turns():
            return session, log
    return None


def _undo_store(ctx: _Context, session: Session) -> UndoStore:
    secrets = (*SECRET_FILE_PATTERNS, *ctx.config.redact.extra_secret_files)
    policy = PathPolicy(ctx.root, ctx.config.core.protected_paths, secrets)
    files = TextFileStore(
        ctx.root, policy, ctx.config.files.fallback_encoding, ctx.config.context.max_file_chars
    )
    return UndoStore(session, files)


def _undo_line(outcome: UndoOutcome, verbose: bool) -> str:
    head = f"{outcome.turn}: {outcome.path} {outcome.status}"
    if outcome.status in _UNDONE_STATUSES:
        line = f"{head} ({outcome.detail})" if verbose and outcome.detail else head
    else:
        line = f"{head}: {outcome.detail}" if outcome.detail else head
    return terminal_line(line)


def _forget_checks(session: Session) -> None:
    """After an undo that reversed a change: no check has run on the files as they are now.

    As a rewind does (DESIGN.md 11.2): the outcome of the checks goes
    back to unset and their results leave the pending results, so a new
    chat's progress section and the next request's status do not say
    that the checks failed or passed on files the undo put back. The
    results of the reply's own blocks stay; a native backend answers
    its tool calls with them.
    """
    state = session.state
    kept = [result for result in state.pending_results if not is_check_result(result)]
    if state.last_check_passed is None and len(kept) == len(state.pending_results):
        return
    state.last_check_passed = None
    state.pending_results = kept
    session.save_state()


def run_undo(args: argparse.Namespace) -> int:
    """ADR 0010: reverse the latest step, step N, or the whole session.

    The session is the newest one in which a step changed files. A plain
    `ulak undo` takes the latest `t<N>` step that is not undone yet, so
    repeating it walks back one step at a time instead of re-applying what
    the previous undo reversed; `--step uK` reverses an undo step.
    """
    step: str | None = None
    if args.step is not None:
        match = _STEP_ARG.fullmatch(args.step)
        if match is None or int(match.group(2)) < 1:
            raise UsageError(f"--step {args.step}: use N, tN or uK (N and K at least 1)")
        step = f"{match.group(1) or 't'}{int(match.group(2))}"
    ctx = _open(args, trust=False)
    # The interactive shell sets `only_session` on the parsed arguments
    # (not a command-line option): its /undo acts on its conversation only.
    only: str | None = getattr(args, "only_session", None)
    target = _undo_target(ctx, only)
    if target is None:
        if only is not None:
            ctx.say(f"nothing to undo in this conversation ({only}): no step changed files")
        else:
            ctx.say(f"no session in {ctx.root} changed files; nothing to undo")
        return EXIT_WAITING
    session, log = target
    if ctx.verbose:
        ctx.say(f"session {session.id}")
    store = _undo_store(ctx, session)
    if step is not None:
        if step not in log.steps():
            ctx.say(f"{step} changed no files in session {session.id}; nothing to undo")
            return EXIT_WAITING
        outcomes = store.undo_step(step, force=args.force)
    else:
        pending = [turn for turn in log.turns() if not log.undone(turn)]
        if not pending:
            ctx.say(
                f"nothing left to undo in session {session.id}: every step that changed "
                "files is undone; `ulak undo --step uK` reverses an undo step"
            )
            return EXIT_WAITING
        if args.session:
            outcomes = store.undo_session(force=args.force)
        else:
            outcomes = store.undo_step(pending[0], force=args.force)
    for outcome in outcomes:
        ctx.say(_undo_line(outcome, ctx.verbose))
    undone = any(outcome.status in _UNDONE_STATUSES for outcome in outcomes)
    steps = {o.turn for o in outcomes if o.status in _UNDONE_STATUSES and o.turn.startswith("t")}
    if steps and step is None and args.session:
        # The whole session is reversed, so a turn that only ran commands
        # (no undo step of its own) counts too.
        steps = session_steps(session)
    ran = commands_line(session, steps) if steps else None
    if ran is not None:
        # M1.T16: RUN commands and checks of these steps are not reversed.
        ctx.say(ran)
    if not undone:
        # Nothing was reversed (a conflict, for example): nothing changed.
        return EXIT_WAITING
    _forget_checks(session)
    if any(outcome.status not in _UNDONE_STATUSES for outcome in outcomes):
        return EXIT_REFUSED
    return EXIT_OK


# sessions and resume


def run_sessions(args: argparse.Namespace) -> int:
    """List the sessions (newest first), or `prune --keep N` (ADR 0010)."""
    ctx = _open(args, trust=False)
    if args.sessions_command == "prune":
        return _prune(ctx, args.keep)
    types = action_types(ctx.registry)
    summaries = Session.list_sessions(ctx.root, action_types=types)
    if not summaries:
        ctx.say(f"no session in {ctx.root}; start one with `ulak edit TASK`")
        return EXIT_WAITING
    current = next((s.id for s in summaries if s.state not in FINISHED_STATES), None)
    rows = [["  id", "mode", "backend", "state", "turn", "task"]]
    for summary in summaries:
        try:
            state = Session.load(ctx.root, summary.id, action_types=types).state
        except UlakError:
            continue
        first = state.task.strip().split("\n", 1)[0]
        task = first if len(first) <= 60 else first[:57] + "..."
        mark = "*" if summary.id == current else " "
        rows.append(
            [
                f"{mark} {summary.id}",
                summary.mode,
                terminal_line(state.backend),
                summary.state,
                f"t{summary.turn}",
                terminal_line(task),
            ]
        )
    for line in output.format_table(rows):
        ctx.say(line)
    return EXIT_OK


def _prune(ctx: _Context, keep: int) -> int:
    summaries = Session.list_sessions(ctx.root, action_types=action_types(ctx.registry))
    doomed = summaries[keep:]
    if not doomed:
        ctx.say(f"nothing to prune: {_plural(len(summaries), 'session')}, --keep {keep}")
        return EXIT_OK
    failed = False
    deleted = 0
    base = sessions_dir(ctx.root)
    for summary in doomed:
        path = base / summary.id
        if os.path.islink(path) or _is_junction(path):
            output.warn("warning: " + terminal_line(f"{path} is a link; not deleted"))
            failed = True
            continue
        try:
            _delete_session_dir(path)
        except OSError as error:
            output.warn("error: " + terminal_line(f"cannot delete {path}: {error}"))
            failed = True
            continue
        deleted += 1
        ctx.say(f"deleted session {summary.id}")
    ctx.say(f"kept {_plural(len(summaries) - deleted, 'session')}")
    return EXIT_ERROR if failed else EXIT_OK


# IO_REPARSE_TAG_MOUNT_POINT; the stat module has it on Windows only.
_MOUNT_POINT_TAG: int = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003)


def _is_junction(path: str | Path) -> bool:
    """True for a Windows directory junction (os.path.islink misses it on 3.11).

    Only the mount-point tag counts, as in shutil.rmtree: a OneDrive
    folder carries other reparse tags and is an ordinary directory.
    """
    try:
        info = os.lstat(path)
    except OSError:
        return False
    attributes = getattr(info, "st_file_attributes", 0)
    return bool(attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT) and (
        getattr(info, "st_reparse_tag", 0) == _MOUNT_POINT_TAG
    )


def _delete_session_dir(path: Path) -> None:
    """Delete a session directory so that a failed delete can be repeated.

    state.json goes last: `Session.list_sessions` lists a directory only
    while its state.json is readable, so a delete that stops part way
    (on Windows a file that an editor, a scanner or OneDrive holds open)
    leaves a session that `ulak sessions` still shows and the next
    `sessions prune` deletes. Every other entry is tried before the first
    error is raised, so that as little as possible (snapshots, the
    redaction map) stays behind. A link or junction inside is removed
    without following it.
    """
    errors: list[OSError] = []
    with os.scandir(path) as entries:
        names = sorted(entry.name for entry in entries)
    for name in names:
        if name == STATE_FILE:
            continue
        entry = os.path.join(path, name)
        try:
            if _is_junction(entry):
                os.rmdir(entry)  # the junction only, not its target
            elif os.path.isdir(entry) and not os.path.islink(entry):
                shutil.rmtree(entry)
            else:
                # A file or a symbolic link; on Windows os.unlink also
                # removes a directory link without following it.
                os.unlink(entry)
        except OSError as error:
            errors.append(error)
    if errors:
        raise errors[0]
    with contextlib.suppress(FileNotFoundError):
        os.unlink(path / STATE_FILE)
    os.rmdir(path)


def _last_activity(session: Session) -> datetime | None:
    """The time of the session's last event."""
    found: datetime | None = None
    for event in session.events():
        ts = event.get("ts")
        if not isinstance(ts, str):
            continue
        try:
            found = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        except ValueError:
            continue
    return found


def run_resume(args: argparse.Namespace) -> int:
    """DESIGN.md 12.3: load the session and continue with `go`.

    After more than `[session] stale_after_hours` without an event the chat
    is reset (DESIGN.md 8.5), so the next request is a bootstrap. A request
    that waits for its reply keeps it: the reply the user copied from the
    old chat is consumed first, and only then is the chat reset. When that
    reply is not there yet, nothing is reset and the clipboard is left as
    it is. The note about the bootstrap is printed only when the session
    does not finish.
    """
    ctx = _open(args)
    if args.session_id is None:
        session = _require_session(ctx, args)
        if session is None:
            return EXIT_WAITING
    else:
        session = Session.load(ctx.root, args.session_id, action_types=action_types(ctx.registry))
        if session.state.state in FINISHED_STATES:
            ctx.say(
                f"session {session.id} is finished ({session.state.state}); start a new "
                "session with `ulak edit TASK`"
            )
            return EXIT_WAITING
        if args.backend and args.backend != session.state.backend:
            raise UsageError(
                f"session {session.id} uses backend {session.state.backend}; --backend "
                "applies only when a session starts"
            )
    state = session.state
    backend = _backend(ctx, state.backend)
    machine = _machine(ctx, session, backend, TickOverrides())
    ctx.say(f"session {session.id} mode {state.mode} backend {state.backend}")
    driver = _Driver(ctx, machine)
    limit = ctx.config.session.stale_after_hours
    last = _last_activity(session)
    if last is not None and state.chat_turns > 0:
        hours = (datetime.now(UTC) - last).total_seconds() / 3600
        if hours > limit:
            ctx.say(
                f"the session was last active {int(hours)} hours ago (more than [session] "
                f"stale_after_hours = {limit})"
            )
            if not _stale_reset(ctx, driver):
                return driver.exit_code()
    outcome = driver.go(None)
    if not isinstance(outcome, (Finished, Stopped)):
        driver.flush_note()
    return driver.exit_code()


def _stale_reset(ctx: _Context, driver: _Driver) -> bool:
    """Reset the chat of a stale session; False when `resume` should stop here.

    A waiting request's reply belongs to the old chat: it is consumed (as
    `ulak apply` does) before the reset, so new_chat() never discards it.
    The `go` that follows starts from APPLIED, where the machine does not
    ask the edit-mode question after failing checks (DESIGN.md 6.2 step 5),
    so it is asked here, as the `go` that consumes a reply asks it; with no
    yes the reply stays applied and nothing is prepared. When the reply also
    has an ASK, this question comes first and the `go` asks the ASK.
    """
    machine = driver.machine
    waiting = machine.state.submission
    consumed: TickOutcome | None = None
    if machine.state.state == "AWAITING_REPLY" and waiting is not None:
        consumed = driver.tick(prepare_next=False, continuing=True)
        if machine.state.state == "AWAITING_REPLY":
            turn = waiting.turn_id
            ctx.say(
                f"the chat was not reset because {turn} still waits for its reply; copy the "
                f"reply to {turn} from the chat and run `ulak resume` again, or run `ulak "
                f"new-chat` to drop {turn} and start over in a new chat"
            )
            return False
    if machine.state.state in FINISHED_STATES:
        return False
    # Reset before the question: the reply is consumed and saved, so after
    # Ctrl+C at the prompt (or a no) the next request is a bootstrap too.
    machine.new_chat()
    note = "the chat was reset, so the next request is a bootstrap for a new chat"
    if (
        isinstance(consumed, Applied)
        and _asks_after_failed_checks(machine, consumed)
        and ctx.io.confirm(_FAILED_CHECKS_QUESTION) is not True
    ):
        ctx.say(note)
        ctx.say(f"{consumed.turn_id}: reply applied; run `ulak next` to prepare the next request")
        return False
    driver.note = note
    return True


# The machine's question after failing checks in edit mode (loop._decide).
_FAILED_CHECKS_QUESTION = (
    "checks failed (the results show the failures); send them to the model and continue? [y/N]"
)


def _asks_after_failed_checks(machine: StepMachine, applied: Applied) -> bool:
    """Whether the `go` that consumed `applied` would ask _FAILED_CHECKS_QUESTION.

    As loop._decide: only in edit mode with failing checks of this reply,
    and not when the reply finishes the session (DONE) or a turn or
    iteration limit stops it first.
    """
    state = machine.state
    if state.state != "APPLIED" or state.mode != "edit":
        return False
    if not applied.checks or state.last_check_passed is not False:
        return False
    if any(isinstance(r.action, Finish) and r.status == "ok" for r in applied.results):
        return False
    return state.iteration < state.max_iterations and state.turns_total < state.max_turns


def run_new_chat(args: argparse.Namespace) -> int:
    """DESIGN.md 8.5: reset the ledger and the chat turn count; next request is a bootstrap."""
    ctx = _open(args, trust=False)
    session = _require_session(ctx, args)
    if session is None:
        return EXIT_WAITING
    backend = _backend(ctx, session.state.backend)
    machine = _machine(ctx, session, backend, TickOverrides())
    machine.new_chat()
    turn = f"t{session.state.turn + 1}"
    if backend.spec.asynchronous:
        then = "run `ulak next` and paste the request into a new chat"
    else:
        then = "run `ulak go` to send it"
    ctx.say(
        f"session {session.id}: new chat; the ledger, the chat turn count and the "
        f"refused-block count are reset and the next request ({turn}) is a bootstrap with "
        f"the progress so far; {then}"
    )
    return EXIT_OK


# redact purge


def run_redact_purge(args: argparse.Namespace) -> int:
    """DESIGN.md 11.5: delete the redaction maps of finished sessions left behind."""
    ctx = _open(args, trust=False)
    types = action_types(ctx.registry)
    removed = 0
    failed = False
    for summary in Session.list_sessions(ctx.root, action_types=types):
        if summary.state not in FINISHED_STATES:
            continue
        path = sessions_dir(ctx.root) / summary.id / REDACTION_MAP_FILE
        try:
            path.unlink()
        except FileNotFoundError:
            continue
        except OSError as error:
            # Windows: another process holds the file open.
            output.warn("error: " + terminal_line(f"cannot delete {path}: {error}"))
            failed = True
            continue
        removed += 1
        ctx.say(f"removed the redaction map of session {summary.id}")
    if removed:
        ctx.say(f"{_plural(removed, 'redaction map')} removed")
    elif not failed:
        ctx.say("no redaction maps of finished sessions to remove")
    return EXIT_ERROR if failed else EXIT_OK

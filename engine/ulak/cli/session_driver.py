"""The driver that runs the step machine for one session command.

`_Driver` ticks the machine (ulak/core/loop.py), prints what happened
and turns the outcome into an exit code (DESIGN.md 6.3, 8.1 to 8.3).
The helpers that describe results, reply problems and a session's state
are shared with the relay, watch and inspection commands. Split out of
ulak/cli/commands_session.py.
"""

from __future__ import annotations

import argparse
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from ulak.backends.base import Backend
from ulak.cli import output
from ulak.cli.session_context import (
    EXIT_ERROR,
    EXIT_OK,
    EXIT_REFUSED,
    EXIT_WAITING,
    _Context,
    _warn_app_control,
    commands_line,
    net_change_report,
)
from ulak.cli.session_terminal import (
    _EMPTY_MESSAGE,
    MALFORMED_HINT,
    REPEATED_REFUSAL_APPLIED,
    REPEATED_REFUSAL_NEXT,
    REPEATED_REFUSAL_NEXT_PLAIN,
    _indented,
    chat_damage,
    left_out_line,
    printable_error,
    terminal_line,
    terminal_text,
)
from ulak.core.context.builder import is_check_result
from ulak.core.edit.applier import DRY_RUN, result_text
from ulak.core.loop import (
    AUTO_APPROVED,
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
    action_types,
    make_machine,
)
from ulak.core.session import FINISHED_STATES, Session
from ulak.core.types import (
    ActionResult,
    AskUser,
    CreateFile,
    DeleteFile,
    EditFile,
    FindInFiles,
    Finish,
    ListTree,
    Mode,
    PlanText,
    ReadFile,
    RewriteFile,
    RunCommand,
    UlakError,
)
from ulak.tools import ToolRegistry

# Results that count as "some blocks refused" for exit code 4. A RUN,
# DELETE or ASK that a dry run did not execute is `skipped` with a summary
# that starts with "(dry run)"; that is not a refusal.
_REFUSED_STATUSES = frozenset(
    {"refused", "failed", "skipped", "needs_confirmation", "not_allowed_in_mode"}
)


# The parser's message for a refused block starts with "block N (" and the
# one for an unknown verb names it (docs/protocol.md 1.7); a missing reply
# id or a stray line refuses nothing.
_REFUSED_BLOCK = re.compile(r"^block [0-9]+ \(|unknown_verb")

# The start of the reason of a stop at the turn limit (ulak/core/step_decide.py).
_TURN_LIMIT = "turn limit reached"


def _overrides(args: argparse.Namespace) -> TickOverrides:
    dry_run = getattr(args, "dry_run", None)
    return TickOverrides(
        dry_run=dry_run if isinstance(dry_run, bool) else None,
        preview="ask" if args.preview else None,
        strict=True if args.strict else None,
    )


def _machine(
    ctx: _Context, session: Session, backend: Backend, overrides: TickOverrides
) -> StepMachine:
    machine = make_machine(
        ctx.root, session, ctx.config, backend, ctx.io, overrides, global_dir=ctx.global_dir
    )
    if backend.spec.asynchronous:
        # A relay channel (the clipboard) is shared by every session.
        machine.foreign_replies = _foreign_replies(ctx, session)
    return machine


def _placed_at(session: Session) -> str | None:
    """When the request of the current turn was last placed (`ts` of its event)."""
    submission = session.state.submission
    if submission is None:
        return None
    found: str | None = None
    try:
        for event in session.events():
            ts = event.get("ts")
            if (
                event.get("type") in ("part_placed", "turn_prepared")
                and event.get("turn") == submission.turn_id
                and isinstance(ts, str)
            ):
                found = ts
    except (UlakError, OSError):
        return None
    return found


def _foreign_replies(ctx: _Context, session: Session) -> dict[str, str]:
    """`foreign_replies` for the repository and the tools of `ctx`."""
    return foreign_replies(ctx.root, ctx.registry, session, verbose=ctx.verbose)


def foreign_replies(
    root: Path, registry: ToolRegistry, session: Session, *, verbose: bool = False
) -> dict[str, str]:
    """Hashes of the replies other sessions consumed after this request was placed.

    M1.F audit: two sessions both have a t1. Without this, the reply a newer
    session consumed would be applied again by an older unfinished one that
    `go` continues once the newer one finished. A reply another session
    consumed before this session placed its request is not counted: the
    model may give this session the same short reply. The event times have
    whole seconds; at the same second the reply counts when the other
    session is the newer one. A session whose files cannot be read is
    skipped (`--verbose` names it).
    """
    found: dict[str, str] = {}
    placed = _placed_at(session)
    types = action_types(registry)
    for summary in Session.list_sessions(root, action_types=types):
        if summary.id == session.id:
            continue
        newer = summary.id > session.id
        try:
            other = Session.load(root, summary.id, action_types=types)
            events = list(other.events())
        except (UlakError, OSError) as error:
            if verbose:
                output.warn(
                    terminal_line(
                        f"note: session {summary.id} skipped when looking for its replies: {error}"
                    )
                )
            continue
        for event in events:
            digest = event.get("sha256")
            turn = event.get("turn")
            ts = event.get("ts")
            if (
                event.get("type") != "reply_received"
                or not isinstance(digest, str)
                or event.get("dry_run") is True
            ):
                continue
            earlier = isinstance(ts, str) and placed is not None and ts < placed
            same_second = isinstance(ts, str) and ts == placed and not newer
            if earlier or same_second:
                continue
            found[digest] = f"session {other.id} at {turn}"
    return found


# Printing what happened


def _verb(registry: ToolRegistry, action: object) -> str:
    for spec in registry.all():
        if type(action) is spec.action_type:
            return spec.verb
    return type(action).__name__.upper()


def _argument(action: object) -> str:
    """What the block named after its verb (as the result lines of docs/protocol.md 3)."""
    if isinstance(action, ReadFile):
        if action.line_range is None:
            return action.path
        return f"{action.path} {action.line_range[0]}-{action.line_range[1]}"
    if isinstance(action, FindInFiles):
        return f"{action.scope} {action.pattern}"
    if isinstance(action, ListTree):
        return action.path if action.depth is None else f"{action.path} {action.depth}"
    if isinstance(action, RunCommand):
        return action.command
    if isinstance(action, (EditFile, CreateFile, RewriteFile, DeleteFile)):
        return action.path
    if isinstance(action, (Finish, AskUser, PlanText)):
        return ""
    path = getattr(action, "path", "")
    return path if isinstance(path, str) else ""


def _result_line(registry: ToolRegistry, turn: str, result: ActionResult, mode: Mode) -> str:
    """One result line for the terminal.

    A check reads `passed` or `failed` instead of the protocol status `ok`
    (which only says that the command ran), and an action whose
    confirmation `[commands] approval = "auto"` answered says so.
    """
    verb = _verb(registry, result.action)
    argument = _argument(result.action)
    head = f"{verb} {argument}" if argument else verb
    if result.status == "not_allowed_in_mode":
        text = f"not allowed in {mode} mode"
    elif result.status == "ok" and is_check_result(result):
        text = ("passed, " if result.exit_code == 0 else "failed, ") + result.summary
    elif isinstance(result.action, Finish) and result.status == "ok":
        text = result.action.summary.strip().split("\n", 1)[0][:100] or "ok"
    else:
        text = result_text(result)
    if result.detail.startswith(AUTO_APPROVED):
        text += " (approved automatically)"
    return terminal_line(f"{turn}: {head}: {text}")


def _is_refusal(result: ActionResult) -> bool:
    if result.status not in _REFUSED_STATUSES:
        return False
    return not (result.status == "skipped" and result.summary.startswith(DRY_RUN))


def _room_option(reason: str) -> str:
    """The start option that gives a new session more room after a limit stop."""
    return "--max-turns N" if reason.startswith(_TURN_LIMIT) else "--max-iterations N"


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def refused_again(state: Any) -> bool:
    """The last consumed reply refused a block the reply before it refused the same way.

    Step 5 then stops the session (decision 0031), at once or at the next
    `ulak next` after `ulak apply`, so no request asks for the block again.
    """
    return any(block.times >= REFUSALS_TO_STOP for block in state.refused_blocks)


def reply_hints(machine: Any, problems: Sequence[str]) -> tuple[bool, str | None]:
    """For the shell and the gui: whether a next request follows, and the chat hint.

    After the reply that refused a block the second time no next request
    is prepared (decision 0031), so no hint may promise one. Otherwise a
    relay backend gets MALFORMED_HINT when a problem refuses a block the
    chat may have damaged (docs/protocol.md 1.7), as `ulak go` prints it.
    """
    if refused_again(machine.state):
        return False, None
    if machine.backend.spec.asynchronous and any(map(chat_damage, problems)):
        return True, MALFORMED_HINT
    return True, None


def chat_damaged(session: Session, asynchronous: bool) -> bool:
    """Whether the chat steps of decision 0031 apply after a repeated refusal.

    A relay backend, and the last consumed reply has a block refused as
    the chat may have damaged it (`chat_damage`); a synchronous backend
    has no chat, and a matcher refusal is no copy damage.
    """
    if not asynchronous:
        return False
    last = _last_reply(session)
    return last is not None and any(map(chat_damage, last[1]))


def repeated_results(session: Session) -> Path | None:
    """The results file of the last stop after a repeated refusal (decision 0031)."""
    found: Path | None = None
    for event in session.events():
        ref = event.get("results")
        if event.get("type") == "refusal_repeated" and isinstance(ref, str):
            found = session.dir / ref
    return found


def _files_changed(session: Session) -> int:
    paths = {
        str(event.get("path"))
        for event in session.events()
        if event.get("type") in ("file_written", "file_deleted")
    }
    return len(paths)


def _checks_failed(state: Any) -> bool:
    """The last reply ran checks and they failed."""
    return state.last_check_passed is False and any(
        is_check_result(result) for result in state.pending_results
    )


def _last_reply(session: Session) -> tuple[str, list[str]] | None:
    """The turn and the parse problems of the last consumed reply (not a dry run)."""
    found: tuple[str, list[str]] | None = None
    for event in session.events():
        if event.get("type") != "reply_received" or event.get("dry_run") is True:
            continue
        turn = event.get("turn")
        problems = event.get("problems")
        if isinstance(turn, str):
            listed = [str(p) for p in problems] if isinstance(problems, list) else []
            found = (turn, listed)
    return found


def _reply_problems(session: Session, turn: str) -> list[str]:
    """The parse problems of the reply consumed for `turn`."""
    last = _last_reply(session)
    return last[1] if last is not None and last[0] == turn else []


def _arg(path: Path) -> str:
    """A path as a command line argument: quoted when it holds a blank."""
    text = str(path)
    return f'"{text}"' if any(c.isspace() for c in text) else text


def _part_size(session: Session, turn: str) -> int:
    size = 0
    for event in session.events():
        if event.get("type") == "turn_prepared" and event.get("turn") == turn:
            found = event.get("size")
            size = found if isinstance(found, int) else size
    return size


def _last_seq(session: Session) -> int:
    seq = 0
    for event in session.events():
        value = event.get("seq")
        if isinstance(value, int):
            seq = max(seq, value)
    return seq


class _Driver:
    """Ticks the machine, prints each step and keeps what the exit code needs."""

    def __init__(
        self,
        ctx: _Context,
        machine: StepMachine,
        *,
        from_clipboard: bool = True,
    ) -> None:
        self.ctx = ctx
        self.machine = machine
        self.from_clipboard = from_clipboard
        self.progressed = False
        # A reply was consumed in this invocation, and the last tick's outcome.
        self.consumed = False
        self.last: TickOutcome | None = None
        self.refused = False
        self.failed = False
        self.recommended = False
        # The end of the request line; None: chosen by `_then`.
        self.then: str | None = None
        # Printed once, before the next request (or when `go` stops short of one).
        self.note: str | None = None
        self.start_seq = _last_seq(machine.session)
        self._printed: Applied | None = None
        # The machine asks its questions (the ASK, the edit-mode question
        # after failing checks) inside the tick that consumed the reply;
        # the results are printed before the first of them.
        ctx.io.asynchronous = machine.backend.spec.asynchronous
        ctx.io.free_question = lambda: machine.state.pending_question
        ctx.io.before_prompt = self._flush_applied

    @property
    def session(self) -> Session:
        return self.machine.session

    def say(self, text: str) -> None:
        self.ctx.say(text)

    # Ticking

    def tick(self, prepare_next: bool = True, *, continuing: bool = False) -> TickOutcome:
        """One tick; `continuing` when a `go` follows, so "run `ulak next`" is not printed."""
        before = self.machine.state.state
        try:
            outcome = self.machine.tick(prepare_next)
            self.last = outcome
        finally:
            # Also when the tick raised or was interrupted after it consumed
            # a reply: the files are written, so the user sees what happened.
            self._flush_applied()
        applied = self.machine.applied
        if (
            applied is not None
            and self.from_clipboard
            and not self._dry_run()
            and not isinstance(outcome, Prepared)
        ):
            consumed = getattr(self.machine.backend, "consumed", None)
            if callable(consumed):
                consumed(None)
        if not (
            continuing and isinstance(outcome, Applied) and self.machine.state.state == "APPLIED"
        ):
            self._print_outcome(outcome, before)
        return outcome

    def flush_note(self) -> None:
        """Print the pending note, once."""
        if self.note is not None:
            self.say(self.note)
            self.note = None

    def _flush_applied(self) -> None:
        """Print the results of the reply consumed in this tick, once."""
        applied = self.machine.applied
        if applied is None or applied is self._printed:
            return
        self._printed = applied
        self.progressed = True
        self.consumed = True
        self._print_applied(applied)

    def go(self, max_turns: int | None) -> TickOutcome:
        """The `ulak go` loop of DESIGN.md 6.3 (the bounds of `loop.drive`).

        `max_turns` is `ulak go --max-turns N`: at most N requests prepared
        in this run. Without it the bound is the session's turn limit,
        which counts consumed replies (6.5): the machine stops after the
        last reply it allows, so the loop sends every request it prepared
        and pauses only after `max_turns` requests were sent in this run.
        """
        spec = self.machine.backend.spec
        state = self.machine.state
        prepared = 0
        sent = 0
        while True:
            if state.state == "AWAITING_REPLY":
                sent += 1  # this tick collects, which sends a synchronous request
            outcome = self.tick()
            if not isinstance(outcome, Prepared) or spec.asynchronous:
                return outcome
            prepared += 1
            per_run = spec.turns_per_invocation
            if per_run is not None and prepared >= per_run:
                # The request is prepared, not sent: a backend such as
                # m365copilot posts it in collect, in the next run (M3-10).
                most = "one request" if per_run == 1 else f"at most {per_run} requests"
                self.say(
                    f"paused: the {spec.name} backend sends {most} per run; "
                    f"{outcome.turn_id} is prepared; run `ulak go` to send it"
                    + self._last_request_note()
                )
                return outcome
            if max_turns is not None and prepared >= max_turns:
                head = (
                    f"paused after {_plural(prepared, 'request')} in this run (--max-turns "
                    f"{max_turns}); {outcome.turn_id} is prepared"
                )
                if sent == 0:
                    # D 6.3: the bound counts prepared requests, and a run
                    # that starts in NEW, APPLIED or NEEDS_USER has none
                    # waiting, so `--max-turns 1` sends nothing.
                    head += (
                        " but not sent: this run started with no request to send, and "
                        "--max-turns counts the requests it prepares; run `ulak go` to send it"
                    )
                else:
                    head += "; run `ulak go` to continue"
                self.say(head + self._last_request_note())
                return outcome
            if max_turns is None and sent >= state.max_turns:
                # Only a backend that keeps losing the conversation gets
                # here: its requests bring no reply that counts.
                self.say(
                    f"paused after {_plural(sent, 'request')} sent in this run (max_turns "
                    f"{state.max_turns}); {outcome.turn_id} is prepared; run `ulak go` to send it"
                    + self._last_request_note()
                )
                return outcome

    def _last_request_note(self) -> str:
        """For a pause: when the prepared request's reply reaches the turn limit (6.5)."""
        state = self.machine.state
        if state.turns_total + 1 < state.max_turns:
            return ""
        return f"; after its reply the session reaches its turn limit (max_turns {state.max_turns})"

    def exit_code(self) -> int:
        if self.failed:
            return EXIT_ERROR
        if self._refused_blocks():
            self.refused = True
        if self.refused:
            return EXIT_REFUSED
        if isinstance(self.last, WaitingForReply) and not self.consumed:
            # D 8.2: a rejected reply is exit 3, also when this run prepared
            # the request (a synchronous backend sends and collects in one
            # run, M2-3).
            return EXIT_WAITING
        return EXIT_OK if self.progressed else EXIT_WAITING

    # Printing

    def _dry_run(self) -> bool:
        override = self.machine.overrides.dry_run
        return self.machine.state.dry_run if override is None else override

    def _print_applied(self, applied: Applied) -> None:
        self._print_results(applied)
        if refused_again(self.machine.state):
            # Decision 0031: no next request will ask the model to resend
            # the block; the stop message says what to do instead.
            return
        problems = _reply_problems(self.session, applied.turn_id)
        if any("): truncated" in problem for problem in problems):
            # DESIGN.md 8.7: the next step for a cut-off block. Only a relay
            # reply is copied by hand; a synchronous backend names its own
            # output limit on stderr when the server stopped the reply there.
            if self.machine.backend.spec.asynchronous:
                self.say(
                    "hint: a block was cut off; if the chat was still writing when you copied "
                    "the reply, do not copy it again: paste the next request, which tells the "
                    "model that the block was cut off"
                )
            else:
                self.say(
                    "hint: a block was cut off; the next request tells the model that the "
                    "block was cut off"
                )
        if self.machine.backend.spec.asynchronous and any(map(chat_damage, problems)):
            # DESIGN.md 8.7: the problem line tells the model what to resend;
            # the user is told what to check in the chat (Windows trial: a
            # chat changed markup and dropped a `@@ REPLACE` line).
            self.say(MALFORMED_HINT)

    def _print_results(self, applied: Applied) -> None:
        registry = self.ctx.registry
        mode = self.machine.state.mode
        verbose = self.ctx.verbose
        for result in (*applied.results, *applied.checks):
            action = result.action
            if result.status == "ok" and isinstance(action, (Finish, AskUser, PlanText)):
                continue  # shown with the outcome (DONE, the question, the plan)
            self.say(_result_line(registry, applied.turn_id, result, mode))
            refused = _is_refusal(result)
            if refused:
                self.refused = True
            dry = result.summary.startswith(DRY_RUN)
            if result.detail and (verbose or refused or dry):
                self._detail(result.detail)
            elif result.detail_ref and isinstance(action, RunCommand) and result.exit_code:
                self.say(f"  output: {self.session.dir / result.detail_ref}")

    def _detail(self, detail: str) -> None:
        for line in terminal_text(detail).rstrip("\n").split("\n"):
            self.say(f"  {line}" if line else "")

    def _print_outcome(self, outcome: TickOutcome, before: str) -> None:
        state = self.machine.state
        if isinstance(outcome, Prepared):
            self.progressed = True
            self.flush_note()
            self._print_prepared(outcome)
        elif isinstance(outcome, WaitingForReply):
            # The step machine names the clipboard only on a relay backend;
            # on a synchronous one a warning on stderr names a content
            # filter or a refusal when the server reported one (M2-3).
            self.say(terminal_line(outcome.message))
            missing = (
                _missing_clipboard_file(self.machine.backend)
                if outcome.message == _EMPTY_MESSAGE
                else None
            )
            if missing is not None:
                self.say(
                    terminal_line(
                        f"hint: the clipboard file {missing} does not exist; check the path "
                        "given with --clipboard-file (or [backends.clipboard] file)"
                    )
                )
            else:
                self.ctx.io.show_hint(outcome.message)
        elif isinstance(outcome, Applied):
            if self._dry_run() and state.state == "AWAITING_REPLY":
                self.say(
                    "dry run: nothing was written and nothing was run; to apply this reply, "
                    "run `ulak apply --no-dry-run` (or `ulak go --no-dry-run`)"
                )
            elif state.state == "APPLIED" and state.pending_question is not None:
                # `ulak apply` on a reply with an ASK: the question waits in
                # APPLIED (D 6.2 step 5); `ulak answer` takes it.
                self._print_question(state.pending_question)
            elif state.state == "APPLIED":
                done = next(
                    (
                        r.action.summary
                        for r in state.pending_results
                        if isinstance(r.action, Finish) and r.status == "ok"
                    ),
                    None,
                )
                # A second `ulak apply` before `ulak next` consumes nothing.
                applied = (
                    "the reply was applied before; nothing new was applied"
                    if before == "APPLIED"
                    else "reply applied"
                )
                if done is not None:
                    # `ulak apply` on a reply with DONE: `ulak next` finishes.
                    self._print_summary(outcome.turn_id, "DONE", done)
                    self.say(f"{outcome.turn_id}: {applied}; run `ulak next` to finish the session")
                elif refused_again(state):
                    # Decision 0031: step 5 stops at `ulak next`, it does
                    # not prepare a request (before the failing-checks
                    # question, as in step 5).
                    self.say(
                        f"{outcome.turn_id}: {REPEATED_REFUSAL_APPLIED}; run `ulak next` to stop "
                        "the session and see what to do instead"
                    )
                elif _checks_failed(state):
                    self.say(
                        f"{outcome.turn_id}: checks failed; run `ulak next` to send the failures "
                        "to the model (or fix them yourself first)"
                    )
                else:
                    self.say(
                        f"{outcome.turn_id}: {applied}; run `ulak next` to prepare the next request"
                    )
        elif isinstance(outcome, NeedsUser):
            self._print_question(outcome.question)
        elif isinstance(outcome, Finished):
            if before not in FINISHED_STATES:
                self.progressed = True
            self._print_done(outcome.summary)
        elif isinstance(outcome, Stopped):
            if before not in FINISHED_STATES:
                self.progressed = True
            self.say(terminal_line(f"t{state.turn}: stopped: {outcome.reason}"))
            changed = _files_changed(self.session)
            self.say(
                f"stopped after {_plural(state.turns_total, 'turn')}, "
                f"{_plural(changed, 'file')} changed"
            )
            ran = commands_line(self.session)
            if ran is not None:
                self.say(ran)
            if before not in FINISHED_STATES and outcome.reason.startswith(REPEATED_REFUSAL):
                self._print_repeated_stop(changed)
            elif before not in FINISHED_STATES:
                self.say(
                    "the session cannot continue; the files keep their changes ("
                    + ("`ulak undo --session` reverses them; " if changed else "")
                    + "the last results were not sent to the model); to go on, start a new "
                    "session, with more room if needed: ulak "
                    + f"{state.mode} TASK {_room_option(outcome.reason)}"
                )
        elif isinstance(outcome, BackendFailed):
            self.failed = True
            output.warn(f"error: {printable_error(str(outcome.error), self.ctx.config)}")
            _warn_app_control(outcome.error)

    def _print_repeated_stop(self, changed: int) -> None:
        """Decision 0031: why the session stopped, where the results are, what to do."""
        self.say(
            "the model sent a block that was refused for the same reason in "
            f"{REFUSALS_TO_STOP} replies in a row; another request would most likely bring it back the same way, so the "
            "session stopped instead of sending one"
        )
        results = repeated_results(self.session)
        kept = (
            "the files keep their changes (`ulak undo --session` reverses them); "
            if changed
            else ""
        )
        where = (
            f"the results the model did not receive are in {results}"
            if results is not None
            else "the results were not sent to the model"
        )
        self.say(terminal_line(kept + where))
        chat = chat_damaged(self.session, self.machine.backend.spec.asynchronous)
        steps = REPEATED_REFUSAL_NEXT if chat else REPEATED_REFUSAL_NEXT_PLAIN
        self.say(steps.format(mode=self.machine.state.mode))

    def _print_summary(self, turn: str, label: str, summary: str) -> None:
        """`tN: DONE: text`, or the label and the indented lines of a longer text."""
        lines = _indented(summary)
        if len(lines) > 1:
            # Indented as the model's question is, so that no line of the
            # body can pass for a result line or the summary below.
            self.say(f"{turn}: {label}:")
            for line in lines:
                self.say(line)
        else:
            self.say(f"{turn}: {label}: {terminal_text(summary).strip()}")

    def _print_question(self, question: str) -> None:
        turn = f"t{self.machine.state.turn}"
        lines = _indented(question)
        if len(lines) > 1:
            self.say(f"{turn}: the model asks:")
            for line in lines:
                self.say(line)
        else:
            self.say(f"{turn}: the model asks: {terminal_text(question).strip()}")
        self.say("answer with: ulak answer TEXT")

    def _print_prepared(self, outcome: Prepared) -> None:
        spec = self.machine.backend.spec
        if spec.asynchronous:
            self.say(request_line(outcome, spec.unit, self._then()))
        elif self.ctx.verbose:
            self.say(f"{outcome.turn_id}: request prepared ({outcome.size:,} {spec.unit})")
        if outcome.part <= 1:
            # Once per request, not again for each later part.
            left_out = left_out_line(self.machine.session, outcome.turn_id)
            if left_out is not None:
                self.say(left_out)
        self._recommend_new_chat()

    def _then(self) -> str:
        if self.then is not None:
            return self.then
        return THEN_APPLY if _write_only(self.machine.backend) else "then run: ulak go"

    def _recommend_new_chat(self) -> None:
        """DESIGN.md 8.5: recommend a new chat once the chat had turns_per_chat requests."""
        if self.recommended:
            return
        options = getattr(self.machine.backend, "options", None)
        if not isinstance(options, Mapping):
            return
        limit = options.get("turns_per_chat")
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
            return
        turns = self.machine.state.chat_turns
        if turns < limit:
            return
        self.recommended = True
        name = self.machine.backend.spec.name
        self.say(
            f"note: this chat has had {_plural(turns, 'request')} ([backends.{name}] "
            f"turns_per_chat = {limit}); consider a new chat: run `ulak new-chat`, then "
            "`ulak next`, and paste into a new chat"
        )

    def _print_done(self, summary: str) -> None:
        state = self.machine.state
        label = "DONE"
        if (
            state.mode == "plan"
            and any(
                isinstance(r.action, PlanText) and r.status == "ok" for r in state.pending_results
            )
            and not any(
                isinstance(r.action, Finish) and r.status == "ok" for r in state.pending_results
            )
        ):
            label = "PLAN"
        self._print_summary(f"t{state.turn}", label, summary)
        self.say(
            f"finished after {_plural(state.turns_total, 'turn')}, "
            f"{_plural(_files_changed(self.session), 'file')} changed"
        )
        if state.mode in ("edit", "auto") or _files_changed(self.session):
            # Decision 0028: what the session changed, next to the model's claim.
            for line in net_change_report(self.ctx.root, self.ctx.config, self.session):
                self.say(line)
        ran = commands_line(self.session)
        if ran is not None:
            # M1.T16: undo reverses ulak's own writes, not what these did.
            self.say(ran)
        plan = self.session.dir / PLAN_FILE
        if state.mode == "plan" and plan.is_file():
            # DESIGN.md 6.4: a plan session feeds `ulak edit --from-plan`.
            self.say(terminal_line(f"carry out the plan with: ulak edit --from-plan {_arg(plan)}"))

    def _refused_blocks(self) -> bool:
        """Blocks the parser refused in the replies this invocation consumed."""
        for event in self.session.events():
            seq = event.get("seq")
            if not isinstance(seq, int) or seq <= self.start_seq:
                continue
            if event.get("type") != "reply_received":
                continue
            problems = event.get("problems")
            if isinstance(problems, list) and any(
                isinstance(p, str) and _REFUSED_BLOCK.search(p) for p in problems
            ):
                return True
        return False


# The end of the request line (DESIGN.md 8.3) when `go` cannot read the
# reply: the request was printed or written to a file, or the clipboard can
# only be written (OSC 52).
THEN_APPLY = "then run: ulak apply --stdin (or --from-file PATH) with the reply, and ulak next"


# The same while `ulak watch` runs: it applies the reply itself.
THEN_WATCH = "watch applies it"


def request_line(outcome: Prepared, unit: str, then: str = "then run: ulak go") -> str:
    """The line after placing a request (DESIGN.md 8.3).

    `then` is what the user does after copying the reply; `THEN_APPLY` or
    `THEN_WATCH` instead of the default.
    """
    size = f"({outcome.size:,} {unit})"
    if outcome.part > 1:
        what = f"part {outcome.part} of {outcome.parts} {size}"
    else:
        what = f"{_plural(outcome.parts, 'part')} {size}"
    return f"request {outcome.turn_id}: {what}; paste it into the chat, copy the reply, {then}"


def _missing_clipboard_file(backend: Backend) -> str | None:
    """The path of a file clipboard (`--clipboard-file`) that does not exist, else None."""
    clipboard = getattr(backend.transport, "clipboard", None)
    path = getattr(clipboard, "path", None)
    if getattr(clipboard, "name", None) != "file" or not isinstance(path, Path):
        return None
    try:
        return None if path.exists() else str(path)
    except OSError:
        return None


def _write_only(backend: Backend) -> bool:
    """The backend's clipboard can only be written (OSC 52), so `go` cannot read a reply."""
    clipboard = getattr(backend.transport, "clipboard", None)
    resolve = getattr(clipboard, "resolve", None)
    try:
        actual = resolve() if callable(resolve) else clipboard
    except UlakError:
        return False
    return getattr(actual, "name", None) in _WRITE_ONLY_CLIPBOARDS


# Clipboards that can only be written (DESIGN.md 8.8: OSC 52 through the
# terminal, ULAK_OSC52=1).
_WRITE_ONLY_CLIPBOARDS = frozenset({"osc52"})


_STATE_TEXT = {
    "NEW": "nothing sent yet; run `ulak go` (without a clipboard: `ulak next --print`)",
    "APPLIED": "reply consumed, next request not prepared; run `ulak next` or `ulak go`",
    "NEEDS_USER": "the model asked a question; answer with `ulak answer TEXT`",
    "IDLE": "conversation open in the ulak shell; type the next message there",
}


def _state_text(session: Session) -> str:
    state = session.state
    if state.state == "AWAITING_REPLY":
        submission = state.submission
        turn = submission.turn_id if submission is not None else f"t{state.turn}"
        text = f"waiting for the reply to {turn}"
        if submission is not None and len(submission.parts) > 1:
            text += f"; part {submission.part_index} of {len(submission.parts)} placed"
        return text
    if state.state == "APPLIED" and state.pending_question is not None:
        return "reply consumed, the model asked a question; answer with `ulak answer TEXT`"
    if state.state == "APPLIED" and any(
        isinstance(r.action, Finish) and r.status == "ok" for r in state.pending_results
    ):
        return "reply consumed, the model said DONE; run `ulak next` to finish the session"
    if state.state == "APPLIED" and refused_again(state):
        return f"reply consumed, {REPEATED_REFUSAL_APPLIED}; `ulak next` stops the session"
    if state.state == "APPLIED" and _checks_failed(state):
        return "reply consumed, checks failed; run `ulak next` to send the failures to the model"
    if state.state in ("DONE", "STOPPED"):
        field = "summary" if state.state == "DONE" else "reason"
        found = ""
        for event in session.events():
            if event.get("type") == "state_changed" and event.get("to") == state.state:
                value = event.get(field)
                found = value if isinstance(value, str) else found
        first = found.strip().split("\n", 1)[0]
        return terminal_line(first[:100]) if first else state.state.lower()
    return _STATE_TEXT.get(state.state, state.state)

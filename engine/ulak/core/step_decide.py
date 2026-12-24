"""Step 5 of the tick and steps 6 and 7 (DESIGN.md 6.2).

After a reply was applied: DONE, a pending question, repeated refusals
(decision 0031), the iteration and turn limits (DESIGN.md 6.5), failing
checks in edit mode, or the next request; and the end of a session or,
in a conversation session, of the current user message.
"""

from __future__ import annotations

import dataclasses
import re
import sys
import unicodedata
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, Literal

from ulak.core.config import plain_replies
from ulak.core.context.builder import escape_content, is_check_result
from ulak.core.edit.applier import BY_USER
from ulak.core.session import RefusedBlock
from ulak.core.step_core import MachineCore, _one_line, _refused_text
from ulak.core.step_types import (
    REFUSALS_TO_STOP,
    REPEATED_REFUSAL,
    Applied,
    Finished,
    NeedsUser,
    Stopped,
    TickOutcome,
)
from ulak.core.types import (
    WRITE_ACTIONS,
    ActionResult,
    AskUser,
    Finish,
    ParseProblem,
    PlanText,
    PolicyRefusal,
    RunCommand,
)

if TYPE_CHECKING:
    from ulak.core.config import Config


# The results the next request would have carried, logged at that stop.
RESULTS_FILE = "results.txt"
# The verb in a problem line of a refused block: "block 2 (EDIT a.py): ..."
# from the text codec, "call 2 (name): ..." from the tools codec.
_PROBLEM_VERB = re.compile(r"(?:block|call) [0-9]+ \((?P<verb>[A-Za-z_][A-Za-z0-9_]*)")
# The reason at the start of the summary of a refused write ("not_found").
_REASON = re.compile(r"[A-Za-z_]+")
# Whether two spellings of a path that differ in case name one file when
# refused blocks are compared (decision 0031; the platform default).
_CASE_INSENSITIVE = sys.platform in ("win32", "darwin")


def turn_limits(
    config: Config, max_iterations: int | None = None, max_turns: int | None = None
) -> tuple[int, int]:
    """`(max_iterations, max_turns)` for a new session (DESIGN.md 6.5).

    The arguments are the command line values. Without `max_turns`, a given
    `max_iterations` N makes the turn limit 3 * N unless `[auto] max_turns`
    was set explicitly (its origin is not the default).
    """
    iterations = config.auto.max_iterations if max_iterations is None else max_iterations
    if max_turns is not None:
        return iterations, max_turns
    explicit = config.origins.get("auto.max_turns", "default") != "default"
    if max_iterations is not None and not explicit:
        return iterations, 3 * max_iterations
    return iterations, config.auto.max_turns


def _is_check(result: ActionResult) -> bool:
    """A check result: a RUN that no block asked for, labelled `(check <name>)`."""
    return is_check_result(result)


class DecideMixin(MachineCore):
    """What follows an applied reply (steps 5 to 7); a part of StepMachine."""

    # Step 5 and steps 6 and 7

    def _decide(self, *, ask_on_failed_checks: bool) -> TickOutcome:
        """What follows a consumed reply (DESIGN.md 6.2 step 5, from DONE on).

        From APPLIED (`ask_on_failed_checks` False) the edit-mode question
        after failing checks is not asked: `ulak next` is the answer.
        """
        state = self.state
        done = self._done_text()
        if done is not None and plain_replies(self.config):
            if self._model_must_see():
                done = None
            state.pending_results = [
                result for result in state.pending_results if not isinstance(result.action, Finish)
            ]
        if done is not None:
            if state.mode == "auto" and state.last_check_passed is False:
                self._overrule_done()
            else:
                return self._end_message("DONE", self._redact(done))
        if state.pending_question is not None:
            answer = self.io.ask(state.pending_question)
            if answer is None:
                state.state = "NEEDS_USER"
                self._save()
                return NeedsUser(state.pending_question)
            self._record_answer(answer)
        checks_now = any(_is_check(result) for result in state.pending_results)
        if (
            state.mode == "auto"
            and self.config.auto.stop_when_checks_pass
            and checks_now
            and state.last_check_passed is True
        ):
            return self._end_message("DONE", "checks pass ([auto] stop_when_checks_pass is on)")
        repeated = [block for block in state.refused_blocks if block.times >= REFUSALS_TO_STOP]
        if repeated:
            # Before the limits: when both apply, this reason says what to do.
            return self._stop_repeated(repeated)
        if state.iteration >= state.max_iterations:
            reason = f"iteration limit reached ({state.iteration} of {state.max_iterations})"
            more = max(state.max_iterations - state.iteration_base, 1)
            what = "reply that changes files" if more == 1 else "replies that change files"
            if not self._go_past_limit(reason, more, what):
                return self._end_message("STOPPED", reason)
            # A new allowance of the same size: the next message keeps its own.
            state.iteration_base = state.iteration
            state.max_iterations = state.iteration + more
        if state.turns_total >= state.max_turns:
            reason = f"turn limit reached ({state.turns_total} of {state.max_turns})"
            more = max(state.max_turns - state.turns_base, 1)
            if not self._go_past_limit(reason, more, "request" if more == 1 else "requests"):
                return self._end_message("STOPPED", reason)
            state.turns_base = state.turns_total
            state.max_turns = state.turns_total + more
        if (
            ask_on_failed_checks
            and state.mode == "edit"
            and checks_now
            and state.last_check_passed is False
        ):
            go_on = self.io.confirm(
                "checks failed (the results show the failures); "
                "send them to the model and continue? [y/N]"
            )
            if go_on is not True:
                self._save()
                return self.applied or self._pending_applied()
        return self._prepare()

    def _go_past_limit(self, reason: str, more: int, what: str) -> bool:
        """Ask whether to go on at a limit (R1); False when the answer is no or nobody can answer."""
        answer = self.io.confirm(f"{reason}; go on for {more} more {what}? [y/N]")
        if answer is not True:
            return False
        self.session.append_event("limit_extended", reason=reason, more=more)
        self._save()
        return True

    def _refused_blocks(
        self, problems: Sequence[ParseProblem], results: Sequence[ActionResult]
    ) -> list[RefusedBlock]:
        """The refused blocks of a consumed reply, each counted in a row (decision 0031).

        A block is refused by the parser (a problem with a block index; its
        verb is read from the problem line, as ParseProblem has no verb
        field) or by the applier (a write action with status `refused`,
        except one the user declined after the preview). Its count is one
        more than the count of the same identity in the previous consumed
        reply, or 1 when that reply did not refuse it.
        """
        # Keyed by (verb, file key, reason); the value is the path as shown.
        found: dict[tuple[str, str | None, str], str | None] = {}
        for problem in problems:
            if problem.block_index is None:
                continue
            match = _PROBLEM_VERB.match(problem.message)
            verb = match.group("verb") if match is not None else ""
            shown = self._block_path(problem.path)
            found[(verb, self._refused_key(shown), problem.kind)] = shown
        for result in results:
            action = result.action
            if (
                result.status != "refused"
                or not isinstance(action, WRITE_ACTIONS)
                or result.summary.startswith(BY_USER)
            ):
                continue
            reason = _REASON.match(result.summary)
            text = reason.group() if reason is not None else _one_line(result.summary)
            shown = self._block_path(action.path)
            found[(self._verb(action), self._refused_key(shown), text)] = shown
        before = {
            (b.verb, self._refused_key(b.path), b.reason): b.times
            for b in self.state.refused_blocks
        }
        return [
            RefusedBlock(verb, shown, reason, before.get((verb, key, reason), 0) + 1)
            for (verb, key, reason), shown in found.items()
        ]

    def _block_path(self, path: str | None) -> str | None:
        """A block's path as recorded: redacted, forward slashes, no outer blanks."""
        if path is None:
            return None
        return self._redact(path.strip().replace("\\", "/"))

    def _refused_key(self, shown: str | None) -> str | None:
        """The file a recorded block path names, for comparing refused blocks.

        As `_skip_refused_files` treats paths: `./a.py` and `a.py` are one
        file, and on a case-insensitive file system so is `A.py`. The key is
        the path the policy resolves (relative, `/`), NFC-normalised and
        case-folded on Windows and macOS (the platform default, as the
        baseline compares paths); a path the policy refuses is compared as
        written. The recorded path is redacted, so both sides of a
        comparison resolve the same text.
        """
        if shown is None:
            return None
        try:
            rel = self.policies.path.resolve(shown, for_write=True).rel
        except PolicyRefusal:
            return shown
        if _CASE_INSENSITIVE:
            return unicodedata.normalize("NFC", rel).casefold()
        return rel

    def _stop_repeated(self, repeated: Sequence[RefusedBlock]) -> TickOutcome:
        """Stop after the same block was refused REFUSALS_TO_STOP times in a row (decision 0031).

        The results the next request would have carried (the result lines
        and the problem lines) are written to `turns/<turn>/results.txt`.
        """
        state = self.state
        turn_id = f"t{state.turn}"
        parts = [self.builder.results_text(state.pending_results, state.mode)]
        parts.extend(
            escape_content(self._redact(f"### {problem}")) for problem in self._last_problems()
        )
        text = "\n\n".join(part for part in parts if part) + "\n"
        ref = self.session.write_text_artifact(turn_id, RESULTS_FILE, text)
        self.session.append_event(
            "refusal_repeated",
            turn=turn_id,
            blocks=[dataclasses.asdict(block) for block in repeated],
            results=ref,
        )
        blocks = "; ".join(_refused_text(block) for block in repeated)
        return self._end_message("STOPPED", f"{REPEATED_REFUSAL} ({blocks})")

    def _answer_pending(self) -> TickOutcome:
        """NEEDS_USER: ask now; with an answer, go on as step 5 does after it.

        The checks after the question (`stop_when_checks_pass`, the
        iteration and turn limits, the edit-mode question after failing
        checks) run as they do when the question is answered in the tick
        that consumed the reply, so a later answer cannot take the session
        past its limits (DESIGN.md 6.4, 6.5).
        """
        state = self.state
        question = state.pending_question
        if question is None:
            state.state = "APPLIED"
            return self._decide(ask_on_failed_checks=False)
        answer = self.io.ask(question)
        if answer is None:
            return NeedsUser(question)
        self._record_answer(answer)
        state.state = "APPLIED"
        return self._decide(ask_on_failed_checks=True)

    def _pending_applied(self) -> Applied:
        """The Applied of the last consumed reply, from `pending_results`."""
        results = self.state.pending_results
        return Applied(
            f"t{self.state.turn}",
            tuple(r for r in results if not _is_check(r)),
            tuple(r for r in results if _is_check(r)),
        )

    def _done_text(self) -> str | None:
        """The DONE body of the last reply; in plan mode also its PLAN."""
        results = self.state.pending_results
        for result in results:
            if isinstance(result.action, Finish) and result.status == "ok":
                return result.action.summary
        if self.state.mode == "plan":
            for result in results:
                if isinstance(result.action, PlanText) and result.status == "ok":
                    return result.action.text
        return None

    def _model_must_see(self) -> bool:
        """Whether a plain reply's DONE is not the end: something failed or was asked for.

        With plain replies DONE spares the user a paste, so it holds only
        when nothing in the results needs the model (ADR 0050).
        """
        if self._last_problems():
            return True
        for result in self.state.pending_results:
            known = isinstance(result.action, (*WRITE_ACTIONS, RunCommand, Finish, PlanText))
            if not (known or is_check_result(result)):
                return True
            if result.status not in ("ok", "applied", "already_applied"):
                return True
            if result.exit_code not in (None, 0):
                return True
        return False

    def _overrule_done(self) -> None:
        """Auto mode with failing checks: the DONE goes back to the model (DESIGN.md 6.2)."""
        results = self.state.pending_results
        for index, result in enumerate(results):
            if isinstance(result.action, Finish) and result.status == "ok":
                results[index] = ActionResult(
                    action=result.action,
                    status="refused",
                    summary="you said done but checks fail",
                    detail="the checks in these results fail; fix them before you send DONE",
                )
        self.io.notify("the model said it is done, but checks fail; the failures go back to it")

    def _record_answer(self, answer: str) -> None:
        state = self.state
        question = state.pending_question or ""
        text = self._redact(answer)
        result = ActionResult(
            action=AskUser(question=question),
            status="ok",
            summary="answered",
            detail=f"the user answered:\n{text}",
        )
        for index, earlier in enumerate(state.pending_results):
            if isinstance(earlier.action, AskUser) and earlier.status == "ok":
                state.pending_results[index] = dataclasses.replace(result, action=earlier.action)
                break
        else:
            state.pending_results.append(result)
        state.pending_question = None
        self.session.append_event("user_answer", turn=f"t{state.turn}", answer=text)

    def _finish(self, name: Literal["DONE", "STOPPED"], text: str) -> TickOutcome:
        """Final state; Session.finish saves it and deletes the redaction map."""
        state = self.state
        state.state = name
        self._sync_allow()
        field = "summary" if name == "DONE" else "reason"
        self.session.append_event(
            "state_changed",
            **{"turn": f"t{state.turn}", "from": self._persisted, "to": name, field: text},
        )
        self.session.finish(name)
        self._persisted = name
        return Finished(text) if name == "DONE" else Stopped(text)

    def _end_message(self, name: Literal["DONE", "STOPPED"], text: str) -> TickOutcome:
        """`_finish` for a plain session; IDLE for a conversation session (ADR 0029)."""
        if not self.state.conversation:
            return self._finish(name, text)
        state = self.state
        state.state = "IDLE"
        field = "summary" if name == "DONE" else "reason"
        self.session.append_event(
            "state_changed",
            **{"turn": f"t{state.turn}", "from": self._persisted, "to": "IDLE", field: text},
        )
        self._persisted = "IDLE"
        # The map stays: the next message may need its placeholders.
        self._save()
        return Finished(text) if name == "DONE" else Stopped(text)

    def _idle_outcome(self) -> TickOutcome:
        """The Finished or Stopped that ended the last message, from the event log."""
        last: dict[str, Any] = {}
        for event in self.session.events():
            if event.get("type") == "state_changed" and event.get("to") == "IDLE":
                last = event
        reason = last.get("reason")
        if isinstance(reason, str):
            return Stopped(reason)
        summary = last.get("summary")
        return Finished(summary if isinstance(summary, str) else "")

    def _final_text(self, name: str) -> str:
        field = "summary" if name == "DONE" else "reason"
        text = ""
        for event in self.session.events():
            if event.get("type") == "state_changed" and event.get("to") == name:
                value = event.get(field)
                text = value if isinstance(value, str) else ""
        return text

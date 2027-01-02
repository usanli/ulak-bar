"""What follows a reply that was carried out.

The model's DONE ends the user's message when nothing in the results needs
the model; a block refused again and again and the limits stop it;
otherwise the next text is made.
"""

from __future__ import annotations

import dataclasses
import re
import sys
import unicodedata
from collections.abc import Sequence
from typing import Any, Literal

from ulak.core.edit.applier import BY_USER
from ulak.core.protocol import MEM
from ulak.core.session import RefusedBlock
from ulak.core.step_core import PROBLEM_VERB, MachineCore, _one_line, _refused_text
from ulak.core.step_types import (
    REFUSALS_TO_STOP,
    REPEATED_REFUSAL,
    Finished,
    Stopped,
    TickOutcome,
)
from ulak.core.text import escape_content
from ulak.core.types import (
    WRITE_ACTIONS,
    ActionResult,
    CheckProject,
    Finish,
    ParseProblem,
    PolicyRefusal,
    RunCommand,
    UndoChange,
    is_memory_write,
)


# The results the next request would have carried, logged at that stop.
RESULTS_FILE = "results.txt"
# The reason at the start of the summary of a refused write ("not_found").
_REASON = re.compile(r"[A-Za-z_]+")
# Whether two spellings of a path that differ in case name one file when
# refused blocks are compared (the platform default).
_CASE_INSENSITIVE = sys.platform in ("win32", "darwin")


class DecideMixin(MachineCore):
    """What follows an applied reply (steps 5 to 7); a part of StepMachine."""

    def _decide(self) -> TickOutcome:
        state = self.state
        done = next(
            (r.action.summary for r in state.pending_results if isinstance(r.action, Finish)), None
        )
        if done is not None:
            if not self._model_must_see():
                return self._end_message("DONE", self._redact(done))
            state.pending_results = [
                result for result in state.pending_results if not isinstance(result.action, Finish)
            ]
        elif self._only_memory():
            count = len(self.memory.entries)
            said = f"memory: {count} change{'' if count == 1 else 's'}"
            return self._end_message("DONE", said, by="memory")
        repeated = [block for block in state.refused_blocks if block.times >= REFUSALS_TO_STOP]
        if repeated:
            # Before the limits: when both apply, this reason says what to do.
            return self._stop_repeated(repeated)
        if state.iteration >= state.max_iterations:
            more = max(state.max_iterations - state.iteration_base, 1)
            reason = f"{more} replies changed files since your last message"
            if not self._go_past_limit(reason, more):
                return self._end_message("STOPPED", reason)
            # A new allowance of the same size: the next message keeps its own.
            state.iteration_base = state.iteration
            state.max_iterations = state.iteration + more
        if state.turns_total >= state.max_turns:
            more = max(state.max_turns - state.turns_base, 1)
            reason = f"{more} replies were carried out since your last message"
            if not self._go_past_limit(reason, more):
                return self._end_message("STOPPED", reason)
            state.turns_base = state.turns_total
            state.max_turns = state.turns_total + more
        return self._prepare()

    def _go_past_limit(self, reason: str, more: int) -> bool:
        """Ask whether to go on at a limit; False when the answer is no or nobody can answer."""
        if self.io.confirm(f"{reason}. Go on for as many more? [y/N]") is not True:
            return False
        self.session.append_event("limit_extended", reason=reason, more=more)
        self._save()
        return True

    def _refused_blocks(
        self, problems: Sequence[ParseProblem], results: Sequence[ActionResult]
    ) -> list[RefusedBlock]:
        """The refused blocks of a consumed reply, each counted in a row.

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
            match = PROBLEM_VERB.match(problem.message)
            verb = match.group("verb") if match is not None else ""
            if verb == MEM:
                continue  # told again each time, and no reason to stop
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
        """Stop after the same block was refused REFUSALS_TO_STOP times in a row.

        The results the next request would have carried (the result lines
        and the problem lines) are written to `turns/<turn>/results.txt`.
        """
        state = self.state
        turn_id = f"t{state.turn}"
        parts = [self.texts.results_text(state.pending_results, state.mode)]
        parts.extend(escape_content(self._redact(problem)) for problem in self._last_problems())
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

    def _only_memory(self) -> bool:
        """Whether the reply only changed memory, and that answers the user's message.

        In the middle of a task that changes files the results go back, as the
        model may have more to do.
        """
        state = self.state
        results = state.pending_results
        answers = state.mode in ("ask", "plan") or state.turns_total - state.turns_base == 1
        return (
            bool(results)
            and answers
            and all(is_memory_write(r.action) and r.status == "ok" for r in results)
            and not self._last_problems()
        )

    def _model_must_see(self) -> bool:
        """Whether the model has to see the results although it said DONE.

        DONE spares the user a paste, so it holds only when nothing failed
        and nothing was asked for.
        """
        if self._last_problems():
            return True
        for result in self.state.pending_results:
            quiet = (*WRITE_ACTIONS, RunCommand, CheckProject, UndoChange, Finish)
            if not isinstance(result.action, quiet) and not is_memory_write(result.action):
                return True
            if result.status not in ("ok", "applied", "already_applied"):
                return True
            if result.exit_code not in (None, 0):
                return True
        return False

    def _end_message(
        self, name: Literal["DONE", "STOPPED"], text: str, *, by: str = "done"
    ) -> TickOutcome:
        """The user's message is done with, or stopped; the next one goes on in the same chat."""
        state = self.state
        state.state = "IDLE"
        field = "summary" if name == "DONE" else "reason"
        self.session.append_event(
            "state_changed",
            **{"turn": f"t{state.turn}", "from": self._persisted, "to": "IDLE", field: text,
               "by": by if name == "DONE" else "stopped"},
        )
        self._persisted = "IDLE"
        # The map stays: the next message may need its placeholders.
        self._save()
        return Finished(text, by) if name == "DONE" else Stopped(text)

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
        return Finished(
            summary if isinstance(summary, str) else "", str(last.get("by") or "done")
        )

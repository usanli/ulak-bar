"""Making the next text for the model, and handing over its parts."""

from __future__ import annotations

from ulak.core.memory.render import count_profile_asked
from ulak.core.step_core import MachineCore, _refused_text
from ulak.core.step_types import REFUSALS_TO_STOP, REFUSALS_TO_WARN, Prepared, TickOutcome
from ulak.core.text import join
from ulak.core.types import Submission, UlakError


class RequestMixin(MachineCore):
    """Building and sending texts; a part of StepMachine."""

    def _prepare(self) -> TickOutcome:
        """The next text: the first one of a chat, or the results of the last reply."""
        state = self.state
        turn_id = f"t{state.turn + 1}"
        first = state.chat_turns == 0
        if first:
            message = state.user_message if state.user_message is not None else state.task
            changed = self._changed_files() if state.turns_total else ()
            text = self.texts.first(state, turn_id, message=message, changed=changed)
        else:
            text = self.texts.following(
                state,
                turn_id,
                problems=[*self._last_problems(), *self._repeat_warnings()],
                message=state.user_message if state.message_pending else None,
            )
        for line in (*text.redactions(), *(f"warning: {line}" for line in text.warnings)):
            self.io.notify(line)
        if text.blocked:
            self._save()
            raise UlakError(
                f"the text {turn_id} was not made: [redact] mode is block and "
                f"{', '.join(text.blocked)} holds a detected secret"
            )
        # The placeholders of this text must be restorable in a later
        # process before they leave this one.
        self._save_map()
        submission = self.relay.send(text.sections, turn_id)
        self.texts.record(text, turn_id)
        if text.asks_profile:
            count_profile_asked(self.memory)
        state.turn += 1
        state.submission = submission
        state.chat_turns += 1
        state.state = "AWAITING_REPLY"
        state.message_pending = False
        state.chat_mode = state.mode
        whole = join(text.sections)
        ref = self.session.write_text_artifact(turn_id, "request.txt", whole)
        self.session.append_event(
            "turn_prepared",
            turn=turn_id,
            first=first,
            parts=len(submission.parts),
            size=len(whole),
            request=ref,
        )
        counts: dict[str, int] = {}
        for rules in text.redacted.values():
            for rule, count in rules.items():
                counts[rule] = counts.get(rule, 0) + count
        if counts:
            self.session.append_event("redaction", turn=turn_id, rules=counts)
        return self._placed(submission)

    def _place_next_part(self, submission: Submission) -> TickOutcome:
        self.state.submission = self.relay.next_part(submission)
        return self._placed(self.state.submission)

    def _placed(self, submission: Submission) -> TickOutcome:
        """Log the part that goes now, and save."""
        turn_id, number, count = submission.turn_id, submission.part_index, len(submission.parts)
        if count > 1:
            self.session.write_text_artifact(
                turn_id, f"part-{number}.txt", submission.parts[number - 1]
            )
        self.session.append_event("part_placed", turn=turn_id, part=number, of=count)
        self._save()
        return Prepared(turn_id, count, number)

    def _changed_files(self) -> list[str]:
        """The files the session wrote or deleted, in the order first changed."""
        found: dict[str, None] = {}
        for event in self.session.events():
            if event.get("type") in ("file_written", "file_deleted"):
                path = event.get("path")
                if isinstance(path, str) and path:
                    found[path] = None
        return list(found)

    def _repeat_warnings(self) -> list[str]:
        """The lines that tell the model a block was refused again."""
        return [
            f"{_refused_text(block)} was refused {block.times} times in a row. READ the file as "
            "it is now and send a corrected, complete block, or a smaller change; "
            f"REPORT lists what was tried. After {REFUSALS_TO_STOP} refusals in a row ulak stops."
            for block in self.state.refused_blocks
            if REFUSALS_TO_WARN <= block.times < REFUSALS_TO_STOP
        ]

    def _last_problems(self) -> list[str]:
        """What was wrong with the last reply, as logged."""
        turn_id = f"t{self.state.turn}"
        problems: list[str] = []
        for event in self.session.events():
            if event.get("type") == "reply_received" and event.get("turn") == turn_id:
                found = event.get("problems")
                problems = [str(p) for p in found] if isinstance(found, list) else []
        return problems

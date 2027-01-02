"""What the user does between replies: a message, another mode, a new chat."""

from __future__ import annotations

import copy
import typing

from ulak.core.session import FINISHED_STATES
from ulak.core.step_core import MachineCore
from ulak.core.text import Text
from ulak.core.types import Mode, UlakError

# The states in which the user may add a message or change the mode.
_OPEN_FOR_USER: frozenset[str] = frozenset({"NEW", "IDLE"})
_MESSAGE_ORIGIN = "/<your message>"


class ConversationMixin(MachineCore):
    """The user's side of the conversation; a part of StepMachine."""

    def add_user_message(self, text: str, *, mode: Mode | None = None) -> None:
        """Record the user's next message; the next tick makes the text that carries it.

        Allowed in NEW and IDLE. The message is redacted before it is stored.
        The limits and the count of blocks refused in a row start again; a
        second message before the next tick is added to the first. `mode`
        changes the mode first (`set_mode`).
        """
        state = self.state
        if state.state not in _OPEN_FOR_USER:
            raise UlakError(
                "a new message can be added once the model has finished with the current one"
            )
        message = text.replace("\r\n", "\n").replace("\r", "\n").strip("\n")
        if not message.strip():
            raise UlakError("the message is empty")
        # A copy decides block mode, so a refused message leaves no trace
        # in the session map either.
        if copy.deepcopy(self.redactor).redact(message, _MESSAGE_ORIGIN).blocked:
            raise UlakError(
                "the message was not recorded: [redact] mode is block and it holds a "
                "detected secret"
            )
        if mode is not None:
            self.set_mode(mode)
        result = self.redactor.redact(message, _MESSAGE_ORIGIN)
        if result.hits:
            for line in Text(redacted={"your message": dict(result.hits)}).redactions():
                self.io.notify(line)
        redacted = result.text
        if state.state == "NEW":
            state.task = f"{state.task.rstrip()}\n\n{redacted}" if state.task.strip() else redacted
        elif state.message_pending and state.user_message is not None:
            state.user_message = f"{state.user_message}\n\n{redacted}"
        else:
            state.refused_blocks = []
            iterations = state.max_iterations - state.iteration_base
            turns = state.max_turns - state.turns_base
            state.iteration_base = state.iteration
            state.turns_base = state.turns_total
            state.max_iterations = state.iteration + iterations
            state.max_turns = state.turns_total + turns
            state.user_message = redacted
            state.message_pending = True
        self.session.append_event("user_message", turn=f"t{state.turn + 1}", text=redacted)
        self._save()

    def set_mode(self, mode: Mode) -> None:
        """Change the mode in NEW or IDLE; the next text tells the model."""
        if mode not in typing.get_args(Mode):
            names = ", ".join(typing.get_args(Mode))
            raise UlakError(f"unknown mode {mode!r}; the modes are {names}")
        if self.state.state not in _OPEN_FOR_USER:
            raise UlakError("the mode can change once the model has finished with the message")
        self._change_mode(mode)

    def switch_mode(self, mode: Mode) -> None:
        """Change the mode while a text waits for its reply.

        That text is dropped and the next tick makes it again for the new
        mode, in the same chat, unless it is the chat's first.
        """
        state = self.state
        submission = state.submission
        if state.state != "AWAITING_REPLY" or submission is None:
            self.set_mode(mode)
            return
        if mode not in typing.get_args(Mode):
            raise UlakError(f"unknown mode {mode!r}")
        if state.chat_turns <= 1:
            self.new_chat()
        else:
            self.texts.ledger.forget_turn(submission.turn_id)
            self.relay.reset()
            state.chat_turns -= 1
            self._reopen()
        self._change_mode(mode)

    def _change_mode(self, mode: Mode) -> None:
        state = self.state
        if mode == state.mode:
            self._save()
            return
        before, state.mode = state.mode, mode
        self.session.append_event(
            "mode_changed", **{"turn": f"t{state.turn}", "from": before, "to": mode}
        )
        self._save()

    def new_chat(self) -> None:
        """Make the next text the first one of a new chat; a text that waits is dropped."""
        if self.state.state in FINISHED_STATES:
            raise UlakError("that chat has ended")
        self._reset_chat()
        self._save()

    def _reset_chat(self) -> None:
        """The model of a new chat has seen nothing, and was refused nothing."""
        state = self.state
        self.texts.ledger.reset()
        self.relay.reset()
        state.chat_turns = 0
        state.refused_blocks = []
        state.memory_repeat_pending = state.rules_repeat_pending = False
        state.memory_refusals.clear()
        state.memory_undone.clear()
        if state.state == "AWAITING_REPLY":
            self._reopen()

    def _reopen(self) -> None:
        """Back to before the open text was made."""
        state = self.state
        state.submission = None
        if state.turns_total == 0:
            state.state = "NEW"
        elif state.user_message is not None and state.turns_total == state.turns_base:
            # No reply to the current message yet: it goes out again.
            state.state = "IDLE"
            state.message_pending = True
        else:
            state.state = "APPLIED"

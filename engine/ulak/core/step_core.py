"""The shared base of the step machine mixins.

`MachineCore` declares the attributes that `StepMachine.__init__`
(ulak/core/loop.py) sets, holds the persistence helpers every step uses,
and declares, for the type checker only, the methods one mixin calls on
another.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import TYPE_CHECKING, Literal

from ulak.core.policy import Policies
from ulak.core.redact.redactor import Redactor
from ulak.core.session import FINISHED_STATES, RefusedBlock, Session, SessionState, StateName
from ulak.core.step_types import REPLY_ORIGIN, Applied, TickOutcome, UserIO
from ulak.core.types import (
    Action,
    ActionResult,
    ModelReply,
    ParseProblem,
    Submission,
    ToolSpec,
)
from ulak.tools import ToolRegistry
from ulak.tools.context import ToolContext

if TYPE_CHECKING:
    from ulak.core.config import ApprovalMode, Config
    from ulak.core.memory.store import MemoryStore
    from ulak.core.relay import Relay
    from ulak.core.text import TextBuilder
    from ulak.core.textfile import Eol


# The verb in a problem line of a refused block: "block 2 (EDIT a.py): ..."
# from the text codec, "call 2 (name): ..." from the tools codec.
PROBLEM_VERB = re.compile(r"(?:block|call) [0-9]+ \((?P<verb>[A-Za-z_][A-Za-z0-9_]*)")


def _refused_text(block: RefusedBlock) -> str:
    """`EDIT src/a.py: malformed`: what a stop after a repeated refusal names."""
    head = " ".join(part for part in (block.verb, block.path) if part)
    return f"{head}: {block.reason}" if head else block.reason


def _one_line(text: str) -> str:
    return " ".join(text.split())


class MachineCore:
    """What every part of `StepMachine` shares: its attributes and persistence.

    The attributes are set in `StepMachine.__init__` (ulak/core/loop.py).
    """

    session: Session
    relay: Relay
    tools: ToolRegistry
    policies: Policies
    texts: TextBuilder
    redactor: Redactor
    io: UserIO
    applied: Applied | None
    foreign_replies: dict[str, str]
    context: ToolContext
    memory: MemoryStore
    approval: ApprovalMode
    _persisted: StateName
    _newline: Eol | None

    if TYPE_CHECKING:
        # Defined by the mixins; declared here for the type checker only.

        # RequestMixin
        def _prepare(self) -> TickOutcome:
            raise NotImplementedError

        # RequestMixin
        def _place_next_part(self, submission: Submission) -> TickOutcome:
            raise NotImplementedError

        # RequestMixin
        def _last_problems(self) -> list[str]:
            raise NotImplementedError

        # ConversationMixin
        def _reset_chat(self) -> None:
            raise NotImplementedError

        # ApplyMixin
        def _consume(self, reply: ModelReply, turn_id: str, digest: str) -> TickOutcome:
            raise NotImplementedError

        # DecideMixin
        def _decide(self) -> TickOutcome:
            raise NotImplementedError

        # DecideMixin
        def _refused_blocks(
            self, problems: Sequence[ParseProblem], results: Sequence[ActionResult]
        ) -> list[RefusedBlock]:
            raise NotImplementedError

        # DecideMixin
        def _end_message(
            self, name: Literal["DONE", "STOPPED"], text: str, *, by: str = "done"
        ) -> TickOutcome:
            raise NotImplementedError

    @property
    def state(self) -> SessionState:
        return self.session.state

    @property
    def config(self) -> Config:
        return self.texts.config

    # Persistence and helpers

    def _save(self) -> None:
        """Write state.json, the redaction map and a `state_changed` event when it changed."""
        state = self.state
        self._sync_allow()
        self.session.save_state()
        if state.state not in FINISHED_STATES:
            self._save_map()
        if state.state != self._persisted:
            self.session.append_event(
                "state_changed",
                **{"turn": f"t{state.turn}", "from": self._persisted, "to": state.state},
            )
            self._persisted = state.state

    def _save_map(self) -> None:
        if self.redactor.enabled and self.state.state not in FINISHED_STATES:
            self.redactor.save()

    def _sync_allow(self) -> None:
        """Commands allowed for the session, redacted for state.json."""
        self.state.session_allow = sorted(
            {self._redact(command) for command in self.policies.command.session_allow}
        )

    def _redact(self, text: str) -> str:
        return self.redactor.redact(text, REPLY_ORIGIN).text

    def _spec_for(self, action: Action) -> ToolSpec | None:
        for spec in self.tools.all():
            if type(action) is spec.action_type:
                return spec
        return None

    def _verb(self, action: Action) -> str:
        spec = self._spec_for(action)
        return spec.verb if spec is not None else type(action).__name__.upper()

"""The shared base of the step machine mixins (DESIGN.md 6).

`MachineCore` declares the attributes that `StepMachine.__init__`
(ulak/core/loop.py) sets, holds the persistence helpers every step uses,
and declares, for the type checker only, the methods one mixin calls on
another. The mixins are ConversationMixin (step_conversation.py),
RequestMixin (step_request.py), CollectMixin (step_collect.py), ApplyMixin
(step_apply.py) and DecideMixin (step_decide.py); `StepMachine` combines them.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, Literal

from ulak.core.context.builder import ContextBuilder
from ulak.core.policy import Policies
from ulak.core.redact.redactor import Redactor
from ulak.core.session import FINISHED_STATES, RefusedBlock, Session, SessionState, StateName
from ulak.core.step_types import REPLY_ORIGIN, Applied, TickOutcome, TickOverrides, UserIO
from ulak.core.types import (
    Action,
    ActionResult,
    ImageAttachment,
    ModelReply,
    ParseProblem,
    ToolSpec,
)
from ulak.tools import ToolRegistry
from ulak.tools.context import ToolContext

if TYPE_CHECKING:
    from ulak.backends.base import Backend, Submission
    from ulak.core.config import ApprovalMode, Config
    from ulak.core.textfile import Eol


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
    backend: Backend
    tools: ToolRegistry
    policies: Policies
    builder: ContextBuilder
    redactor: Redactor
    io: UserIO
    overrides: TickOverrides
    applied: Applied | None
    foreign_replies: dict[str, str]
    context: ToolContext
    approval: ApprovalMode
    _persisted: StateName
    _newline: Eol | None
    _problems: tuple[str, list[str]] | None

    if TYPE_CHECKING:
        # Defined by the mixins; declared here for the type checker only.

        # ConversationMixin
        def _images(self, names: Sequence[str]) -> tuple[ImageAttachment, ...]:
            raise NotImplementedError

        # ConversationMixin
        def _turn_image_names(self, turn_id: str) -> list[str]:
            raise NotImplementedError

        # RequestMixin
        def _prepare(self) -> TickOutcome:
            raise NotImplementedError

        # RequestMixin
        def _place_next_part(self, submission: Submission) -> TickOutcome:
            raise NotImplementedError

        # RequestMixin
        def _last_problems(self) -> list[str]:
            raise NotImplementedError

        # CollectMixin
        def _logged_message(self, text: str) -> dict[str, Any] | None:
            raise NotImplementedError

        # CollectMixin
        def _logged_reply(self, reply: ModelReply, redactor: Redactor) -> str:
            raise NotImplementedError

        # CollectMixin
        def _reset_chat(self) -> None:
            raise NotImplementedError

        # ApplyMixin
        def _consume(
            self, reply: ModelReply, turn_id: str, digest: str | None, prepare_next: bool
        ) -> TickOutcome:
            raise NotImplementedError

        # DecideMixin
        def _decide(self, *, ask_on_failed_checks: bool) -> TickOutcome:
            raise NotImplementedError

        # DecideMixin
        def _refused_blocks(
            self, problems: Sequence[ParseProblem], results: Sequence[ActionResult]
        ) -> list[RefusedBlock]:
            raise NotImplementedError

        # DecideMixin
        def _finish(self, name: Literal["DONE", "STOPPED"], text: str) -> TickOutcome:
            raise NotImplementedError

    @property
    def state(self) -> SessionState:
        return self.session.state

    @property
    def config(self) -> Config:
        return self.builder.config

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
        """Commands allowed for the session, redacted for state.json (DESIGN.md 11.5)."""
        self.state.session_allow = sorted(
            {self._redact(command) for command in self.policies.command.session_allow}
        )

    def _dry_run(self) -> bool:
        if self.overrides.dry_run is not None:
            return self.overrides.dry_run
        return self.state.dry_run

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

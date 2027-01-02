"""Outcomes and constants shared by the step machine modules."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, TypeAlias

from ulak.core.types import ActionResult

# The redaction origin of reply text and of what the machine itself writes
# about a reply. The leading `/` makes it absolute, so `[redact] allow_paths`
# never exempts it (as runner.OUTPUT_ORIGIN and tools.context.RESULT_ORIGIN).
REPLY_ORIGIN = "/<model reply>"

# A block refused for the same reason in REFUSALS_TO_WARN replies in a row is
# pointed out to the model in the next text; REFUSALS_TO_STOP in a row stop
# the work until the user writes again.
REFUSALS_TO_WARN = 2
REFUSALS_TO_STOP = 4
REPEATED_REFUSAL = (
    f"the same block was refused {REFUSALS_TO_STOP} times in a row for the same reason"
)


@dataclass(frozen=True)
class Prepared:
    """A text waits for its way to the chat: `parts` in all, `part` the one that goes now."""

    turn_id: str
    parts: int
    part: int = 1


@dataclass(frozen=True)
class WaitingForReply:
    """The reply given was not taken; `message` says why."""

    turn_id: str
    message: str


@dataclass(frozen=True)
class Applied:
    turn_id: str
    results: tuple[ActionResult, ...]
    checks: tuple[ActionResult, ...]
    memory: str = ""  # what the reply changed in memory, for the user


@dataclass(frozen=True)
class Finished:
    summary: str
    by: str = "done"  # or `memory`: only memory commands, and all went well


@dataclass(frozen=True)
class Stopped:
    reason: str


TickOutcome: TypeAlias = Prepared | WaitingForReply | Finished | Stopped


class UserIO(Protocol):
    def confirm(self, prompt: str) -> bool | None:
        """Yes or no; None means nobody can be asked."""
        ...

    def ask(self, prompt: str) -> str | None:
        """One of the letters the prompt ends with; None means nobody can be asked."""
        ...

    def notify(self, text: str) -> None: ...

"""Outcomes, overrides and constants shared by the step machine modules.

`StepMachine.tick` (ulak/core/loop.py) returns one of the outcomes of
DESIGN.md 6.2 defined here. ulak.core.loop re-exports every public name,
and callers import them from there.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol, TypeAlias

from ulak.core.types import ActionResult, BackendError

# The redaction origin of reply text and of what the machine itself writes
# about a reply. The leading `/` makes it absolute, so `[redact] allow_paths`
# never exempts it (as runner.OUTPUT_ORIGIN and context.RESULT_ORIGIN).
REPLY_ORIGIN = "/<model reply>"

PLAN_FILE = "plan.md"

# Decision 0031 as changed by the owner on 2026-10-20 (R1): a block refused
# for the same reason in REFUSALS_TO_WARN consumed replies in a row is
# pointed out to the model in the next request; REFUSALS_TO_STOP in a row
# stops the session. Fixed: making them configurable would need new public
# configuration keys.
REFUSALS_TO_WARN = 2
REFUSALS_TO_STOP = 4
# The start of the reason of that stop; the CLI recognises it by this text.
REPEATED_REFUSAL = (
    f"the same block was refused {REFUSALS_TO_STOP} times in a row for the same reason"
)


# Outcomes (DESIGN.md 6.2)


@dataclass(frozen=True)
class Prepared:
    """A request was placed or sent: `parts` in all, `part` the one just placed.

    `size` is the size of the whole rendered request in the backend's unit,
    the same for every part (the parts are longer: they carry part headers).
    """

    turn_id: str
    parts: int
    size: int  # in the backend's unit
    part: int = 1


@dataclass(frozen=True)
class WaitingForReply:
    turn_id: str
    message: str


@dataclass(frozen=True)
class Applied:
    turn_id: str
    results: tuple[ActionResult, ...]
    checks: tuple[ActionResult, ...]


@dataclass(frozen=True)
class NeedsUser:
    question: str


@dataclass(frozen=True)
class Finished:
    summary: str


@dataclass(frozen=True)
class Stopped:
    reason: str


@dataclass(frozen=True)
class BackendFailed:
    error: BackendError


TickOutcome: TypeAlias = (
    Prepared | WaitingForReply | Applied | NeedsUser | Finished | Stopped | BackendFailed
)

# Per turn: the names of the images (ADR 0034) sent with its request.
TURN_IMAGES = "images.json"


class UserIO(Protocol):
    def confirm(self, prompt: str) -> bool | None:
        """Yes or no; None means nobody can be asked (non-interactive)."""
        ...

    def ask(self, prompt: str) -> str | None:
        """A free answer; None means nobody can be asked."""
        ...

    def notify(self, text: str) -> None: ...


@dataclass(frozen=True)
class TickOverrides:
    """Per invocation, from command line flags; None uses the session or config value."""

    dry_run: bool | None = None
    preview: Literal["never", "always", "ask"] | None = None
    strict: bool | None = None

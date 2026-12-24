"""ASK: the model needs input from the user.

Grammar (docs/protocol.md section 1.2): `@@ ASK`, the text as body,
`@@ END`. The grammar gives this verb no argument; text written after the
verb anyway becomes the first line of the text.

The handler returns `ok` with the question, redacted, as the detail and an
empty summary. It asks nobody: the step machine sets `pending_question` and
the NEEDS_USER state after the other actions (DESIGN.md section 6.2 step
3). In a dry run an ASK is not executed and reports `skipped (dry run)`
with the question as the detail (docs/protocol.md section 3).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ulak.core.edit.applier import DRY_RUN
from ulak.core.types import Action, ActionResult, AskUser, Hunk, ToolSpec
from ulak.tools import body_text
from ulak.tools.context import ToolContext

JSON_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "properties": {
        "question": {"type": "string", "description": "The question for the user."},
    },
    "required": ["question"],
    "additionalProperties": False,
}


def parse_args(argument: str, body: str, hunks: tuple[Hunk, ...]) -> AskUser:
    return AskUser(question=body_text(argument, body))


def handle(action: Action, ctx: ToolContext) -> ActionResult:
    if not isinstance(action, AskUser):
        raise TypeError(f"ASK handler got {type(action).__name__}")
    if ctx.dry_run:
        return ctx.result(action, "skipped", DRY_RUN, action.question)
    return ctx.result(action, "ok", "", action.question)


SPEC = ToolSpec(
    verb="ASK",
    kind="body",
    action_type=AskUser,
    modes=frozenset({"ask", "plan", "edit", "auto"}),
    description=(
        "Ask the user a question before continuing. The user cannot send files:"
        " ask for file contents or line ranges with READ, not ASK."
    ),
    example="@@ ASK\nShould the new function keep the old name as an alias?\n@@ END",
    json_schema=JSON_SCHEMA,
    parse_args=parse_args,
    handle=handle,
)

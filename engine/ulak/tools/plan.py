"""PLAN: plan mode output.

Grammar (docs/protocol.md section 1.2): `@@ PLAN`, the text as body,
`@@ END`. The grammar gives this verb no argument; text written after the
verb anyway becomes the first line of the text.

The handler returns `ok` with the plan, redacted, as the detail and an
empty summary. It writes nothing: the step machine saves the plan to the
session's `plan.md` and shows it (DESIGN.md section 6.4). A dry run changes
nothing here.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ulak.core.types import Action, ActionResult, Hunk, PlanText, ToolSpec
from ulak.tools import body_text
from ulak.tools.context import ToolContext

JSON_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "properties": {
        "text": {"type": "string", "description": "The plan as plain text."},
    },
    "required": ["text"],
    "additionalProperties": False,
}


def parse_args(argument: str, body: str, hunks: tuple[Hunk, ...]) -> PlanText:
    return PlanText(text=body_text(argument, body))


def handle(action: Action, ctx: ToolContext) -> ActionResult:
    if not isinstance(action, PlanText):
        raise TypeError(f"PLAN handler got {type(action).__name__}")
    return ctx.result(action, "ok", "", action.text)


SPEC = ToolSpec(
    verb="PLAN",
    kind="body",
    action_type=PlanText,
    modes=frozenset({"plan", "edit", "auto"}),
    description="Give the plan; it is saved to the session and shown to the user.",
    example="@@ PLAN\n1. Rename helper to add_one in src/app/util.py.\n2. Add tests/test_util.py.\n@@ END",
    json_schema=JSON_SCHEMA,
    parse_args=parse_args,
    handle=handle,
)

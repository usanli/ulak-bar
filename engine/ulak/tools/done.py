"""DONE: the task is complete.

Grammar (docs/protocol.md section 1.2): `@@ DONE`, the text as body,
`@@ END`. The grammar gives this verb no argument; text written after the
verb anyway becomes the first line of the text.

The handler returns `ok` with the text, redacted, as the detail and an
empty summary (the result line reads `### DONE: ok`). It ends nothing by
itself: the step machine remembers the DONE and decides in step 5 of
DESIGN.md section 6.2 (in ask mode the text is the answer). A dry run
changes nothing here.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ulak.core.types import Action, ActionResult, Finish, Hunk, ToolSpec
from ulak.tools import body_text
from ulak.tools.context import ToolContext

JSON_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {"type": "string", "description": "What was done, or the answer in ask mode."},
    },
    "required": ["summary"],
    "additionalProperties": False,
}


def parse_args(argument: str, body: str, hunks: tuple[Hunk, ...]) -> Finish:
    return Finish(summary=body_text(argument, body))


def handle(action: Action, ctx: ToolContext) -> ActionResult:
    if not isinstance(action, Finish):
        raise TypeError(f"DONE handler got {type(action).__name__}")
    return ctx.result(action, "ok", "", action.summary)


SPEC = ToolSpec(
    verb="DONE",
    kind="body",
    action_type=Finish,
    modes=frozenset({"ask", "plan", "edit", "auto"}),
    description="The task is complete; the body summarises what was done (in ask mode it is the answer).",
    example="@@ DONE\nRenamed helper to add_one and added a test. Tests pass.\n@@ END",
    json_schema=JSON_SCHEMA,
    parse_args=parse_args,
    handle=handle,
)

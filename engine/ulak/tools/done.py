"""DONE: the task is complete.

`@@ DONE`, the text as body, `@@ END`. Text written after the verb becomes the
first line of the text.

The handler returns `ok` with the text, redacted, as the detail. It ends
nothing by itself: the step machine decides whether the model has to see the
other results first. Every mode accepts DONE, as a model may add it out of
habit; the texts name it only where files can change.
"""

from __future__ import annotations

from ulak.core.types import Action, ActionResult, Finish, Hunk, ToolSpec
from ulak.tools import body_text
from ulak.tools.context import ToolContext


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
    usage="DONE",
    description=(
        "last in a block that finishes what I asked: one line that says what changed, worded "
        "like a commit message, then `@@ END`. I then paste results only if something "
        "failed. Leave it out when a step is left or you want to read an output"
    ),
    parse_args=parse_args,
    handle=handle,
)

"""NOTE: the command before MEM. Chats that started with it may still send it.

`@@ NOTE <text>` adds a line to the notes of the project in memory,
`@@ NOTE forget <words of it>` drops one. It is not named to the model any more.
"""

from __future__ import annotations

import re

from ulak.core import notes
from ulak.core.types import Action, ActionResult, Hunk, SaveNote, ToolArgError, ToolSpec
from ulak.tools.context import ToolContext

_FORGET = re.compile(r"forget\b[:\s]*(?P<words>.*)", re.IGNORECASE)


def parse_args(argument: str, body: str, hunks: tuple[Hunk, ...]) -> SaveNote:
    lines = [line for line in (argument, *body.splitlines()) if line.strip()]
    # A list becomes one line that still reads as a list.
    between = "; " if any(notes.is_item(line) for line in lines[1:]) else " "
    whole = between.join(notes.one_line(line) for line in lines)
    found = _FORGET.fullmatch(whole)
    text = notes.one_line(found["words"] if found else whole)
    if not text:
        raise ToolArgError("NOTE needs the text to keep, or `forget` and words of a note")
    return SaveNote(text=text, forget=found is not None)


def handle(action: Action, ctx: ToolContext) -> ActionResult:
    if not isinstance(action, SaveNote):
        raise TypeError(f"NOTE handler got {type(action).__name__}")
    return ctx.memory.note(action)


SPEC = ToolSpec(
    verb="NOTE",
    kind="open_line",
    action_type=SaveNote,
    modes=frozenset({"ask", "plan", "edit", "auto"}),
    usage="NOTE <one line>",
    description="keep a line for later chats about this project",
    parse_args=parse_args,
    handle=handle,
    listed=False,
)

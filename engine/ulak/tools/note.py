"""NOTE: one line that every later chat about this project starts with.

`@@ NOTE <text>` keeps a line, `@@ NOTE forget <words of it>` drops one. The
lines are in `.ulak/notes.md` (`ulak.core.notes`), on this computer only,
where the user can read and change them too. The text may also stand below the
command, up to `@@ END`. A NOTE is answered like every other command, because
the model may wait for that to go on; with DONE after it nothing is pasted.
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
    if action.forget:
        return _forget(action, ctx)
    if ctx.redact(action.text) != action.text:
        return ctx.result(
            action, "refused", "", "it holds something that looks like a secret; note it without that"
        )
    if len(action.text) > notes.MAX_NOTE_CHARS:
        return ctx.result(
            action, "refused", "", f"a note has at most {notes.MAX_NOTE_CHARS} characters"
        )
    kept = notes.read(ctx.root)
    if any(note.casefold() == action.text.casefold() for note in kept):
        return ctx.result(action, "ok", "it is there already")
    if len(kept) >= notes.MAX_NOTES:
        return ctx.result(
            action,
            "refused",
            "",
            f"there are {len(kept)} notes already; forget one first:\n" + _listed(kept),
        )
    notes.add(ctx.root, action.text)
    return ctx.result(action, "ok", "kept for later chats")


def _forget(action: SaveNote, ctx: ToolContext) -> ActionResult:
    kept = notes.read(ctx.root)
    wanted = action.text.casefold()
    found = [n for n in kept if n.casefold() == wanted] or [
        n for n in kept if wanted in n.casefold()
    ]
    if len(found) != 1:
        why = "several notes have these words" if found else "no note has these words"
        listed = "\n" + _listed(found or kept) if kept else ""
        return ctx.result(action, "refused", "", why + listed)
    notes.remove(ctx.root, found[0])
    return ctx.result(action, "ok", "forgotten")


def _listed(lines: list[str]) -> str:
    return "\n".join(f"- {line}" for line in lines)


SPEC = ToolSpec(
    verb="NOTE",
    kind="open_line",
    action_type=SaveNote,
    modes=frozenset({"ask", "plan", "edit", "auto"}),
    usage="NOTE <one line>",
    description=(
        "keep a line that every later chat about this project starts with: a decision or wish of "
        "mine that lasts, or something that was hard to find out; nothing the files say. When I stop for "
        "today: what is done and what is left. "
        f"At most {notes.MAX_NOTE_CHARS} characters; put it in one block with your next commands. "
        "`@@ NOTE forget <words of it>` drops one"
    ),
    parse_args=parse_args,
    handle=handle,
)

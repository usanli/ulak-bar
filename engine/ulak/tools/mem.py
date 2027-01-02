"""MEM: the model reads and changes its memory of the user and their work.

One verb with the commands FIND, READ, ADD, CHANGE, DROP, NEW and REWRITE. The
first word after the command is the file; names with blanks stand in quotes.
More lines go below, up to `@@ END`. What the commands do is in
`ulak.core.memory.store`.
"""

from __future__ import annotations

from ulak.core.memory.messages import SUBS, TEXTS, USER_ONLY
from ulak.core.memory.paths import split_section, take_path
from ulak.core.types import (
    Action,
    ActionResult,
    Hunk,
    MemoryCommand,
    ToolArgError,
    ToolSpec,
)
from ulak.tools.context import ToolContext


def parse_args(argument: str, body: str, hunks: tuple[Hunk, ...]) -> MemoryCommand:
    first, _, rest = argument.strip().partition(" ")
    sub, rest = first.strip("`").upper(), rest.strip()
    lines = tuple(body.split("\n")[:-1] if body.endswith("\n") else body.splitlines())
    if not sub:
        # The command itself may stand on the line below.
        at = next((n for n, line in enumerate(lines) if line.strip()), None)
        if at is None:
            return MemoryCommand(sub="READ")
        return parse_args(lines[at], "".join(f"{line}\n" for line in lines[at + 1 :]), hunks)
    if sub in USER_ONLY:
        raise ToolArgError(f"R-USERONLY, {TEXTS['R-USERONLY'].format(x=sub)}")
    if sub not in SUBS:
        raise ToolArgError(f"R-UNKNOWN, {TEXTS['R-UNKNOWN'].format(x=sub)}")
    if sub == "FIND":
        return MemoryCommand(sub=sub, words=" ".join([rest, *lines]).strip())
    path, words = take_path(rest)
    if sub == "READ":
        return MemoryCommand(sub=sub, mem_path=path, words=words)
    if not path:
        raise ToolArgError(f"MEM {sub} needs a file")
    named, section = split_section(path)
    if sub != "ADD":
        section = ""
    if sub in ("ADD", "DROP") and not words and not any(line.strip() for line in lines):
        what = "the fact to keep" if sub == "ADD" else "words of the line to drop"
        raise ToolArgError(f"MEM {sub} needs {what}")
    return MemoryCommand(sub=sub, mem_path=named, section=section, words=words, lines=lines)


def goes_on(text: str) -> bool:
    """Whether a command without `@@ END` needs the next line too."""
    first, _, rest = text.partition("\n")
    words = first.split()
    sub = words[0].upper() if words else ""
    if sub == "REWRITE":
        return True  # without its END nobody knows whether it is whole
    if sub == "CHANGE":
        return not rest.strip()
    if sub in ("ADD", "DROP"):
        return bool(take_path(first.strip()[len(sub) :])[0]) and not (
            take_path(first.strip()[len(sub) :])[1] or rest.strip()
        )
    return False


def handle(action: Action, ctx: ToolContext) -> ActionResult:
    if not isinstance(action, MemoryCommand):
        raise TypeError(f"MEM handler got {type(action).__name__}")
    return ctx.memory.run(action)


SPEC = ToolSpec(
    verb="MEM",
    kind="open_line",
    action_type=MemoryCommand,
    modes=frozenset({"ask", "plan", "edit", "auto"}),
    usage="MEM <command> ...",
    description="read and change your memory of me and my work; the commands are under Memory",
    parse_args=parse_args,
    handle=handle,
    goes_on=goes_on,
)

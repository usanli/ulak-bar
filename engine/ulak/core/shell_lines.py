"""Whether a shell command goes on below its line.

The parser asks it to tell the rest of a RUN from ordinary text below it. It
is no shell: it knows quotes, `$(...)`, here-documents, comments and lines
that end with a backslash or an operator. What it takes wrongly for
unfinished is refused with a reason, never run in part.
"""

from __future__ import annotations

import re

# `<<EOF`, `<<-EOF`, `<<'EOF'`; not `<<<` and not a shift such as `1<<2`.
_HERE = re.compile(r"<<(?P<dash>-?)[ \t]*(?P<quote>['\"\\]?)(?P<word>[A-Za-z_][A-Za-z0-9_.-]*)")
_GOES_ON = re.compile(r"(?:\||&&)[ \t]*$")


def goes_on(command: str) -> bool:
    """True when `command` is not finished: an open quote or bracket, a missing end mark."""
    stack: list[str] = []
    marks: list[tuple[str, bool]] = []
    at, end = 0, len(command)
    while at < end:
        char = command[at]
        quoted = bool(stack) and stack[-1] == '"'
        if char == "\\":
            if command[at + 1 : at + 2] in ("", "\n") and at + 2 >= end:
                return True
            at += 2
            continue
        if char == "\n" and marks:
            at += 1
            for mark, dash in marks:
                found = False
                while at < end and not found:
                    stop = command.find("\n", at)
                    stop = end if stop < 0 else stop
                    line = command[at:stop]
                    found = (line.lstrip("\t") if dash else line) == mark
                    at = stop + 1
                if not found:
                    return True
            marks = []
            continue
        if quoted:
            if char == '"':
                stack.pop()
            elif command.startswith("$(", at):
                stack.append("(")
                at += 1
        elif char == "'":
            at = command.find("'", at + 1)
            if at < 0:
                return True
        elif char == '"':
            stack.append('"')
        elif char == "(":
            stack.append("(")
        elif char == ")":
            if stack:
                stack.pop()
        elif char == "#" and (at == 0 or command[at - 1] in " \t\n;&|("):
            stop = command.find("\n", at)
            at = end if stop < 0 else stop
            continue
        elif char == "<" and command.startswith("<<", at):
            if command.startswith("<<<", at):
                at += 3
                continue
            here = _HERE.match(command, at)
            if here is not None and stack[-2:] != ["(", "("]:
                marks.append((here["word"], bool(here["dash"])))
                at = here.end() + (here["quote"] in ("'", '"') and here["quote"] != "")
                continue
            at += 1
        at += 1
    return bool(stack or marks) or _GOES_ON.search(command) is not None

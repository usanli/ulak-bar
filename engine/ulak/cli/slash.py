"""Slash commands of the interactive shell (DESIGN.md, shell section).

The table is data only. `complete` feeds the command palette under the
prompt, `find` gives the palette the argument hint and the flags of one
command, and `parse` turns a submitted line into a command and its
arguments; the shell does the work. Command names are stored without the
leading slash.

Two flags steer the palette (spec 14.1, task U2):

- `selector`: Enter on the bare command opens a sub-selector
  (ulak/cli/selector.py) instead of running it; the choice is submitted as
  the command with its argument (`/mode auto`).
- `destructive`: reaching the command in the palette by navigation or by a
  prefix never runs it on Enter; the editor asks first. Typing the full name
  and pressing Enter runs it as before.
"""

from __future__ import annotations

from dataclasses import dataclass

from ulak.cli.i18n import tr
from ulak.cli.theme import THEME_ORDER

__all__ = ["COMMANDS", "Command", "complete", "find", "parse"]


@dataclass(frozen=True)
class Command:
    """One slash command: its name (no slash), an argument hint and a help line."""

    name: str
    args: str
    help: str
    destructive: bool = False
    selector: bool = False


COMMANDS: tuple[Command, ...] = (
    Command("new", "", "end this conversation, start a new one", destructive=True),
    Command("new-chat", "", "same conversation in a new browser chat"),
    Command("mode", "[ask|plan|edit|auto]", "show or choose the work mode", selector=True),
    Command(
        "undo",
        "[step|session]",
        "undo the last step or the conversation",
        destructive=True,
        selector=True,
    ),
    Command(
        "rewind",
        "[SEQ]",
        "go back to before one of your messages",
        destructive=True,
        selector=True,
    ),
    Command("diff", "", "show the changes made in this session"),
    Command("status", "", "show the session state"),
    Command("log", "", "show the session log"),
    Command("cost", "", "show request sizes and counts"),
    Command("stats", "", "count turns and edits of all sessions"),
    Command("copy", "", "place the current request part again"),
    Command("approval", "[ask]", "show or change the approval mode", selector=True),
    Command("theme", f"[{'|'.join(THEME_ORDER)}]", "choose the colour theme", selector=True),
    Command("language", "[en|tr]", "choose the language of ulak's screens", selector=True),
    Command("backend", "[NAME|clipboard]", "choose how ulak reaches the model", selector=True),
    Command(
        "limits",
        "[request|reply|measure] [VALUE]",
        "message sizes: show, set or measure",
    ),
    Command("init", "", "write a starter configuration"),
    Command("help", "", "list the commands and keys"),
    Command("session", "[ID]", "list or switch persisted sessions", selector=True),
    Command("sessions", "", "list persisted sessions"),
    Command("resume", "[ID]", "open saved history without sending", selector=True),
    Command("screen", "[alternate|normal]", "choose terminal screen ownership"),
    Command("quit", "", "leave the shell", destructive=True),
)


def complete(text: str) -> list[tuple[str, str]]:
    """Return (command, help line) pairs whose name starts with `text`.

    `text` must start with a slash and contain no whitespace: once the user
    types an argument there is nothing left to complete. The argument hint
    is not part of the pair; `find(command).args` gives it.
    """
    if not text.startswith("/") or any(ch.isspace() for ch in text):
        return []
    prefix = text[1:].lower()
    return [
        ("/" + command.name, tr(command.help))
        for command in COMMANDS
        if command.name.startswith(prefix)
    ]


def find(name: str) -> Command | None:
    """The command called `name` (with or without the slash, any case), or None."""
    wanted = name.removeprefix("/").lower()
    if not wanted:
        return None
    for command in COMMANDS:
        if command.name == wanted:
            return command
    return None


def parse(text: str) -> tuple[Command, list[str]] | None:
    """Parse a submitted line as a slash command.

    Returns None when the line is not a known command: it does not start with
    a slash, the name is unknown (so a pasted path is a normal message), or it
    spans several lines (a pasted message). The name is matched exactly,
    ignoring case; arguments are split on whitespace and kept as typed.
    """
    stripped = text.strip()
    if not stripped.startswith("/") or "\n" in stripped or "\r" in stripped:
        return None
    if len(stripped) < 2 or stripped[1].isspace():
        return None
    parts = stripped[1:].split()
    name = parts[0].lower()
    for command in COMMANDS:
        if command.name == name:
            return command, parts[1:]
    return None

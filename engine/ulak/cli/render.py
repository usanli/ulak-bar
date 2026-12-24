"""What the ulak shell shows of a conversation (tasks U1 and U2).

The renderer turns data into already styled terminal lines. It writes
nothing: the shell hands the lines to `ulak.cli.screen.Screen`, which
prints transcript blocks once (`print_block`) and draws the ephemeral
activity region and the footer (`set_activity`, `set_footer`).

Transcript blocks (docs/ulak-terminal-ux-spec.md 10, 11, 16, 17) are told
apart by their first characters, not only by colour:

    \u276f the user's message       on the `surface_user` row background
      the model's prose        indented, `text_secondary`, never "Thinking"
    \u25cf Read(src/app.py)        a real action, `tool_name` in bold
      \u2514 120 lines              its factual result, statuses as words
    \u25c6 Answer                  the final answer, a plan (`\u25c6 Plan`)
    ? Question                 the model's question
    \u2717 block 2 ...             a refused block (parse problem)

Every transcript block method returns its lines with one empty line in
front, so blocks never run together; notices, warnings, errors and the
completion summary are single lines without one. `activity(state, ...)`
gives the lines of the ephemeral activity region for each UI state of
spec 13 (the clipboard relay of spec 12 among them); `footer(...)` the
live footer; `approval_panel(prompt)` the panel of a confirmation.

Every method is a pure function over its arguments. Text that came from
the model, a command, a path or the clipboard is escaped first: control
characters, escape sequences and bidirectional controls become visible
escapes (`\\x1b`, `\\u202e`), then the text goes through `term.sanitize`
as a last guard, so a reply cannot move the cursor, set the title, write
the clipboard or reorder what is shown. Styling only goes through the
semantic roles of ulak/cli/theme.py (`palette.paint(text, role, bold=,
italic=)`); without a palette, or at colour depth "none", no escape code
is written.

Unicode glyphs fall back to ASCII (`*`, `|`, `...`, `>`) when the output
encoding cannot represent them, for example a legacy Windows code page.
Widths are terminal cells (`term.display_width`): lines are wrapped or
cut to `width`, except the code blocks and tables of an answer, which
are kept verbatim (ulak/cli/markdown.py). The shell passes the terminal
width minus one, so nothing is written in the last column (DESIGN 20.6).
"""

from __future__ import annotations

import difflib
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePath
from typing import cast

from ulak import brand
from ulak.cli import mascot
from ulak.cli.i18n import tr
from ulak.cli.markdown import Painter, palette_enabled, render_markdown
from ulak.cli.screen import clean_line as clean_screen_line
from ulak.cli.screen import line_cells, wrap_line
from ulak.cli.term import display_width, sanitize
from ulak.core.context.builder import CHECK_MARK, is_check_result
from ulak.core.edit.applier import result_text
from ulak.core.loop import AUTO_APPROVED
from ulak.core.policy import ALWAYS_ASKS
from ulak.core.types import (
    Action,
    ActionResult,
    AskUser,
    CreateFile,
    DeleteFile,
    EditFile,
    FindInFiles,
    Finish,
    ListTree,
    ModelReply,
    ParseProblem,
    PlanText,
    ReadFile,
    RewriteFile,
    RunCommand,
)

# How much of a diff, a new file, a command's output and a refusal's
# detail is shown before "... N more lines" (source lines, not wrapped rows).
DIFF_LINES = 8
CREATE_LINES = 6
EXCERPT_LINES = 8
DETAIL_LINES = 6
# The relay card (ADR 0032): its widest and narrowest size in cells, the
# length of the mascot's path, and up to how many parts the part
# track is drawn (beyond that the title's `Part i/n` says it).
RELAY_CARD_MAX = 92
RELAY_CARD_MIN = 46
RELAY_TRACK_WIDTH = 20
RELAY_TRACK_PARTS = 8
# Rows of an error in the activity region.
ACTIVITY_ERROR_LINES = 3
# Rows of one line of the activity region at most (wrapped, not cut).
ACTIVITY_HINT_LINES = 3

_MIN_WIDTH = 20
# Below this width the identity is one line: name, version and project.
IDENTITY_WIDE = 44


@dataclass(frozen=True)
class Glyphs:
    bullet: str  # a tool call
    result: str  # the result connector, indent included
    ellipsis: str
    prompt: str  # the user's message
    answer: str  # the final answer and a plan
    question: str
    refused: str  # a refused block, a declined question
    allowed: str  # an allowed question
    warn: str
    note: str  # a notice
    pause: str
    dot: str  # the separator inside a line
    rule: str  # horizontal line of a panel
    rail: str  # left edge of a panel
    top: str  # top left corner of a panel
    bottom: str  # bottom left corner of a panel
    spinner: tuple[str, ...]


UNICODE_GLYPHS = Glyphs(
    bullet="\u25cf",
    result="  \u2514 ",
    ellipsis="\u2026",
    prompt="\u276f",
    answer="\u25c6",
    question="?",
    refused="\u2717",
    allowed="\u2713",
    warn="!",
    note="\u00b7",
    pause="\u2016",
    dot="\u00b7",
    rule="\u2500",
    rail="\u2502",
    top="\u256d",
    bottom="\u2570",
    spinner=tuple("\u280b\u2819\u2839\u2838\u283c\u2834\u2826\u2827\u2807\u280f"),
)
ASCII_GLYPHS = Glyphs(
    bullet="*",
    result="  | ",
    ellipsis="...",
    prompt=">",
    answer="=",
    question="?",
    refused="x",
    allowed="+",
    warn="!",
    note="-",
    pause="||",
    dot="-",
    rule="-",
    rail="|",
    top="+",
    bottom="+",
    spinner=("|", "/", "-", "\\"),
)

_PROBE = "".join(
    str(value) if isinstance(value, str) else "".join(value)
    for value in vars(UNICODE_GLYPHS).values()
)


def can_encode(encoding: str | None) -> bool:
    """True when `encoding` can represent the Unicode glyphs of the renderer."""
    if not encoding:
        return False
    try:
        _PROBE.encode(encoding)
    except (UnicodeError, LookupError):
        return False
    return True


# Terminal safety: the characters `terminal_text` of
# ulak/cli/commands_session.py escapes: C0 except tab and line feed, DEL,
# C1, the line and paragraph separators and the bidirectional controls.
_UNSAFE = re.compile(
    "[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028\u2029\u202a-\u202e\u2066-\u2069]"
)


def _escape_char(match: re.Match[str]) -> str:
    code = ord(match.group())
    if match.group() == "\r":
        return "\\r"
    return f"\\x{code:02x}" if code < 0x100 else f"\\u{code:04x}"


def clean(text: str) -> str:
    """Model or command text made safe for a terminal; line feeds are kept.

    CR LF counts as a line end, tabs become spaces (tab stops of 4), every
    other control character is escaped visibly; `term.sanitize` then
    guarantees that nothing a terminal acts on is left.
    """
    text = text.replace("\r\n", "\n").expandtabs(4)
    return sanitize(_UNSAFE.sub(_escape_char, text))


def clean_line(text: str) -> str:
    """`clean(text)` as one line: line feeds are written as `\\n`."""
    return clean(text).replace("\n", "\\n")


def cell_width(text: str) -> int:
    """Terminal cells `text` takes (`term.display_width`)."""
    return display_width(text)


def _cut(text: str, width: int, ellipsis: str) -> str:
    """`text` cut to `width` cells, ending in `ellipsis` when it was cut."""
    if display_width(text) <= width:
        return text
    room = max(width - display_width(ellipsis), 0)
    kept: list[str] = []
    used = 0
    for char in text:
        size = display_width(char)
        if used + size > room:
            break
        kept.append(char)
        used += size
    return "".join(kept) + ellipsis


def _cut_left(text: str, width: int, ellipsis: str) -> str:
    """`text` cut to `width` cells from the left: the tail (a file name) stays."""
    if display_width(text) <= width:
        return text
    room = max(width - display_width(ellipsis), 0)
    kept: list[str] = []
    used = 0
    for char in reversed(text):
        size = display_width(char)
        if used + size > room:
            break
        kept.append(char)
        used += size
    return ellipsis + "".join(reversed(kept))


def _chunk(text: str, room: int) -> list[str]:
    """`text` split into rows of at most `room` cells, every character kept."""
    room = max(room, 2)
    rows: list[str] = []
    current: list[str] = []
    used = 0
    for char in text:
        size = display_width(char)
        if current and used + size > room:
            rows.append("".join(current))
            current, used = [], 0
        current.append(char)
        used += size
    rows.append("".join(current))
    return rows


def _fill(text: str, room: int) -> list[str]:
    """One paragraph wrapped at spaces into rows of at most `room` cells.

    A word longer than a row is broken; the spaces at a break are dropped,
    the indentation at the start of the paragraph is kept.
    """
    room = max(room, 2)
    rows: list[str] = []
    current = ""
    pending = ""
    for token in re.findall(r" +|[^ ]+", text):
        if token.startswith(" "):
            if current or not rows:
                pending += token
            continue
        need = display_width(pending) + display_width(token)
        if current and display_width(current) + need > room:
            rows.append(current)
            current, pending = "", ""
        if display_width(pending + token) > room:
            pieces = _chunk(pending + token, room)
            rows.extend(pieces[:-1])
            current = pieces[-1]
        else:
            current += pending + token
        pending = ""
    if current or not rows:
        rows.append(current)
    return rows


def _plural(count: int, word: str, plural: str | None = None) -> str:
    if count == 1:
        return f"{count} {word}"
    return f"{count} {plural or word + 's'}"


def _elapsed(seconds: float) -> str:
    whole = max(int(seconds), 0)
    if whole < 60:
        return f"{whole}s"
    return f"{whole // 60}m {whole % 60:02d}s"


def final_body(reply: ModelReply) -> str | None:
    """The text the shell renders as the final answer, or None.

    The PLAN texts and the DONE summaries of the reply in order (the
    ask-mode answer is the DONE body), separated by a blank line.
    """
    bodies: list[str] = []
    for action in reply.actions:
        if isinstance(action, PlanText):
            bodies.append(action.text)
        elif isinstance(action, Finish):
            bodies.append(action.summary)
    bodies = [body.strip("\n") for body in bodies if body.strip()]
    return "\n\n".join(bodies) if bodies else None


# Statuses of results that went through.
_GOOD = frozenset({"ok", "applied", "already_applied"})
_BAD = frozenset({"refused", "failed"})
_ASKED = frozenset({"needs_confirmation", "not_allowed_in_mode", "skipped"})
_WRITES = (EditFile, CreateFile, RewriteFile, DeleteFile)

_TOOL_NAMES: dict[type, str] = {
    ReadFile: "Read",
    FindInFiles: "Find",
    ListTree: "Tree",
    RunCommand: "Run",
    EditFile: "Edit",
    CreateFile: "Create",
    RewriteFile: "Rewrite",
    DeleteFile: "Delete",
    Finish: "Done",
    AskUser: "Ask",
    PlanText: "Plan",
}

# Problems that refuse nothing (docs/protocol.md 1.7).
_WARNING_PROBLEMS = frozenset({"missing_reply_id"})
_CUT_OFF_PROBLEMS = frozenset({"truncated", "missing_end"})
_CUT_OFF_HINT = (
    "hint: a block was cut off; the next request tells the model that the block was cut off"
)
_REFUSED_HINT = "hint: the next request tells the model why the block was refused"

# Choices of a confirmation question (`[y/N]`, `[y/N/a]`, `[y/n/a/q]`).
_CHOICES = re.compile(r"\s*\[(?P<letters>[A-Za-z](?:/[A-Za-z])+)\]\s*$")
_NOT_OFFERED = " (`a` is not offered: this command asks every time)"
# The command and the path in these questions are the model's text and may
# contain the question's own words, so they are taken as everything up to
# the LAST place where ulak's own wording starts (greedy), and that wording
# must match what the policy and the applier write. Otherwise the question
# is shown as it is (U1 review: a command could otherwise put a harmless
# prefix into the bold `Allow Run(...)` label).
_RUN_QUESTION = re.compile(
    r"^RUN (?P<cmd>.*): run this command\? "
    rf"\((?P<reason>{re.escape(ALWAYS_ASKS)}: [^\n]*|not on the allowlist)\)$",
    re.DOTALL,
)
_DELETE_QUESTION = re.compile(r"^DELETE (?P<path>.*): delete this file\?$", re.DOTALL)
_REWRITE_QUESTION = re.compile(
    r"^REWRITE (?P<path>.*): (?P<rest>replace all \d+ lines of this file with [^:]*)\?$",
    re.DOTALL,
)

_SANDBOX_NOTE = "Commands run with your permissions; they are not confined to the file sandbox."
_DEFAULT_NOTE = "Enter, Esc or Ctrl+C: no"
# A question whose choices name `Y` in capitals (`[Y/n]`, the send question
# of OPEN_QUESTIONS 14): Enter says yes, Esc and Ctrl+C still say no.
_ENTER_YES_NOTE = "Enter: yes; Esc or Ctrl+C: no"

# The UI states of spec 13 that `activity` knows.
ACTIVITY_STATES = frozenset(
    {
        "ready",
        "preparing",
        "sending",
        "relay_part",
        "relay_final",
        "processing",
        "executing",
        "awaiting_approval",
        "awaiting_user",
        "paused",
        "results_pending",
        "error",
        "stopped",
    }
)


@dataclass(frozen=True)
class _Question:
    """A confirmation prompt taken apart."""

    kind: str  # run, delete, rewrite, other
    context: tuple[str, ...]  # lines ulak wrote before the question
    question: str  # the question without its choices, cleaned
    letters: tuple[str, ...]
    subject: str = ""  # the command or the path
    detail: str = ""  # the reason of a RUN, the extent of a REWRITE
    always_asks: bool = False
    enter: str = "n"  # the answer of Enter: `y` only for a capital Y in the choices


def _parse_question(prompt: str) -> _Question:
    lines = prompt.rstrip().split("\n")
    context = tuple(clean_line(line) for line in lines[:-1])
    question = lines[-1].strip()
    letters: list[str] = ["y", "n"]
    enter = "n"
    match = _CHOICES.search(question)
    if match is not None:
        question = question[: match.start()]
        letters = []
        for letter in match.group("letters").lower().split("/"):
            if letter not in letters:
                letters.append(letter)
        if "Y" in match.group("letters").split("/"):
            enter = "y"
    always_asks = question.endswith(_NOT_OFFERED)
    question = question.removesuffix(_NOT_OFFERED)
    if found := _RUN_QUESTION.match(question):
        return _Question(
            "run",
            context,
            clean_line(question),
            tuple(letters),
            subject=clean_line(found.group("cmd")),
            detail=clean_line(found.group("reason")),
            always_asks=always_asks,
        )
    if found := _DELETE_QUESTION.match(question):
        return _Question(
            "delete",
            context,
            clean_line(question),
            tuple(letters),
            subject=clean_line(found.group("path")),
        )
    if found := _REWRITE_QUESTION.match(question):
        return _Question(
            "rewrite",
            context,
            clean_line(question),
            tuple(letters),
            subject=clean_line(found.group("path")),
            detail=clean_line(found.group("rest")),
        )
    text = clean_line(question).strip()
    if text:
        text = text[0].upper() + text[1:]
    return _Question("other", context, text, tuple(letters), enter=enter)


class Renderer:
    """Styled lines for the shell.

    `palette` paints semantic roles (ulak.cli.theme.Palette); None writes
    no escape codes. `width` is the room in cells (the shell passes the
    terminal width minus one). `unicode` chooses the glyphs; None decides
    from `encoding`, which defaults to the encoding of sys.stdout.
    """

    def __init__(
        self,
        palette: Painter | None,
        width: int,
        *,
        unicode: bool | None = True,
        encoding: str | None = None,
    ) -> None:
        self.palette = palette
        # A palette at colour depth "none" paints nothing: no row padding then.
        self.color = palette_enabled(palette)
        self.width = max(width, _MIN_WIDTH)
        if unicode is None:
            if encoding is None:
                encoding = getattr(sys.stdout, "encoding", None)
            unicode = can_encode(encoding)
        self.unicode = unicode
        self.glyphs = UNICODE_GLYPHS if unicode else ASCII_GLYPHS

    # Helpers

    def _p(self, text: str, role: str, *, bold: bool = False, italic: bool = False) -> str:
        if self.palette is None or not text:
            return text
        return self.palette.paint(text, role, bold=bold, italic=italic)

    def _wrap(
        self, text: str, first: str, rest: str, role: str, *, bold: bool = False
    ) -> list[str]:
        """`text` (one paragraph per line) wrapped between the prefixes, painted in `role`."""
        lines: list[str] = []
        prefix = first
        for paragraph in text.split("\n"):
            room = max(self.width - display_width(prefix), 8)
            for piece in _fill(paragraph, room):
                lines.append(prefix + self._p(piece, role, bold=bold) if piece else prefix.rstrip())
                prefix = rest
        return lines

    def _markdown(self, text: str, indent: str, base: str) -> list[str]:
        """Model text as Markdown under `indent`; no row of it starts at column 0.

        Code blocks, tables and words longer than the room are not
        re-wrapped by the Markdown renderer; such a row is broken here at
        the width, its continuation rows indented two cells deeper, so a
        model cannot place text (a fake tool call or result) at the left
        edge where ulak's own records start (spec 10 and 11, T16).
        """
        room = self.width - display_width(indent)
        palette = self.palette if self.color else None
        lines: list[str] = []
        for line in render_markdown(clean(text).strip("\n"), room, palette, base=base):
            if not line:
                lines.append("")
                continue
            row = clean_screen_line(indent + line)
            if line_cells(row) <= self.width:
                lines.append(row)
            else:
                lines.extend(wrap_line(row, self.width, indent=indent + "  "))
        return lines

    def _more(self, text: str, indent: str) -> str:
        return indent + self._p(f"{self.glyphs.ellipsis} {text}", "text_secondary")

    @property
    def _cont(self) -> str:
        """The indent of lines under a result line."""
        return " " * display_width(self.glyphs.result)

    def _label(self, mark: str, mark_role: str, label: str) -> str:
        return self._p(mark, mark_role) + " " + self._p(label, "text_primary", bold=True)

    # Identity

    def identity(
        self,
        version: str,
        backend: str,
        root: Path | str | None,
        *,
        hints: bool = True,
        project: str | None = None,
        tall: bool = True,
    ) -> list[str]:
        """The Ulak identity: the edition's mascot, version, backend and project.

        The one identity of ulak: the shell's header and the first-run
        picker (ulak/cli/onboard.py) both draw it here. No work mode or
        approval: those live in the footer. Below `IDENTITY_WIDE` cells
        only `ulak <version> \u00b7 <project>` is shown. Wider, the
        mascot of ulak/cli/mascot.py (its large size; 2 rows with `tall` False) has the
        three text rows beside it when there is colour and Unicode; the
        text rows stand alone otherwise (ADR 0032). `project`
        defaults to the last part of `root`; an empty backend, project or
        root leaves its part out.
        """
        g = self.glyphs
        version = clean_line(version)
        backend = clean_line(backend)
        root_text = clean_line(str(root)) if root else ""
        if project is None:
            project = PurePath(str(root)).name if root else ""
        project = clean_line(project) or root_text
        dot = f" {g.dot} "
        lines: list[str] = []
        if self.width < IDENTITY_WIDE:
            line = _cut(
                dot.join(part for part in (f"ulak {version}", project) if part),
                self.width,
                g.ellipsis,
            )
            name, _, tail = line.partition(" ")
            lines.append(
                self._p(name, "text_primary", bold=True) + " " + self._p(tail, "text_secondary")
            )
        else:
            # The mascot when it can be drawn (colour and Unicode), the
            # large mascot or, with `tall` False, the small one; else text only.
            art: list[str] = []
            if mascot.drawable(self.palette, self.unicode) and self.palette is not None:
                inks = cast(mascot.InkPalette, self.palette)
                art = mascot.sitting(inks) if tall else mascot.small(inks, 0)
            art_width = (mascot.SITTING_WIDTH if tall else mascot.SMALL_WIDTH) if art else 0
            lead = (1 + art_width + 3) if art else 2
            room = self.width - lead
            title = _cut(f"ulak {version}", room, g.ellipsis)
            name, _, rest = title.partition(" ")
            first = self._p(name, "text_primary", bold=True) + " " + self._p(rest, "text_secondary")
            # The edition's byline at the right, when it has one.
            byline = brand.current().byline
            gap = room - display_width(title) - display_width(byline)
            if byline and gap >= 2:
                first += " " * gap + self._p(byline, "text_secondary")
            second = _cut(dot.join(part for part in (backend, project) if part), room, g.ellipsis)
            third = _cut_left(root_text, room, g.ellipsis) if root_text else ""
            text = [first, self._p(second, "text_secondary"), self._p(third, "text_secondary")]
            if not art:
                lines += [("  " + row).rstrip(" ") for row in text]
            else:
                # The text sits beside the mascot's head.
                start = 2 if tall else 0
                rows = max(len(art), start + len(text))
                for index in range(rows):
                    cell = art[index] if index < len(art) else " " * art_width
                    beside = index - start
                    row = text[beside] if 0 <= beside < len(text) else ""
                    lines.append((" " + cell + "   " + row).rstrip(" "))
        if hints:
            lines.append("")
            lines += self._wrap(
                tr("Ask about this repository or describe a change."), "  ", "  ", "text_primary"
            )
            lines += self._wrap(tr("/ for commands"), "  ", "  ", "text_secondary")
        return lines

    # Transcript blocks

    def user_message(self, text: str) -> list[str]:
        """The user's message: `\u276f first line`, the next lines in the same text column.

        With colour every row has the `surface_user` background up to the width.
        """
        prompt = self.glyphs.prompt + " "
        indent = " " * display_width(prompt)
        room = max(self.width - display_width(prompt), 8)
        lines = [""]
        prefix = prompt
        for paragraph in clean(text).strip("\n").split("\n"):
            for piece in _fill(paragraph, room):
                if self.color:
                    pad = " " * (self.width - display_width(prefix) - display_width(piece))
                    lines.append(
                        self._p(prefix, "surface_user", bold=True)
                        + self._p(piece + pad, "surface_user")
                    )
                else:
                    lines.append((prefix + piece).rstrip())
                prefix = indent
        return lines

    def prose(self, text: str) -> list[str]:
        """The model's prose outside its blocks (`ModelReply.prose`), indented, as Markdown.

        It is what the model wrote to the user, not hidden reasoning: no
        "Thinking" label, readable secondary text. Nothing in it is a tool.
        """
        if not text.strip():
            return []
        return ["", *self._markdown(text, "  ", "text_secondary")]

    def final_answer(self, text: str, *, label: str = "Answer") -> list[str]:
        """The model's final text (DONE body) under `\u25c6 Answer`, as Markdown."""
        return [
            "",
            self._label(self.glyphs.answer, "accent", tr(clean_line(label))),
            *self._markdown(text, "  ", "text_primary"),
        ]

    def plan(self, text: str, *, saved_to: str | Path | None = None) -> list[str]:
        """A PLAN body under `\u25c6 Plan`, then where it was saved."""
        lines = self.final_answer(text, label="Plan")
        if saved_to is not None:
            lines += self._wrap(
                tr("saved to {path}", path=clean_line(str(saved_to))),
                "  ",
                "    ",
                "text_secondary",
            )
        return lines

    def question(self, text: str) -> list[str]:
        """The model's question (ASK) and that the next message answers it."""
        return [
            "",
            self._label(self.glyphs.question, "accent", tr("Question")),
            *self._markdown(text, "  ", "text_primary"),
            "",
            *self._wrap(
                tr("Your next message answers this question."), "  ", "  ", "text_secondary"
            ),
        ]

    def notice(self, text: str) -> list[str]:
        """A short note of ulak's own (`\u00b7 text`)."""
        mark = self.glyphs.note + " "
        return self._wrap(
            tr(clean(text).strip("\n")), self._p(mark, "text_secondary"), "  ", "text_secondary"
        )

    def warning(self, text: str) -> list[str]:
        """Something the user should act on (`! text`)."""
        mark = self.glyphs.warn + " "
        return self._wrap(tr(clean(text).strip("\n")), self._p(mark, "warning"), "  ", "warning")

    def error(self, text: str) -> list[str]:
        """A real error (`error: text`)."""
        return self._wrap(tr("error: ") + tr(clean(text).strip("\n")), "", "  ", "error")

    def command_record(self, command: str, outcome: str = "") -> list[str]:
        """A short record of a slash command and its outcome (spec 10.1, 14.3)."""
        lines = ["", *self._wrap(clean_line(command), "", "  ", "text_secondary", bold=True)]
        if outcome:
            lines += self._wrap(
                tr(clean(outcome).strip("\n")),
                self._p(self.glyphs.result, "text_secondary"),
                self._cont,
                "text_secondary",
            )
        return lines

    def summary(self, files_changed: int, checks_passed: bool | None, turns: int) -> list[str]:
        """The completion summary of a user message (spec 10.3 and 17).

        Nothing for a plain answer (no file changed, no check run). A failed
        check and a changed file are always shown; checks that did not run
        are not called passed.
        """
        if files_changed == 0 and checks_passed is None:
            return []
        dot = self._p(f" {self.glyphs.dot} ", "text_secondary")
        files = self._p(_plural(files_changed, "file") + " changed", "text_secondary")
        if checks_passed is None:
            checks = self._p("no checks run", "text_secondary")
        elif checks_passed:
            checks = self._p("checks passed", "success")
        else:
            checks = self._p("checks failed", "error")
        turn_text = self._p(_plural(turns, "model turn"), "text_secondary")
        line = "  " + files + dot + checks + dot + turn_text
        if display_width(line) <= self.width:
            return ["", line]
        if checks_passed is None:
            check_text = "no checks run"
        else:
            check_text = "checks passed" if checks_passed else "checks failed"
        text = f"{_plural(files_changed, 'file')} changed, {check_text}, {_plural(turns, 'model turn')}"
        role = "error" if checks_passed is False else "text_secondary"
        return ["", *self._wrap(text, "  ", "  ", role)]

    # Replies

    def reply(
        self,
        reply: ModelReply,
        results: Sequence[ActionResult],
        *,
        warnings: Sequence[str] = (),
        detail_root: Path | str | None = None,
        next_request: bool = True,
        relay_hint: str | None = None,
    ) -> list[str]:
        """The prose, every tool call with its result, checks, problems and warnings.

        A refused or cut-off block gets a hint that the next request tells
        the model; `next_request` false leaves it out, for the reply after
        which the session stops (decision 0031). `relay_hint`, when given,
        is shown after the problems: the chat-damage hint of
        docs/protocol.md 1.7 that the caller chose for a relay backend.

        Results of DONE, PLAN and ASK that went through are left out: the
        shell shows their text with `final_answer`, `plan` or `question`.
        A refused DONE is shown like any other refusal. Prose that is the
        same text as the reply's final body is shown only once, as the
        answer. `detail_root` is the session directory: with it, a failed
        command names the file with its full output (`detail_ref`).
        """
        blocks: list[list[str]] = []
        body = final_body(reply)
        prose = reply.prose
        if prose.strip() and not (body is not None and prose.strip() == body.strip()):
            blocks.append(self.prose(prose)[1:])
        for text in warnings:
            blocks.append(self._warning_line(text))
        for result in results:
            if isinstance(result.action, (Finish, PlanText, AskUser)) and result.status in _GOOD:
                continue
            blocks.append(self.tool(result, detail_root=detail_root))
        for problem in reply.problems:
            blocks.append(self._problem(problem, next_request))
        if relay_hint:
            blocks.append(self._wrap(relay_hint, self._cont, self._cont, "text_secondary"))
        lines: list[str] = []
        for block in blocks:
            lines.append("")
            lines.extend(block)
        return lines

    def _warning_line(self, text: str) -> list[str]:
        mark = self._p(self.glyphs.warn + " ", "warning")
        return self._wrap("warning: " + clean(text).strip("\n"), mark, "  ", "warning")

    def tool(self, result: ActionResult, *, detail_root: Path | str | None = None) -> list[str]:
        """One action as `\u25cf Name(argument)` and its result under `\u2514`."""
        detail = result.detail
        approved = detail.startswith(AUTO_APPROVED)
        if approved:
            detail = detail[len(AUTO_APPROVED) :].lstrip("\n")
        if is_check_result(result):
            return self._check(result, detail, approved, detail_root)
        return self._action(result.action, result, detail, approved, detail_root)

    def _call(self, name: str, argument: str, role: str, extras: Sequence[tuple[str, str]]) -> str:
        """The call line; `extras` are (text, role) after the parenthesis."""
        g = self.glyphs
        tail = "".join(text for text, _ in extras)
        head = self._p(g.bullet, role) + " " + self._p(name, "tool_name", bold=True)
        styled_tail = "".join(self._p(text, extra) for text, extra in extras)
        if not argument:
            return head + styled_tail
        room = self.width - display_width(f"{g.bullet} {name}(){tail}")
        if room < 4:
            styled_tail, room = "", self.width - display_width(f"{g.bullet} {name}()")
        shown = _cut(clean_line(argument), max(room, 4), g.ellipsis)
        return (
            head
            + self._p("(", "text_secondary")
            + self._p(shown, "text_primary")
            + self._p(")", "text_secondary")
            + styled_tail
        )

    def _result_line(self, text: str, role: str = "text_secondary") -> list[str]:
        return self._wrap(
            clean(text), self._p(self.glyphs.result, "text_secondary"), self._cont, role
        )

    def _detail(
        self, text: str, limit: int, role: str, *, tail: bool = False, wrap: bool = False
    ) -> list[str]:
        """Up to `limit` source lines of `text` under a result line.

        `tail` keeps the last lines instead of the first; `wrap` wraps long
        lines (a reason and its hint) instead of cutting them (output). The
        count of hidden lines is of source lines, never of wrapped rows.
        """
        raw = clean(text).strip("\n").split("\n")
        while raw and not raw[-1].strip():
            raw.pop()
        if not raw or raw == [""]:
            return []
        indent = self._cont
        room = max(self.width - display_width(indent), 8)
        hidden = max(len(raw) - limit, 0)
        shown = raw[-limit:] if tail else raw[:limit]
        lines: list[str] = []
        for line in shown:
            if not line:
                lines.append("")
            elif wrap:
                lines += [
                    indent + self._p(piece, role) if piece else "" for piece in _fill(line, room)
                ]
            else:
                lines.append(indent + self._p(_cut(line, room, self.glyphs.ellipsis), role))
        if hidden:
            if tail:
                lines.insert(0, self._more(_plural(hidden, "earlier line"), indent))
            else:
                lines.append(self._more(_plural(hidden, "more line"), indent))
        return lines

    def _full_output(self, result: ActionResult, detail_root: Path | str | None) -> list[str]:
        if not result.detail_ref or detail_root is None:
            return []
        path = clean_line(str(Path(detail_root) / result.detail_ref))
        return self._wrap(f"full output: {path}", self._cont, self._cont + "  ", "text_secondary")

    def _role(self, result: ActionResult) -> str:
        """The bullet colour: red for a failure, amber-free for plain reads."""
        if result.status in _BAD:
            return "error"
        if result.status in _ASKED:
            return "warning"
        if isinstance(result.action, RunCommand):
            return "error" if result.exit_code not in (None, 0) else "success"
        if result.status == "applied" and isinstance(result.action, _WRITES):
            return "success"
        return "text_secondary"

    def _action(
        self,
        action: Action,
        result: ActionResult,
        detail: str,
        approved: bool,
        detail_root: Path | str | None,
    ) -> list[str]:
        role = self._role(result)
        name = _TOOL_NAMES.get(type(action), type(action).__name__)
        extras: list[tuple[str, str]] = []
        if isinstance(action, RewriteFile):
            extras.append((" whole file", "text_secondary"))
        if approved:
            extras.append((f" {self.glyphs.dot} approved automatically", "warning"))
        lines = [self._call(name, _argument(action), role, extras)]
        status = result.status
        if status not in _GOOD:
            lines += self._result_line(
                result_text(result), "error" if status in _BAD else "warning"
            )
            lines += self._detail(detail, DETAIL_LINES, "text_secondary", wrap=True)
            return lines
        if isinstance(action, RunCommand):
            lines += self._run(result, detail, detail_root)
        elif isinstance(action, ListTree):
            entries = sum(1 for line in detail.split("\n") if line.strip())
            text = _plural(entries, "entry", "entries")
            lines += self._result_line(f"{text}; {result.summary}" if result.summary else text)
        elif isinstance(action, EditFile):
            lines += self._edit(action, result)
        elif isinstance(action, CreateFile):
            lines += self._result_line(result_text(result))
            if status == "applied":
                lines += self._added(action.content)
        elif isinstance(action, ReadFile):
            lines += self._result_line(result.summary or "read")
        elif isinstance(action, FindInFiles):
            if result.summary:
                lines += self._result_line(result.summary)
            elif not detail.strip():
                lines += self._result_line("no matches")
            else:
                lines += self._result_line(result_text(result))
        else:
            lines += self._result_line(result_text(result))
        return lines

    def _run(self, result: ActionResult, detail: str, detail_root: Path | str | None) -> list[str]:
        text = result.summary or result_text(result)
        failed = result.exit_code not in (None, 0) or "timed out" in result.summary
        dot = f" {self.glyphs.dot} "
        if failed:
            text = "failed" + dot + text
        if result.duration_s is not None:
            text += f"{dot}{result.duration_s:.1f} s"
        lines = self._result_line(text, "error" if failed else "text_secondary")
        if failed:
            lines += self._detail(detail, EXCERPT_LINES, "text_secondary", tail=True)
            lines += self._full_output(result, detail_root)
        return lines

    def _check(
        self,
        result: ActionResult,
        detail: str,
        approved: bool,
        detail_root: Path | str | None,
    ) -> list[str]:
        summary = result.summary
        at = summary.rfind(CHECK_MARK)
        name = summary[at + len(CHECK_MARK) : -1]
        outcome = summary[:at]
        passed = result.status == "ok" and result.exit_code == 0
        role = "success" if passed else "error"
        extras = [(f" {self.glyphs.dot} approved automatically", "warning")] if approved else []
        lines = [self._call("Check", name, role, extras)]
        facts = [outcome] if outcome else []
        if result.duration_s is not None:
            facts.append(f"{result.duration_s:.1f} s")
        text = ("passed" if passed else "failed") + (f" ({', '.join(facts)})" if facts else "")
        lines += self._result_line(text, role)
        if not passed:
            command = result.action.command if isinstance(result.action, RunCommand) else ""
            if command:
                lines += self._wrap(
                    "$ " + clean_line(command), self._cont, self._cont + "  ", "text_secondary"
                )
            lines += self._detail(detail, EXCERPT_LINES, "text_secondary", tail=True)
            lines += self._full_output(result, detail_root)
        return lines

    def _edit(self, action: EditFile, result: ActionResult) -> list[str]:
        chunks: list[tuple[list[str], list[str]]] = []
        for hunk in action.hunks:
            before = hunk.search.split("\n")
            after = hunk.replace.split("\n")
            matcher = difflib.SequenceMatcher(a=before, b=after, autojunk=False)
            for tag, a1, a2, b1, b2 in matcher.get_opcodes():
                if tag != "equal":
                    chunks.append((before[a1:a2], after[b1:b2]))
        removed = sum(len(minus) for minus, _ in chunks)
        added = sum(len(plus) for _, plus in chunks)
        text = result_text(result)
        if result.status == "applied" and (added or removed):
            text += f" (+{added} -{removed})"
        lines = self._result_line(text)
        if result.status != "applied":
            return lines
        for change in result.changes:
            if change.note:
                level = f" at level {change.level}" if change.level is not None else ""
                lines += self._wrap(
                    f"matched{level}: {clean_line(change.note)}",
                    self._cont,
                    self._cont + "  ",
                    "text_secondary",
                )
        budget = DIFF_LINES
        hidden = 0
        for minus, plus in chunks:
            if budget <= 0:
                hidden += len(minus) + len(plus)
                continue
            if len(minus) + len(plus) <= budget:
                show_minus, show_plus = len(minus), len(plus)
            elif minus and plus:
                show_minus = min(len(minus), max(1, budget // 2))
                show_plus = min(len(plus), budget - show_minus)
            elif minus:
                show_minus, show_plus = budget, 0
            else:
                show_minus, show_plus = 0, budget
            for line in minus[:show_minus]:
                lines.append(self._diff_line("- ", line, "diff_remove"))
            for line in plus[:show_plus]:
                lines.append(self._diff_line("+ ", line, "diff_add"))
            hidden += len(minus) - show_minus + len(plus) - show_plus
            budget -= show_minus + show_plus
        if hidden:
            lines.append(self._more(_plural(hidden, "more line"), self._cont))
        return lines

    def _diff_line(self, mark: str, line: str, role: str) -> str:
        indent = self._cont
        room = self.width - display_width(indent)
        return indent + self._p(_cut(mark + clean_line(line), room, self.glyphs.ellipsis), role)

    def _added(self, content: str) -> list[str]:
        raw = content.split("\n")
        if raw and raw[-1] == "":
            raw.pop()
        lines = [self._diff_line("+ ", line, "diff_add") for line in raw[:CREATE_LINES]]
        if len(raw) > CREATE_LINES:
            lines.append(self._more(_plural(len(raw) - CREATE_LINES, "more line"), self._cont))
        return lines

    def _problem(self, problem: ParseProblem, next_request: bool = True) -> list[str]:
        message = clean(problem.message).strip("\n") or problem.kind
        if problem.kind in _WARNING_PROBLEMS:
            return self._warning_line(message)
        mark = self._p(self.glyphs.refused + " ", "error")
        lines = self._wrap(message, mark, "  ", "error")
        if not next_request:
            return lines
        hint = _CUT_OFF_HINT if problem.kind in _CUT_OFF_PROBLEMS else _REFUSED_HINT
        lines += self._wrap(tr(hint), self._cont, self._cont, "text_secondary")
        return lines

    # Questions

    def approval_choices(self, prompt: str) -> tuple[str, ...]:
        """The answer letters `prompt` offers, `y` and `n` when it names none."""
        return _parse_question(prompt).letters

    def approval_enter(self, prompt: str) -> str:
        """The answer Enter gives to `prompt`: `y` for `[Y/n]`, else the safe `n`.

        Esc and Ctrl+C always give `n`; only the send question of a
        backend with one request per message (OPEN_QUESTIONS 14) names a
        capital Y, so that Enter goes on with the work the user started.
        """
        return _parse_question(prompt).enter

    def approval_panel(self, prompt: str, *, compact: bool = False) -> list[str]:
        """The panel of a confirmation question of the step machine (spec 16).

        The action and its full command or path (wrapped, never cut), why
        it asks, the sandbox note for a command, the choices the question
        really offers and the safe default. Lines ulak wrote before the
        question (the project trust question) are all kept.

        `compact` gives the short panel the shell keeps open when the full
        one is taller than the screen allows: the title, a pointer to the
        full question (which the shell printed to the transcript just
        before), the choices and the default. Nothing of the question is
        ever cut from what the user sees before answering.
        """
        q = _parse_question(prompt)
        g = self.glyphs
        if q.kind == "run":
            title = tr("Run this command?")
        elif q.kind == "delete":
            title = tr("Delete this file?")
        elif q.kind == "rewrite":
            title = tr("Replace the whole file?")
        else:
            title = tr("Confirm")
        rail = self._p(g.rail, "border") + " "
        room = max(self.width - display_width(g.rail + " "), 8)
        body: list[str] = []

        def text(
            value: str, role: str = "text_primary", *, bold: bool = False, hang: str = ""
        ) -> None:
            for paragraph in value.split("\n"):
                rows = _fill(paragraph, room)
                for index, row in enumerate(rows):
                    body.append(rail + (hang if index else "") + self._p(row, role, bold=bold))

        def exact(lead: str, value: str) -> None:
            # A command or a path: every character shown, rows cut by cells.
            hang = " " * display_width(lead)
            rows = _chunk(value, room - display_width(lead))
            for index, row in enumerate(rows):
                prefix = lead if index == 0 else hang
                body.append(
                    rail
                    + self._p(prefix, "text_secondary")
                    + self._p(row, "text_primary", bold=True)
                )

        if compact:
            if q.kind == "run":
                text(tr("The whole command is shown above."), "text_secondary")
            else:
                text(tr("The whole question is shown above."), "text_secondary")
        else:
            for line in q.context:
                text(line)
            if q.kind == "run":
                exact("$ ", q.subject)
                text(tr("Why: ") + q.detail, "text_secondary")
                if q.always_asks:
                    text(tr("This command asks every time; `a` is not offered."), "text_secondary")
                text(tr(_SANDBOX_NOTE), "text_secondary")
            elif q.kind == "delete":
                exact(tr("file: "), q.subject)
                text(tr("Why: [apply] confirm_delete is on"), "text_secondary")
            elif q.kind == "rewrite":
                exact(tr("file: "), q.subject)
                text(q.detail, "text_secondary")
                text(
                    tr("Why: the file is longer than [apply] confirm_rewrite_over"),
                    "text_secondary",
                )
            else:
                text(q.question, "text_primary", bold=True)
        names = {
            "y": tr("yes"),
            "n": tr("no"),
            "q": tr("quit"),
            "a": tr("allow this command for the rest of this session")
            if q.kind == "run"
            else tr("all"),
        }
        choices = f" {g.dot} ".join(f"{letter} {names.get(letter, letter)}" for letter in q.letters)
        text(choices, "text_primary")
        text(tr(_ENTER_YES_NOTE if q.enter == "y" else _DEFAULT_NOTE), "text_secondary")
        lead = f"{g.top}{g.rule} "
        head_room = self.width - display_width(lead) - 1
        shown_title = _cut(title, head_room, g.ellipsis)
        fill = g.rule * max(self.width - display_width(lead + shown_title) - 1, 0)
        top = (
            self._p(lead, "border")
            + self._p(shown_title, "warning", bold=True)
            + self._p(" " + fill if fill else "", "border")
        )
        bottom = self._p(g.bottom + g.rule * (self.width - 1), "border")
        if compact:
            return [top, *body, bottom]
        return ["", top, *body, bottom]

    def approval_decision(self, prompt: str, answer: str | None) -> list[str]:
        """The permanent record of a question's answer (`answer` a letter, None for none)."""
        q = _parse_question(prompt)
        g = self.glyphs
        if q.kind == "run":
            subject = f"Run({q.subject})"
        elif q.kind == "delete":
            subject = f"Delete({q.subject})"
        elif q.kind == "rewrite":
            subject = f"Rewrite({q.subject})"
        else:
            subject = q.question
        action = q.kind != "other"
        letter = (answer or "").strip().lower()[:1]
        if answer is None:
            verdict, mark, role = "No answer (nothing allowed)", g.refused, "warning"
        elif letter == "y":
            verdict, mark, role = ("Allowed" if action else "Answered yes"), g.allowed, "success"
        elif letter == "a":
            verdict = "Allowed for this session" if q.kind == "run" else "Yes to all"
            mark, role = g.allowed, "success"
        elif letter == "q":
            verdict, mark, role = "Quit", g.refused, "warning"
        else:
            verdict, mark, role = ("Declined" if action else "Answered no"), g.refused, "warning"
        verdict = tr(verdict)
        head = self._p(mark + " " + verdict + ":", role, bold=True)
        lines = self._wrap(subject, head + " ", "  ", "text_primary")
        return ["", *lines]

    def confirm_question(self, text: str) -> str:
        """A confirmation prompt of the step machine as one compact question.

        For a plain terminal. `RUN x: run this command? (reason) [y/N/a]`
        becomes `Allow Run(x)? (reason) [y]es [n]o [a]lways this session `;
        the choices offered are the ones of the original prompt (`[y]es
        [n]o` when it names none). The answer is read by the caller.
        """
        question = clean_line(text).strip()
        letters = ["y", "n"]
        match = _CHOICES.search(question)
        if match is not None:
            question = question[: match.start()]
            letters = []
            for letter in match.group("letters").lower().split("/"):
                if letter not in letters:
                    letters.append(letter)
        run = False
        question = question.removesuffix(_NOT_OFFERED)
        if found := _RUN_QUESTION.match(question):
            run = True
            question = f"Allow Run({found.group('cmd')})? ({found.group('reason')})"
        elif found := _DELETE_QUESTION.match(question):
            question = f"Allow Delete({found.group('path')})?"
        elif found := _REWRITE_QUESTION.match(question):
            question = f"Allow Rewrite({found.group('path')})? ({found.group('rest')})"
        elif question:
            question = question[0].upper() + question[1:]
        names = {"y": tr("[y]es"), "n": tr("[n]o"), "q": tr("[q]uit")}
        names["a"] = tr("[a]lways this session") if run else tr("[a]ll")
        choices = " ".join(names.get(letter, f"[{letter}]") for letter in letters)
        if _parse_question(text).enter == "y":
            choices += " " + tr("(Enter: yes)")
        return f"{self._p(question, 'warning', bold=True)} {self._p(choices, 'text_secondary')} "

    # The live parts: activity region and footer

    def activity(
        self,
        state: str,
        *,
        turn_id: str = "",
        part: int = 1,
        parts: int = 1,
        frame: int = 0,
        elapsed: float | None = None,
        again: bool = False,
        text: str = "",
        backend: str = "",
        clipboard: bool = True,
        card: bool = False,
        images: int = 0,
        images_placed: int = 0,
    ) -> list[str]:
        """The lines of the ephemeral activity region for a UI state of spec 13.

        With `card`, the clipboard relay states (`relay_part`,
        `relay_final`, `paused`) are drawn as the relay card of ADR 0032
        (`relay_card`) when the width allows; the shell asks for it when
        the terminal has the rows. Without it, or when it does not fit,
        the plain rows below.

        `turn_id`, `part` and `parts` (1-based, from `Prepared.part` and
        `Prepared.parts`) describe the placed request; `frame` turns the
        spinner; `elapsed` is the real time since the request was placed;
        `again` says that /copy placed the same part again; `text` is the
        phase of `executing` or the reason of `error` and `stopped`;
        `backend` names a synchronous backend for `sending`; `clipboard`
        False words `processing` for a backend that is not the clipboard.
        Each line fits the width. `ready`, `awaiting_user` and
        `awaiting_approval` (the approval panel takes the place) have none.
        """
        if state not in ACTIVITY_STATES:
            raise ValueError(f"unknown activity state: {state!r}")
        if card and clipboard and state in ("relay_part", "relay_final", "paused"):
            drawn = self.relay_card(
                state,
                turn_id=turn_id,
                part=part,
                parts=parts,
                frame=frame,
                elapsed=elapsed,
                again=again,
                images=images,
                images_placed=images_placed,
            )
            if drawn:
                return drawn
        g = self.glyphs
        spin = g.spinner[frame % len(g.spinner)]
        dot = f" {g.dot} "
        turn = clean_line(turn_id)
        request = tr("Request {turn}", turn=turn) if turn else tr("Request")
        since = f"{dot}{_elapsed(elapsed)}" if elapsed is not None else ""
        copied = tr("copied again") if again else tr("copied")
        rows: list[tuple[str, str, str]] = []  # (mark, mark role, text)
        hint = "text_secondary"
        if state in ("ready", "awaiting_user", "awaiting_approval"):
            return []
        if state == "preparing":
            rows.append((spin, "status_busy", tr("Preparing request")))
        elif state == "sending":
            name = clean_line(backend)
            sent = (
                tr("{request} sent to {name}", request=request, name=name)
                if name
                else tr("{request} sent", request=request)
            )
            rows.append((spin, "status_busy", sent))
            rows.append(("", hint, tr("Waiting for the response") + since))
        elif state == "relay_part":
            ready = tr(" ready") if part == 1 else ""
            track = tr("Part {part}/{parts}", part=part, parts=parts)
            rows.append((spin, "status_waiting", f"{request}{ready}{dot}{track} {copied}"))
            rows.append(("", hint, tr("Paste it into your web chat and send it.")))
            rows.append(("", hint, tr("Then copy the acknowledgement (@@ WAITING)") + since))
        elif state == "relay_final":
            if parts > 1:
                track = tr("Part {part}/{parts}", part=part, parts=parts)
                rows.append(
                    (
                        spin,
                        "status_waiting",
                        f"{request}{dot}{track} {copied}{dot}" + tr("final part"),
                    )
                )
                rows.append(
                    ("", hint, tr("Paste it into your web chat and send it, then copy the reply."))
                )
            else:
                rows.append(
                    (
                        spin,
                        "status_waiting",
                        tr("{request} {copied} to clipboard", request=request, copied=copied),
                    )
                )
                rows.append(
                    ("", hint, tr("Paste it into your web chat and send it, then copy the reply."))
                )
            if images and images_placed < images:
                which = f"{images_placed + 1}/{images}"
                rows.append(
                    ("", hint, tr("After the text, press Space for image {which}.", which=which))
                )
            elif images:
                rows.append(
                    (
                        "",
                        hint,
                        tr("Image {count}/{count} is on the clipboard: paste it.", count=images),
                    )
                )
            rows.append(("", hint, tr("Waiting for clipboard reply") + since))
        elif state == "processing":
            rows.append(
                (
                    spin,
                    "status_busy",
                    tr("Processing copied reply") if clipboard else tr("Processing reply"),
                )
            )
        elif state == "executing":
            rows.append((spin, "status_busy", tr(clean_line(text) or "Processing reply")))
        elif state == "paused":
            still = tr("{request} is still open", request=request.lower())
            rows.append((g.pause, "status_paused", tr("Paused") + dot + still))
            if clipboard:
                rows.append(("", hint, self._watch_hint(part, parts, dot)))
            else:
                # An API backend: the request failed or was stopped; Enter
                # sends it again (no clipboard words, ADR 0032).
                rows.append(("", hint, tr("Enter sends it again") + f"{dot}/backend{dot}/status"))
        elif state == "results_pending":
            rows.append((g.pause, "status_paused", tr("Results not sent to the model yet")))
            rows.append(("", hint, tr("Enter sends them") + f"{dot}/undo{dot}/new"))
        elif state == "error":
            message = clean(text).strip("\n") or "error"
            room = self.width - display_width(g.warn + " ")
            pieces = [
                piece for paragraph in message.split("\n") for piece in _fill(paragraph, room)
            ]
            if len(pieces) > ACTIVITY_ERROR_LINES:
                pieces = pieces[: ACTIVITY_ERROR_LINES - 1] + [
                    pieces[ACTIVITY_ERROR_LINES - 1] + g.ellipsis
                ]
            rows.append((g.warn, "error", pieces[0]))
            rows += [("", "error", piece) for piece in pieces[1:]]
        else:  # stopped
            reason = clean_line(text) or tr("the turn stopped")
            rows.append((g.warn, "warning", tr("Stopped: {reason}", reason=reason)))
        lines: list[str] = []
        for mark, role, body in rows:
            lead = (mark + " ") if mark else "  "
            hang = " " * display_width(lead)
            room = self.width - display_width(lead)
            # Wrapped, not cut (a few rows at most), so a narrow terminal
            # keeps the state and every step the user takes next (spec
            # 12.1, 18.3).
            pieces = _fill(body, room) or [""]
            if len(pieces) > ACTIVITY_HINT_LINES:
                last = " ".join(pieces[ACTIVITY_HINT_LINES - 1 :])
                pieces = pieces[: ACTIVITY_HINT_LINES - 1] + [_cut(last, room, g.ellipsis)]
            if mark:
                body_role = "error" if role == "error" else "text_primary"
                lines.append(self._p(mark, role) + " " + self._p(pieces[0], body_role))
                lines += [hang + self._p(piece, body_role) for piece in pieces[1:]]
                continue
            lines += [hang + self._p(piece, role) for piece in pieces]
        return lines

    def relay_card(
        self,
        state: str,
        *,
        turn_id: str = "",
        part: int = 1,
        parts: int = 1,
        frame: int = 0,
        elapsed: float | None = None,
        again: bool = False,
        images: int = 0,
        images_placed: int = 0,
    ) -> list[str]:
        """The relay card of ADR 0032 for `relay_part`, `relay_final` or `paused`.

        `images` (ADR 0034) is the number of images that go after the
        request, `images_placed` how many of them the user already put on
        the clipboard with Space: the steps then ask for the next image, or
        say that the last one is copied.

        A framed block of five rows: the title (the request, its part and,
        on the right, the part track and the time since the part was
        copied); the small mascot moving along a dotted path,
        beside what was copied and what to do; and
        the three steps of the relay. ulak ticks only the step it saw
        (`Copied`). It cannot see the paste, so `Paste and send` is never
        ticked, and the spinner sits on the step it watches for: the
        copied reply, or the `@@ WAITING` acknowledgement of an
        intermediate part. Paused, the mascot stays at the start and the
        keys to go on replace the hint. Without colour or Unicode there is
        no mascot; the rest stays. Empty when the card does not fit the
        width: the caller then draws the plain rows.
        """
        if state not in ("relay_part", "relay_final", "paused"):
            raise ValueError(f"not a relay state: {state!r}")
        g = self.glyphs
        uni = self.unicode
        width = min(self.width, RELAY_CARD_MAX)
        inner = width - 4
        if width < RELAY_CARD_MIN:
            return []
        dot = f" {g.dot} "
        turn = clean_line(turn_id)
        parts = max(parts, 1)
        part = min(max(part, 1), parts)
        paused = state == "paused"
        final = state == "relay_final" or (paused and part == parts)
        request = tr("Request {turn}", turn=turn) if turn else tr("Request")
        edge_role = "status_paused" if paused else "border"
        rule = g.rule

        # The title row: what is open; on the right the part track and time.
        track_text = tr("Part {part}/{parts}", part=part, parts=parts)
        title = request if parts == 1 else f"{request}{dot}{track_text}"
        if paused:
            title = tr("Paused") + dot + title
        elif parts > 1 and final:
            title += dot + tr("final part")
        right: list[tuple[str, str]] = []
        if 1 < parts <= RELAY_TRACK_PARTS:
            done, now, todo = ("\u25cf", "\u25c9", "\u25cb") if uni else ("*", "@", "o")
            joint_done, joint = ("\u2501", "\u2500") if uni else ("=", "-")
            for index in range(1, parts + 1):
                if index > 1:
                    reached = index <= part
                    right.append((joint_done, "success") if reached else (joint, "border"))
                if index < part:
                    right.append((done, "success"))
                elif index == part:
                    right.append((now, "status_paused" if paused else "accent"))
                else:
                    right.append((todo, "border"))
        if elapsed is not None and not paused:
            if right:
                right.append((dot, "border"))
            right.append((_elapsed(elapsed), "text_secondary"))
        right_text = "".join(text for text, _ in right)
        lead = f"{g.top}{rule} "
        corner = "\u256e" if uni else g.top
        tail = (display_width(right_text) + 2 if right else 1) + 2
        title = _cut(title, width - display_width(lead) - tail - 2, g.ellipsis)
        fill = width - display_width(lead) - display_width(title) - 1 - tail
        if fill < 1:
            return []
        top = self._p(lead, edge_role) + self._p(title, "text_primary", bold=True)
        top += self._p(" " + rule * fill, edge_role)
        if right:
            top += " " + "".join(self._p(text, role) for text, role in right) + " "
        else:
            top += self._p(rule, edge_role)
        top += self._p(rule + corner, edge_role)

        # The small mascot along a dotted path, when it can be drawn; one
        # that walks back turns at the end (mascot.track).
        track: list[str] = []
        if mascot.drawable(self.palette, uni) and self.palette is not None:
            inks = cast(mascot.InkPalette, self.palette)
            span = RELAY_TRACK_WIDTH - mascot.SMALL_WIDTH
            position, left = (0, False) if paused else mascot.track(frame, span)
            wings = mascot.small(inks, 0 if paused else frame, left=left)
            path = self._p("\u00b7", "border")
            for index, art in enumerate(wings):

                def ground(column: int, index: int = index) -> str:
                    return path if index == 1 and column % 2 else " "

                before = "".join(ground(column) for column in range(position))
                after = "".join(
                    ground(column)
                    for column in range(position + mascot.SMALL_WIDTH, RELAY_TRACK_WIDTH)
                )
                track.append(before + art + after)

        # Beside it: what happened and what to do.
        copied = tr("Copied again") if again else tr("Copied to clipboard")
        if paused:
            headline = tr("{request} is still open", request=request)
            hint = self._watch_hint(part, parts, dot)
        elif state == "relay_final" and images and images_placed < images:
            headline = copied
            hint = tr(
                "Paste it into the chat, then press Space for image {which}.",
                which=f"{images_placed + 1}/{images}",
            )
        elif state == "relay_final" and images:
            headline = tr("Image {count}/{count} copied", count=images)
            hint = tr("Paste it into the chat and send; then copy the reply.")
        elif state == "relay_final" and parts > 1:
            headline = copied
            hint = tr("Last part: the chat's real reply comes after it.")
        else:
            headline = copied
            hint = tr("Paste it into your web chat and send it.")
        room = inner - (RELAY_TRACK_WIDTH + 2 if track else 0)
        texts = [
            self._p(_cut(headline, room, g.ellipsis), "text_primary", bold=True),
            self._p(_cut(hint, room, g.ellipsis), "text_secondary"),
        ]

        # The steps: only Copied is ticked; the spinner is on what ulak watches for.
        todo_mark = "\u25cc" if uni else "o"
        arrow = "\u203a" if uni else ">"
        last_mark = todo_mark if paused else g.spinner[frame % len(g.spinner)]
        watched = tr("Copy the @@ WAITING reply") if state == "relay_part" else tr("Copy the reply")
        with_images = bool(images) and state != "relay_part"
        steps_line = ""
        for labels, gap in (
            ((tr("Copied"), tr("Paste and send"), watched), "  "),
            ((tr("Copied"), tr("Paste"), tr("Copy reply")), " "),
        ):
            if with_images:
                pieces = self._image_steps(
                    labels, gap, arrow, todo_mark, last_mark, paused, images, images_placed
                )
            else:
                pieces = [
                    (f"{g.allowed} {labels[0]}", "success"),
                    (f"{gap}{arrow}{gap}", "border"),
                    (f"{todo_mark} {labels[1]}", "text_secondary"),
                    (f"{gap}{arrow}{gap}", "border"),
                    (f"{last_mark} {labels[2]}", "text_secondary" if paused else "accent"),
                ]
            if sum(display_width(text) for text, _ in pieces) <= inner:
                steps_line = "".join(
                    self._p(text, role, bold=role == "accent") for text, role in pieces
                )
                break
        if not steps_line:
            return []

        rail = self._p(g.rail, edge_role)

        def row(content: str) -> str:
            pad = max(inner - line_cells(content), 0)
            return rail + " " + content + " " * pad + " " + rail

        middle = [row((track[index] + "  " if track else "") + texts[index]) for index in range(2)]
        end = "\u256f" if uni else g.bottom
        bottom = self._p(g.bottom + rule * (width - 2) + end, edge_role)
        return [top, *middle, row(steps_line), bottom]

    def _image_steps(
        self,
        labels: tuple[str, str, str],
        gap: str,
        arrow: str,
        todo_mark: str,
        spin: str,
        paused: bool,
        images: int,
        placed: int,
    ) -> list[tuple[str, str]]:
        """The relay steps with the images of ADR 0034: text, then each image, then the reply."""
        g = self.glyphs
        join = (f"{gap}{arrow}{gap}", "border")
        short = gap == " "
        pieces: list[tuple[str, str]] = [(f"{g.allowed} {labels[0]}", "success"), join]
        mark = todo_mark if paused else spin
        role = "text_secondary" if paused else "accent"
        if placed < images:
            pieces.append((f"{todo_mark} Paste", "text_secondary"))
            pieces.append(join)
            which = f"{placed + 1}/{images}"
            pieces.append((f"{mark} Space{' ' if short else ': image '}{which}", role))
            return pieces
        done = f"{g.allowed} Img" if short else f"{g.allowed} Image {images}/{images}"
        pieces.append((done, "success"))
        pieces.append(join)
        pieces.append((f"{todo_mark} {labels[1]}", "text_secondary"))
        pieces.append(join)
        pieces.append((f"{mark} {labels[2]}", role))
        return pieces

    @staticmethod
    def _watch_hint(part: int, parts: int, dot: str) -> str:
        """`Enter watches again \u00b7 /copy places it again \u00b7 /status`, translated."""
        if parts > 1:
            places = tr("/copy places part {part}/{parts} again", part=part, parts=parts)
        else:
            places = tr("/copy places it again")
        return tr("Enter watches again") + dot + places + dot + "/status"

    def attachments(self, items: Sequence[tuple[str, str]]) -> list[str]:
        """Attached images (ADR 0034): `\u25a3 Image 1  name \u00b7 1280x720 PNG, 240 KB`."""
        mark = "\u25a3" if self.unicode else "[img]"
        lines: list[str] = []
        for number, (name, description) in enumerate(items, 1):
            label = tr("Image {number}", number=number)
            text = _cut(
                f"{clean_line(name)} {self.glyphs.dot} {clean_line(description)}",
                max(self.width - display_width(f"  {mark} {label}  "), 8),
                self.glyphs.ellipsis,
            )
            lines.append(
                "  "
                + self._p(mark, "accent")
                + " "
                + self._p(label, "text_primary", bold=True)
                + "  "
                + self._p(text, "text_secondary")
            )
        return lines

    def footer(
        self,
        mode: str,
        approval: str,
        *,
        next_mode: str | None = None,
        hints: Sequence[str] = (),
    ) -> str:
        """The live footer: `Work mode: X \u00b7 Approval: Y` and right-aligned key hints.

        `next_mode` (different from `mode`) is the mode /mode chose while a
        turn of `mode` is open: `Current: X \u00b7 Next: Z \u00b7 Approval: Y`. When
        the width is short the hints go first, then the wording gets
        shorter; the values stay.
        """
        g = self.glyphs
        mode = clean_line(mode)
        approval = clean_line(approval)
        nxt = clean_line(next_mode) if next_mode is not None and next_mode != mode else None
        auto = approval == "auto"
        sec, pri = "text_secondary", "text_primary"
        dot = (f" {g.dot} ", sec)
        value_role = "warning" if auto else pri

        def approval_part(long: bool) -> list[tuple[str, str]]:
            value = approval + tr(" (questions answered yes)") if auto and long else approval
            return [(tr("Approval: "), sec), (value, value_role)]

        if nxt is not None:
            mode_full: list[tuple[str, str]] = [
                (tr("Current: "), sec),
                (mode, pri),
                dot,
                (tr("Next: "), sec),
                (nxt, pri),
            ]
            mode_short: list[tuple[str, str]] = [
                (tr("Mode: "), sec),
                (mode, pri),
                (tr(", next "), sec),
                (nxt, pri),
            ]
        else:
            mode_full = [(tr("Work mode: "), sec), (mode, pri)]
            mode_short = [(tr("Mode: "), sec), (mode, pri)]
        forms = [
            [("  ", sec), *mode_full, dot, *approval_part(True)],
            [("  ", sec), *mode_full, dot, *approval_part(False)],
            [("  ", sec), *mode_short, dot, *approval_part(False)],
            [*mode_short, dot, *approval_part(False)],
        ]

        def width_of(parts: list[tuple[str, str]]) -> int:
            return sum(display_width(text) for text, _ in parts)

        def paint(parts: list[tuple[str, str]]) -> str:
            return "".join(self._p(text, role) for text, role in parts)

        hint_text = f" {g.dot} ".join(tr(clean_line(hint)) for hint in hints if hint)
        if hint_text:
            used = width_of(forms[0])
            gap = self.width - used - display_width(hint_text)
            if gap >= 2:
                return paint(forms[0]) + " " * gap + self._p(hint_text, sec)
        for form in forms:
            if width_of(form) <= self.width:
                return paint(form)
        return self._p(_cut("".join(text for text, _ in forms[-1]), self.width, g.ellipsis), pri)


def _argument(action: Action) -> str:
    """What a tool call line shows in parentheses."""
    if isinstance(action, ReadFile):
        if action.line_range is None:
            return action.path
        return f"{action.path}:{action.line_range[0]}-{action.line_range[1]}"
    if isinstance(action, FindInFiles):
        return f'"{action.pattern}", {action.scope}'
    if isinstance(action, ListTree):
        return action.path if action.depth is None else f"{action.path}, depth {action.depth}"
    if isinstance(action, RunCommand):
        return action.command
    if isinstance(action, (EditFile, CreateFile, RewriteFile, DeleteFile)):
        return action.path
    if isinstance(action, (Finish, AskUser, PlanText)):
        return ""
    path = getattr(action, "path", "")
    return path if isinstance(path, str) else ""


__all__ = [
    "ACTIVITY_STATES",
    "ASCII_GLYPHS",
    "UNICODE_GLYPHS",
    "Glyphs",
    "Painter",
    "Renderer",
    "can_encode",
    "cell_width",
    "clean",
    "clean_line",
    "final_body",
]

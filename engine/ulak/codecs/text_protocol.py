"""Text protocol codec: the `@@` grammar of docs/protocol.md sections 1 and 2.

`TextProtocolCodec.parse` turns a model reply into actions and problems in
one pass over its lines (DESIGN.md section 7.1). The verbs come from the
ToolSpecs the codec is given; only the protocol's own words (REPLY, WAITING,
SEARCH, REPLACE, END) are handled here, so a plugin verb needs no change in
this module (DESIGN.md section 17.2). Parsing never touches the file
system.

`render` lays the context items of a TurnRequest out with the request
templates (`bootstrap.md` or `turn.md`, DESIGN.md section 13): each item
goes into the template slot named by its `meta["section"]`, a slot left
empty drops its section, and every file and every result is a section of
its own, so that `split_parts` can cut a long request into parts between
sections (docs/protocol.md 2.3, ADR 0023). With the `escape_angle_brackets`
option the whole request is HTML-escaped and replies are unescaped before
they are parsed (DESIGN.md section 8.9). With `history="replay"` the
request also comes as chat messages (DESIGN.md section 15.2).

This module also holds the helpers both directions share: the `@@` escape
rule (docs/protocol.md section 1.4), the HTML escaping and the reply id
normalisation (docs/protocol.md section 1.2).
"""

from __future__ import annotations

import dataclasses
import re
import string
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from ulak.backends.base import RawReply, RenderedRequest
from ulak.core.context.builder import fence_for
from ulak.core.context.outlines import outline
from ulak.core.edit.matcher import ESCAPE_LEAD, escape_at_line
from ulak.core.images import content as image_content
from ulak.core.images import content_size
from ulak.core.prompts import Templates
from ulak.core.types import (
    Action,
    ConfigError,
    ContextItem,
    Hunk,
    ModelReply,
    ParseProblem,
    ProblemKind,
    ToolArgError,
    ToolSpec,
    TurnRequest,
)

if TYPE_CHECKING:
    from ulak.core.context.estimate import Estimator

__all__ = [
    "ESCAPING_NOTE",
    "FENCE",
    "SENTINEL",
    "TextProtocolCodec",
    "escape_content_line",
    "escape_html",
    "item_text",
    "normalise_reply_id",
    "shown_label",
    "slot_of",
    "unescape_body_line",
    "unescape_html",
]

# docs/protocol.md section 1.1: group 1 is the verb, group 2 the argument.
SENTINEL = re.compile(r"^[ \t]*@@[ \t]+([A-Z]+)(?:[ \t]+(.*?))?[ \t]*$")
# docs/protocol.md section 1.5: group 1 is the run of fence markers.
FENCE = re.compile(r"^[ \t]*(`{3,}|~{3,})[^`]*$")

# The protocol's own words. ToolRegistry refuses them as verbs; the codec
# handles them before it looks at the specs.
_REPLY = "REPLY"
_WAITING = "WAITING"
_SEARCH = "SEARCH"
_REPLACE = "REPLACE"
_END = "END"
_KEYWORDS = frozenset({_REPLY, _WAITING, _SEARCH, _REPLACE, _END})

# docs/protocol.md section 1.6, step 3 (step 1, the byte order mark, is
# U+FEFF and goes with the zero-width characters).
_NORMALISE = str.maketrans(
    {"\u200b": None, "\u200c": None, "\u200d": None, "\ufeff": None, "\u00a0": " "}
)

# Leading characters of a line that the normalisation turns into a blank or
# removes. The escape helpers treat them as leading blanks, so that a file
# line like NBSP + "@@ END" is escaped too and never becomes a sentinel
# line after normalisation. The class is the core's (the context builder
# escapes file content with `escape_at_line`), so that the unescape here is
# the exact inverse of the escape there.
_UNESCAPE = re.compile(f"^{ESCAPE_LEAD}@(?=@@)")

_HTML_ESCAPE = str.maketrans({"&": "&amp;", "<": "&lt;", ">": "&gt;"})
_HTML_ENTITY = re.compile(r"&(amp|lt|gt);")
_HTML_UNESCAPE = {"amp": "&", "lt": "<", "gt": ">"}

_ASCII_DIGITS = re.compile(r"[0-9]+")

# Characters that must not reach the terminal verbatim in a problem message.
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")

# The next steps that end the problem messages (DESIGN.md 8.7). The same
# line goes to the user and, in the next request, to the model, so it is
# written as an instruction the model can follow.
_RESEND = "resend the whole block"
_RESEND_FENCED = "resend the whole block inside one four-backtick fence"


def escape_content_line(line: str) -> str:
    """The `@@` escape for a file line sent to the model (docs/protocol.md 1.4).

    A line whose first non-blank characters are `@@` gets one more `@`:
    `@@ END` becomes `@@@ END`. Other lines are returned unchanged. The
    line is passed without its terminator. This is the core's
    `escape_at_line`, which the context builder uses for file content.
    """
    return escape_at_line(line)


def unescape_body_line(line: str) -> str:
    """The inverse of `escape_content_line`: `@@@ END` in a body means `@@ END`."""
    match = _UNESCAPE.match(line)
    if match is None:
        return line
    return line[: match.end() - 1] + line[match.end() :]


def escape_html(text: str) -> str:
    """Replace `&`, `<` and `>` with `&amp;`, `&lt;` and `&gt;` (DESIGN.md 8.9)."""
    return text.translate(_HTML_ESCAPE)


def unescape_html(text: str) -> str:
    """The inverse of `escape_html`, in one pass so that `&amp;lt;` gives `&lt;`.

    Only the three entities `escape_html` produces are replaced; any other
    entity stays as written.
    """
    return _HTML_ENTITY.sub(lambda match: _HTML_UNESCAPE[match.group(1)], text)


def normalise_reply_id(argument: str) -> str | None:
    """The turn id echoed in `@@ REPLY <turn-id>`, as `t<N>` (docs/protocol.md 1.2).

    Backticks, quotes, punctuation, case and the `t` do not matter: `T7.`,
    `` `t7` ``, `7` and `t7 (edit)` all give `t7`. The first run of ASCII
    digits is the number; leading zeros are dropped. An argument without
    digits gives None (a missing id).
    """
    match = _ASCII_DIGITS.search(argument)
    if match is None:
        return None
    # Not int(): 3.11 refuses to convert strings of more than 4300 digits.
    return "t" + (match.group().lstrip("0") or "0")


def _shown(text: str, limit: int = 60) -> str:
    """Text from the reply for a problem message: control characters escaped, cut at `limit`."""
    text = _CONTROL.sub(lambda match: f"\\x{ord(match.group()):02x}", text)
    if len(text) > limit:
        text = text[: limit - 3] + "..."
    return text


def _count(number: int, noun: str) -> str:
    """'1 `@@ SEARCH` line' or '2 `@@ SEARCH` lines'."""
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def _blank(line: str) -> bool:
    """A blank line is empty or whitespace-only (docs/protocol.md 1.2)."""
    return not line.strip()


@dataclass
class _Block:
    """A body block being read: CREATE, REWRITE, DONE, ASK, PLAN or EDIT."""

    index: int  # block number in the reply, 1-based
    spec: ToolSpec
    argument: str
    fence: str | None  # fence markers on the line before the opening sentinel
    # "body" for body verbs; "pre", "search" or "replace" for EDIT
    section: str
    lines: list[str] = field(default_factory=list)  # current body or section, unescaped
    search: list[str] = field(default_factory=list)  # the SEARCH lines of the open hunk
    hunks: list[Hunk] = field(default_factory=list)
    searches: int = 0  # `@@ SEARCH` lines seen in the block
    replaces: int = 0  # `@@ REPLACE` lines seen in the block
    refused: bool = False
    reported: set[ProblemKind] = field(default_factory=set)  # problem kinds reported for it

    @property
    def head(self) -> str:
        argument = _shown(self.argument)
        return f"{self.spec.verb} {argument}" if argument else self.spec.verb

    @property
    def path(self) -> str | None:
        """The path in the block's argument, as its verb parses it; None without one.

        A refused block has no action, so its verb's `parse_args` is run on
        the argument with an empty body (and one placeholder hunk for EDIT,
        which needs a hunk) and the action's `path` field is taken. The
        step machine uses it to skip the other blocks for the same file
        (docs/protocol.md 1.7). This is a probe: a plugin parser that fails
        on the empty body, in any way, means "no path".
        """
        hunks = (Hunk("x", "x"),) if self.spec.kind == "edit" else ()
        try:
            action = self.spec.parse_args(self.argument, "", hunks)
        except Exception:  # noqa: BLE001 (a probe on a made-up body; any failure means no path)
            return None
        path = getattr(action, "path", None)
        return path if isinstance(path, str) and path else None


@dataclass
class _Tail:
    """The block that ended last (docs/protocol.md 1.7, "the last closed block").

    A body block ends at `@@ END` or at the sentinel line that refuses it
    as `missing_end`; either one replaces the tail. Single-line verbs,
    REPLY, WAITING, unknown verbs and stray section lines have no body and
    do not replace it, so a stray `@@ END` after them still finds the
    block that ended early.
    """

    block: _Block
    action: Action | None  # the action it produced, None when it was refused
    prose: bool = False  # a non-blank line has been seen since


class _Parser:
    """One pass over the lines of a normalised reply."""

    def __init__(self, verbs: dict[str, ToolSpec], allowed: tuple[str, ...] = ()) -> None:
        self.verbs = verbs
        # The verbs the request's mode allows, named in the unknown_verb next
        # step; empty when the mode is unknown (a relay backend parses with
        # no request), and the step then points at the list in the request.
        self.allowed = allowed
        self.actions: list[Action] = []
        self.problems: list[ParseProblem] = []
        self.prose: list[str] = []
        self.seen_verbs: set[str] = set()
        self.reply_line: int | None = None
        self.reply_to: str | None = None
        self.block: _Block | None = None
        self.blocks = 0
        # Fence markers of the last non-blank line, when no sentinel line came
        # after it; None when that line is not a fence line.
        self.fence: str | None = None
        self.tail: _Tail | None = None

    # Problems

    def _problem(
        self,
        kind: ProblemKind,
        message: str,
        line: int | None,
        block: _Block | None = None,
    ) -> None:
        index = block.index if block is not None else None
        path = block.path if block is not None else None
        self.problems.append(
            ParseProblem(kind=kind, message=message, line=line, block_index=index, path=path)
        )

    def _refuse(self, block: _Block, kind: ProblemKind, reason: str, line: int, step: str) -> None:
        """Refuse a block; a block reports each problem kind at most once.

        A second `malformed` finding in the same block adds nothing, but
        `truncated` and `missing_end` are reported even for a block refused
        already: they say what happened to the reply (docs/protocol.md 1.7).
        `step` is the next step that ends the message (DESIGN.md 8.7).
        """
        block.refused = True
        if kind in block.reported:
            return
        block.reported.add(kind)
        self._problem(
            kind, f"block {block.index} ({block.head}): {kind}, {reason}; {step}", line, block
        )

    # Lines

    def run(self, text: str) -> None:
        lines = text.split("\n")
        if lines[-1] == "":
            lines.pop()  # the text ended with a newline, or was empty
        for number, line in enumerate(lines, 1):
            self._line(number, line)
        block = self.block
        if block is not None:
            where = {
                "body": "the body",
                "pre": "the block before its first `@@ SEARCH`",
                "search": "the SEARCH section",
                "replace": "the REPLACE section",
            }[block.section]
            self._refuse(
                block,
                "truncated",
                f"reply ended inside {where}",
                len(lines),
                f"{_RESEND}; split a long change into smaller blocks",
            )
            self.block = None

    def _line(self, number: int, line: str) -> None:
        match = SENTINEL.match(line)
        if match is not None:
            self.seen_verbs.add(match.group(1))
        elif not _blank(line):
            # Remembered for the next opening sentinel (docs/protocol.md 1.5).
            # Body lines count too: after a missing END the next block opens
            # right after a line of the refused body.
            marker = FENCE.match(line)
            self.fence = marker.group(1) if marker is not None else None
        if self.block is not None and self._in_block(number, line, match):
            return
        self._outside(number, line, match)

    def _in_block(self, number: int, line: str, match: re.Match[str] | None) -> bool:
        """Handle a line of an open block; False when the block ended without END."""
        block = self.block
        assert block is not None
        if match is None:
            if block.section == "pre":
                if not _blank(line):
                    self._refuse(
                        block,
                        "malformed",
                        "text between `@@ EDIT` and its first `@@ SEARCH`",
                        number,
                        f"put `@@ SEARCH` on the line after `@@ EDIT` and {_RESEND}",
                    )
            else:
                block.lines.append(unescape_body_line(line))
            return True
        verb, argument = match.group(1), match.group(2) or ""
        if verb == _END:
            self._close(number)
            return True
        if block.spec.kind == "edit" and verb in (_SEARCH, _REPLACE):
            self.fence = None
            self._section(block, number, verb, argument)
            return True
        self._refuse(
            block,
            "missing_end",
            f"line {number} (`@@ {verb}`) came before `@@ END`; the block is refused",
            number,
            "end the block with `@@ END` before the next `@@` line and resend it; "
            "write a body line that starts with `@@` with one more `@`",
        )
        self.block = None
        # The block ended here: its real `@@ END`, if it comes later, is
        # blamed on it and not on an earlier correct block.
        self.tail = _Tail(block, None)
        return False

    def _section(self, block: _Block, number: int, verb: str, argument: str) -> None:
        if argument:
            # Dropping the text would search for less than the model meant.
            self._refuse(
                block,
                "malformed",
                f"text after `@@ {verb}` on the same line; it belongs on the next line",
                number,
                _RESEND,
            )
        if verb == _SEARCH:
            block.searches += 1
            if block.section == "search":
                self._refuse(
                    block,
                    "malformed",
                    "`@@ SEARCH` directly after `@@ SEARCH`",
                    number,
                    "every `@@ SEARCH` section needs its `@@ REPLACE` section before the "
                    f"next `@@ SEARCH`; {_RESEND_FENCED}",
                )
            elif block.section == "replace":
                block.hunks.append(Hunk("\n".join(block.search), "\n".join(block.lines)))
            block.section = "search"
            block.lines = []
            return
        block.replaces += 1
        if block.section == "pre":
            self._refuse(
                block,
                "malformed",
                "`@@ REPLACE` before `@@ SEARCH`",
                number,
                f"put the `@@ SEARCH` section, with the text to find, first; {_RESEND_FENCED}",
            )
            block.search = []
        elif block.section == "replace":
            self._refuse(
                block,
                "malformed",
                "`@@ REPLACE` directly after `@@ REPLACE`",
                number,
                "each `@@ REPLACE` section follows its own `@@ SEARCH` section; " + _RESEND_FENCED,
            )
            block.search = []
        else:
            if all(_blank(item) for item in block.lines):
                self._refuse(
                    block,
                    "malformed",
                    "the SEARCH section has no non-blank line",
                    number,
                    f"copy at least one non-blank line of the file into it and {_RESEND}",
                )
            block.search = block.lines
        block.section = "replace"
        block.lines = []

    def _close(self, number: int) -> None:
        block = self.block
        assert block is not None
        self.block = None
        if block.spec.kind == "edit":
            if block.section == "pre":
                self._refuse(
                    block,
                    "malformed",
                    "no `@@ SEARCH` / `@@ REPLACE` section",
                    number,
                    "an EDIT block holds a `@@ SEARCH` section and a `@@ REPLACE` section; "
                    + _RESEND_FENCED,
                )
            elif block.section == "search":
                self._refuse(
                    block,
                    "malformed",
                    f"`@@ SEARCH` without `@@ REPLACE` (the block has "
                    f"{_count(block.searches, '`@@ SEARCH` line')} and "
                    f"{_count(block.replaces, '`@@ REPLACE` line')})",
                    number,
                    "the reply had a SEARCH section without its REPLACE section; "
                    f"{_RESEND_FENCED}, with both sections of every change",
                )
            else:
                block.hunks.append(Hunk("\n".join(block.search), "\n".join(block.lines)))
        if block.fence is not None:
            last = next((item for item in reversed(block.lines) if not _blank(item)), None)
            fence = FENCE.match(last) if last is not None else None
            if (
                fence is not None
                and fence.group(1)[0] == block.fence[0]
                and len(fence.group(1)) >= len(block.fence)
            ):
                self._refuse(
                    block,
                    "fence_in_body",
                    "the closing fence came before `@@ END`",
                    number,
                    "put `@@ END` inside the fence and resend the block",
                )
        action: Action | None = None
        if not block.refused:
            if block.spec.kind == "edit":
                body, hunks = "", tuple(block.hunks)
            else:
                body, hunks = "".join(item + "\n" for item in block.lines), ()
            action = self._build(block, body, hunks, number)
        self.tail = _Tail(block, action)
        self.fence = None

    def _build(
        self, block: _Block, body: str, hunks: tuple[Hunk, ...], number: int
    ) -> Action | None:
        try:
            action = block.spec.parse_args(block.argument, body, hunks)
        except ToolArgError as exc:
            self._refuse(block, "malformed", str(exc), number, "correct the block and resend it")
            return None
        action = dataclasses.replace(action, block_index=block.index)
        self.actions.append(action)
        return action

    def _outside(self, number: int, line: str, match: re.Match[str] | None) -> None:
        if match is None:
            self.prose.append(line)
            if self.tail is not None and not _blank(line):
                self.tail.prose = True
            return
        verb, argument = match.group(1), match.group(2) or ""
        fence, self.fence = self.fence, None
        if verb == _END:
            self._stray_end(number)
        elif verb == _REPLY:
            if self.reply_line is None:
                self.reply_line = number
                self.reply_to = normalise_reply_id(argument)
            else:
                self._problem(
                    "malformed",
                    f"line {number}: malformed, a second `@@ REPLY` line; "
                    f"the one on line {self.reply_line} counts; write one `@@ REPLY` line",
                    number,
                )
        elif verb == _WAITING:
            pass
        elif verb in (_SEARCH, _REPLACE):
            self._problem(
                "malformed",
                f"line {number}: malformed, `@@ {verb}` outside an `@@ EDIT` block; ignored; "
                "a SEARCH or REPLACE section belongs inside an `@@ EDIT <path>` block",
                number,
            )
        else:
            spec = self.verbs.get(verb)
            if spec is None:
                self._problem(
                    "unknown_verb",
                    f"line {number}: unknown_verb, `@@ {verb}` is not a known verb; ignored; "
                    + (
                        f"use one of the verbs: {', '.join(self.allowed)}"
                        if self.allowed
                        else "use one of the verbs listed in the request"
                    ),
                    number,
                )
                return
            self._open(number, spec, argument, fence)

    def _open(self, number: int, spec: ToolSpec, argument: str, fence: str | None) -> None:
        self.blocks += 1
        if spec.kind == "single_line":
            block = _Block(self.blocks, spec, argument, None, "body")
            self._build(block, "", (), number)
            return
        section = "pre" if spec.kind == "edit" else "body"
        self.block = _Block(self.blocks, spec, argument, fence, section)

    def _stray_end(self, number: int) -> None:
        tail = self.tail
        if tail is None or not tail.prose:
            self._problem(
                "malformed",
                f"line {number}: malformed, `@@ END` with no open block; ignored; "
                "end each block with one `@@ END`",
                number,
            )
            return
        # The block was closed early by a body line that looked like `@@ END`;
        # what the model meant as the rest of its body became prose.
        # Reported even when the block was refused already: this problem is
        # about the stray line, found after the block was closed.
        self.tail = None  # reported once; a later stray END is malformed
        block = tail.block
        block.refused = True
        self._problem(
            "suspect_early_end",
            f"block {block.index} ({block.head}): suspect_early_end, "
            f"a body line looked like `@@ END`; write it as `@@@ END`; {_RESEND}",
            number,
            block,
        )
        if tail.action is not None:
            self.actions = [action for action in self.actions if action is not tail.action]


# Rendering (docs/protocol.md section 2, DESIGN.md sections 8.9 and 13)

# The "How to reply" note of DESIGN.md 8.9. It is added after the escaping,
# so the entity names reach the model as written, and it holds no bracket
# or ampersand of its own that the chat UI could damage.
ESCAPING_NOTE = (
    "This message is HTML-escaped: `&lt;` stands for a less-than sign, `&gt;` for a "
    "greater-than sign and `&amp;` for an ampersand. Copy text exactly as shown, "
    "entities included; your reply is unescaped the same way, so write `&amp;` for a "
    "literal ampersand."
)

# Placeholders filled from the request itself, not from items.
_REQUEST_SLOTS = ("turn_id", "session_id", "mode")

# The item slots of `bootstrap.md` and `turn.md` (DESIGN.md 13). A slot
# without items is filled with nothing, which drops its section; any other
# placeholder stays as written, as `Templates.render` leaves it.
_ITEM_SLOT_NAMES = frozenset(
    {
        "system",
        "protocol",
        "instructions",
        "repo_map",
        "files",
        "task",
        "progress",
        "baseline",
        "warnings",
        "how_to_reply",
        "results",
        "unchanged",
        "omitted",
        "status",
        "reminder",
    }
)

# The template slot of an item without `meta["section"]` (the context
# builder always sets it). "reminder" and "omitted" depend on the request.
_KIND_SLOT: Mapping[str, str] = {
    "system": "system",
    "protocol": "protocol",
    "instructions": "instructions",
    "task": "task",
    "status": "status",
    "results": "results",
    "file": "files",
    "file_range": "files",
    "repo_map": "repo_map",
    "git_status": "repo_map",
    "progress": "progress",
    "warning": "warnings",
}

# Slots whose items each become a section of their own when the slot stands
# alone on the last line of its template section; `split_parts` can then
# keep each file and each result whole.
_ITEM_SLOTS = frozenset({"files", "results"})
# Slots whose items are the lines of one list.
_LINE_SLOTS = frozenset({"warnings", "omitted"})
# The slot that carries the escaping note.
_NOTE_SLOT = "how_to_reply"

_SECTION_JOIN = "\n\n"

# A template section starts at a level one or two heading, or at a
# placeholder that stands alone in its paragraph (`${progress}` in
# bootstrap.md, whose value brings its own heading).
_TEMPLATE_HEADING = re.compile(r"#{1,2}[ \t]")
_LONE_PLACEHOLDER = re.compile(
    r"\$(?:\{(?P<braced>[_A-Za-z][_A-Za-z0-9]*)\}|(?P<named>[_A-Za-z][_A-Za-z0-9]*))"
)

# File section headers written by `_file_header`, read back by `split_parts`.
_FILE_HEAD = re.compile(r"### (?P<path>.+) \((?P<lines>[0-9]+) lines?, (?:LF|CRLF)\)")
_RANGE_HEAD = re.compile(
    r"### (?P<path>.+), lines [0-9]+ to [0-9]+ of (?P<lines>[0-9]+) \((?:LF|CRLF)\)"
)
# The outline-only form, written for a file over `max_file_chars`: the
# builder's hint line, then the outline entries in a text fence.
_OUTLINE_HEAD = re.compile(
    r"### (?P<path>.+) \((?:(?P<lines>[0-9]+) lines?, )?(?:(?:LF|CRLF), )?outline only\)"
)
_OPEN_FENCE = re.compile(r"(`{4,})[^`]*")
# The last entry of an outline that was already cut.
_MORE_ENTRIES = re.compile(r"\(\.\.\. and (?P<count>[0-9]+) more\)")

# Where `split_parts` finds the turn id when it is not given: the title of
# the request templates, then the reply instruction.
_TITLE_TURN = re.compile(r"#[ \t]+ulak[ \t]+([A-Za-z0-9_-]+)")
_REPLY_TURN = re.compile(r"@@ REPLY ([A-Za-z0-9_-]+)")


def _identifiers(text: str) -> list[str]:
    return string.Template(text).get_identifiers()


def _substitute(text: str, values: Mapping[str, str]) -> str:
    return string.Template(text).safe_substitute(values)


def _join_sections(sections: Sequence[str]) -> str:
    """The request text: sections separated by a blank line, one final line end."""
    return _SECTION_JOIN.join(sections) + "\n" if sections else ""


def _line_count(count: str) -> str:
    return "1 line" if count == "1" else f"{count} lines"


@dataclass(frozen=True)
class _Chunk:
    """One section of a request template."""

    text: str  # the template text, trailing blank lines removed
    body: str  # the text below the heading line (all of it without a heading)
    slots: frozenset[str]  # every placeholder in the section
    body_slots: frozenset[str]  # the placeholders in the body
    last_slot: str | None  # a placeholder standing alone on the last line


def _chunks(template: str) -> list[_Chunk]:
    """Cut a request template into its sections (see `_TEMPLATE_HEADING`)."""
    lines = template.split("\n")
    groups: list[list[str]] = []
    for index, line in enumerate(lines):
        starts = _TEMPLATE_HEADING.match(line) is not None or (
            _LONE_PLACEHOLDER.fullmatch(line) is not None
            and index > 0
            and not lines[index - 1].strip()
        )
        if starts or not groups:
            groups.append([line])
        else:
            groups[-1].append(line)
    chunks: list[_Chunk] = []
    for group in groups:
        while group and not group[-1].strip():
            group.pop()
        while group and not group[0].strip():
            group.pop(0)
        if not group:
            continue
        heading = _TEMPLATE_HEADING.match(group[0]) is not None
        body = group[1:] if heading else group
        lone = _LONE_PLACEHOLDER.fullmatch(body[-1]) if body else None
        text = "\n".join(group)
        body_text = "\n".join(body)
        chunks.append(
            _Chunk(
                text=text,
                body=body_text,
                slots=frozenset(_identifiers(text)),
                body_slots=frozenset(_identifiers(body_text)),
                last_slot=None if lone is None else (lone.group("braced") or lone.group("named")),
            )
        )
    return chunks


def slot_of(item: ContextItem, bootstrap: bool) -> str:
    """The template placeholder an item belongs to."""
    section = item.meta.get("section", "")
    if section:
        return section
    if item.kind == "reminder":
        return "how_to_reply" if bootstrap else "reminder"
    if item.kind == "omitted":
        return "warnings" if bootstrap else "omitted"
    return _KIND_SLOT.get(item.kind, item.kind)


def shown_label(item: ContextItem) -> str:
    """The label as the model sees it: a secret in a file name is a placeholder there too."""
    return item.meta.get("shown_label", item.label)


def _file_header(item: ContextItem) -> str:
    """`### path (42 lines, LF)` (docs/protocol.md 2.1), or the range or outline form."""
    meta = item.meta
    label = shown_label(item)
    lines = meta.get("lines", "")
    eol = meta.get("eol", "")
    shown = meta.get("shown", "full")
    start, _, end = meta.get("range", "").partition("-")
    if (
        shown == "range"
        and start.isdigit()
        and end.isdigit()
        and lines.isdigit()
        and eol in ("LF", "CRLF")
    ):
        return f"### {label}, lines {start} to {end} of {lines} ({eol})"
    details = [_line_count(lines)] if lines.isdigit() else []
    if eol:
        details.append(eol)
    if shown == "outline":
        details.append("outline only")
    return f"### {label} ({', '.join(details)})" if details else f"### {label}"


def item_text(item: ContextItem) -> str:
    """The text an item contributes to its slot."""
    text = item.text.strip("\n")
    if item.kind in ("file", "file_range"):
        return f"{_file_header(item)}\n{text}"
    if item.kind == "git_status":
        return f"### {item.label}\n{text}"
    return text


def _line_chunks(section: str, capacity: int) -> list[str]:
    """`section` cut at line ends into runs of at most `capacity` characters.

    A single line longer than `capacity` stays whole, as a run of its own.
    """
    runs: list[str] = []
    run: list[str] = []
    size = 0
    for line in section.split("\n"):
        extra = len(line) + (1 if run else 0)
        if run and size + extra > capacity:
            runs.append("\n".join(run))
            run, size = [line], len(line)
        else:
            run.append(line)
            size += extra
    if run:
        runs.append("\n".join(run))
    return runs


def _file_head(line: str) -> tuple[str, str] | None:
    """The path and line count of a file section header, or None."""
    match = _FILE_HEAD.fullmatch(line) or _RANGE_HEAD.fullmatch(line)
    return None if match is None else (match.group("path"), match.group("lines"))


def _turn_of(sections: Sequence[str]) -> str:
    """The turn id of a rendered request, from its title or its reply instruction."""
    if sections:
        title = _TITLE_TURN.match(sections[0].split("\n", 1)[0])
        if title is not None:
            return title.group(1)
    for section in reversed(sections):
        found = _REPLY_TURN.findall(section)
        if found:
            return str(found[-1])
    raise ValueError(
        "cannot tell the turn id of the request from its sections; pass turn_id to split_parts"
    )


class TextProtocolCodec:
    """Codec for the `@@` text protocol (DESIGN.md section 5.5).

    The keyword arguments are additions to the D 5.5 constructor, each with
    the default that keeps `TextProtocolCodec(specs, estimator)` working:

    - `templates`: where the request templates come from (DESIGN.md 13);
      by default the packaged ones. The composition root passes a
      `Templates` with the project and global directories.
    - `escape_angle_brackets`: `[backends.clipboard] escape_angle_brackets`
      (DESIGN.md 8.9). The rendered request is HTML-escaped, the "How to
      reply" text carries `ESCAPING_NOTE`, and replies are unescaped before
      they are parsed.
    - `history`: the backend's `spec.history`. With "replay" the request
      also comes as chat messages: a system message, the earlier turns as
      user and assistant messages, then the current request.
    """

    name = "text"

    def __init__(
        self,
        specs: Sequence[ToolSpec],
        estimator: Estimator,
        *,
        templates: Templates | None = None,
        escape_angle_brackets: bool = False,
        history: Literal["none", "replay"] = "none",
    ) -> None:
        if history not in ("none", "replay"):
            raise ValueError(f"history must be 'none' or 'replay', not {history!r}")
        self.specs = tuple(specs)
        self.estimator = estimator
        self.templates = templates if templates is not None else Templates(None, None, "")
        self.escape_angle_brackets = escape_angle_brackets
        self.history: Literal["none", "replay"] = history
        verbs: dict[str, ToolSpec] = {}
        for spec in self.specs:
            if spec.verb not in _KEYWORDS:
                verbs.setdefault(spec.verb, spec)
        self._verbs = verbs

    def normalise(self, text: str) -> str:
        """docs/protocol.md section 1.6: BOM, line ends, zero-width and NBSP; nothing else."""
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        return text.translate(_NORMALISE)

    # Requests

    def render(self, request: TurnRequest) -> RenderedRequest:
        """The request as text (docs/protocol.md 2.1 and 2.2), and as messages for replay.

        `sections` are the rendered sections in order; `text` joins them with
        a blank line and ends with one line end. `size` is the estimator's
        measure of the text, or of every message content with replay.
        """
        sections = self._sections(request)
        text = _join_sections(sections)
        messages = self._messages(request, text) if self.history == "replay" else None
        if messages is None:
            size = self.estimator.measure(text)
        else:
            size = sum(
                content_size(self.estimator.measure, message["content"]) for message in messages
            )
        return RenderedRequest(
            text=text, sections=tuple(sections), messages=messages, tools=None, size=size
        )

    def measure(self, request: TurnRequest) -> int:
        """The estimator's measure of the rendered request (`render(request).size`)."""
        return self.render(request).size

    def split_parts(
        self, sections: Sequence[str], max_chars: int, *, turn_id: str | None = None
    ) -> list[str]:
        """Cut a rendered request into parts of at most `max_chars` characters.

        docs/protocol.md 2.3 and ADR 0023. A request that fits is returned
        as one part, unchanged (the text `render` made). Otherwise each part
        starts with the header from `parts.md` (the last one with the final
        header, which tells the model to reply) and a blank line. Sections
        are kept whole when they fit in a part; a longer section is cut at
        line ends only, and a single line longer than a part stays whole in
        a part of its own, which is then over the limit. A file section that
        does not fit in a part is replaced by its outline and the hint to
        READ it in ranges, cut to fit.

        `turn_id` defaults to the id in the request's title line (`# ulak
        t7`), else the last `@@ REPLY <id>` in the sections; ValueError when
        neither is there, or when `max_chars` leaves no room after the
        header.
        """
        sections = [section for section in sections if section.strip()]
        text = _join_sections(sections)
        if len(text) <= max_chars:
            return [text]
        turn = turn_id if turn_id is not None else _turn_of(sections)
        waiting, final = self._part_headers()
        digits = 1
        while True:
            widest = 10**digits - 1
            room = max(
                len(self._header(waiting, turn, widest, widest)),
                len(self._header(final, turn, widest, widest)),
            )
            capacity = max_chars - room - 3  # the blank line after the header, the final "\n"
            if capacity < 1:
                raise ValueError(
                    f"a part of {max_chars} characters has no room for content after its header"
                )
            bodies = self._pack(sections, capacity)
            if len(str(len(bodies))) <= digits:
                break
            digits = len(str(len(bodies)))
        count = len(bodies)
        if count == 1:
            return [bodies[0] + "\n"]
        return [
            f"{self._header(final if index == count else waiting, turn, index, count)}\n\n{body}\n"
            for index, body in enumerate(bodies, 1)
        ]

    def _sections(self, request: TurnRequest) -> list[str]:
        escape = self.escape_angle_brackets

        def out(text: str) -> str:
            return escape_html(text) if escape else text

        template, _origin = self.templates.resolve(
            "bootstrap.md" if request.bootstrap else "turn.md"
        )
        chunks = _chunks(template)
        used = frozenset().union(*(chunk.slots for chunk in chunks))
        pieces: dict[str, list[str]] = {}
        unplaced: list[str] = []
        for item in request.items:
            text = item_text(item)
            if not text.strip():
                continue
            slot = slot_of(item, request.bootstrap)
            if slot in used and slot not in _REQUEST_SLOTS:
                pieces.setdefault(slot, []).append(out(text))
            else:
                # Nothing is left out because a template has no slot for it.
                unplaced.append(out(f"## {shown_label(item)}\n{text}"))
        values = dict.fromkeys(_ITEM_SLOT_NAMES, "")
        values.update(
            turn_id=out(request.turn_id), session_id=out(request.session_id), mode=out(request.mode)
        )
        for slot, texts in pieces.items():
            values[slot] = ("\n" if slot in _LINE_SLOTS else _SECTION_JOIN).join(texts)
        if escape:
            # After the escaping, so the note's entity names stay as written.
            if _NOTE_SLOT in used:
                note = values.get(_NOTE_SLOT, "")
                values[_NOTE_SLOT] = f"{note}\n{ESCAPING_NOTE}" if note else ESCAPING_NOTE
            else:
                unplaced.append(f"## How to reply\n{ESCAPING_NOTE}")
        sections: list[str] = []
        for index, chunk in enumerate(chunks):
            if index == len(chunks) - 1:
                # Before the last section, which holds the reply instruction.
                sections.extend(unplaced)
                unplaced = []
            sections.extend(self._render_chunk(chunk, values, pieces, out))
        sections.extend(unplaced)
        return [section for section in sections if section.strip()]

    @staticmethod
    def _render_chunk(
        chunk: _Chunk,
        values: Mapping[str, str],
        pieces: Mapping[str, list[str]],
        out: Callable[[str], str],
    ) -> list[str]:
        """One template section; empty when its body is blank once filled in."""
        if chunk.body_slots and not _substitute(out(chunk.body), values).strip():
            return []
        template = out(chunk.text)
        slot = chunk.last_slot
        items = pieces.get(slot, []) if slot is not None and slot in _ITEM_SLOTS else []
        if len(items) > 1 and slot is not None:
            first = _substitute(template, {**values, slot: items[0]}).rstrip()
            return [first, *(text.rstrip() for text in items[1:])]
        return [_substitute(template, values).rstrip()]

    def _messages(self, request: TurnRequest, text: str) -> list[dict[str, Any]]:
        """System, then each earlier turn as user and assistant, then the request.

        The system message is the mode text (`mode_<mode>.md`): it is the
        same on every call, and the bootstrap request, the first user
        message, carries the full instructions. A history entry without a
        reply is left out, so the roles keep alternating.
        """
        system = self.templates.render(f"mode_{request.mode}.md").strip()
        if self.escape_angle_brackets:
            system = escape_html(system)
        messages: list[dict[str, Any]] = [{"role": "system", "content": system}]
        for entry in request.history:
            if entry.reply is None:
                continue
            # The images of a turn go with its user message again on every
            # replay, so the model keeps seeing them (ADR 0034).
            user = image_content(entry.request_text, entry.images)
            messages.append({"role": "user", "content": user})
            messages.append({"role": "assistant", "content": entry.reply.raw})
        messages.append({"role": "user", "content": image_content(text, request.images)})
        return messages

    # Parts

    def _part_headers(self) -> tuple[str, str]:
        """The two blocks of `parts.md`: the header of a part, and of the last part."""
        text, origin = self.templates.resolve("parts.md")
        blocks: list[list[str]] = []
        for line in text.split("\n"):
            if line.startswith("# "):
                blocks.append([line])
            elif blocks:
                blocks[-1].append(line)
        headers = [block for block in ("\n".join(lines).strip() for lines in blocks) if block]
        if len(headers) < 2:
            raise ConfigError(
                f"template parts.md ({origin}) needs two blocks that start with a '# ' line: "
                "the header of a part that is not the last, then the header of the last part"
            )
        return headers[0], headers[1]

    def _header(self, block: str, turn: str, index: int, count: int) -> str:
        header = _substitute(block, {"turn_id": turn, "index": str(index), "count": str(count)})
        return escape_html(header) if self.escape_angle_brackets else header

    def _pack(self, sections: Sequence[str], capacity: int) -> list[str]:
        """Part bodies of at most `capacity` characters (except a line longer than that)."""
        bodies: list[str] = []
        current: list[str] = []
        size = 0

        def place(piece: str, joiner: str) -> None:
            nonlocal size
            if current and size + len(joiner) + len(piece) <= capacity:
                current.append(joiner + piece)
                size += len(joiner) + len(piece)
                return
            if current:
                bodies.append("".join(current))
            current[:] = [piece]
            size = len(piece)

        for section in sections:
            if len(section) > capacity:
                section = self._outline_section(section, capacity) or section
            if len(section) <= capacity:
                place(section, _SECTION_JOIN)
                continue
            for number, run in enumerate(_line_chunks(section, capacity)):
                place(run, _SECTION_JOIN if number == 0 else "\n")
        if current:
            bodies.append("".join(current))
        return bodies

    def _outline_section(self, section: str, capacity: int) -> str | None:
        """A file section cut to its outline and a READ hint; None for other sections.

        The section is a file header (`_file_header`), possibly after the
        slot's heading, then the content in a backtick fence. For a full or
        range file the outline is made from the content (unescaped first
        when the request is HTML-escaped) under a hint to READ the file in
        ranges. An outline-only file (the builder's form) keeps its hint
        and its entries. Either way the entries are cut to fit `capacity`,
        with a line saying how many were left out, so that the section
        stays in one part (ADR 0023).
        """
        lines = section.split("\n")
        start = 0
        if _file_head(lines[0]) is None and _OUTLINE_HEAD.fullmatch(lines[0]) is None:
            if len(lines) < 2:
                return None
            start = 1
        if _OUTLINE_HEAD.fullmatch(lines[start]) is not None:
            return self._cut_outline_only(lines, start, capacity)
        head = _file_head(lines[start])
        if head is None or len(lines) - start < 3:
            return None
        opening = _OPEN_FENCE.fullmatch(lines[start + 1])
        if opening is None or lines[-1] != opening.group(1):
            return None
        escape = self.escape_angle_brackets

        def plain(text: str) -> str:
            return unescape_html(text) if escape else text

        def out(text: str) -> str:
            return escape_html(text) if escape else text

        content = [plain(line) for line in lines[start + 2 : -1]]
        path, total = plain(head[0]), head[1] or str(len(content))
        hint = (
            f"This file is too large for one part of this message ({_line_count(total)}), "
            "so only its outline is shown. Ask for the lines you need with "
            f"`READ {path} <start>-<end>`."
        )
        fixed = "\n".join(out(line) for line in [*map(plain, lines[: start + 1]), hint])
        # File lines carry the `@@` escape; no definition starts with `@@`,
        # and the entries get the escape again for the same reason.
        entries = [out(escape_at_line(entry)) for entry in outline(path, content)]
        if not entries:
            entries = [out("(no outline for this file type)")]
        fence = fence_for("\n".join(entries))
        return self._fit_entries(fixed, f"{fence}text", fence, entries, 0, capacity)

    def _cut_outline_only(self, lines: Sequence[str], start: int, capacity: int) -> str | None:
        """An outline-only file section with its entries cut to fit `capacity`.

        The lines from the header to the opening fence (the builder's hint)
        are kept as rendered; a `(... and N more)` entry the builder wrote
        is counted into the new one.
        """
        for index in range(start + 1, len(lines) - 1):
            opening = _OPEN_FENCE.fullmatch(lines[index])
            if opening is not None and opening.group(1) == lines[-1]:
                break
        else:
            return None
        entries = list(lines[index + 1 : -1])
        dropped = 0
        if entries:
            more = _MORE_ENTRIES.fullmatch(entries[-1])
            if more is not None:
                entries.pop()
                dropped = int(more.group("count"))
        fixed = "\n".join(lines[:index])
        return self._fit_entries(fixed, lines[index], lines[-1], entries, dropped, capacity)

    def _fit_entries(
        self,
        fixed: str,
        opening: str,
        closing: str,
        entries: Sequence[str],
        dropped: int,
        capacity: int,
    ) -> str:
        """`fixed`, then as many `entries` as fit `capacity` in a fence.

        `dropped` entries were left out before; the entries cut here are
        added to them, and a last `(... and N more)` line gives the total.
        When even no entry fits, the result is longer than `capacity`.
        """
        escape = self.escape_angle_brackets

        def out(text: str) -> str:
            return escape_html(text) if escape else text

        base = len(fixed) + len(opening) + len(closing) + 3
        sums = [0]
        for entry in entries:
            sums.append(sums[-1] + len(entry))
        keep = 0
        for keep in range(len(entries), -1, -1):
            left = len(entries) - keep + dropped
            more = len(out(f"(... and {left} more)")) if left else 0
            body = sums[keep] + more + max(keep + (1 if left else 0) - 1, 0)
            if base + body <= capacity:
                break
        shown = list(entries[:keep])
        left = len(entries) - keep + dropped
        if left:
            shown.append(out(f"(... and {left} more)"))
        return f"{fixed}\n{opening}\n" + "\n".join(shown) + f"\n{closing}"

    # Replies

    def parse(self, raw: RawReply, request: TurnRequest | None) -> ModelReply:
        """The reply text to actions and problems (docs/protocol.md 1.7).

        The text protocol needs no call-id map; `request`, when given, only
        narrows the verbs an `unknown_verb` problem names to those of its
        mode. Relay backends pass None in a fresh process. With the
        `escape_angle_brackets` option the text is HTML-unescaped before the
        normalisation (DESIGN.md 8.9).
        """
        text = raw.text if raw.text is not None else ""
        if self.escape_angle_brackets:
            text = unescape_html(text)
        text = self.normalise(text)
        allowed: tuple[str, ...] = ()
        if request is not None:
            allowed = tuple(
                dict.fromkeys(spec.verb for spec in request.tools if spec.verb in self._verbs)
            )
        parser = _Parser(self._verbs, allowed)
        parser.run(text)
        problems = list(parser.problems)
        if raw.finish_reason == "length" and not any(p.kind == "truncated" for p in problems):
            problems.append(
                ParseProblem(
                    kind="truncated",
                    message=(
                        "truncated, the backend stopped the reply at its length limit; "
                        "resend what was cut off, in smaller blocks"
                    ),
                )
            )
        if parser.reply_to is None:
            step = "start the reply with `@@ REPLY` and the turn id from the request title"
            if parser.reply_line is None:
                message = f"missing_reply_id, the reply has no `@@ REPLY <turn-id>` line; {step}"
            else:
                message = (
                    f"line {parser.reply_line}: missing_reply_id, "
                    f"the `@@ REPLY` line has no turn id; {step}"
                )
            problems.append(
                ParseProblem(kind="missing_reply_id", message=message, line=parser.reply_line)
            )
        seen = parser.seen_verbs
        return ModelReply(
            raw=text,
            prose="\n".join(parser.prose).strip("\n"),
            actions=tuple(parser.actions),
            problems=tuple(problems),
            reply_to=parser.reply_to,
            has_sentinels=bool(seen),
            waiting=_WAITING in seen and seen <= {_REPLY, _WAITING},
            usage=raw.usage,
            finish_reason=raw.finish_reason,
        )

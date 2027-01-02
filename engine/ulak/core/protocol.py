"""The `@@` commands: from the text of a reply to actions and problems.

`Protocol.parse` goes over the lines of a reply once. The verbs come from the
tools; only the protocol's own words (REPLY, WAITING, SEARCH, REPLACE, END)
are handled here. Parsing never touches the file system, and a damaged block
is refused as a whole: a broken reply must never cause a wrong edit.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Sequence
from dataclasses import dataclass, field

from ulak.core.edit.matcher import ESCAPE_LEAD
from ulak.core.memory.guard import unescape, was_escaped
from ulak.core.memory.messages import BELOW, SPACE
from ulak.core.types import (
    Action,
    Hunk,
    ModelReply,
    ParseProblem,
    ProblemKind,
    ToolArgError,
    ToolSpec,
)

# Group 1 is the verb, group 2 the argument.
SENTINEL = re.compile(r"^[ \t]*@@[ \t]+([A-Z]+)(?:[ \t]+(.*?))?[ \t]*$")
# Group 1 is the run of fence markers.
FENCE = re.compile(r"^[ \t]*(`{3,}|~{3,})[^`]*$")

# The protocol's own words. ToolRegistry refuses them as verbs; the codec
# handles them before it looks at the specs.
_REPLY = "REPLY"
_WAITING = "WAITING"
_SEARCH = "SEARCH"
_REPLACE = "REPLACE"
_END = "END"
# Two verbs of the tools whose text a chat may have escaped.
MEM = "MEM"
_NOTE = "NOTE"
# `@@ MEM_ADD`, which is no sentinel.
_JOINED_MEM = re.compile(r"^[ \t]*@@[ \t]*MEM[._-]")
# Normalisation of a reply (the byte order mark is
# U+FEFF and goes with the zero-width characters).
_NORMALISE = str.maketrans(
    {"\u200b": None, "\u200c": None, "\u200d": None, "\ufeff": None, "\u00a0": " "}
)

# Leading characters of a line that the normalisation turns into a blank or
# removes. The escape helpers treat them as leading blanks, so that a file
# line like NBSP + "@@ END" is escaped too and never becomes a sentinel
# line after normalisation. The class is the core's (the text builder
# escapes file content with `escape_at_line`), so that the unescape here is
# the exact inverse of the escape there.
_UNESCAPE = re.compile(f"^{ESCAPE_LEAD}@(?=@@)")

_ASCII_DIGITS = re.compile(r"[0-9]+")

# Characters that must not reach the terminal verbatim in a problem message.
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")

# The next steps that end the problem messages. The same
# line goes to the user and, in the next request, to the model, so it is
# written as an instruction the model can follow.
_RESEND = "resend the whole block"
_RESEND_FENCED = "resend the whole block inside one four-backtick fence"


def unescape_body_line(line: str) -> str:
    """The inverse of `escape_content_line`: `@@@ END` in a body means `@@ END`."""
    match = _UNESCAPE.match(line)
    if match is None:
        return line
    return line[: match.end() - 1] + line[match.end() :]


def normalise_reply_id(argument: str) -> str | None:
    """The turn id echoed in `@@ REPLY <turn-id>`, as `t<N>`.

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


def _only_needs_text(memory: bool, text: str) -> bool:
    """A MEM command other than REWRITE that lacks its text says so itself."""
    return memory and text.split()[0].upper() != "REWRITE"


def _blank(line: str) -> bool:
    """A blank line is empty or whitespace-only."""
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
        step machine uses it to skip the other blocks for the same file.
        This is a probe: a plugin parser that fails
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
    """The block that ended last.

    A body block ends at `@@ END` or at the sentinel line that refuses it
    as `missing_end`; either one replaces the tail. Single-line verbs,
    REPLY, WAITING, unknown verbs and stray section lines have no body and
    do not replace it, so a stray `@@ END` after them still finds the
    block that ended early.
    """

    block: _Block
    action: Action | None  # the action it produced, None when it was refused
    prose: bool = False  # a non-blank line has been seen since


@dataclass
class _OpenLine:
    """An `open_line` command (RUN, NOTE, REPORT) and the lines below it so far.

    Models close every command with `@@ END`, or write the text of a note
    below the command. Both are taken as they are meant.
    """

    block: _Block
    number: int
    lines: list[str] = field(default_factory=list)


class _Parser:
    """One pass over the lines of a normalised reply."""

    def __init__(self, verbs: dict[str, ToolSpec]) -> None:
        self.verbs = verbs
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
        self.open_line: _OpenLine | None = None
        # The last command was an `open_line` one and nothing came after it:
        # an `@@ END` below the fence belongs to it.
        self.end_allowed = False
        # The fence around the block, None when it was lost or not copied.
        self.around: str | None = None
        # The reply starts with a command: only the block was copied.
        self.block_only = False
        # The chat turned every `<` of the reply into `&lt;`.
        self.escaped = False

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
        already: they say what happened to the reply.
        `step` is the next step that ends the message.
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
        first = next((line for line in lines if not _blank(line)), "")
        self.block_only = SENTINEL.match(first) is not None
        self.escaped = was_escaped(text)
        for number, line in enumerate(lines, 1):
            self._line(number, line)
        self._close_line()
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
            # Remembered for the next opening sentinel.
            # Body lines count too: after a missing END the next block opens
            # right after a line of the refused body.
            marker = FENCE.match(line)
            self.fence = marker.group(1) if marker is not None else None
        if self.open_line is not None and self._below(line, match):
            return
        if self.block is not None and self._in_block(number, line, match):
            return
        self._outside(number, line, match)

    def _below(self, line: str, match: re.Match[str] | None) -> bool:
        """Handle a line below an `open_line` command; False when it is not a part of it."""
        opened = self.open_line
        assert opened is not None
        if match is not None:
            # Text between an earlier block's END and this command says that the block was
            # closed early by a line of its own body: this END is that block's.
            early = self.tail is not None and self.tail.prose
            ended = match.group(1) == _END and not early
            self._close_line(ended=ended)
            return ended
        fence = FENCE.match(line)
        if fence is not None and not self._inside(opened, fence.group(1)):
            self._close_line()
            self.end_allowed = True
            return False
        opened.lines.append(line)
        return True

    def _inside(self, opened: _OpenLine, marker: str) -> bool:
        """Whether a fence line belongs to a command, as in a here-document of Markdown."""
        closes = marker[0] == self.around[0] and len(marker) >= len(self.around) if (
            self.around is not None
        ) else len(marker) > 3
        goes_on = opened.block.spec.goes_on
        if closes or goes_on is None:
            return False
        return goes_on("\n".join([opened.block.argument, *opened.lines]))

    def _needed(self, opened: _OpenLine) -> int | None:
        """How many lines below a command without `@@ END` belong to it; None: it was refused."""
        body, block = opened.lines, opened.block
        goes_on = block.spec.goes_on
        count = 0
        if goes_on is None:
            if not block.argument:
                while count < len(body) and not _blank(body[count]):
                    count += 1
            return count
        text = block.argument
        while count < len(body) and (not text.strip() or goes_on(text)):
            text += "\n" + unescape_body_line(body[count])
            count += 1
        memory = block.spec.verb == MEM
        written = memory or any(not _blank(line) for line in body[:count])
        if written and text.strip() and goes_on(text) and not _only_needs_text(memory, text):
            what = "a quote, bracket or here-document of the command is not closed"
            if memory:
                what = "the command has no `@@ END`"
            self._refuse(
                block,
                "truncated",
                f"{what}; it was not run",
                opened.number,
                "resend the whole command and end it with `@@ END`",
            )
            return None
        if (
            (self.around is not None or self.block_only or memory)
            and count < len(body)
            and not _blank(body[count])
        ):
            if memory:
                self._refuse(block, "malformed", BELOW, opened.number, _RESEND)
                return None
            self._refuse(
                block,
                "malformed",
                "there is more text below the command; it was not run",
                opened.number,
                "end a command of several lines with `@@ END`, or write one `@@ RUN` for each",
            )
            return None
        return count

    def _close_line(self, *, ended: bool = False) -> None:
        """Build the open `open_line` command.

        With `@@ END` all lines above it belong to the command. Without it,
        those it needs (`goes_on`), or the first paragraph when the command's
        own line says nothing; the rest is ordinary talk.
        """
        opened, self.open_line = self.open_line, None
        if opened is None:
            return
        body = opened.lines
        if not ended:
            count = self._needed(opened)
            if count is None:
                return
            body, rest = body[:count], body[count:]
            self.prose.extend(rest)
            if self.tail is not None and any(not _blank(line) for line in rest):
                self.tail.prose = True
        text = "".join(unescape_body_line(line) + "\n" for line in body)
        self._build(opened.block, text, (), opened.number)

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
        argument = block.argument
        decode = self.escaped and block.spec.verb in (MEM, _NOTE)
        if decode:
            argument, body = unescape(argument), unescape(body)
        try:
            action = block.spec.parse_args(argument, body, hunks)
            if decode:
                action = dataclasses.replace(action, unescaped=True)  # type: ignore[call-arg]
        except ToolArgError as exc:
            self._refuse(block, "malformed", str(exc), number, "correct the block and resend it")
            return None
        action = dataclasses.replace(action, block_index=block.index)
        self.actions.append(action)
        return action

    def _outside(self, number: int, line: str, match: re.Match[str] | None) -> None:
        if match is None:
            if _JOINED_MEM.match(line) and MEM in self.verbs:
                # Would be ordinary talk, and the model would take it as done.
                self.blocks += 1
                self.problems.append(
                    ParseProblem(
                        kind="malformed",
                        message=f"block {self.blocks} (MEM): malformed, {SPACE}",
                        line=number,
                        block_index=self.blocks,
                    )
                )
            self.prose.append(line)
            if not _blank(line) and FENCE.match(line) is None:
                self.end_allowed = False
            if self.tail is not None and not _blank(line):
                self.tail.prose = True
            return
        verb, argument = match.group(1), match.group(2) or ""
        fence, self.fence = self.fence, None
        allowed, self.end_allowed = self.end_allowed, False
        if verb == _END:
            if not allowed:
                self._stray_end(number)
        elif verb == _REPLY:
            if self.reply_line is None:
                self.reply_line = number
                self.around = fence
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
                    f"the commands are {', '.join(v for v, s in self.verbs.items() if s.listed)}",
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
        if spec.kind == "open_line":
            self.open_line = _OpenLine(_Block(self.blocks, spec, argument, None, "body"), number)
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


class Protocol:
    """Reads the `@@` commands out of a reply."""

    def __init__(self, specs: Sequence[ToolSpec]) -> None:
        self._verbs = {spec.verb: spec for spec in specs}

    def parse(self, text: str) -> ModelReply:
        """The reply's actions and problems."""
        text = normalise(text)
        parser = _Parser(self._verbs)
        parser.run(text)
        problems = list(parser.problems)
        if parser.reply_to is None:
            step = "start the block with `@@ REPLY` and the number in my latest message's title"
            if parser.reply_line is None:
                message = f"missing_reply_id, the reply has no `@@ REPLY` line; {step}"
            else:
                message = (
                    f"line {parser.reply_line}: missing_reply_id, "
                    f"the `@@ REPLY` line has no number; {step}"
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
            unfenced=parser.around is None and not parser.block_only,
        )


def normalise(text: str) -> str:
    """LF line ends, no zero-width characters, ordinary spaces; nothing else changes."""
    return text.replace("\r\n", "\n").replace("\r", "\n").translate(_NORMALISE)

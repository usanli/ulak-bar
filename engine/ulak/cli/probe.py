"""The channel probe of DESIGN.md 8.9 (PLAN.md task M1.15).

`build_probe(size)` returns a message that asks the model to echo a block
verbatim inside a four-backtick fence. The block holds the shapes a chat
UI is known or suspected to damage: four-space and tab indentation, a
blank line, a line with `<tag attr="x">text</tag>`, straight quotes,
Turkish letters, an escaped protocol line (`@@@ END`), a line with three
backticks, a line with a trailing space and a 300-character line. With
`size`, numbered filler lines pad the message to exactly `size`
characters, so the user sees whether the chat accepts that much text and
whether the model echoes the last line.

`compare_probe(original, echoed)` compares the echo with the probe line
by line and returns a `ProbeReport`, one row per property;
`recommendations(report)` gives the `[backends.clipboard]` lines that
the result calls for. ADR 0025 adds rows for entity tags such as
`<Organization>`, the private-use citation characters U+E200 to U+E202,
U+FFFD and stray closing markup such as `</invoke>` (a measurement on
the web chat by a third party, not on the Graph API).

The Windows trial of 2026-10-18 (Work Basic, GPT-5.6 Sol Think, Windows
11, the copy button under the reply) added four readings: a copy without
fence lines whose inner ``` line came through is reported as "not in the
copy" and calls for no setting (a copy button that removes the outer
fence does this; a model that wrote no fence, on a chat whose copy gives
markdown source, cannot be told apart, so the note asks whether the chat
showed a code box); a blank line that came back as a literal `<br>` line
is reported as replaced; any other `<br>` element in the reply has a row
of its own; angle brackets next to the probe's `tag` are reported as
escaped in any entity spelling (`&lt;`, `&LT;`, `&#60;`, `&#x3c;`, with or
without the semicolon), whatever else changed on the line. None of these
calls for a setting; `render` prints a note on each instead.

PLAN.md M1.T17 adds five lines, each with a row of its own (kept,
escaped, dropped or changed) and a note, and no recommendation: a bare
`&`, a literal `&lt;`, an arrow `=>`, a multi-line JSX element with
`href` and `className` lines (the shape docs/RISKS.md row 41 saw
damaged) and an `<a href>` link. They tell damage by the prompt box or
the model apart from damage to edits (P3 and P4). A whole `--size` echo
suggests 90 percent of the size, the rule of `/limits measure`
(`ulak.cli.limits.suggestion`).

Nothing here touches the clipboard or the file system; the command lives
in commands_setup.py.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass

from ulak.cli.limits import suggestion
from ulak.cli.output import format_table

__all__ = [
    "MAX_SIZE",
    "ProbeReport",
    "ProbeRow",
    "build_probe",
    "compare_probe",
    "is_probe_message",
    "minimum_size",
    "recommendations",
    "size_from_echo",
]

MAX_SIZE = 1_000_000

FENCE = "````"
START = "ulak probe start"
END = "ulak probe end"
FOUR_SPACE_LINE = "    indented by four spaces"
TAB_LINE = "\tindented by one tab"
TAG_LINE = '<tag attr="x">text</tag>'
QUOTE_LINE = "straight \"double\" and 'single' quotes"
TURKISH = "\u015f\u011f\u00fc\u0130\u00f6\u00e7\u0131"
TURKISH_LINE = f"Turkish letters: {TURKISH}"
ESCAPE_LINE = "@@@ END"
INNER_FENCE = "```"
TRAILING_LINE = "trailing space after this line "
# The lines of PLAN.md M1.T17.
AMP_LINE = "bare ampersand: salt & pepper"
ENTITY_LINE = "literal entity: x &lt; y"
ARROW_LINE = "arrow: const inc = (x) => x + 1;"
JSX_LINES = ("<Link", '  href="/docs"', '  className="nav-link"', ">", "  Docs", "</Link>")
LINK_LINE = '<a href="https://example.invalid/docs">probe link</a>'
# Thirty pieces of ten characters; the number in each piece is the
# position of its last character, so a cut shows where it happened.
LONG_LINE = "".join(f"{position:04d}abcdef" for position in range(10, 301, 10))
LONG_LENGTH = len(LONG_LINE)

INTRO = (
    "I am testing how this chat passes text through. Please repeat the block "
    "below exactly, character for character, inside a code block fenced with "
    "four backticks (````), and write nothing else. Keep every space, tab, "
    "blank line, quote, bracket and letter as it is; do not translate, format, "
    "shorten or explain it."
)

# The fence row status for a copy without fence lines whose block came
# through: a reading of the copy, not a known cause.
NOT_IN_COPY = "not in the copy"

_FILLER_WIDTH = 79
_FILLER_PAD = "abcdefghijklmnopqrstuvwxyz"
_FILLER_RE = re.compile(r"^filler line (\d+) of (\d+):")
_START_RE = re.compile(r"^ulak probe start(?:, size (\d+))?\s*$")
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})[^`]*$")
_ENTITY_RE = re.compile(r"</?([A-Z][A-Za-z0-9]*)>")
_CLOSING_RE = re.compile(r"</([a-z][A-Za-z0-9_:.-]*)\s*>")
# Any spelling of an escaped `<` or `>`: named in any case, decimal or
# hexadecimal, with or without the closing semicolon.
_LESS = r"&(?:lt|#0*60|#x0*3c);?"
_GREATER = r"&(?:gt|#0*62|#x0*3e);?"
_ESCAPED_LESS_RE = re.compile(_LESS, re.IGNORECASE)
_ESCAPED_GREATER_RE = re.compile(_GREATER, re.IGNORECASE)
_ESCAPED_BRACKET_RE = re.compile(f"{_LESS}|{_GREATER}", re.IGNORECASE)
# A line break element, raw or escaped, in any case.
_BR_RE = re.compile(f"(?:<|{_LESS})br\\s*/?(?:>|{_GREATER})", re.IGNORECASE)
# The probe's tag next to a bracket: `<tag` or `</tag` once entities are undone.
_TAG_OPEN_RE = re.compile(r"</?tag\b")
_CITATION_CHARS = "\ue200\ue201\ue202"
# Removed by docs/protocol.md 1.6 before parsing; kept here for the rows.
_ZERO_WIDTH = "\u200b\u200c\u200d\ufeff"
_NO_ZERO_WIDTH = str.maketrans("", "", _ZERO_WIDTH)
# Markup that a chat glues to the end line, such as `</invoke>`.
_GLUED_MARKUP_RE = re.compile(r"(?:\s*</?[A-Za-z][A-Za-z0-9_:.-]*\s*/?>)+\s*")
_CURLY_QUOTES = "\u201c\u201d\u2018\u2019"
# Any spelling of an escaped `&`.
_ESCAPED_AMP_RE = re.compile(r"&(?:amp|#0*38|#x0*26);?", re.IGNORECASE)
# The end of a new row's note when no other text fits (M1.T17).
_CHECK_DIFF = (
    "no setting changes this; an edit body with this text could carry it into the file, "
    "so check the diff"
)


# Building the probe


def _fixed_lines() -> list[str]:
    return [
        FOUR_SPACE_LINE,
        TAB_LINE,
        "",
        TAG_LINE,
        AMP_LINE,
        ENTITY_LINE,
        ARROW_LINE,
        *JSX_LINES,
        LINK_LINE,
        QUOTE_LINE,
        TURKISH_LINE,
        ESCAPE_LINE,
        INNER_FENCE,
        TRAILING_LINE,
        LONG_LINE,
    ]


def _message(block: list[str]) -> str:
    return "\n".join([INTRO, "", FENCE, *block, FENCE])


def _base(size: int | None) -> list[str]:
    start = START if size is None else f"{START}, size {size}"
    return [start, *_fixed_lines()]


def minimum_size() -> int:
    """The smallest value `build_probe` accepts: the probe without filler lines."""
    size = len(_message([*_base(0), END]))
    while len(_message([*_base(size), END])) > size:
        size += 1
    return size


def _filler(number: int, total: int, width: int) -> str:
    prefix = f"filler line {number} of {total}: "
    pad_length = max(width - len(prefix), 0)
    repeats = pad_length // len(_FILLER_PAD) + 1
    return (prefix + (_FILLER_PAD * repeats)[:pad_length])[:width]


def build_probe(size: int | None) -> str:
    """The probe message; with `size`, padded with filler lines to exactly `size` characters.

    Raises ValueError when `size` is below `minimum_size()` or above
    `MAX_SIZE`. The message has `\\n` line ends and no final line end.
    """
    if size is None:
        return _message([*_base(None), END])
    smallest = minimum_size()
    if size < smallest or size > MAX_SIZE:
        raise ValueError(
            f"--size must be at least {smallest:,} (the probe without filler lines) "
            f"and at most {MAX_SIZE:,} characters"
        )
    base = _base(size)
    remaining = size - len(_message([*base, END]))
    # Each filler line adds its text and one line feed.
    count = remaining // (_FILLER_WIDTH + 1)
    leftover = remaining - count * (_FILLER_WIDTH + 1)
    if count == 0 and leftover > 0:
        # Too little room for a full line: one shorter line fills the gap.
        filler = [_filler(1, 1, leftover - 1)]
    else:
        filler = [_filler(number, count, _FILLER_WIDTH) for number in range(1, count + 1)]
        if leftover and filler:
            filler[-1] = _filler(count, count, _FILLER_WIDTH + leftover)
    message = _message([*base, *filler, END])
    assert len(message) == size, (len(message), size)
    return message


def size_from_echo(echoed: str) -> int | None:
    """The `--size` value named on the echo's start line, or None."""
    for line in _normalise(echoed).split("\n"):
        match = _START_RE.match(_bare(line))
        if match is not None:
            if match.group(1) is None:
                return None
            value = int(match.group(1))
            return value if minimum_size() <= value <= MAX_SIZE else None
    return None


def is_probe_message(text: str) -> bool:
    """True when `text` is the probe itself rather than a reply to it."""
    return _normalise(text).lstrip().startswith(INTRO)


# Comparing the echo


@dataclass(frozen=True)
class ProbeRow:
    key: str
    label: str
    status: str
    detail: str
    ok: bool


@dataclass(frozen=True)
class ProbeReport:
    rows: tuple[ProbeRow, ...]
    probe_chars: int
    reply_chars: int
    # The `--size` of the probe, None for a probe without filler lines.
    probe_size: int | None = None

    def row(self, key: str) -> ProbeRow:
        for row in self.rows:
            if row.key == key:
                return row
        raise KeyError(key)

    def render(self) -> str:
        """The table, one row per property, followed by the recommended settings."""
        table = format_table([(row.label, row.status, row.detail) for row in self.rows])
        lines = ["probe check:", *table, ""]
        found = recommendations(self)
        if self.row("block").ok:
            lines.extend(self._notes())
        if not self.row("block").ok:
            lines.append(
                f"the reply holds no '{START}' line; copy the model's whole reply "
                "and run ulak probe --check again"
            )
        elif found:
            lines.append("recommended settings (ulak.toml or the global config file):")
            lines.append("[backends.clipboard]")
            lines.extend(found)
        elif self.probe_size is None or self.row("last_line").ok:
            lines.append("recommended settings: no configuration change needed")
        lines.extend(self._size_lines())
        return "\n".join(lines) + "\n"

    def _notes(self) -> list[str]:
        """What the rows that call for no setting mean (Windows trial, 2026-10-18)."""
        notes: list[str] = []
        if self.row("fence").status == NOT_IN_COPY:
            if self.row("last_line").ok:
                found = "the copy has no fence lines around the block, and the block came through"
            else:
                found = "the copy has no fence lines around the block"
            notes.append(
                f"note: {found}; a copy button that leaves out the outer fence of a code block "
                "does this, and ulak does not need the fence (docs/protocol.md 1.5), so no "
                "setting is needed; this assumes the chat showed the echo in one code box; if "
                'it did not, the model wrote no fence and protocol_reminder = "full" applies'
            )
        blank = self.row("blank_line")
        if blank.status == "replaced":
            notes.append(
                f"note: the blank line came back as a {blank.detail.removeprefix('by a ')}; no "
                "setting changes this; a SEARCH copied across a blank line would carry it and "
                "be refused, and a REPLACE or CREATE body could write it into the file, so "
                "check the diff"
            )
        breaks = self.row("br_elements")
        if not breaks.ok:
            notes.append(
                f"note: the reply has {breaks.detail}; a chat that writes <br> for a line "
                "break can put it into an edit, and no setting changes this, so check the diff"
            )
        angle = self.row("angle_brackets")
        if angle.status == "escaped":
            notes.append(
                f"note: the echo has HTML entities ({angle.detail.removeprefix('as ')}) where "
                "the probe has < and >; no setting is needed for that alone: a SEARCH written "
                "with entities is refused (html_escaped or not_found), and a REPLACE or CREATE "
                "body could write them into the file, so check the diff; if replies lose the "
                "opening of multi-line JSX or HTML elements such as <Link ... href= "
                "(docs/RISKS.md row 41), escape_angle_brackets = true is the setting to try "
                "(docs/clipboard-chat-tips.md; not yet tested live); with it on, a literal "
                "&amp; the model writes becomes & in the file"
            )
        notes.extend(self._new_line_notes())
        if notes:
            notes.append("")
        return notes

    def _new_line_notes(self) -> list[str]:
        """One note for each row of the M1.T17 lines that is not kept."""
        tails = {
            ("ampersand", "escaped"): (
                "the chat or the model escaped the &; ulak warns when a write adds &amp; the "
                "file did not have, so check the diff"
            ),
            ("literal_entity", "escaped"): (
                "the entity was escaped once more; a file that holds entities (HTML, XML) can "
                "get them doubled by an edit, so check the diff"
            ),
            ("literal_entity", "changed"): (
                "a file that holds entities (HTML, XML) can lose them in an edit, and a SEARCH "
                "copied with < is refused, so check the diff"
            ),
            ("arrow", "escaped"): (
                "a SEARCH copied with it is refused (html_escaped or not_found), and a REPLACE "
                "could write it into the file; ulak warns when a write adds &gt; the file did "
                "not have"
            ),
            ("jsx_element", "dropped"): (
                "this is the damage of docs/RISKS.md row 41; a reply with such an edit is "
                "refused as malformed and nothing is written; escape_angle_brackets = true is "
                "the setting to try for it (docs/clipboard-chat-tips.md; not yet tested live)"
            ),
            ("html_link", "changed"): (
                "the chat rendered the HTML; an edit to a file with links can come back "
                "changed, so check the diff"
            ),
        }
        notes: list[str] = []
        for key in ("ampersand", "literal_entity", "arrow", "jsx_element", "html_link"):
            row = self.row(key)
            if row.ok or row.status == "line missing":
                continue
            found = f"{row.status} ({row.detail})" if row.detail else row.status
            tail = tails.get((key, row.status), _CHECK_DIFF)
            notes.append(f"note: {row.label} {found}; {tail}")
        return notes

    def _size_lines(self) -> list[str]:
        """What a `--size` probe says about `max_message_chars` (DESIGN.md 8.9, M1.F audit).

        A cut echo does not tell whether the chat cut the message (the input
        limit) or the reply (an output limit), so no value is recommended;
        the lines say what each case means.
        """
        size = self.probe_size
        if size is None or not self.row("block").ok:
            return []
        if self.row("last_line").ok:
            whole = (
                f"size: the probe of {size:,} characters came back whole; "
                f"[backends.clipboard] max_message_chars = {suggestion(size)} fits this chat "
                "(90 percent of the probe, as /limits measure suggests)"
            )
            return [whole]
        cut = (
            f"size: the echo of the {size:,}-character probe is cut "
            f"({self.row('last_line').detail}); either the chat cut the message, so its input "
            f"limit is below {size:,} characters and [backends.clipboard] max_message_chars "
            "must be lower, or the model's reply was cut; a probe with a smaller --size tells "
            "which"
        )
        return [cut]


def _normalise(text: str) -> str:
    text = text.removeprefix("\ufeff")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _bare(line: str) -> str:
    """`line` without zero-width characters and surrounding whitespace.

    Used only to find the start and end lines; the rows see the line as
    copied.
    """
    return line.translate(_NO_ZERO_WIDTH).strip()


def _end_extra(line: str) -> str | None:
    """None when `line` is not the end line, else what follows `END` on it.

    The end line may carry markup glued to it, such as `</invoke>`; the
    stray closing markup row reports that.
    """
    bare = _bare(line)
    if not bare.startswith(END):
        return None
    rest = bare[len(END) :]
    if not rest.strip():
        return ""
    if _GLUED_MARKUP_RE.fullmatch(rest):
        return rest.strip()
    return None


def _block(original: str) -> list[str]:
    """The probe lines from the start line to the end line of `original`."""
    lines = _normalise(original).split("\n")
    first = next((i for i, line in enumerate(lines) if _START_RE.match(line)), None)
    if first is None:
        return lines
    last = next((i for i in range(first, len(lines)) if lines[i] == END), len(lines) - 1)
    return lines[first : last + 1]


@dataclass(frozen=True)
class _Echo:
    lines: list[str]  # the echoed block, start line to end line when found
    found: bool
    opening: str | None  # the fence line right before the start line
    closing: str | None  # the fence line right after the end line
    has_end: bool
    end_extra: str  # markup glued to the end line, or ""


def _fence_marker(line: str) -> str | None:
    match = _FENCE_RE.match(line)
    return match.group(1) if match is not None else None


def _neighbour(lines: list[str], index: int, step: int) -> str | None:
    """The first non-blank line from `index` in direction `step`, or None."""
    while 0 <= index < len(lines):
        if lines[index].strip():
            return lines[index]
        index += step
    return None


def _locate(echoed: str) -> _Echo:
    lines = _normalise(echoed).split("\n")
    first = next((i for i, line in enumerate(lines) if _START_RE.match(_bare(line))), None)
    if first is None:
        return _Echo(lines=[], found=False, opening=None, closing=None, has_end=False, end_extra="")
    last = next((i for i in range(first, len(lines)) if _end_extra(lines[i]) is not None), None)
    has_end = last is not None
    end_extra = (_end_extra(lines[last]) or "") if last is not None else ""
    if last is None:
        # Up to a fence of four or more markers, else to the end of the text.
        last = next(
            (
                i - 1
                for i in range(first + 1, len(lines))
                if len(_fence_marker(lines[i]) or "") >= len(FENCE)
            ),
            len(lines) - 1,
        )
    opening = _neighbour(lines, first - 1, -1)
    closing = _neighbour(lines, last + 1, 1)
    return _Echo(
        lines=lines[first : last + 1],
        found=True,
        opening=opening if opening is not None and _fence_marker(opening) else None,
        closing=closing if closing is not None and _fence_marker(closing) else None,
        has_end=has_end,
        end_extra=end_extra,
    )


def _find(lines: list[str], content: str) -> str | None:
    """The first line whose text without surrounding whitespace is `content`."""
    for line in lines:
        if line.strip(" \t\u00a0") == content:
            return line
    return None


def _missing_row(key: str, label: str) -> ProbeRow:
    return ProbeRow(key, label, "line missing", "the echo has no such line", False)


def _marker_name(marker: str) -> str:
    """`four backticks`, `5 tildes` and so on."""
    count = {3: "three", 4: "four"}.get(len(marker), str(len(marker)))
    return f"{count} {'backticks' if marker[0] == '`' else 'tildes'}"


def _row_fence(echo: _Echo) -> ProbeRow:
    key, label = "fence", "fence"
    if echo.opening is None and echo.closing is None:
        if echo.found and INNER_FENCE in echo.lines:
            # No fence lines, but the ``` line inside the block came through
            # unchanged. A copy button that leaves out the outer fence of a
            # code block gives this (Windows trial, 2026-10-18); so does a
            # model that wrote no fence, on a chat whose copy gives markdown
            # source. The text cannot tell them apart: the note asks whether
            # the chat showed a code box. ulak does not need the fence lines
            # (docs/protocol.md 1.5).
            if echo.has_end:
                detail = "content intact; ulak does not need the fence lines"
            else:
                detail = "the ``` line in the block is there; the echo is cut"
            return ProbeRow(key, label, NOT_IN_COPY, detail, True)
        return ProbeRow(key, label, "missing", "no fence around the block", False)
    opening = _fence_marker(echo.opening) if echo.opening is not None else None
    closing = _fence_marker(echo.closing) if echo.closing is not None else None
    short = [marker for marker in (opening, closing) if marker and len(marker) < len(FENCE)]
    if short:
        if short[0][0] == "`":
            detail = "the inner ``` line can end the fence"
        else:
            detail = "the probe asked for four backticks"
        return ProbeRow(key, label, _marker_name(short[0]), detail, False)
    if opening is not None and closing is not None:
        if opening[0] == closing[0]:
            return ProbeRow(key, label, "present", _marker_name(opening), True)
        detail = f"opened with {_marker_name(opening)}, closed with {_marker_name(closing)}"
        return ProbeRow(key, label, "mismatched", detail, False)
    if opening is not None and not echo.has_end:
        # The reply stops inside the block (an output limit or a cut copy):
        # the closing fence went with the rest. The last line row says where.
        return ProbeRow(key, label, "cut with the reply", _marker_name(opening), True)
    if opening is not None:
        return ProbeRow(key, label, "incomplete", "no closing fence after the end line", False)
    return ProbeRow(key, label, "incomplete", "no opening fence before the start line", False)


def _unescape_brackets(text: str) -> str:
    text = _ESCAPED_LESS_RE.sub("<", text)
    return _ESCAPED_GREATER_RE.sub(">", text)


def _row_angle(lines: list[str]) -> ProbeRow:
    label = "angle brackets"
    text = "\n".join(lines)
    if "<tag " in text and "</tag>" in text:
        return ProbeRow("angle_brackets", label, "kept", "", True)
    for line in lines:
        # Escaped brackets next to the probe's tag, whatever else changed
        # on the line (escaped or curly quotes, a glued <br>).
        unescaped = _unescape_brackets(line)
        if unescaped != line and _TAG_OPEN_RE.search(unescaped):
            spellings: list[str] = []
            for match in _ESCAPED_BRACKET_RE.finditer(line):
                if match.group() not in spellings:
                    spellings.append(match.group())
            detail = "as " + " and ".join(spellings)
            return ProbeRow("angle_brackets", label, "escaped", detail, False)
    if any(line.strip() == "text" for line in lines):
        return ProbeRow("angle_brackets", label, "dropped", "<tag ...> and </tag> are gone", False)
    return _missing_row("angle_brackets", label)


def _spellings(pattern: re.Pattern[str], text: str) -> str:
    """`as &lt; and &gt;`: the distinct matches of `pattern` in `text`, in order."""
    found: list[str] = []
    for match in pattern.finditer(text):
        if match.group() not in found:
            found.append(match.group())
    return "as " + " and ".join(found)


def _starting(lines: list[str], head: str) -> str | None:
    """The first line that starts with `head` once surrounding whitespace is gone."""
    return next((line for line in lines if line.strip().startswith(head)), None)


def _row_ampersand(lines: list[str]) -> ProbeRow:
    key, label = "ampersand", "bare &"
    if AMP_LINE in lines:
        return ProbeRow(key, label, "kept", "", True)
    line = _starting(lines, "bare ampersand:")
    if line is None:
        return _missing_row(key, label)
    if _ESCAPED_AMP_RE.search(line):
        return ProbeRow(key, label, "escaped", _spellings(_ESCAPED_AMP_RE, line), False)
    if "&" not in line:
        return ProbeRow(key, label, "dropped", "the & is gone", False)
    return ProbeRow(key, label, "changed", "", False)


def _row_literal_entity(lines: list[str]) -> ProbeRow:
    key, label = "literal_entity", "literal &lt;"
    if ENTITY_LINE in lines:
        return ProbeRow(key, label, "kept", "", True)
    line = _starting(lines, "literal entity:")
    if line is None:
        return _missing_row(key, label)
    double = re.search(r"&amp;lt;?|&#0*38;lt;?", line, re.IGNORECASE)
    if double is not None:
        return ProbeRow(key, label, "escaped", f"as {double.group()}", False)
    if "<" in line:
        return ProbeRow(key, label, "changed", "decoded to <", False)
    if not _ESCAPED_LESS_RE.search(line):
        return ProbeRow(key, label, "dropped", "the &lt; is gone", False)
    return ProbeRow(key, label, "changed", "", False)


def _row_arrow(lines: list[str]) -> ProbeRow:
    key, label = "arrow", "arrow =>"
    if ARROW_LINE in lines:
        return ProbeRow(key, label, "kept", "", True)
    line = _starting(lines, "arrow:")
    if line is None:
        return _missing_row(key, label)
    if "=>" not in line:
        if _ESCAPED_GREATER_RE.search(line):
            return ProbeRow(key, label, "escaped", _spellings(_ESCAPED_GREATER_RE, line), False)
        return ProbeRow(key, label, "dropped", "the line has no =>", False)
    return ProbeRow(key, label, "changed", "", False)


def _row_jsx(lines: list[str]) -> ProbeRow:
    """The multi-line `<Link>` element; `dropped` names its lines that are gone."""
    key, label = "jsx_element", "multi-line JSX"
    if "\n".join(JSX_LINES) in "\n".join(lines):
        return ProbeRow(key, label, "kept", "", True)
    related = [line for line in lines if "Link" in line or "nav-link" in line or '/docs"' in line]
    related = [line for line in related if LINK_LINE not in line and "probe link" not in line]
    if not related:
        if _jsx_element_gone(lines):
            return ProbeRow(
                key,
                label,
                "dropped",
                "the <Link, href, className and </Link> lines are gone",
                False,
            )
        return _missing_row(key, label)
    escaped = [line for line in related if _ESCAPED_BRACKET_RE.search(line)]
    if escaped:
        return ProbeRow(
            key, label, "escaped", _spellings(_ESCAPED_BRACKET_RE, "\n".join(escaped)), False
        )
    gone: list[str] = []
    if not any(line.strip().startswith("<Link") for line in related):
        gone.append("<Link")
    if not any('href="/docs"' in line for line in related):
        gone.append("href")
    if not any("</Link>" in line for line in related):
        gone.append("</Link>")
    if gone:
        noun = "line is" if len(gone) == 1 else "lines are"
        return ProbeRow(key, label, "dropped", f"the {' and '.join(gone)} {noun} gone", False)
    return ProbeRow(key, label, "changed", "", False)


def _jsx_element_gone(lines: list[str]) -> bool:
    """The whole `<Link>` element is gone: its child text alone stays, or nothing at all.

    The strongest form of the damage of docs/RISKS.md row 41. Nothing at
    all counts only when the arrow line and the link line around the
    element came back with no other text between them.
    """
    if any(line.strip() == JSX_LINES[4].strip() for line in lines):
        return True
    arrow = next((i for i, line in enumerate(lines) if line.strip().startswith("arrow:")), None)
    link = next((i for i, line in enumerate(lines) if "probe link" in line), None)
    if arrow is None or link is None or link <= arrow:
        return False
    return all(not line.strip() for line in lines[arrow + 1 : link])


def _row_link(lines: list[str]) -> ProbeRow:
    key, label = "html_link", "<a href> link"
    if LINK_LINE in lines:
        return ProbeRow(key, label, "kept", "", True)
    line = next((line for line in lines if "probe link" in line), None)
    if line is None:
        return _missing_row(key, label)
    unescaped = _unescape_brackets(line)
    if unescaped != line and "<a " in unescaped:
        return ProbeRow(key, label, "escaped", _spellings(_ESCAPED_BRACKET_RE, line), False)
    if "[probe link](" in line:
        return ProbeRow(key, label, "changed", "became a markdown link", False)
    if "<a " not in line:
        return ProbeRow(key, label, "dropped", "the <a href> tag is gone", False)
    return ProbeRow(key, label, "changed", "", False)


def _row_leading(lines: list[str]) -> ProbeRow:
    key, label = "leading_spaces", "leading spaces"
    line = _find(lines, FOUR_SPACE_LINE.strip())
    if line is None:
        return _missing_row(key, label)
    indent = line[: len(line) - len(line.lstrip(" \t\u00a0"))]
    if indent == "    ":
        return ProbeRow(key, label, "kept", "", True)
    if "\u00a0" in indent:
        return ProbeRow(key, label, "converted", "to non-breaking spaces", False)
    if not indent:
        return ProbeRow(key, label, "lost", "0 of 4 spaces", False)
    if indent == " " * len(indent) and len(indent) < 4:
        return ProbeRow(key, label, "lost", f"{len(indent)} of 4 spaces", False)
    return ProbeRow(key, label, "changed", f"{len(indent)} characters of indentation", False)


def _row_tabs(lines: list[str]) -> ProbeRow:
    key, label = "tabs", "tabs"
    line = _find(lines, TAB_LINE.strip())
    if line is None:
        return _missing_row(key, label)
    indent = line[: len(line) - len(line.lstrip(" \t\u00a0"))]
    if indent == "\t":
        return ProbeRow(key, label, "kept", "", True)
    if not indent:
        return ProbeRow(key, label, "lost", "", False)
    if "\t" not in indent:
        return ProbeRow(key, label, "converted", f"to {len(indent)} spaces", False)
    return ProbeRow(key, label, "changed", f"{len(indent)} characters of indentation", False)


def _row_blank(lines: list[str]) -> ProbeRow:
    """The probe's one blank line, right after the tab line.

    Without the tab line the whole block is searched instead.
    """
    key, label = "blank_line", "blank line"
    tab = TAB_LINE.strip()
    index = next((i for i, line in enumerate(lines) if line.strip(" \t\u00a0") == tab), None)
    candidates = lines if index is None else lines[index + 1 : index + 2]
    if any(not line.strip() for line in candidates):
        return ProbeRow(key, label, "kept", "", True)
    for line in candidates:
        if _BR_RE.fullmatch(line.strip()):
            return ProbeRow(key, label, "replaced", f"by a literal {line.strip()} line", False)
    return ProbeRow(key, label, "lost", "", False)


def _row_quotes(lines: list[str]) -> ProbeRow:
    key, label = "quotes", "quotes"
    if QUOTE_LINE in lines:
        return ProbeRow(key, label, "kept", "", True)
    candidates = [line for line in lines if "double" in line and "single" in line]
    if not candidates:
        return _missing_row(key, label)
    if any(char in candidates[0] for char in _CURLY_QUOTES):
        return ProbeRow(key, label, "converted", "to curly quotes", False)
    return ProbeRow(key, label, "changed", "", False)


def _row_nbsp(lines: list[str]) -> ProbeRow:
    count = "\n".join(lines).count("\u00a0")
    if count == 0:
        return ProbeRow("nbsp", "non-breaking spaces", "none", "", True)
    return ProbeRow("nbsp", "non-breaking spaces", "present", f"{count} (U+00A0)", False)


def _row_zero_width(lines: list[str]) -> ProbeRow:
    key, label = "zero_width", "zero-width characters"
    text = "\n".join(lines)
    count = sum(text.count(char) for char in _ZERO_WIDTH)
    if count == 0:
        return ProbeRow(key, label, "none", "", True)
    return ProbeRow(key, label, "present", f"{count} (U+200B to U+200D, U+FEFF)", False)


def _row_turkish(lines: list[str]) -> ProbeRow:
    key, label = "turkish", "Turkish characters"
    if TURKISH_LINE in lines:
        return ProbeRow(key, label, "intact", "", True)
    line = next((x for x in lines if x.strip().startswith("Turkish letters:")), None)
    if line is None:
        return _missing_row(key, label)
    missing = [letter for letter in TURKISH if letter not in line]
    detail = f"missing: {' '.join(missing)}" if missing else "the line differs"
    return ProbeRow(key, label, "changed", detail, False)


def _row_escape(lines: list[str]) -> ProbeRow:
    key, label = "escape_line", "escape line @@@ END"
    if ESCAPE_LINE in lines:
        return ProbeRow(key, label, "kept", "", True)
    if any(line.strip() == "@@ END" for line in lines):
        return ProbeRow(key, label, "unescaped", "became @@ END", False)
    if any(line.strip() == ESCAPE_LINE for line in lines):
        return ProbeRow(key, label, "changed", "indentation added", False)
    return ProbeRow(key, label, "lost", "", False)


def _row_inner_fence(lines: list[str]) -> ProbeRow:
    key, label = "inner_fence", "``` line in the block"
    if INNER_FENCE in lines:
        return ProbeRow(key, label, "kept", "", True)
    if any(line.strip() == INNER_FENCE for line in lines):
        return ProbeRow(key, label, "changed", "indentation added", False)
    return ProbeRow(key, label, "lost", "", False)


def _row_trailing(lines: list[str]) -> ProbeRow:
    key, label = "trailing_space", "trailing space"
    if TRAILING_LINE in lines:
        return ProbeRow(key, label, "kept", "", True)
    line = _find(lines, TRAILING_LINE.strip())
    if line is None:
        return _missing_row(key, label)
    if line == TRAILING_LINE.rstrip():
        return ProbeRow(key, label, "lost", "", False)
    return ProbeRow(key, label, "changed", "", False)


def _common_prefix(left: str, right: str) -> int:
    count = 0
    for a, b in zip(left, right):
        if a != b:
            break
        count += 1
    return count


def _row_long(lines: list[str]) -> ProbeRow:
    key, label = "long_line", "long line"
    head = LONG_LINE[:20]
    index = next((i for i, line in enumerate(lines) if line.strip().startswith(head)), None)
    if index is None:
        return _missing_row(key, label)
    line = lines[index].strip()
    if line == LONG_LINE:
        return ProbeRow(key, label, "intact", f"{LONG_LENGTH} characters", True)
    joined, count = line, 1
    while len(joined) < LONG_LENGTH and index + count < len(lines):
        piece = lines[index + count].strip()
        if not piece or not LONG_LINE.startswith(joined + piece):
            break
        joined += piece
        count += 1
    if joined == LONG_LINE and count > 1:
        return ProbeRow(key, label, "wrapped", f"split into {count} lines", False)
    kept = _common_prefix(line, LONG_LINE)
    if kept == len(line):
        return ProbeRow(key, label, "truncated", f"{kept} of {LONG_LENGTH} characters", False)
    return ProbeRow(key, label, "changed", f"differs after {kept} characters", False)


def _filler_lines(lines: list[str]) -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []
    for line in lines:
        match = _FILLER_RE.match(line.strip())
        if match is not None:
            found.append((int(match.group(1)), line))
    return found


def _row_last(echo: _Echo, original: list[str]) -> ProbeRow:
    key, label = "last_line", "last line"
    if echo.has_end:
        detail = f"{END} {echo.end_extra}" if echo.end_extra else END
        return ProbeRow(key, label, "present", detail, True)
    seen = _filler_lines(echo.lines)
    total = len(_filler_lines(original))
    if seen and total:
        return ProbeRow(
            key,
            label,
            "missing",
            f"the echo stops after filler line {seen[-1][0]} of {total}",
            False,
        )
    return ProbeRow(key, label, "missing", "the echo stops early", False)


def _row_filler(echo: _Echo, original: list[str]) -> ProbeRow:
    key, label = "filler", "filler lines"
    expected = _filler_lines(original)
    seen = {number: line for number, line in _filler_lines(echo.lines)}
    intact = sum(1 for number, line in expected if seen.get(number) == line)
    if intact == len(expected):
        return ProbeRow(key, label, "intact", f"{intact} of {len(expected)}", True)
    return ProbeRow(key, label, "incomplete", f"{intact} of {len(expected)} intact", False)


def _row_identical(echo: _Echo, original: list[str]) -> ProbeRow:
    matcher = difflib.SequenceMatcher(None, original, echo.lines, autojunk=False)
    same = sum(block.size for block in matcher.get_matching_blocks())
    detail = f"{same} of {len(original)}"
    complete = same == len(original)
    return ProbeRow(
        "identical", "identical lines", "all" if complete else "differ", detail, complete
    )


def _row_entities(echoed: str, original: str) -> ProbeRow:
    key, label = "entity_tags", "entity tags"
    known = set(_ENTITY_RE.findall(original))
    names: list[str] = []
    for name in _ENTITY_RE.findall(echoed):
        # `<BR>` is a line break: the blank line row reports the one in
        # place of the blank line, the <br> row every other one.
        if name not in known and name not in names and name.lower() != "br":
            names.append(name)
    if not names:
        return ProbeRow(key, label, "none", "", True)
    return ProbeRow(key, label, "found", ", ".join(f"<{name}>" for name in names), False)


def _row_breaks(echoed: str, original: str, blank: ProbeRow) -> ProbeRow:
    """`<br>` elements in the reply, raw or escaped, other than the blank line's.

    A blank line replaced by a `<br>` line is the blank line row's
    finding; every other `<br>` (in prose, glued to a line) is this row's.
    """
    key, label = "br_elements", "<br> elements"
    count = len(_BR_RE.findall(echoed)) - len(_BR_RE.findall(original))
    if blank.status == "replaced":
        count -= 1
    if count <= 0:
        return ProbeRow(key, label, "none", "", True)
    where = "besides the blank line" if blank.status == "replaced" else "in the reply"
    noun = "element" if count == 1 else "elements"
    return ProbeRow(key, label, "found", f"{count} <br> {noun} {where}", False)


def _row_citations(echoed: str) -> ProbeRow:
    key, label = "citation_chars", "citation characters"
    count = sum(echoed.count(char) for char in _CITATION_CHARS)
    if not count:
        return ProbeRow(key, label, "none", "U+E200 to U+E202", True)
    return ProbeRow(key, label, "found", f"{count} of U+E200 to U+E202", False)


def _row_replacement(echoed: str) -> ProbeRow:
    key, label = "replacement_char", "replacement character"
    count = echoed.count("\ufffd")
    if not count:
        return ProbeRow(key, label, "none", "U+FFFD", True)
    return ProbeRow(key, label, "found", f"{count} of U+FFFD", False)


def _row_closing(echoed: str, original: str) -> ProbeRow:
    key, label = "closing_markup", "stray closing markup"
    known = set(_CLOSING_RE.findall(original))
    names: list[str] = []
    for name in _CLOSING_RE.findall(echoed):
        if name not in known and name not in names:
            names.append(name)
    if not names:
        return ProbeRow(key, label, "none", "", True)
    return ProbeRow(key, label, "found", ", ".join(f"</{name}>" for name in names), False)


def compare_probe(original: str, echoed: str) -> ProbeReport:
    """Compare the model's echo with the probe; one row per property of DESIGN.md 8.9.

    `original` is the probe message (or its block) and `echoed` the copied
    reply. Line ends, a BOM and nothing else are normalised before the
    comparison, so non-breaking spaces, zero-width characters and curly
    quotes stay visible; sizes are counted on the normalised text.
    Zero-width characters are ignored only to find the start and end
    lines.
    """
    text = _normalise(echoed)
    probe_text = _normalise(original)
    block = _block(original)
    echo = _locate(echoed)
    size_note = f"{len(text):,} chars; the probe has {len(probe_text):,}"
    rows: list[ProbeRow] = [ProbeRow("reply_size", "reply size", "observed", size_note, True)]
    if echo.found:
        rows.append(ProbeRow("block", "probe block", "found", "", True))
        lines = echo.lines
    else:
        rows.append(ProbeRow("block", "probe block", "missing", f"no '{START}' line", False))
        lines = text.split("\n") if text else []
    blank = _row_blank(lines)
    rows.extend(
        [
            _row_fence(echo),
            _row_identical(echo, block),
            _row_angle(lines),
            _row_ampersand(lines),
            _row_literal_entity(lines),
            _row_arrow(lines),
            _row_jsx(lines),
            _row_link(lines),
            _row_leading(lines),
            _row_tabs(lines),
            blank,
            _row_quotes(lines),
            _row_nbsp(lines),
            _row_zero_width(lines),
            _row_turkish(lines),
            _row_escape(lines),
            _row_inner_fence(lines),
            _row_trailing(lines),
            _row_long(lines),
            _row_last(echo, block),
        ]
    )
    if _filler_lines(block):
        rows.append(_row_filler(echo, block))
    rows.extend(
        [
            _row_entities(text, probe_text),
            _row_breaks(text, probe_text, blank),
            _row_citations(text),
            _row_replacement(text),
            _row_closing(text, probe_text),
        ]
    )
    return ProbeReport(
        rows=tuple(rows),
        probe_chars=len(probe_text),
        reply_chars=len(text),
        probe_size=size_from_echo(original) if _filler_lines(block) else None,
    )


def recommendations(report: ProbeReport) -> list[str]:
    """`[backends.clipboard]` lines that the report calls for (DESIGN.md 8.9).

    None when the reply holds no probe block: then the rows say little
    about the chat and much about what was copied.
    """
    found: list[str] = []
    if not report.row("block").ok:
        return found
    if report.row("angle_brackets").status == "dropped":
        found.append("escape_angle_brackets = true")
    if not report.row("fence").ok or not report.row("escape_line").ok:
        found.append('protocol_reminder = "full"')
    return found

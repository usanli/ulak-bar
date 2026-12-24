"""Markdown to terminal lines for the ulak shell.

render_markdown(text, width, palette, base=...) turns the Markdown a model
wrote into a list of terminal lines. It handles the subset that models
actually produce: headings, paragraphs, emphasis, inline code, links,
bullet and numbered lists, block quotes, fenced code blocks and tables.

Rules:

* Fenced code blocks are kept verbatim (never re-wrapped, no inline markup),
  indented by four spaces. With a palette, strings, comments and numbers are
  highlighted for a few common languages and diffs are painted per line.
  Stripping the escape codes from a highlighted line gives the original.
* Tables are passed through unchanged and never wrapped.
* Everything else is wrapped to width. A word longer than width is not
  broken here; the shell's renderer (render.py) breaks such a row, a
  code row and a table row at the width with the continuation indented,
  so model text never starts at column 0.
* Escape sequences (CSI, OSC, an OSC 8 hyperlink included) and every other
  control character are removed from the input, so model output cannot
  inject terminal control. Only the codes the palette writes appear in
  the result.
* Styling goes through the semantic roles of ulak/cli/theme.py (task U2):
  `palette.paint(text, role, bold=, italic=)`. Plain text gets `base`
  (`text_primary` for an answer, `text_secondary` for the model's prose),
  inline code `code`, link targets and struck text `text_secondary`, an
  H1 `accent`, quote bars, rules and table separators `border`, diff
  lines `diff_add`, `diff_remove` and `diff_context`. Adjacent words of
  the same style are painted as one span.
* Without a palette no escape codes are written. Emphasis markers are
  dropped, inline code keeps its backticks, headings keep their leading
  hashes.

Pure function over text: no I/O, standard library only.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Protocol

Chunk = tuple[str, tuple[str, ...]]
# A painted segment of a line: the text and (role, bold, italic), or None
# for text written as it is (indentation).
Style = tuple[str, bool, bool]
Segment = tuple[str, "Style | None"]


class Painter(Protocol):
    """What the renderers need of ulak.cli.theme.Palette."""

    def paint(self, text: str, role: str, *, bold: bool = False, italic: bool = False) -> str: ...


def palette_enabled(palette: Painter | None) -> bool:
    """Whether `palette` writes styles at all.

    theme.Palette says so in `enabled`; the "ansi" theme leaves
    text_primary in the terminal's own colour, so painting that role says
    nothing. Other painters (tests) are asked to paint a few roles.
    """
    if palette is None:
        return False
    enabled = getattr(palette, "enabled", None)
    if isinstance(enabled, bool):
        return enabled
    return any(palette.paint("x", role) != "x" for role in ("text_primary", "accent", "border"))


_NBSP = "\u00a0"
_MIN_WIDTH = 8
_CODE_INDENT = "    "
_PUNCT = frozenset("!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~")

_ESCAPE_RE = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]"  # CSI
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?"  # OSC, a hyperlink included
    r"|\x1b[ -/]*[0-~]?"  # other escapes, or a lone ESC
)
_CONTROL_RE = re.compile(
    "[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028\u2029\u202a-\u202e\u2066-\u2069]"
)
_FENCE_RE = re.compile(r"^(\s*)(`{3,}|~{3,})\s*([^`]*)$")
_HEADING_RE = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$")
_HR_RE = re.compile(r"^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$")
_BULLET_RE = re.compile(r"^([ \t]*)([-*+])[ \t]+(.*)$")
_NUMBER_RE = re.compile(r"^([ \t]*)(\d{1,9})([.)])[ \t]+(.*)$")
_QUOTE_RE = re.compile(r"^ {0,3}>[ ]?(.*)$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$")


class _Out:
    """The palette and base role of one rendering."""

    def __init__(self, palette: Painter | None, base: str) -> None:
        self.palette = palette
        self.base = base

    @property
    def color(self) -> bool:
        return self.palette is not None

    def paint(self, text: str, style: Style | None) -> str:
        if self.palette is None or style is None or not text:
            return text
        role, bold, italic = style
        return self.palette.paint(text, role, bold=bold, italic=italic)

    def join(self, segments: list[Segment]) -> str:
        """`segments` with neighbours of the same style merged, then painted."""
        merged: list[Segment] = []
        for text, style in segments:
            if not text:
                continue
            if merged and merged[-1][1] == style:
                merged[-1] = (merged[-1][0] + text, style)
            else:
                merged.append((text, style))
        return "".join(self.paint(text, style) for text, style in merged)

    def style(self, styles: tuple[str, ...]) -> Style:
        """The (role, bold, italic) of an inline chunk."""
        if "code" in styles:
            role = "code"
        elif "accent" in styles:
            role = "accent"
        elif "gray" in styles or "strike" in styles:
            role = "text_secondary"
        else:
            role = self.base
        return role, "bold" in styles, "italic" in styles


def render_markdown(
    text: str, width: int, palette: Painter | None, *, base: str = "text_primary"
) -> list[str]:
    """Render Markdown text as terminal lines no wider than width (see module doc).

    `palette` None writes no escape codes; `base` is the role of plain text.
    """
    width = max(width, _MIN_WIDTH)
    cleaned = text.replace("\r\n", "\n").replace("\r", "\n")
    cleaned = _ESCAPE_RE.sub("", cleaned)
    cleaned = _CONTROL_RE.sub(lambda m: "\t" if m.group(0) == "\t" else "", cleaned)
    return _render_lines(cleaned.split("\n"), width, _Out(palette, base))


def _render_lines(lines: list[str], width: int, out: _Out) -> list[str]:
    blocks: list[tuple[str, list[str]]] = []
    n = len(lines)
    i = 0
    while i < n:
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        fence = _FENCE_RE.match(line)
        if fence is not None:
            i, rendered = _code_block(lines, i, fence, out)
            blocks.append(("code", rendered))
            continue
        heading = _HEADING_RE.match(line)
        if heading is not None:
            blocks.append(
                ("heading", _heading(len(heading.group(1)), heading.group(2), width, out))
            )
            i += 1
            continue
        if _HR_RE.match(line):
            blocks.append(("hr", [out.paint("-" * min(width, 40), ("border", False, False))]))
            i += 1
            continue
        if _table_start(lines, i):
            j = i
            while j < n and "|" in lines[j] and lines[j].strip():
                j += 1
            blocks.append(("table", _table(lines[i:j], out)))
            i = j
            continue
        quote = _QUOTE_RE.match(line)
        if quote is not None:
            inner: list[str] = []
            while i < n:
                q = _QUOTE_RE.match(lines[i])
                if q is None:
                    break
                inner.append(q.group(1))
                i += 1
            blocks.append(("quote", _quote(inner, width, out)))
            continue
        if _list_item(line) is not None:
            i, rendered = _list_block(lines, i, width, out)
            blocks.append(("list", rendered))
            continue
        j = i + 1
        while j < n and lines[j].strip() and not _interrupts_paragraph(lines, j):
            j += 1
        paragraph = " ".join(part.strip() for part in lines[i:j])
        blocks.append(("para", _wrap(_parse_inline(paragraph, (), out), width, "", "", out)))
        i = j
    result: list[str] = []
    previous = ""
    for kind, block_lines in blocks:
        if not block_lines:
            continue
        if result and not (kind == "list" and previous == "list"):
            result.append("")
        result.extend(block_lines)
        previous = kind
    return result


# ----------------------------------------------------------------------------
# Block parsers


def _list_item(line: str) -> tuple[int, str, str] | None:
    """Return (indent, marker, text) when line starts a list item."""
    if _HR_RE.match(line):
        return None
    bullet = _BULLET_RE.match(line)
    if bullet is not None:
        return len(bullet.group(1).expandtabs(4)), "-", bullet.group(3)
    number = _NUMBER_RE.match(line)
    if number is not None:
        return (
            len(number.group(1).expandtabs(4)),
            number.group(2) + number.group(3),
            number.group(4),
        )
    return None


def _table_start(lines: list[str], i: int) -> bool:
    line = lines[i]
    if "|" not in line:
        return False
    stripped = line.strip()
    if len(stripped) > 1 and stripped.startswith("|") and stripped.endswith("|"):
        return True
    if i + 1 < len(lines):
        following = lines[i + 1]
        return "|" in following and "-" in following and _TABLE_SEP_RE.match(following) is not None
    return False


def _starts_other_block(lines: list[str], i: int) -> bool:
    line = lines[i]
    return bool(
        _FENCE_RE.match(line)
        or _HEADING_RE.match(line)
        or _HR_RE.match(line)
        or _QUOTE_RE.match(line)
        or _table_start(lines, i)
    )


def _interrupts_paragraph(lines: list[str], i: int) -> bool:
    if _starts_other_block(lines, i):
        return True
    item = _list_item(lines[i])
    if item is None:
        return False
    marker = item[1]
    return not marker[0].isdigit() or marker[:-1] == "1"


def _code_block(
    lines: list[str], start: int, fence: re.Match[str], out: _Out
) -> tuple[int, list[str]]:
    indent = len(fence.group(1).expandtabs(4))
    marker = fence.group(2)
    info = fence.group(3).strip().split()
    lang = info[0].lower() if info else ""
    closer = re.compile(r"^\s*" + re.escape(marker[0]) + "{" + str(len(marker)) + r",}\s*$")
    result: list[str] = []
    i = start + 1
    while i < len(lines):
        line = lines[i]
        i += 1
        if closer.match(line):
            break
        lead = len(line) - len(line.lstrip(" "))
        body = line[min(indent, lead) :]
        if not body.strip():
            result.append("")
        else:
            result.append(_CODE_INDENT + out.join(_highlight(body, lang, out)))
    return i, result


def _heading(level: int, text: str, width: int, out: _Out) -> list[str]:
    if out.color:
        base = ("bold", "accent") if level == 1 else ("bold",)
        return _wrap(_parse_inline(text, base, out), width, "", "", out)
    return _wrap(_parse_inline(text, (), out), width, "#" * level + " ", "", out)


def _table(rows: list[str], out: _Out) -> list[str]:
    result: list[str] = []
    for row in rows:
        row = row.rstrip()
        if "-" in row and _TABLE_SEP_RE.match(row):
            result.append(out.paint(row, ("border", False, False)))
        else:
            result.append(out.paint(row, (out.base, False, False)))
    return result


def _quote(inner: list[str], width: int, out: _Out) -> list[str]:
    bar = ("border", False, False)
    result: list[str] = []
    for line in _render_lines(inner, width - 2, out):
        result.append(out.paint("| ", bar) + line if line else out.paint("|", bar))
    return result


def _list_block(lines: list[str], start: int, width: int, out: _Out) -> tuple[int, list[str]]:
    item = _list_item(lines[start])
    assert item is not None
    indent, marker, text = item
    indent = min(indent, max(width // 2, 0))
    i = start + 1
    parts = [text.strip()]
    while i < len(lines):
        nxt = lines[i]
        if not nxt.strip() or _starts_other_block(lines, i) or _list_item(nxt) is not None:
            break
        parts.append(nxt.strip())
        i += 1
    first = " " * indent + marker + " "
    rest = " " * len(first)
    wrapped = _wrap(_parse_inline(" ".join(parts), (), out), width, first, rest, out)
    return i, wrapped or [first.rstrip()]


# ----------------------------------------------------------------------------
# Inline parsing and wrapping


def _parse_inline(text: str, base: tuple[str, ...], out: _Out) -> list[Chunk]:
    chunks: list[Chunk] = []
    buf: list[str] = []
    n = len(text)
    i = 0

    def flush() -> None:
        if buf:
            chunks.append(("".join(buf), base))
            buf.clear()

    while i < n:
        c = text[i]
        if c == "\\" and i + 1 < n and text[i + 1] in _PUNCT:
            buf.append(text[i + 1])
            i += 2
            continue
        if c == "`":
            j = i
            while j < n and text[j] == "`":
                j += 1
            run = j - i
            close = _find_backtick_close(text, j, run)
            if close < 0:
                buf.append("`" * run)
                i = j
                continue
            content = text[j:close]
            if len(content) > 2 and content[0] == " " and content[-1] == " " and content.strip():
                content = content[1:-1]
            content = content.replace(" ", _NBSP).replace("\t", _NBSP)
            flush()
            if out.color:
                chunks.append((content, base + ("code",)))
            else:
                chunks.append(("`" + content + "`", base))
            i = close + run
            continue
        if c in "*_~":
            handled = _emphasis(text, i, base, out)
            if handled is not None:
                flush()
                chunks.extend(handled[0])
                i = handled[1]
                continue
            j = i
            while j < n and text[j] == c:
                j += 1
            buf.append(text[i:j])
            i = j
            continue
        if c == "[":
            link = _link(text, i, base, out)
            if link is not None:
                if buf and buf[-1].endswith("!"):
                    buf[-1] = buf[-1][:-1]
                flush()
                chunks.extend(link[0])
                i = link[1]
                continue
        buf.append(c)
        i += 1
    flush()
    return chunks


def _find_backtick_close(text: str, start: int, run: int) -> int:
    pos = start
    n = len(text)
    while pos < n:
        if text[pos] == "`":
            end = pos
            while end < n and text[end] == "`":
                end += 1
            if end - pos == run:
                return pos
            pos = end
        else:
            pos += 1
    return -1


def _emphasis(
    text: str, i: int, base: tuple[str, ...], out: _Out
) -> tuple[list[Chunk], int] | None:
    n = len(text)
    c = text[i]
    j = i
    while j < n and text[j] == c:
        j += 1
    run = j - i
    if c == "~":
        if run != 2:
            return None
        styles: tuple[str, ...] = ("strike",)
    elif run == 1:
        styles = ("italic",)
    elif run == 2:
        styles = ("bold",)
    elif run == 3:
        styles = ("bold", "italic")
    else:
        return None
    if j >= n or text[j].isspace():
        return None
    if c == "_" and i > 0 and text[i - 1].isalnum():
        return None
    pos = j
    while pos < n:
        if text[pos] != c:
            pos += 1
            continue
        end = pos
        while end < n and text[end] == c:
            end += 1
        closes = end - pos == run and pos > j and not text[pos - 1].isspace()
        if closes and not (c == "_" and end < n and text[end].isalnum()):
            return _parse_inline(text[j:pos], base + styles, out), end
        pos = end
    return None


def _link(text: str, i: int, base: tuple[str, ...], out: _Out) -> tuple[list[Chunk], int] | None:
    mid = text.find("](", i + 1)
    if mid < 0:
        return None
    label = text[i + 1 : mid]
    if "[" in label or "]" in label:
        return None
    close = text.find(")", mid + 2)
    if close < 0:
        return None
    url_parts = text[mid + 2 : close].strip().split()
    if not url_parts:
        return None
    url = url_parts[0]
    chunks = _parse_inline(label, base, out)
    if url != label.strip() and label.strip():
        chunks.append((" (", base))
        chunks.append((url, base + ("gray",)))
        chunks.append((")", base))
    elif not label.strip():
        chunks.append((url, base))
    return chunks, close + 1


def _char_width(ch: str) -> int:
    if unicodedata.combining(ch) or unicodedata.category(ch) in ("Cf", "Mn", "Me"):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def _vlen(text: str) -> int:
    return sum(_char_width(ch) for ch in text)


def _words(chunks: list[Chunk]) -> list[list[Chunk]]:
    words: list[list[Chunk]] = []
    current: list[Chunk] = []
    for text, styles in chunks:
        for k, piece in enumerate(re.split(r"[ \t\n]", text)):
            if k > 0 and current:
                words.append(current)
                current = []
            if piece:
                current.append((piece, styles))
    if current:
        words.append(current)
    return words


def _wrap(chunks: list[Chunk], width: int, first: str, rest: str, out: _Out) -> list[str]:
    """The words of `chunks` filled into lines of `width` cells after the prefixes.

    The space between two words takes the style of the words when they
    share it, else the plain base style, so a run of plain words is one
    painted span.
    """
    words = _words(chunks)
    if not words:
        return []
    plain: Style = (out.base, False, False)
    lines: list[str] = []
    segments: list[Segment] = [(first, None)]
    used = _vlen(first)
    empty = True
    last: Style | None = None
    for word in words:
        word_len = sum(_vlen(text) for text, _ in word)
        if not empty and used + 1 + word_len > width:
            lines.append(out.join(segments))
            segments = [(rest, None)]
            used = _vlen(rest)
            empty = True
        styled = [(text.replace(_NBSP, " "), out.style(styles)) for text, styles in word]
        if not empty:
            segments.append((" ", last if last == styled[0][1] else plain))
            used += 1
        segments.extend(styled)
        last = styled[-1][1]
        used += word_len
        empty = False
    lines.append(out.join(segments))
    return lines


# ----------------------------------------------------------------------------
# Code highlighting

_STRING = r"\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'"
_NUMBER = r"\b\d+(?:\.\d+)?\b"
_NEVER = r"(?!)"
_COMMENTS = {
    "hash": r"#.*",
    "slash": r"//.*|/\*.*?\*/",
    "dash": r"--.*",
    "none": _NEVER,
}
_LANG_FAMILY = {
    "python": "hash",
    "py": "hash",
    "sh": "hash",
    "bash": "hash",
    "shell": "hash",
    "zsh": "hash",
    "yaml": "hash",
    "yml": "hash",
    "toml": "hash",
    "ruby": "hash",
    "rb": "hash",
    "make": "hash",
    "makefile": "hash",
    "dockerfile": "hash",
    "r": "hash",
    "perl": "hash",
    "js": "slash",
    "javascript": "slash",
    "jsx": "slash",
    "ts": "slash",
    "typescript": "slash",
    "tsx": "slash",
    "java": "slash",
    "c": "slash",
    "cpp": "slash",
    "c++": "slash",
    "cs": "slash",
    "csharp": "slash",
    "go": "slash",
    "rust": "slash",
    "rs": "slash",
    "swift": "slash",
    "kotlin": "slash",
    "php": "slash",
    "scala": "slash",
    "dart": "slash",
    "jsonc": "slash",
    "sql": "dash",
    "lua": "dash",
    "haskell": "dash",
    "json": "none",
    "html": "none",
    "xml": "none",
}
_SLASH_STRINGS = _STRING + r"|`(?:\\.|[^`\\])*`"
_TOKEN_RES = {
    family: re.compile(
        "(?P<c>"
        + comment
        + ")|(?P<s>"
        + (_SLASH_STRINGS if family == "slash" else _STRING)
        + ")|(?P<n>"
        + _NUMBER
        + ")"
    )
    for family, comment in _COMMENTS.items()
}


def _highlight(line: str, lang: str, out: _Out) -> list[Segment]:
    """The segments of a code line; joined without styles they give the line."""
    text: Style = ("text_primary", False, False)
    if not out.color:
        return [(line, None)]
    if lang in ("diff", "patch"):
        if line.startswith(("+++", "---")):
            return [(line, ("text_primary", True, False))]
        if line.startswith("@@"):
            return [(line, ("text_secondary", True, False))]
        if line.startswith("+"):
            return [(line, ("diff_add", False, False))]
        if line.startswith("-"):
            return [(line, ("diff_remove", False, False))]
        return [(line, ("diff_context", False, False))]
    family = _LANG_FAMILY.get(lang)
    if family is None:
        return [(line, text)]
    pattern = _TOKEN_RES[family]
    segments: list[Segment] = []
    pos = 0
    for match in pattern.finditer(line):
        segments.append((line[pos : match.start()], text))
        if match.lastgroup == "c":
            style: Style = ("text_secondary", False, True)
        else:
            style = ("code", False, False)
        segments.append((match.group(0), style))
        pos = match.end()
    segments.append((line[pos:], text))
    return segments

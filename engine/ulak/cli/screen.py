"""The only writer to the terminal while the shell runs (task U2).

The screen has two parts (DESIGN.md section 20, spec 5 and 18):

- the permanent transcript: lines written once with `print_block`, which
  scroll up into the terminal's normal scrollback and are never touched
  again;
- the live bottom region below it, redrawn in place:

      [activity]          set_activity: spinner, part progress, pause
      [separator]         only while there is a composer
      [composer]          draw_bottom: the input rows of the line editor
      [separator]
      [overlay]           the slash palette or a selector
      [footer]            set_footer: work mode and approval

The guarantee: nothing of the bottom region ever reaches the scrollback.
Before a permanent write the region is erased with the row count it was
drawn with (cursor up, carriage return, erase to the end of the screen),
the permanent lines are written once, and the region is drawn again
below them. The region is never taller than the screen less one row, so
moving the cursor up always reaches its first row; when everything does
not fit, rows are dropped in a fixed order (the separators first, then
extra activity rows, the composer rows away from the cursor, the
activity, the footer, the overlay), and the composer row with the cursor
is always kept. An overlay that is cut ends in a row saying how many rows
are not shown; a caller that must show all of an overlay (the approval
panel) asks `overlay_fits` first and prints it to the transcript instead.

Rows are cut or wrapped one column before the terminal width: nothing is
written in the last column, because the Windows console without
DISABLE_NEWLINE_AUTO_RETURN wraps at once where xterm waits, and a row
count would then be wrong (DESIGN.md 20.6). Widths are counted in
terminal cells: East Asian wide characters take two, combining marks
none.

Every line passes through `clean_line`: only SGR sequences (colour and
attributes, produced by the palette) survive; every other escape
sequence, C0 and C1 control and bidirectional control is removed, so
text that reached this module unescaped still cannot move the cursor,
set the title, write the clipboard (OSC 52) or switch screens.

Resize in the normal buffer: the terminal may reflow rows already drawn when it gets
narrower (Windows Terminal, VTE, iTerm2 and the macOS Terminal rewrap a
long line; xterm cuts it). With `assume_reflow` (the default) the erase
counts each old row as the number of rows it takes at the new width;
without it each old row counts as one. Rows that a shrinking height
pushed into the scrollback cannot be reached and are not claimed to be
cleaned (spec 18.3); keeping the region short limits that case.

Plain terminals (not interactive: a pipe, TERM=dumb, an old console):
no cursor movement and no redraw. `print_block` writes lines; an
activity is printed once per `key` (the shell passes a key without the
spinner frame); the footer is printed when it changed, at the next
`draw_bottom`; the composer and overlays are not drawn (the plain line
reader writes its own prompt).
"""

from __future__ import annotations

import contextlib
import re
import unicodedata
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from types import TracebackType
from typing import Protocol, Self

__all__ = [
    "PaletteLike",
    "Screen",
    "ScreenTerminal",
    "TerminalColorsLike",
    "cell_width",
    "clean_line",
    "fit_line",
    "line_cells",
    "terminal_colors_sequence",
    "wrap_line",
]

_RESET = "\x1b[0m"
_HIDE = "\x1b[?25l"
_SHOW = "\x1b[?25h"
_ERASE_DOWN = "\x1b[J"
_TAB = 8
# Back to the terminal's own palette, text, background and cursor colours
# (OSC 104, 110, 111, 112): what `set_terminal_colors(None)` and `close`
# write after ulak set them.
_TERMINAL_RESET = "\x1b]104\x07\x1b]110\x07\x1b]111\x07\x1b]112\x07"
_HEX = re.compile(r"#[0-9A-Fa-f]{6}")

# One escape sequence at the start of the match: SGR (kept), any other
# CSI, an OSC/DCS/APC/PM/SOS string (ended by BEL or ST, or by the end of
# the text), or a two-character escape. A lone ESC at the end matches the
# last alternative.
_SGR = re.compile(r"\x1b\[([0-9;:]*)m")
_ESCAPE = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]?"
    r"|\x1b[\]PX^_][^\x07\x1b]*(?:\x07|\x1b\\)?"
    r"|\x1b[ -/]*[0-~]?"
)
_BIDI = frozenset(
    chr(code) for code in (0x061C, 0x200E, 0x200F, *range(0x202A, 0x202F), *range(0x2066, 0x206A))
)


class ScreenTerminal(Protocol):
    """What the screen needs from `ulak.cli.term.Terminal`."""

    @property
    def interactive(self) -> bool: ...

    def width(self) -> int: ...

    def height(self) -> int: ...

    def write(self, text: str) -> None: ...

    def flush(self) -> None: ...

    def can_encode(self, text: str) -> bool: ...


class TerminalColorsLike(Protocol):
    """What the screen needs from `ulak.cli.theme.TerminalColors`."""

    @property
    def background(self) -> str: ...

    @property
    def foreground(self) -> str: ...

    @property
    def cursor(self) -> str: ...

    @property
    def ansi(self) -> tuple[str, ...]: ...


def terminal_colors_sequence(colors: TerminalColorsLike) -> str:
    """The OSC sequences that set `colors` on the terminal ("#RRGGBB" values only)."""
    values = (colors.background, colors.foreground, colors.cursor, *colors.ansi)
    for value in values:
        if not _HEX.fullmatch(value):
            raise ValueError(f"not a #RRGGBB colour: {value!r}")
    out = [f"\x1b]4;{index};{value}\x07" for index, value in enumerate(colors.ansi)]
    out.append(f"\x1b]10;{colors.foreground}\x07")
    out.append(f"\x1b]11;{colors.background}\x07")
    out.append(f"\x1b]12;{colors.cursor}\x07")
    return "".join(out)


class PaletteLike(Protocol):
    """What the screen needs from `ulak.cli.theme.Palette`."""

    def paint(self, text: str, role: str, *, bold: bool = False, italic: bool = False) -> str: ...


def _paints(palette: PaletteLike) -> bool:
    """Whether `palette` writes styles (theme.Palette.enabled, else a probe)."""
    enabled = getattr(palette, "enabled", None)
    if isinstance(enabled, bool):
        return enabled
    return any(palette.paint("x", role) != "x" for role in ("text_primary", "accent", "border"))


def cell_width(char: str) -> int:
    """Terminal cells of one character: 0 for combining and format marks, 2 for wide ones."""
    if unicodedata.combining(char) or unicodedata.category(char) in ("Mn", "Me", "Cf"):
        return 0
    if unicodedata.east_asian_width(char) in ("W", "F"):
        return 2
    return 1


def clean_line(text: str) -> str:
    """`text` with only SGR sequences left; see the module docstring.

    Line breaks are removed too (callers split on them first); a tab
    becomes spaces up to the next multiple of eight cells.
    """
    out: list[str] = []
    column = 0
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if char == "\x1b":
            sgr = _SGR.match(text, index)
            if sgr is not None:
                out.append(sgr.group(0))
                index = sgr.end()
                continue
            other = _ESCAPE.match(text, index)
            index = other.end() if other is not None else index + 1
            continue
        index += 1
        if char == "\t":
            spaces = _TAB - column % _TAB
            out.append(" " * spaces)
            column += spaces
            continue
        code = ord(char)
        if code < 0x20 or 0x7F <= code <= 0x9F or char in _BIDI:
            continue
        out.append(char)
        column += cell_width(char)
    return "".join(out)


def _tokens(line: str) -> Iterator[tuple[str, int]]:
    """(text, cells) for each SGR sequence (cells -1) and character of a clean line."""
    index = 0
    while index < len(line):
        if line[index] == "\x1b":
            match = _SGR.match(line, index)
            if match is not None:
                yield match.group(0), -1
                index = match.end()
                continue
        char = line[index]
        yield char, cell_width(char)
        index += 1


def _track(active: list[str], sequence: str) -> None:
    """Update the SGR sequences in effect after `sequence`."""
    match = _SGR.match(sequence)
    params = match.group(1) if match is not None else ""
    if params in ("", "0"):
        active.clear()
    elif params.startswith("0;"):
        active[:] = [sequence]
    else:
        active.append(sequence)


def line_cells(line: str) -> int:
    """Cells a clean line takes (SGR sequences take none)."""
    return sum(cells for _, cells in _tokens(line) if cells > 0)


def wrap_line(line: str, limit: int, *, indent: str = "") -> list[str]:
    """A clean line broken into rows of at most `limit` cells.

    The styles in effect at a break are reset at the end of the row and
    set again at the start of the next, so every row stands alone. Every
    row after the first starts with `indent` (plain spaces, unstyled),
    which is dropped when it leaves fewer than eight cells for the text.
    """
    limit = max(limit, 1)
    lead = indent if indent and limit - line_cells(indent) >= 8 else ""
    lead_cells = line_cells(lead)
    rows: list[str] = []
    current: list[str] = []
    cells = 0
    active: list[str] = []
    for text, width in _tokens(line):
        if width < 0:
            _track(active, text)
            current.append(text)
            continue
        if width and cells + width > limit and cells > (lead_cells if rows else 0):
            if active:
                current.append(_RESET)
            rows.append("".join(current))
            current = [lead, *active] if lead else list(active)
            cells = lead_cells
        current.append(text)
        cells += width
    if active:
        current.append(_RESET)
    rows.append("".join(current))
    return rows


def fit_line(line: str, limit: int, *, ellipsis: str = "") -> str:
    """A clean line cut to at most `limit` cells, ending in `ellipsis` when cut."""
    limit = max(limit, 0)
    if line_cells(line) <= limit:
        return line
    room = max(limit - line_cells(ellipsis), 0)
    out: list[str] = []
    cells = 0
    active: list[str] = []
    for text, width in _tokens(line):
        if width < 0:
            _track(active, text)
            out.append(text)
            continue
        if cells + width > room:
            break
        out.append(text)
        cells += width
    if active:
        out.append(_RESET)
    if ellipsis and limit >= line_cells(ellipsis):
        out.append(ellipsis)
    return "".join(out)


def _ends_styled(line: str) -> bool:
    active: list[str] = []
    for text, width in _tokens(line):
        if width < 0:
            _track(active, text)
    return bool(active)


@dataclass
class _Drawn:
    """What is on the screen now: the region rows and where the cursor is among them."""

    cells: list[int]
    width: int
    cursor_row: int
    cursor_col: int


class Screen:
    """The terminal's single drawing owner while the shell runs; see the module docstring."""

    def __init__(
        self,
        term: ScreenTerminal,
        palette: PaletteLike,
        *,
        unicode: bool | None = None,
        assume_reflow: bool = True,
    ) -> None:
        self.term = term
        self.palette = palette
        self.unicode = term.can_encode("─…❯●└") if unicode is None else unicode
        self.assume_reflow = assume_reflow
        self.alternate = False
        self._transcript: list[tuple[str, str]] = []
        self._history_top: tuple[int, int] | None = None
        self._activity: list[str] = []
        self._footer = ""
        self._hint = ""
        self._composer: list[str] = []
        self._cursor: tuple[int, int] | None = None
        self._overlay: list[str] = []
        self._overlay_focus = False
        self._drawn: _Drawn | None = None
        self._cursor_visible = True
        self._closed = False
        self._plain_activity_key: str | None = None
        self._plain_footer = ""
        self._terminal_colors: TerminalColorsLike | None = None

    # Sizes

    @property
    def interactive(self) -> bool:
        return bool(self.term.interactive)

    def width(self) -> int:
        """Columns of the terminal (the selector and the editor size their lines from it)."""
        return self._term_width()

    def height(self) -> int:
        """Rows of the terminal."""
        return self._term_height()

    def columns(self) -> int:
        """Cells a row may use: one less than the terminal width (never below 1)."""
        return max(self._term_width() - 1, 1)

    def rows(self) -> int:
        """Rows the bottom region may use: one less than the terminal height (never below 1)."""
        return max(self._term_height() - 1, 1)

    def composer_room(self, overlay_rows: int = 0) -> int:
        """Composer rows that fit beside the current activity, footer and `overlay_rows`."""
        columns = self.columns()
        used = sum(len(wrap_line(line, columns)) for line in self._activity)
        used += 2 + (1 if self._footer or self._hint else 0) + max(overlay_rows, 0)
        return max(self.rows() - used, 1)

    def overlay_room(self) -> int:
        """Rows an overlay may take with the current composer and footer (at least 1)."""
        used = (1 if self._composer else 0) + (1 if self._footer or self._hint else 0)
        return max(self.rows() - used, 1)

    def overlay_rows(self, lines: Sequence[str]) -> int:
        """Rows `lines` take as an overlay at the current width."""
        columns = self.columns()
        return sum(len(wrap_line(clean_line(line), columns)) for line in lines)

    def overlay_fits(self, lines: Sequence[str]) -> bool:
        """Whether `lines` are shown whole as an overlay (nothing cut) at the current size."""
        return self.overlay_rows(lines) <= self.overlay_room()

    def _term_width(self) -> int:
        try:
            return max(int(self.term.width()), 1)
        except (OSError, ValueError):
            return 80

    def _term_height(self) -> int:
        try:
            return max(int(self.term.height()), 1)
        except (OSError, ValueError):
            return 24

    # Public drawing interface

    def set_alternate(self, enabled: bool) -> None:
        """Select an owned viewport without erasing the caller's main history."""
        if self._closed or not self.interactive or enabled == self.alternate:
            return
        self.release()
        self.alternate = enabled
        self._emit("\x1b[?1049h" if enabled else "\x1b[?1049l")
        self._drawn = None
        self._redraw()

    def _history_rows(self) -> tuple[list[str], list[tuple[int, int]]]:
        rows: list[str] = []
        anchors: list[tuple[int, int]] = []
        for index, (text, indent) in enumerate(self._transcript):
            wrapped = wrap_line(text, self.columns(), indent=indent)
            rows.extend(wrapped)
            anchors.extend((index, row) for row in range(len(wrapped)))
        return rows, anchors

    def _history_window(self, anchors: list[tuple[int, int]], room: int) -> int:
        last = max(len(anchors) - room, 0)
        if self._history_top is None:
            return last
        # Anchor to a logical transcript line across resize and incoming output.
        line, subrow = self._history_top
        matching = [i for i, anchor in enumerate(anchors) if anchor[0] == line]
        return min(matching[min(subrow, len(matching) - 1)], last) if matching else last

    def navigate_history(self, key: str) -> bool:
        """Page keys browse; Home/End are offered by the shell only on empty drafts."""
        if not self.alternate or key not in ("page_up", "page_down", "home", "end"):
            return False
        _, anchors = self._history_rows()
        rows, _ = self._layout()
        room = max(self.height() - len(rows) - 1, 1)
        top = self._history_window(anchors, room)
        last = max(len(anchors) - room, 0)
        if key == "end":
            self._history_top = None
        else:
            target = (
                0
                if key == "home"
                else max(top - max(room - 1, 1), 0)
                if key == "page_up"
                else min(top + max(room - 1, 1), last)
            )
            self._history_top = anchors[target] if anchors and target < last else None
        self._redraw()
        return True

    def reset_transcript(self) -> None:
        """Start the selected conversation's viewport without mixing previous chats."""
        self._transcript.clear()
        self._history_top = None
        if self.alternate:
            self._redraw()

    def _paint_viewport(self) -> str:
        """Rebuild all owned rows; never infer the host's reflow cursor position."""
        rows, cursor = self._layout()
        history, anchors = self._history_rows()
        room = max(self.height() - len(rows) - 1, 0)
        top = self._history_window(anchors, room)
        visible = history[top : top + room] if room else []
        state = (
            f"History {top + 1}-{top + len(visible)}/{len(history)}"
            if self._history_top is not None
            else f"Live {len(history)}/{len(history)}"
        )
        note = fit_line(state + " | PgUp/PgDn | empty draft: Home/End", self.columns())
        if self.height() > len(rows):
            visible.append(self.palette.paint(note, "text_secondary"))
        offset = len(visible)
        output = _HIDE + "\x1b[H\x1b[2J" + "\r\n".join(visible + rows)
        if cursor is not None:
            output += f"\x1b[{offset + cursor[0] + 1};{cursor[1] + 1}H" + _SHOW
        self._cursor_visible = cursor is not None
        self._drawn = None
        return output

    def print_block(self, lines: Sequence[str], *, indent: str = "") -> None:
        """Append permanent transcript lines (each written once, wrapped at the width).

        `indent` starts every row that the width forced to wrap, so a
        block of model text never reaches column 0 through a long line
        (the renderer wraps it first; this covers a later narrowing).
        """
        if not lines:
            return
        rows: list[str] = []
        columns = self.columns()
        cont = clean_line(indent)
        for line in lines:
            for part in line.replace("\r\n", "\n").split("\n"):
                cleaned = clean_line(part)
                self._transcript.append((cleaned, cont))
                if self.interactive:
                    rows.extend(wrap_line(cleaned, columns, indent=cont))
                else:
                    rows.append(cleaned + (_RESET if _ends_styled(cleaned) else ""))
        if not self.interactive:
            self._emit("".join(row + "\n" for row in rows))
            return
        if self.alternate:
            self._emit(self._paint_viewport())
            return
        if self._rewrapped():
            # The new lines are in the transcript already.
            self._emit(self._repaint_normal())
            return
        out = [self._erase()]
        out.append("".join(row + "\r\n" for row in rows))
        if not self._closed:
            out.append(self._draw())
        self._emit("".join(out))

    def set_activity(self, lines: Sequence[str] | None, *, key: str | None = None) -> None:
        """Set or clear (None or empty) the ephemeral activity region.

        On a plain terminal the lines are printed only when `key`
        (default: the text of the lines) differs from the last printed
        activity; clearing the activity forgets the key.
        """
        new = [clean_line(line) for line in lines or ()]
        if not self.interactive:
            if not new:
                self._plain_activity_key = None
                self._activity = []
                return
            mark = key if key is not None else "\n".join(new)
            if mark != self._plain_activity_key:
                self._plain_activity_key = mark
                self._emit("".join(_plain(line) + "\n" for line in new))
            self._activity = new
            return
        if new == self._activity and self._drawn is not None:
            return
        self._activity = new
        self._redraw()

    def set_footer(self, text: str, *, hint: str = "") -> None:
        """Set the live footer: `text` on the left, `hint` right-aligned when there is room."""
        text = clean_line(text)
        hint = clean_line(hint)
        if (text, hint) == (self._footer, self._hint):
            return
        self._footer = text
        self._hint = hint
        if self.interactive:
            self._redraw()

    def draw_bottom(
        self,
        composer_lines: Sequence[str] | None = None,
        cursor_row: int | None = None,
        cursor_col: int | None = None,
        overlay_lines: Sequence[str] | None = None,
    ) -> None:
        """Draw the bottom region at the current size.

        `composer_lines` are the rows of the input area, already laid out
        one column narrower than the terminal; `cursor_row` and
        `cursor_col` (cells) place the cursor among them, and without
        them the cursor is hidden. `composer_lines=None` keeps the
        composer and cursor drawn last. `overlay_lines` (the slash
        palette) are drawn under the composer; the cursor stays in the
        composer.
        """
        if composer_lines is not None:
            self._composer = [clean_line(line) for line in composer_lines]
            if cursor_row is not None and self._composer:
                row = min(max(cursor_row, 0), len(self._composer) - 1)
                self._cursor = (row, max(cursor_col or 0, 0))
            else:
                self._cursor = None
        elif cursor_row is not None and self._composer:
            row = min(max(cursor_row, 0), len(self._composer) - 1)
            self._cursor = (row, max(cursor_col or 0, 0))
        self._overlay = [clean_line(line) for line in overlay_lines or ()]
        self._overlay_focus = False
        if not self.interactive:
            if self._footer and self._footer != self._plain_footer:
                self._plain_footer = self._footer
                self._emit(_plain(self._footer) + "\n")
            return
        self._redraw()

    def set_overlay(self, lines: Sequence[str] | None, *, focus: bool = True) -> None:
        """Show (or close, with None) an overlay such as a selector, keeping the composer.

        With `focus` the overlay has the input focus and the composer's
        cursor is hidden while it is open.
        """
        self._overlay = [clean_line(line) for line in lines or ()]
        self._overlay_focus = focus and bool(self._overlay)
        if self.interactive:
            self._redraw()

    def set_terminal_colors(self, colors: TerminalColorsLike | None) -> None:
        """Set the terminal's colours (one of the edition's themes) or, with None, give back its own.

        Written straight to the terminal, never through `clean_line`, and
        only on an interactive terminal. `close` gives the colours back.
        A process killed without running code leaves them set (ADR 0032).
        """
        if not self.interactive or self._closed or colors == self._terminal_colors:
            return
        if colors is None:
            text = _TERMINAL_RESET
        else:
            text = terminal_colors_sequence(colors)
        self._terminal_colors = colors
        self._emit(text)

    def on_resize(self) -> None:
        """Redraw the region at the new terminal size (see the module docstring)."""
        if self.interactive:
            self._redraw()

    def release(self) -> None:
        """Erase the region and forget it; the next draw starts where the cursor is."""
        if self.interactive and self._drawn is not None:
            self._emit(self._erase() + self._show_cursor())

    @contextlib.contextmanager
    def suspended(self) -> Iterator[None]:
        """Erase the region while another writer prints; draw it again afterwards.

        The other writer must end its output at the start of a row.
        """
        self.release()
        try:
            yield
        finally:
            if self.interactive and not self._closed:
                self._redraw()

    def close(self) -> None:
        """Erase the region, reset styles and show the cursor. Safe to call twice."""
        if self._closed:
            return
        self._closed = True
        if not self.interactive:
            return
        out = self._erase() if self._drawn is not None else ""
        if self._terminal_colors is not None:
            self._terminal_colors = None
            out += _TERMINAL_RESET
        if self.alternate:
            self.alternate = False
            out += "\x1b[?1049l"
        self._cursor_visible = True
        # No style code at all when the palette paints none (NO_COLOR).
        reset = _RESET if _paints(self.palette) else ""
        self._emit(out + reset + _SHOW)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    # Drawing

    def _emit(self, text: str) -> None:
        if text:
            self.term.write(text)
            self.term.flush()

    def _redraw(self) -> None:
        if self._closed:
            return
        if self.alternate:
            self._emit(self._paint_viewport())
            return
        if self._rewrapped():
            self._emit(self._repaint_normal())
            return
        self._emit(self._erase() + self._draw())

    def _rewrapped(self) -> bool:
        """The width changed since the region was drawn on a terminal that rewraps.

        The terminal then rewrapped the old region and may have pushed its
        rows into the scrollback, where no erase reaches them (DESIGN.md
        20.6).
        """
        drawn = self._drawn
        return drawn is not None and self.assume_reflow and drawn.width != self._term_width()

    def _repaint_normal(self) -> str:
        """Clear screen and scrollback, print the transcript at the new width, then the region.

        The scrollback the terminal held before ulak started is cleared
        too; the transcript of this shell is printed again in full.
        """
        self._drawn = None
        columns = self.columns()
        rows: list[str] = []
        for text, indent in self._transcript:
            rows.extend(wrap_line(text, columns, indent=indent))
        out = "\x1b[H\x1b[2J\x1b[3J" + "".join(row + "\r\n" for row in rows)
        if not self._closed:
            out += self._draw()
        return out

    def _erase(self) -> str:
        """Move to the first row of the drawn region and erase to the end of the screen."""
        drawn = self._drawn
        if drawn is None:
            return ""
        self._drawn = None
        width = self._term_width()
        if width == drawn.width or not self.assume_reflow:
            up = drawn.cursor_row
        else:
            up = sum(_rows_at(cells, width) for cells in drawn.cells[: drawn.cursor_row])
            up += drawn.cursor_col // width
        return (f"\x1b[{up}A" if up else "") + "\r" + _ERASE_DOWN

    def _show_cursor(self) -> str:
        if self._cursor_visible:
            return ""
        self._cursor_visible = True
        return _SHOW

    def _draw(self) -> str:
        """Draw the region from the start of the current row; record what was drawn."""
        rows, cursor = self._layout()
        if not rows:
            self._drawn = None
            return self._show_cursor()
        # Hidden while drawing, always: leaving raw mode shows the cursor
        # again (Terminal.restore_output, DESIGN.md 20.6) without telling
        # the screen, so `_cursor_visible` can be stale here.
        out: list[str] = [_HIDE]
        out.append("\r\n".join(rows))
        last = len(rows) - 1
        cells = [line_cells(row) for row in rows]
        if cursor is None:
            self._cursor_visible = False
            target = (last, cells[last])
        else:
            target = cursor
            up = last - cursor[0]
            if up:
                out.append(f"\x1b[{up}A")
            out.append("\r")
            if cursor[1]:
                out.append(f"\x1b[{cursor[1]}C")
            out.append(_SHOW)
            self._cursor_visible = True
        self._drawn = _Drawn(cells, self._term_width(), target[0], target[1])
        return "".join(out)

    def _layout(self) -> tuple[list[str], tuple[int, int] | None]:
        """The region rows that fit and the cursor (row, cell) among them, if shown."""
        columns = self.columns()
        budget = self.rows()
        if self.alternate and not self._overlay:
            # Keep one history row and its position bar, even beside a tall card.
            budget = max(self.height() - 2, 1)
        activity = [row for line in self._activity for row in wrap_line(line, columns)]
        overlay = [row for line in self._overlay for row in wrap_line(line, columns)]
        composer = [fit_line(line, columns) for line in self._composer]
        footer = self._footer_row(columns) if (self._footer or self._hint) else None
        cursor = None if self._overlay_focus else self._cursor
        has_composer = bool(composer)

        # Grant rows in priority order until the budget is spent.
        left = budget
        comp_n = 0
        if has_composer:
            comp_n = 1
            left -= 1

        def grant(wanted: int) -> int:
            nonlocal left
            given = max(min(wanted, left), 0)
            left -= given
            return given

        overlay_n = grant(len(overlay))
        footer_n = grant(1 if footer is not None else 0)
        activity_n = grant(min(len(activity), 1))
        comp_n += grant(len(composer) - comp_n)
        activity_n += grant(len(activity) - activity_n)
        bottom_sep = grant(1 if has_composer else 0)
        top_sep = grant(1 if has_composer else 0)

        rows: list[str] = list(activity[:activity_n])
        separator = self.palette.paint(("─" if self.unicode else "-") * columns, "border")
        if top_sep:
            rows.append(separator)
        shown_cursor: tuple[int, int] | None = None
        if has_composer:
            anchor = cursor[0] if cursor is not None else 0
            first = min(max(anchor - comp_n + 1, 0), len(composer) - comp_n)
            if cursor is not None:
                shown_cursor = (len(rows) + anchor - first, min(cursor[1], columns))
            rows.extend(composer[first : first + comp_n])
        if bottom_sep:
            rows.append(separator)
        if overlay_n < len(overlay) and overlay_n:
            # Never cut silently: the last row left says how much is not shown.
            hidden = len(overlay) - overlay_n + 1
            note = f"{'…' if self.unicode else '...'} {hidden} more rows not shown"
            rows.extend(overlay[: overlay_n - 1])
            rows.append(self.palette.paint(fit_line(note, columns), "text_secondary"))
        else:
            rows.extend(overlay[:overlay_n])
        if footer_n and footer is not None:
            rows.append(footer)
        return rows, shown_cursor

    def _footer_row(self, columns: int) -> str:
        ellipsis = "…" if self.unicode else "."
        text = self._footer
        hint = self._hint
        if hint:
            gap = columns - line_cells(text) - line_cells(hint)
            if not text:
                return fit_line(hint, columns, ellipsis=ellipsis)
            if gap >= 2:
                return text + " " * gap + hint
        return fit_line(text, columns, ellipsis=ellipsis)


def _rows_at(cells: int, width: int) -> int:
    """Rows a hard line of `cells` cells takes on a terminal `width` cells wide that rewraps."""
    if cells <= 0:
        return 1
    return -(-cells // max(width, 1))


def _plain(line: str) -> str:
    """A line for a plain terminal: styles reset at its end when they are left open."""
    return line + (_RESET if _ends_styled(line) else "")

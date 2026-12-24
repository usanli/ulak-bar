"""The composer of the ulak shell: the prompt line editor (tasks U1 and U2).

`LineEditor.read_line()` reads one message from the user on a terminal in
raw mode: cursor movement, backspace and delete, Home and End, history on
Up and Down, a multi-line paste kept as one message, the slash command
palette and the sub-selectors of commands (spec 14 and 15).

Drawing: with a `screen` (ulak/cli/screen.py, the shell's case) the editor
never writes to the terminal itself. Every key press lays out the composer
rows (the prompt and the text, or a dim placeholder while the text is
empty) and the overlay rows (the palette, or a hint), and hands them to
`screen.draw_bottom(composer_lines, cursor_row, cursor_col, overlay_lines)`;
the screen owns the bottom region and keeps it out of the scrollback. When
the line is submitted the composer is drawn empty: the shell shows an
accepted message once, as a user block, so a message that is refused (a
turn still open, a redaction block) never appears as sent (spec 10.1).

Without a screen (a caller that has none) the editor draws its rows below
the cursor itself, as in task U1, and on submit leaves the whole text on
the screen once.

Rows are broken explicitly one column before the terminal width: nothing
is written in the last column, because terminals disagree on what happens
there (xterm waits with the wrap until the next character; the Windows
console without DISABLE_NEWLINE_AUTO_RETURN moves to the next row at
once). A text taller than the room the screen leaves is not drawn whole
while editing: the rows around the cursor are drawn, with a line saying how
many rows are hidden above and below.

What the user typed or pasted is shown, never executed as terminal
control: C0 controls appear as `^X`, DEL as `^?`, C1 controls and the
bidirectional controls as `<U+XXXX>`. The returned text is what was typed.

The palette (spec 14.1) opens while the text starts with "/" and has no
space: two columns (the command with its argument hint, and its help
line), at most `POPUP_ROWS` rows around the selection, and a line with the
position and the keys. Up and Down move the selection and leave the
history alone; Tab completes the selected command without running it (with
a space when it takes arguments); Esc closes the palette and keeps the
draft and the cursor. Enter:

- on a bare "/" that was not navigated: submits "/" (the shell explains);
- on a command with a sub-selector (`slash.Command.selector`), typed or
  selected: opens the selector that `pickers(name)` returns (ulak/cli/
  selector.py) and submits the choice as a command line (`/mode auto`);
  `/undo` has a default selector whose first option keeps everything;
- on a destructive command (`slash.Command.destructive`: `/new`, `/quit`)
  reached by navigation, by a prefix, by Tab completion or from the
  history: asks first with a selector whose first option cancels; only
  the whole name typed by hand and Enter runs it;
- on any other command: submits it.

A cancelled selector returns to the composer with the draft, the cursor
and the palette as they were. The Enter that opened a selector is consumed
by the editor; the selector reads its own keys, and the selectors of
destructive commands drop keys typed before they appeared, so one key
press never acts twice (a buffered Enter does not confirm).

When the terminal is not interactive (stdin or stdout is not a tty, or
TERM=dumb) the editor falls back to `Terminal.read_line`.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from typing import Protocol

from ulak.cli import slash
from ulak.cli.selector import (
    Painter,
    Picker,
    SelectorScreen,
    cell_width,
    confirm_picker,
    run_picker,
    truncate,
    undo_picker,
)

__all__ = ["POPUP_ROWS", "EditorScreen", "LineEditor", "Pickers"]

POPUP_ROWS = 8
"""The slash palette shows at most this many commands at a time."""

_CTRL_C_HINT = "Press Ctrl+C again to quit"
_MIN_DESCRIPTION = 24
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_78]")
_ERASE_DOWN = "\x1b[J"
_RESET = "\x1b[0m"
_BIDI = frozenset("\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")

Completer = Callable[[str], list[tuple[str, str]]]
Pickers = Callable[[str], "Picker | None"]
"""The shell's sub-selector for a command name (without the slash), or None."""


class EditorKey(Protocol):
    """What the editor needs from `ulak.cli.term.Key`."""

    @property
    def name(self) -> str: ...

    @property
    def char(self) -> str: ...


class EditorTerminal(Protocol):
    """What the editor needs from `ulak.cli.term.Terminal`."""

    @property
    def interactive(self) -> bool: ...

    @property
    def color(self) -> bool: ...

    def width(self) -> int: ...

    def height(self) -> int: ...

    def write(self, text: str) -> None: ...

    def flush(self) -> None: ...

    def read_key(self, timeout: float | None) -> EditorKey | None: ...

    def raw(self) -> AbstractContextManager[object]: ...

    def read_line(self, prompt: str) -> str | None: ...


class EditorScreen(SelectorScreen, Protocol):
    """What the editor needs from `ulak.cli.screen.Screen` (only `draw_bottom`).

    Used when present: `width()`, `composer_room(overlay_rows)`, `palette`,
    `unicode` and `set_overlay(lines)`.
    """


def _display(char: str) -> str:
    """What the editor shows for one character of the text (never a control)."""
    if char == "\t":
        return "    "
    code = ord(char)
    if code < 32:
        return "^" + chr(code + 64)
    if code == 127:
        return "^?"
    if 0x80 <= code <= 0x9F or char in _BIDI:
        return f"<U+{code:04X}>"
    return char


def _normalise_paste(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


class _Layout:
    """Lays out tokens in rows of at most `width` columns, breaking them explicitly."""

    def __init__(self, width: int) -> None:
        self.width = width
        self.col = 0
        self.rows: list[list[str]] = [[]]
        self._wrapped = False

    @property
    def row(self) -> int:
        return len(self.rows) - 1

    def lines(self) -> list[str]:
        return ["".join(row) for row in self.rows]

    def _break(self) -> None:
        self.rows.append([])
        self.col = 0

    def newline(self) -> None:
        if not self._wrapped:
            self._break()
        self._wrapped = False

    def put(self, shown: str) -> None:
        """Write one displayed unit (a character, "^X" or the spaces of a tab)."""
        for char in shown:
            width = cell_width(char)
            if width and self.col + width > self.width:
                self._break()
            self.rows[-1].append(char)
            self.col += width
            self._wrapped = False
            if self.col >= self.width:
                self._break()
                self._wrapped = True

    @property
    def at_row_start(self) -> bool:
        """True right after a break caused by a full row (the cursor is already below)."""
        return self._wrapped

    def escape(self, sequence: str) -> None:
        self.rows[-1].append(sequence)


class _Plain:
    def paint(self, text: str, role: str, *, bold: bool = False, italic: bool = False) -> str:
        return text


class _Basic:
    """Bold and dim only: for a colour terminal when no theme palette was given."""

    def paint(self, text: str, role: str, *, bold: bool = False, italic: bool = False) -> str:
        if not text:
            return text
        if role in ("text_secondary", "border"):
            return f"\x1b[2m{text}{_RESET}"
        if bold or role in ("selection_marker", "accent", "tool_name"):
            return f"\x1b[1m{text}{_RESET}"
        return text


class _DirectBottom:
    """Draws the composer and overlay below the cursor when the editor has no screen."""

    def __init__(self, term: EditorTerminal) -> None:
        self.term = term
        self._rows_above = 0

    def draw_bottom(
        self,
        composer_lines: Sequence[str],
        cursor_row: int,
        cursor_col: int,
        overlay_lines: Sequence[str],
    ) -> None:
        out: list[str] = []
        if self._rows_above:
            out.append(f"\x1b[{self._rows_above}A")
        out.append("\r" + _ERASE_DOWN)
        lines = list(composer_lines) + list(overlay_lines)
        out.append("\r\n".join(lines))
        up = len(lines) - 1 - cursor_row
        if up > 0:
            out.append(f"\x1b[{up}A")
        out.append("\r")
        if cursor_col:
            out.append(f"\x1b[{cursor_col}C")
        self._rows_above = cursor_row
        self.term.write("".join(out))
        self.term.flush()

    def finish(self, rows: Sequence[str], at_row_start: bool) -> None:
        """Write all `rows` once and move below them (the submitted text stays)."""
        out: list[str] = []
        if self._rows_above:
            out.append(f"\x1b[{self._rows_above}A")
        out.append("\r" + _ERASE_DOWN)
        out.append("\r\n".join(rows))
        if not at_row_start:
            out.append("\r\n")
        self._rows_above = 0
        self.term.write("".join(out))
        self.term.flush()


class LineEditor:
    """Reads one message at the shell prompt; see the module docstring.

    `prompt` and `placeholder` may be changed between calls of `read_line`.
    `palette` styles the palette and the placeholder (default:
    `screen.palette`, else bold and dim on a colour terminal). `pickers`
    gives the sub-selector of a command whose current value the shell
    knows (`/mode`, `/approval`, `/theme`).
    """

    def __init__(
        self,
        term: EditorTerminal,
        prompt: str,
        completer: Completer,
        history: list[str],
        *,
        screen: EditorScreen | None = None,
        palette: Painter | None = None,
        pickers: Pickers | None = None,
        placeholder: str = "",
        on_key: Callable[[EditorKey, str], bool] | None = None,
        draft: str = "",
    ) -> None:
        self.term = term
        # The text the composer opens with (a message `/rewind` gave back).
        self.draft = draft
        self.prompt = prompt
        self.completer = completer
        self.history = history
        self.placeholder = placeholder
        self.pickers = pickers
        # Called with a key and the draft before the editor handles it; True
        # means the shell handled it (Alt+V, a pasted image path, Backspace
        # on an empty draft that removes an attachment; ADR 0034).
        self.on_key = on_key
        self._palette = palette
        self._direct = _DirectBottom(term) if screen is None else None
        self._screen: EditorScreen = screen if screen is not None else self._direct  # type: ignore[assignment]
        self._text = ""
        self._cursor = 0
        self._scratch: list[str] = []
        self._index = 0
        self._selected = 0
        self._navigated = False
        # The text came from Tab completion or the history, not from typing.
        self._filled = False
        self._dismissed = False
        self._matches: list[tuple[str, str]] = []
        self._hint = ""
        self._ctrl_c = False

    # Public

    def read_line(self) -> str | None:
        """One message, or None for Ctrl+D on an empty line, Ctrl+C twice or end of input."""
        if not self.term.interactive:
            return self._read_plain()
        self._text = ""
        self._cursor = 0
        self._scratch = list(self.history) + [""]
        self._index = len(self.history)
        self._hint = ""
        self._ctrl_c = False
        self._filled = False
        self._reset_popup()
        if self.draft:
            self._set_text(self.draft, len(self.draft))
        with self.term.raw():
            self._redraw()
            result = self._loop()
            self._finish()
        if result is not None:
            self._remember(result)
        return result

    # Plain fallback

    def _read_plain(self) -> str | None:
        interrupted = False
        while True:
            try:
                line = self.term.read_line(self.prompt)
            except KeyboardInterrupt:
                if interrupted:
                    self.term.write("\n")
                    self.term.flush()
                    return None
                interrupted = True
                self.term.write("\n" + _CTRL_C_HINT + "\n")
                self.term.flush()
                continue
            if line is not None:
                self._remember(line)
            return line

    # Main loop

    def _loop(self) -> str | None:
        while True:
            key = self.term.read_key(None)
            if key is None:
                return None
            name = key.name
            if name != "ctrl_c":
                self._ctrl_c = False
                self._hint = ""
            if (
                self.on_key is not None
                and name in ("alt_v", "paste", "backspace", "page_up", "page_down", "home", "end")
                and not self._matches
                and self.on_key(key, self._text)
            ):
                self._redraw()
                continue
            if name == "enter":
                submitted = self._enter()
                if submitted is not None:
                    return submitted
            elif name == "ctrl_c":
                if self._ctrl_c:
                    self._hint = ""
                    return None
                self._ctrl_c = True
                self._hint = _CTRL_C_HINT
                self._set_text("", 0)
            elif name == "ctrl_d":
                if not self._text:
                    return None
                self._delete_forward()
            else:
                self._edit(name, key.char)
            self._redraw()

    def _enter(self) -> str | None:
        """The line to submit, or None to go on editing (a selector was cancelled)."""
        text = self._text
        if self._matches:
            name = self._matches[self._selected][0]
            if not self._navigated and len(text) <= 1:
                return text
            exact = text.lower() == name.lower() and not self._filled
            return self._command(name, exact=exact)
        stripped = text.strip()
        if stripped.startswith("/") and not any(char.isspace() for char in stripped):
            command = slash.find(stripped)
            if command is not None and (command.selector or (command.destructive and self._filled)):
                return self._command("/" + command.name, exact=not self._filled)
        return text

    def _command(self, name: str, *, exact: bool) -> str | None:
        """Enter on command `name`: open its selector or confirmation, or submit it."""
        command = slash.find(name)
        if command is None:
            return name
        picker: Picker | None = None
        if command.selector:
            picker = self._picker(command.name)
        if picker is None and command.destructive and not exact:
            picker = confirm_picker(command.name)
        if picker is None:
            return name
        return self._open(picker)

    def _picker(self, name: str) -> Picker | None:
        if self.pickers is not None:
            found = self.pickers(name)
            if found is not None:
                return found
        if name == "undo":
            return undo_picker()
        return None

    def _open(self, picker: Picker) -> str | None:
        """Run `picker` under the composer; the line to submit, or None (cancelled)."""
        width = self._layout_width()
        rows, (row, col) = self._composer_rows(width)
        rows, row = self._visible(rows, row, self._composer_room(0), width)
        self._screen.draw_bottom(rows, row, col, [])
        return run_picker(
            self._screen,
            self.term.read_key,
            picker,
            composer_lines=rows,
            cursor=(row, col),
            unicode=self._unicode(),
            palette=self._painter(),
        )

    def _edit(self, name: str, char: str) -> None:
        if name == "char" and char:
            self._insert(char)
        elif name == "paste" and char:
            self._insert(_normalise_paste(char))
        elif name == "backspace":
            if self._cursor > 0:
                text = self._text
                self._set_text(text[: self._cursor - 1] + text[self._cursor :], self._cursor - 1)
        elif name == "delete":
            self._delete_forward()
        elif name == "left":
            self._cursor = max(self._cursor - 1, 0)
        elif name == "right":
            self._cursor = min(self._cursor + 1, len(self._text))
        elif name == "home":
            self._cursor = self._text.rfind("\n", 0, self._cursor) + 1
        elif name == "end":
            end = self._text.find("\n", self._cursor)
            self._cursor = len(self._text) if end < 0 else end
        elif name == "tab":
            self._tab()
        elif name == "esc":
            if self._matches:
                self._dismissed = True
                self._matches = []
        elif name == "up":
            self._up()
        elif name == "down":
            self._down()

    def _tab(self) -> None:
        if not self._matches:
            return
        name = self._matches[self._selected][0]
        command = slash.find(name)
        completed = name + " " if command is None or command.args else name
        self._set_text(completed, len(completed))
        # Enter after a completion is not a typed command: /new and /quit ask.
        self._filled = True

    def _up(self) -> None:
        if self._matches:
            self._selected = (self._selected - 1) % len(self._matches)
            self._navigated = True
            return
        start = self._text.rfind("\n", 0, self._cursor) + 1
        if start > 0:
            previous = self._text.rfind("\n", 0, start - 1) + 1
            column = self._cursor - start
            self._cursor = min(previous + column, start - 1)
            return
        self._recall(self._index - 1)

    def _down(self) -> None:
        if self._matches:
            self._selected = (self._selected + 1) % len(self._matches)
            self._navigated = True
            return
        end = self._text.find("\n", self._cursor)
        if end >= 0:
            start = self._text.rfind("\n", 0, self._cursor) + 1
            column = self._cursor - start
            following = self._text.find("\n", end + 1)
            limit = len(self._text) if following < 0 else following
            self._cursor = min(end + 1 + column, limit)
            return
        self._recall(self._index + 1)

    def _recall(self, index: int) -> None:
        if index < 0 or index >= len(self._scratch):
            return
        self._scratch[self._index] = self._text
        self._index = index
        text = self._scratch[index]
        self._set_text(text, len(text))
        self._filled = True

    def _insert(self, text: str) -> None:
        cursor = self._cursor
        self._set_text(self._text[:cursor] + text + self._text[cursor:], cursor + len(text))

    def _delete_forward(self) -> None:
        if self._cursor < len(self._text):
            text = self._text
            self._set_text(text[: self._cursor] + text[self._cursor + 1 :], self._cursor)

    def _set_text(self, text: str, cursor: int) -> None:
        changed = text != self._text
        self._text = text
        self._cursor = cursor
        if changed:
            self._filled = False
            self._reset_popup()
            self._scratch[self._index] = text

    def _remember(self, text: str) -> None:
        if text.strip() and (not self.history or self.history[-1] != text):
            self.history.append(text)

    # Slash palette

    def _reset_popup(self) -> None:
        self._selected = 0
        self._navigated = False
        self._dismissed = False
        self._matches = self._compute_matches()

    def _compute_matches(self) -> list[tuple[str, str]]:
        text = self._text
        if not text.startswith("/") or any(char.isspace() for char in text):
            return []
        return list(self.completer(text))

    def _palette_rows(self, room: int) -> int:
        return max(min(POPUP_ROWS, room), 1)

    def _palette_lines(self, width: int) -> list[str]:
        """The palette: one row per command in two columns, then position and keys."""
        matches = self._matches
        if not matches:
            return []
        painter = self._painter()
        unicode = self._unicode()
        marker = "\u276f " if unicode else "> "
        # Rows left for the list: the screen less the composer row, the hint and some margin.
        rows = self._palette_rows(self._height() - 8)
        first = 0
        if len(matches) > rows:
            first = min(max(self._selected - rows + 1, 0), len(matches) - rows)
        shown = matches[first : first + rows]
        # The command column is as wide as the rows shown, so one long hint
        # elsewhere in the list does not cut the descriptions on this page.
        lefts = [name + (" " + hint if (hint := self._hint_for(name)) else "") for name, _ in shown]
        left_width = min(max(cell_width(left) for left in lefts), max(width // 2, 12))
        if width - 4 - left_width < _MIN_DESCRIPTION:
            # Narrow: the argument hints go before the descriptions do.
            lefts = [name for name, _ in shown]
            left_width = min(max(cell_width(left) for left in lefts), max(width // 2, 12))
        description_room = width - 2 - left_width - 2
        lines: list[str] = []
        for offset, (name, description) in enumerate(shown):
            selected = first + offset == self._selected
            left = truncate(lefts[offset], min(left_width, width - 2))
            shown_name, shown_hint = left[: len(name)], left[len(name) :]
            row = painter.paint(marker, "selection_marker") if selected else "  "
            row += painter.paint(shown_name, "text_primary", bold=selected)
            if shown_hint:
                row += painter.paint(shown_hint, "text_secondary")
            if description_room >= 8 and description:
                row += " " * (left_width - cell_width(left) + 2)
                row += painter.paint(truncate(description, description_room), "text_secondary")
            lines.append(row)
        dot = " \u00b7 " if unicode else " - "
        parts = ["Tab complete", "Enter choose", "Esc close"]
        if len(matches) > rows:
            parts.insert(0, f"{self._selected + 1}/{len(matches)}")
        lines.append(painter.paint(truncate("  " + dot.join(parts), width), "text_secondary"))
        return lines

    @staticmethod
    def _hint_for(name: str) -> str:
        command = slash.find(name)
        return command.args if command is not None else ""

    # Drawing

    def _layout_width(self) -> int:
        # One column less than the terminal: see the module docstring.
        source = getattr(self._screen, "width", None)
        try:
            width = int(source()) if callable(source) else int(self.term.width())
        except (OSError, ValueError, TypeError):
            width = 80
        return max(width - 1, 4)

    def _height(self) -> int:
        source = getattr(self._screen, "height", None)
        try:
            height = int(source()) if callable(source) else int(self.term.height())
        except (AttributeError, OSError, ValueError, TypeError):
            return 24
        return max(height, 3)

    def _composer_room(self, overlay_rows: int) -> int:
        room = getattr(self._screen, "composer_room", None)
        if callable(room):
            try:
                return max(int(room(overlay_rows)), 1)
            except (OSError, ValueError, TypeError):
                pass
        return max(self._height() - 1 - overlay_rows, 1)

    def _painter(self) -> Painter:
        if self._palette is not None:
            return self._palette
        found = getattr(self._screen, "palette", None)
        if found is not None and callable(getattr(found, "paint", None)):
            return found  # type: ignore[no-any-return]
        return _Basic() if self.term.color else _Plain()

    def _unicode(self) -> bool:
        own = getattr(self._screen, "unicode", None)
        if isinstance(own, bool):
            return own
        can_encode = getattr(self.term, "can_encode", None)
        if callable(can_encode):
            try:
                return bool(can_encode("\u276f\u2713\u00b7"))
            except (LookupError, TypeError):
                return False
        return True

    def _composer_rows(self, width: int) -> tuple[list[str], tuple[int, int]]:
        """The composer rows at `width` and the cursor position among them."""
        layout = _Layout(width)
        self._lay_prompt(layout)
        cursor_pos = (layout.row, layout.col)
        for index, char in enumerate(self._text):
            if index == self._cursor:
                cursor_pos = (layout.row, layout.col)
            if char == "\n":
                layout.newline()
            else:
                layout.put(_display(char))
        if self._cursor >= len(self._text):
            cursor_pos = (layout.row, layout.col)
        if not self._text and self.placeholder and layout.col < width:
            hint = truncate(self.placeholder.replace("\n", " "), width - layout.col)
            layout.escape(self._painter().paint(hint, "text_secondary"))
        return layout.lines(), cursor_pos

    def _redraw(self) -> None:
        width = self._layout_width()
        rows, (cursor_row, cursor_col) = self._composer_rows(width)
        extra = self._palette_lines(width)
        if self._hint:
            extra.append(self._painter().paint(truncate(self._hint, width), "text_secondary"))
        shown, cursor_row = self._visible(rows, cursor_row, self._composer_room(len(extra)), width)
        self._screen.draw_bottom(shown, cursor_row, cursor_col, extra)

    def _visible(
        self, rows: list[str], cursor_row: int, room: int, width: int
    ) -> tuple[list[str], int]:
        """The rows that fit in `room` screen rows around the cursor, and its row among them."""
        room = max(room, 1)
        if len(rows) <= room:
            return rows, cursor_row
        markers = room >= 3
        content = room - 2 if markers else room
        first = min(max(cursor_row - content + 1, 0), len(rows) - content)
        if markers and (first == 0 or first + content >= len(rows)):
            # Only one marker is needed at an end: its row holds text.
            content = room - 1
            first = min(max(cursor_row - content + 1, 0), len(rows) - content)
        shown = rows[first : first + content]
        cursor_row -= first
        if not markers:
            return shown, cursor_row
        above = first
        below = len(rows) - first - content
        result: list[str] = []
        if above:
            result.append(self._marker(f"({above} more rows above)", width))
            cursor_row += 1
        result.extend(shown)
        if below:
            result.append(self._marker(f"({below} more rows below)", width))
        return result, cursor_row

    def _marker(self, text: str, width: int) -> str:
        return self._painter().paint(truncate(text, width), "text_secondary")

    def _lay_prompt(self, layout: _Layout) -> None:
        position = 0
        prompt = self.prompt
        for match in _ANSI.finditer(prompt):
            self._lay_plain(layout, prompt[position : match.start()])
            layout.escape(match.group(0))
            position = match.end()
        self._lay_plain(layout, prompt[position:])

    @staticmethod
    def _lay_plain(layout: _Layout, text: str) -> None:
        for char in text:
            if char == "\n":
                layout.newline()
            else:
                layout.put(_display(char))

    def _finish(self) -> None:
        """Leave the composer: empty on a screen, the whole text once without one."""
        self._matches = []
        self._hint = ""
        width = self._layout_width()
        if self._direct is not None:
            layout = _Layout(width)
            self._lay_prompt(layout)
            self._lay_plain(layout, self._text)
            self._direct.finish(layout.lines(), layout.at_row_start)
            return
        layout = _Layout(width)
        self._lay_prompt(layout)
        self._screen.draw_bottom(layout.lines(), layout.row, layout.col, [])

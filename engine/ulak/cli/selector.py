"""The sub-selector of the shell: one choice from a short list (task U2).

`select(screen, read_key, title, options, current, help_line)` draws a
list in the overlay of the bottom area through `screen.draw_bottom` (the
screen is the only writer to the terminal, ulak/cli/screen.py), reads keys
until the user chooses or cancels, removes the overlay and returns the
chosen value, or None when the user cancelled.

Keys: Up and Down move the focus (wrapping, skipping disabled options),
Home and End go to the first and last option, a digit 1 to 9 moves the
focus to that option, Enter chooses the focused option, Esc, Ctrl+C,
Ctrl+D and the end of input cancel. Every other key is ignored. One key
is read per action, so the Enter that chose an option is never seen by
whoever reads keys next (spec 14.1: a key event is consumed once).

Two marks are kept apart (spec 14.3): the focus arrow on the row the user
is on, and a check mark (`(current)` without Unicode) on the value in
effect now. A disabled option stays visible with `locked:` and its reason
and cannot get the focus.

`Picker` bundles what the shell's sub-selectors need (spec 9.3, 9.4, 7.2,
14.1): `mode_picker`, `approval_picker`, `theme_picker`, `undo_picker` and
`confirm_picker` build them, `run_picker` runs one and returns the command
line to submit (`/mode auto`), or None.

Width: the selector never writes in the last column of the terminal and
lays its rows out again on every key, so a resize is followed. When the
description column gets too narrow the descriptions move below their
option. When the list does not fit the height, the rows around the focus
are shown with a line naming how many are hidden.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

from ulak.cli import theme
from ulak.cli.i18n import tr

__all__ = [
    "HELP_LINE",
    "THEME_CHOICES",
    "Option",
    "Painter",
    "Picker",
    "SelectorKey",
    "SelectorScreen",
    "approval_picker",
    "cell_width",
    "confirm_picker",
    "mode_picker",
    "run_picker",
    "select",
    "theme_picker",
    "truncate",
    "undo_picker",
    "wrap",
]

HELP_LINE = "Enter select \u00b7 Esc cancel"
"""The key hint under every selector."""

THEME_CHOICES: tuple[tuple[str, str, str], ...] = theme.THEME_CHOICES
"""(value, label, description) of each theme; the values are the keys of theme.THEMES."""

# Rows of the bottom area that are not the overlay: the activity region may
# be empty, so this keeps the composer, its two separators, the footer and
# one spare row on the screen.
_BOTTOM_RESERVE = 6
# A terminal without Unicode shows Turkish letters as their plain Latin ones.
_TURKISH_ASCII = str.maketrans(
    "\u00e7\u011f\u0131\u00f6\u015f\u00fc\u00c7\u011e\u0130\u00d6\u015e\u00dc",
    "cgiosuCGIOSU",
)
_MIN_DESCRIPTION_COLUMN = 24
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_78]")


class SelectorKey(Protocol):
    """What the selector needs from `ulak.cli.term.Key`."""

    @property
    def name(self) -> str: ...

    @property
    def char(self) -> str: ...


ReadKey = Callable[[float | None], SelectorKey | None]


class SelectorScreen(Protocol):
    """What the selector needs from `ulak.cli.screen.Screen`."""

    def draw_bottom(
        self,
        composer_lines: Sequence[str],
        cursor_row: int,
        cursor_col: int,
        overlay_lines: Sequence[str],
    ) -> None: ...


class Painter(Protocol):
    """What the selector needs from `ulak.cli.theme.Palette`."""

    def paint(self, text: str, role: str, *, bold: bool = False, italic: bool = False) -> str: ...


@dataclass(frozen=True)
class Option:
    """One choice: the value returned, its label, a short description, and a lock."""

    value: str
    label: str
    description: str = ""
    disabled: bool = False
    reason: str = ""


@dataclass(frozen=True)
class Picker:
    """A sub-selector of a slash command and how its choice becomes a command line.

    `line(value)` is the line the editor submits: None for the empty value
    (a "keep" or "stay" option), the value itself when it starts with a
    slash (`/quit` of a confirmation), else `/<command> <value>`.
    """

    command: str
    title: str
    options: tuple[Option, ...]
    current: str | None = None
    help_line: str = HELP_LINE
    description: str = ""
    drain: bool = False
    on_focus: Callable[[str], object] | None = None
    preview: Callable[[str], Sequence[str]] | None = None

    def line(self, value: str) -> str | None:
        if not value:
            return None
        if value.startswith("/"):
            return value
        return f"/{self.command} {value}"


# Text measurement


def _char_width(char: str) -> int:
    if unicodedata.combining(char) or unicodedata.category(char) in ("Mn", "Me", "Cf"):
        return 0
    if unicodedata.east_asian_width(char) in ("W", "F"):
        return 2
    return 1


def cell_width(text: str) -> int:
    """Terminal columns of `text`: ANSI sequences count 0, wide characters 2, marks 0."""
    return sum(_char_width(char) for char in _ANSI.sub("", text))


def truncate(text: str, columns: int) -> str:
    """Plain `text` cut to at most `columns` terminal columns."""
    out: list[str] = []
    used = 0
    for char in text:
        width = _char_width(char)
        if used + width > columns:
            break
        out.append(char)
        used += width
    return "".join(out)


def wrap(text: str, columns: int) -> list[str]:
    """Plain `text` broken at spaces into rows of at most `columns` columns.

    A word longer than a row is cut. An empty text gives no rows.
    """
    columns = max(columns, 1)
    rows: list[str] = []
    current = ""
    for word in text.split():
        candidate = f"{current} {word}" if current else word
        if cell_width(candidate) <= columns:
            current = candidate
            continue
        if current:
            rows.append(current)
        while cell_width(word) > columns:
            head = truncate(word, columns)
            rows.append(head)
            word = word[len(head) :]
        current = word
    if current:
        rows.append(current)
    return rows


# The selector


class _Plain:
    def paint(self, text: str, role: str, *, bold: bool = False, italic: bool = False) -> str:
        return text


def _size(screen: object) -> tuple[int, int]:
    """(width, height) of the screen, or of its terminal; 80 by 24 when neither says."""
    sources = (screen, getattr(screen, "term", None))
    for source in sources:
        width = getattr(source, "width", None)
        height = getattr(source, "height", None)
        if callable(width) and callable(height):
            try:
                return max(int(width()), 8), max(int(height()), 4)
            except (OSError, ValueError, TypeError):
                continue
    return 80, 24


def _unicode(screen: object) -> bool:
    own = getattr(screen, "unicode", None)
    if isinstance(own, bool):
        return own
    term = getattr(screen, "term", None)
    can_encode = getattr(term, "can_encode", None)
    if callable(can_encode):
        try:
            return bool(can_encode("\u276f\u2713\u2191\u2193\u00b7"))
        except (LookupError, TypeError):
            return False
    return True


def _painter(screen: object, palette: Painter | None) -> Painter:
    if palette is not None:
        return palette
    found = getattr(screen, "palette", None)
    if found is not None and callable(getattr(found, "paint", None)):
        return found  # type: ignore[no-any-return]
    return _Plain()


class _Layout:
    """The overlay lines of one frame of the selector."""

    def __init__(
        self,
        *,
        title: str,
        description: str,
        options: Sequence[Option],
        current: str | None,
        focus: int | None,
        help_line: str,
        preview: Sequence[str],
        width: int,
        height: int,
        unicode: bool,
        painter: Painter,
    ) -> None:
        self.avail = max(width - 1, 8)
        self.max_lines = max(height - _BOTTOM_RESERVE, 5)
        self.options = options
        self.current = current
        self.focus = focus
        self.unicode = unicode
        self.p = painter
        self.focus_mark = "\u276f " if unicode else "> "
        self.check = " \u2713" if unicode else " (current)"
        # The words are put in the language in effect here (ADR 0042), so
        # every picker is translated without each one asking for it.
        self.title = tr(title)
        self.description = tr(description)
        help_line = tr(help_line)
        self.help_line = help_line if unicode else self._ascii(help_line.replace("\u00b7", "-"))
        self.preview = list(preview)

    def _ascii(self, text: str) -> str:
        if self.unicode:
            return text
        return text.translate(_TURKISH_ASCII).encode("ascii", "replace").decode("ascii")

    def lines(self) -> list[str]:
        p = self.p
        avail = self.avail
        head = [p.paint(truncate(self._ascii(self.title), avail), "text_primary", bold=True)]
        described = [
            p.paint(row, "text_secondary") for row in wrap(self._ascii(self.description), avail)
        ]
        tail = [p.paint(truncate(self.help_line, avail), "text_secondary")]
        blocks = self._blocks()
        total = sum(len(block) for block in blocks)
        # Too tall: the preview goes first, then the description, then the spacing.
        candidates: tuple[tuple[list[str], list[str], bool], ...] = (
            (described, self.preview, True),
            (described, [], True),
            ([], [], True),
            ([], [], False),
        )

        def fixed(desc: list[str], prev: list[str], spacing: bool) -> int:
            gaps = (2 + (1 if prev else 0)) if spacing else 0
            return len(head) + len(desc) + len(prev) + len(tail) + gaps

        chosen = next(
            (c for c in candidates if fixed(*c) + total <= self.max_lines),
            None,
        )
        if chosen is None:
            chosen = next(
                (c for c in candidates if fixed(*c) + min(total, 3) <= self.max_lines),
                candidates[-1],
            )
        desc, prev, spacing = chosen
        gap = [""] if spacing else []
        out = head + desc + gap
        out += self._window(blocks, total, self.max_lines - fixed(desc, prev, spacing))
        if prev:
            out += gap + prev
        return out + gap + tail

    def _blocks(self) -> list[list[str]]:
        p = self.p
        avail = self.avail
        options = self.options
        mark_width = cell_width(self.focus_mark)
        labels = [self._ascii(tr(option.label)) for option in options]
        label_width = max(
            (
                cell_width(label) + (cell_width(self.check) if option.value == self.current else 0)
                for label, option in zip(labels, options)
            ),
            default=0,
        )
        texts = [self._description(option) for option in options]
        column = mark_width + label_width + 2
        longest = max((cell_width(text) for text in texts), default=0)
        inline = column + longest <= avail or avail - column >= _MIN_DESCRIPTION_COLUMN
        blocks: list[list[str]] = []
        for index, (option, label, text) in enumerate(zip(options, labels, texts)):
            focused = index == self.focus
            active = option.value == self.current
            label = truncate(
                label, max(avail - mark_width - (cell_width(self.check) if active else 0), 1)
            )
            head = p.paint(self.focus_mark, "selection_marker") if focused else " " * mark_width
            if option.disabled:
                shown = p.paint(label, "text_secondary")
            else:
                shown = p.paint(label, "text_primary", bold=focused)
            if active:
                shown += p.paint(self.check, "success")
            used = mark_width + cell_width(label) + (cell_width(self.check) if active else 0)
            if not text:
                blocks.append([head + shown])
                continue
            if inline:
                rows = wrap(text, max(avail - column, 1))
                first = head + shown + " " * (column - used) + p.paint(rows[0], "text_secondary")
                rest = [" " * column + p.paint(row, "text_secondary") for row in rows[1:]]
                blocks.append([first, *rest])
            else:
                indent = mark_width + 2
                rows = wrap(text, max(avail - indent, 1))
                blocks.append(
                    [head + shown] + [" " * indent + p.paint(row, "text_secondary") for row in rows]
                )
        return blocks

    def _description(self, option: Option) -> str:
        if option.disabled:
            text = (
                tr("locked: {reason}", reason=tr(option.reason)) if option.reason else tr("locked")
            )
        else:
            text = tr(option.description)
        return self._ascii(text)

    def _window(self, blocks: list[list[str]], total: int, room: int) -> list[str]:
        """The option rows that fit in `room` lines, around the focused option."""
        if total <= room:
            return [line for block in blocks for line in block]
        p = self.p
        room = max(room, 1)
        focus = self.focus if self.focus is not None else 0
        first = last = focus
        used = len(blocks[focus]) if blocks else 0

        def indicators(lo: int, hi: int) -> int:
            return (1 if lo > 0 else 0) + (1 if hi < len(blocks) - 1 else 0)

        grew = True
        while grew:
            grew = False
            if last + 1 < len(blocks):
                size = len(blocks[last + 1])
                if used + size + indicators(first, last + 1) <= room:
                    last += 1
                    used += size
                    grew = True
            if first > 0:
                size = len(blocks[first - 1])
                if used + size + indicators(first - 1, last) <= room:
                    first -= 1
                    used += size
                    grew = True
        out: list[str] = []
        up = "\u2191" if self.unicode else "^"
        down = "\u2193" if self.unicode else "v"
        if first > 0:
            out.append(
                p.paint(
                    truncate(f"  {up} " + tr("{count} more above", count=first), self.avail),
                    "text_secondary",
                )
            )
        for block in blocks[first : last + 1]:
            out.extend(block)
        hidden = len(blocks) - 1 - last
        if hidden > 0:
            out.append(
                p.paint(
                    truncate(f"  {down} " + tr("{count} more below", count=hidden), self.avail),
                    "text_secondary",
                )
            )
        return out


def _enabled(options: Sequence[Option]) -> list[int]:
    return [index for index, option in enumerate(options) if not option.disabled]


def select(
    screen: SelectorScreen,
    read_key: ReadKey,
    title: str,
    options: Sequence[Option],
    current: str | None,
    help_line: str = HELP_LINE,
    *,
    description: str = "",
    composer_lines: Sequence[str] = (),
    cursor: tuple[int, int] = (0, 0),
    on_focus: Callable[[str], object] | None = None,
    preview: Callable[[str], Sequence[str]] | None = None,
    drain: bool = False,
    unicode: bool | None = None,
    palette: Painter | None = None,
) -> str | None:
    """Let the user choose one of `options`; the chosen value, or None when cancelled.

    `current` is the value in effect (it gets the check mark and the first
    focus when it is enabled). `composer_lines` and `cursor` are passed to
    every `draw_bottom` call so the composer stays as it was; a screen with
    `set_overlay(lines)` (ulak/cli/screen.py) gets the list through it
    instead and keeps its composer. `on_focus` is
    called with the focused value whenever the focus changes (and once at
    the start); when the user cancels it is called once more with `current`
    so a live preview (the theme) can go back. `preview(value)` gives lines
    shown under the options for the focused value; they are drawn as given
    (the caller styles them). `drain` drops keys that were typed before the
    selector appeared: a destructive choice is never made by a buffered
    Enter. `unicode` and `palette` default to what the screen's terminal can
    encode and to `screen.palette`.
    """
    options = list(options)
    enabled = _enabled(options)
    focus: int | None = None
    for index in enabled:
        if options[index].value == current:
            focus = index
            break
    if focus is None and enabled:
        focus = enabled[0]
    use_unicode = _unicode(screen) if unicode is None else unicode
    composer = list(composer_lines)
    row, col = cursor
    set_overlay = getattr(screen, "set_overlay", None)

    def show(lines: list[str] | None) -> None:
        # A screen with set_overlay keeps the composer as drawn and hides its
        # cursor while the selector has the focus; otherwise draw_bottom.
        if callable(set_overlay):
            set_overlay(lines)
        else:
            screen.draw_bottom(composer, row, col, lines or [])

    def focused_value() -> str | None:
        return options[focus].value if focus is not None else None

    def notify() -> None:
        value = focused_value()
        if on_focus is not None and value is not None:
            on_focus(value)

    def draw() -> None:
        width, height = _size(screen)
        value = focused_value()
        shown = list(preview(value)) if preview is not None and value is not None else []
        layout = _Layout(
            title=title,
            description=description,
            options=options,
            current=current,
            focus=focus,
            help_line=help_line,
            preview=shown,
            width=width,
            height=height,
            unicode=use_unicode,
            painter=_painter(screen, palette),
        )
        show(layout.lines())

    def move(step: int) -> None:
        nonlocal focus
        if not enabled:
            return
        if focus is None:
            focus = enabled[0]
        else:
            position = enabled.index(focus)
            focus = enabled[(position + step) % len(enabled)]
        notify()

    def jump(index: int) -> None:
        nonlocal focus
        if index != focus and index in enabled:
            focus = index
            notify()

    if drain:
        while read_key(0) is not None:
            pass
    notify()
    result: str | None = None
    cancelled = True
    try:
        while True:
            draw()
            key = read_key(None)
            if key is None:
                break
            name = key.name
            if name in ("esc", "ctrl_c", "ctrl_d"):
                break
            if name == "enter":
                value = focused_value()
                if value is not None:
                    result = value
                    cancelled = False
                    break
            elif name == "up":
                move(-1)
            elif name == "down":
                move(1)
            elif name == "home" and enabled:
                jump(enabled[0])
            elif name == "end" and enabled:
                jump(enabled[-1])
            elif name == "char" and key.char and key.char in "123456789":
                jump(int(key.char) - 1)
    finally:
        if (
            cancelled
            and on_focus is not None
            and current is not None
            and focused_value() != current
        ):
            on_focus(current)
        show(None)
    return result


def run_picker(
    screen: SelectorScreen,
    read_key: ReadKey,
    picker: Picker,
    *,
    composer_lines: Sequence[str] = (),
    cursor: tuple[int, int] = (0, 0),
    unicode: bool | None = None,
    palette: Painter | None = None,
) -> str | None:
    """Run `picker`; the command line to submit, or None (cancelled or kept)."""
    value = select(
        screen,
        read_key,
        picker.title,
        picker.options,
        picker.current,
        picker.help_line,
        description=picker.description,
        composer_lines=composer_lines,
        cursor=cursor,
        on_focus=picker.on_focus,
        preview=picker.preview,
        drain=picker.drain,
        unicode=unicode,
        palette=palette,
    )
    if value is None:
        return None
    return picker.line(value)


# The pickers of the shell's commands


def mode_picker(current: str, *, open_mode: str | None = None) -> Picker:
    """`/mode` (spec 9.3). `open_mode` is the mode of a request still open, if it differs."""
    if open_mode is not None and open_mode != current:
        when = tr(
            "The open request stays in {mode} mode; the choice applies from your next message.",
            mode=open_mode,
        )
    else:
        when = tr("The choice applies from your next message.")
    return Picker(
        command="mode",
        title="Work mode",
        options=(
            Option("ask", "ask", "Answer and inspect; no file changes, no commands"),
            Option("plan", "plan", "Read, then write a plan; no file changes"),
            Option("edit", "edit", "Change files; checks run, you decide after a failure"),
            Option("auto", "auto", "Change files and keep fixing until checks pass, within limits"),
        ),
        current=current,
        description=f"{when} " + tr("Approval is a separate setting."),
    )


def approval_picker(current: str, *, origin: str = "default") -> Picker:
    """`/approval` (spec 9.4): ask can be chosen; auto is locked in the shell."""
    where = "" if origin in ("", "default") else tr(" (set by {origin})", origin=origin)
    return Picker(
        command="approval",
        title="Approval",
        options=(
            Option(
                "ask",
                "ask",
                "Ask before commands that need confirmation, deletes and large rewrites",
            ),
            Option(
                "auto",
                "auto",
                "Answer those questions with yes",
                disabled=True,
                reason="set only when ulak starts: ulak --auto-approve or the global configuration",
            ),
        ),
        current=current,
        description=tr(
            "Now: {value}{where}. The work mode does not change it.", value=current, where=where
        ),
    )


def theme_picker(
    current: str,
    *,
    saved: bool,
    on_focus: Callable[[str], object] | None = None,
    preview: Callable[[str], Sequence[str]] | None = None,
) -> Picker:
    """`/theme` (spec 7.2). `saved` says whether the choice can be stored for later sessions."""
    scope = tr(
        "Your choice is saved for later sessions."
        if saved
        else "Your choice applies to this session only."
    )
    sample = " " + tr("The preview shows sample text; nothing runs.") if preview is not None else ""
    return Picker(
        command="theme",
        title="Theme",
        options=tuple(Option(value, label, text) for value, label, text in THEME_CHOICES),
        current=current,
        description=scope + sample,
        on_focus=on_focus,
        preview=preview,
    )


def undo_picker() -> Picker:
    """`/undo` without an argument: the first option keeps everything (spec 14.1)."""
    return Picker(
        command="undo",
        title="Undo",
        options=(
            Option("", "Keep everything", "close without undoing anything"),
            Option("step", "Last step", "put back the files of the last step"),
            Option("session", "Whole conversation", "put back every step of this conversation"),
        ),
        current=None,
        description="Undo puts files back as they were before ulak changed them.",
        drain=True,
    )


def confirm_picker(name: str) -> Picker:
    """A confirmation for a destructive command reached in the palette (`new`, `quit`)."""
    if name == "quit":
        return Picker(
            command="quit",
            title="Leave the shell?",
            options=(
                Option("", "Stay", "keep the shell open"),
                Option("/quit", "Leave", "end this conversation and leave"),
            ),
            description="Ending the conversation leaves its session on disk.",
            drain=True,
        )
    if name == "new":
        return Picker(
            command="new",
            title="Start a new conversation?",
            options=(
                Option("", "Keep this conversation", "close without changing anything"),
                Option("/new", "New conversation", "end this one, also a request still waiting"),
            ),
            description="Open a new chat in the browser for the next message.",
            drain=True,
        )
    return Picker(
        command=name,
        title=tr("Run /{name}?", name=name),
        options=(
            Option("", "Cancel", "close without running it"),
            Option(f"/{name}", tr("Run /{name}", name=name), ""),
        ),
        drain=True,
    )

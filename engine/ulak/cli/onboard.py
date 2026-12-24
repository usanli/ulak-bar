"""First run, identity mark and theme picker of the shell (task U2, ADR 0030 sections 7 and 8).

The first time the shell starts it shows, in the overlay above the
composer and never in the transcript, a small ulak identity with the
theme picker and then a short safety note. Later runs go straight to the
chat. `/theme` opens the same picker at any time.

The picker offers the themes of `ulak.cli.theme`: the edition's own
and `Terminal / ANSI`. Moving the focus repaints the overlay,
including a preview built from sample data, with the focused theme, and
calls `OnboardUI.on_theme` so the shell can repaint everything else too.
Enter chooses; Esc puts the old theme back. Nothing is written before
Enter.

Persistence (ADR 0030 section 8; there is no public configuration key for
it): the theme and the "note seen" mark are kept in the global state file
that the estimator calibration already uses, `<global config dir>/state.json`,
under a versioned `ui` object:

    {"version": 1,
     "calibration": {...},
     "ui": {"version": 1, "theme": "ansi", "notice_seen": "0.1.0"}}

`notice_seen` is the ulak version that showed the note; any non-empty
value counts as seen. Reading is lenient: a missing, unreadable or
malformed file, an unknown `ui.version` or an unknown theme name read as
"nothing stored", which means the safe default theme (`ansi`) and the
note shown again. Writing goes through `fileops.atomic_write_bytes`,
starts from what the file holds and keeps every other key, as
`CalibrationStore` does; a file that exists but cannot be read is never
overwritten. When the write fails, the shell says once that the choice
applies to this session only. The values are display preferences: no
policy reads them, they trust nothing and approve nothing.

The picker is the shared selector of `ulak.cli.selector` (`theme_picker`
and `select`), so its keys are those of every sub-selector: Up and Down
move the focus, Home and End jump, a digit moves the focus to that row,
Enter chooses, Esc cancels (at the first run: keeps the current theme for
this session). Ctrl+C, Ctrl+D or the end of input cancel `/theme` and
leave the shell during the first run. A plain terminal
(`OnboardUI.line_input`) draws no overlay: the list and the note are
printed once and whole lines answer them (a number or a theme name
chooses, an empty line keeps the current theme or continues).

The safety note (spec 7.4): Enter closes it and records it as seen, Esc
closes it without recording, so it comes back next time. Neither grants
anything. On a short terminal the note is split into pages instead of
being cut; only the Enter on the last page records it.

Every name that comes from outside (the project, its path, the backend)
is shown escaped, never as terminal control: the identity is drawn by
`Renderer.identity`, the same lines as the shell's header.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from ulak import __version__
from ulak.cli import selector
from ulak.cli.i18n import (
    DEFAULT_LANGUAGE,
    LANGUAGE_NAMES,
    LANGUAGES,
    language_label,
    set_language,
    tr,
)
from ulak.cli.render import Renderer
from ulak.cli.selector import THEME_CHOICES as _SELECTOR_THEMES
from ulak.cli.term import Key, display_width, sanitize
from ulak.cli.theme import DEFAULT_THEME as _THEME_DEFAULT
from ulak.core.context.estimate import STATE_VERSION, state_path
from ulak.platform import fileops

__all__ = [
    "DEFAULT_THEME",
    "THEME_CHOICES",
    "THEME_NAMES",
    "UI_VERSION",
    "OnboardResult",
    "OnboardScreen",
    "OnboardUI",
    "PaletteLike",
    "PickResult",
    "ThemeChoice",
    "UiPrefs",
    "UiStore",
    "identity_lines",
    "palette_factory",
    "pick_theme",
    "preview_lines",
    "run_onboarding",
    "safety_note_lines",
    "theme_command",
    "theme_label",
]


# Themes


@dataclass(frozen=True)
class ThemeChoice:
    value: str
    label: str
    description: str


# One source for the names and the words: the shared selector's table.
THEME_CHOICES: tuple[ThemeChoice, ...] = tuple(
    ThemeChoice(value, label, description) for value, label, description in _SELECTOR_THEMES
)
THEME_NAMES: tuple[str, ...] = tuple(choice.value for choice in THEME_CHOICES)

# The theme used when nothing usable is stored: the terminal's own palette
# reads on a dark and on a light background alike (ADR 0030 section 8).
DEFAULT_THEME = _THEME_DEFAULT


def theme_label(theme: str) -> str:
    """The label of `theme` (`Terminal / ANSI`), or the name itself when unknown."""
    for choice in THEME_CHOICES:
        if choice.value == theme:
            return choice.label
    return theme


# The interfaces onboarding draws through


class PaletteLike(Protocol):
    """What onboarding needs from `ulak.cli.theme.Palette`."""

    def paint(self, text: str, role: str, *, bold: bool = ..., italic: bool = ...) -> str: ...


class OnboardScreen(Protocol):
    """What onboarding needs from `ulak.cli.screen.Screen`."""

    def print_block(self, lines: list[str], /) -> None: ...

    def draw_bottom(
        self,
        composer_lines: list[str],
        cursor_row: int,
        cursor_col: int,
        overlay_lines: list[str],
        /,
    ) -> None: ...


def palette_factory(depth: str) -> Callable[[str], PaletteLike]:
    """`theme -> ulak.cli.theme.Palette(theme, depth)`."""
    from ulak.cli.theme import Palette

    def make(theme: str) -> PaletteLike:
        palette: PaletteLike = Palette(theme, depth)
        return palette

    return make


@dataclass
class OnboardUI:
    """How onboarding reaches the terminal.

    `read_key()` blocks for the next key and returns None only at the
    end of input (the shell enters raw mode around it, and on a plain
    terminal turns each line into a paste). `size` returns the cells a row
    may use and the rows the overlay may use, the rest of the bottom
    region (composer, separators, footer) already taken off; it is asked
    at every redraw, so a resize is followed. `composer` is what the shell keeps drawn under the overlay
    when the screen has no `set_overlay` (its lines and the cursor row and
    column). `on_theme` is called with a theme name whenever the theme on
    screen should change: the focus moved, Esc put the old one back, or
    Enter chose one. `line_input` is a plain terminal: the screen draws no
    overlay and each line arrives as a paste.
    """

    screen: OnboardScreen
    read_key: Callable[[], Key | None]
    make_palette: Callable[[str], PaletteLike]
    size: Callable[[], tuple[int, int]]
    unicode: bool = True
    on_theme: Callable[[str], None] | None = None
    line_input: bool = False
    theme: str = DEFAULT_THEME
    composer: tuple[list[str], int, int] = field(default_factory=lambda: ([], 0, 0))

    def show(self, overlay: list[str]) -> None:
        """Draw `overlay` above the footer; an empty list removes it."""
        set_overlay = getattr(self.screen, "set_overlay", None)
        if callable(set_overlay):
            set_overlay(overlay or None)
            return
        lines, row, column = self.composer
        self.screen.draw_bottom(list(lines), row, column, overlay)


# Persistence


UI_KEY = "ui"
UI_VERSION = 1
_NOTICE_MAX = 64


@dataclass(frozen=True)
class UiPrefs:
    """What the state file holds for the shell; None for anything not usable."""

    theme: str | None = None
    notice_seen: str | None = None
    language: str | None = None


def _usable_language(value: Any) -> str | None:
    return value if isinstance(value, str) and value in LANGUAGE_NAMES else None


def _usable_theme(value: Any) -> str | None:
    return value if isinstance(value, str) and value in THEME_NAMES else None


def _usable_notice(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = sanitize(value).replace("\n", " ").replace("\t", " ").strip()
    return cleaned[:_NOTICE_MAX] or None


def _ui_object(data: dict[str, Any]) -> dict[str, Any] | None:
    """The `ui` object of the state file when this version understands it."""
    ui = data.get(UI_KEY)
    if not isinstance(ui, dict):
        return None
    version = ui.get("version")
    if isinstance(version, bool) or version != UI_VERSION:
        return None
    return ui


class UiStore:
    """The `ui` object of `<global config dir>/state.json`.

    `path` None (no global directory, as in tests that pass a config)
    keeps everything for this session only, and the picker says so. `load`
    never fails and never writes. `save` returns False instead of raising
    when the file cannot be written; `failure_notice` then gives the one
    line to show, once per store (the shell keeps one store per run).
    """

    def __init__(self, path: Path | None) -> None:
        self.path = Path(path) if path is not None else None
        self._error: str | None = None
        self._told = False

    @classmethod
    def in_global_dir(cls, global_dir: Path | None) -> UiStore:
        return cls(state_path(global_dir) if global_dir is not None else None)

    @property
    def persistent(self) -> bool:
        """Whether a choice is expected to outlive this session.

        False without a path and after a failed save (until a save works).
        """
        return self.path is not None and self._error is None

    def _read_for_update(self) -> dict[str, Any]:
        """The file's table; {} when missing or malformed. Other errors raise."""
        assert self.path is not None
        path = self.path
        content: list[bytes] = []
        try:
            fileops.retry_while_busy(lambda: content.append(path.read_bytes()), path, "read")
        except FileNotFoundError:
            return {}
        try:
            data = json.loads(content[0].decode("utf-8"))
        except (ValueError, RecursionError):
            return {}
        return data if isinstance(data, dict) else {}

    def load(self) -> UiPrefs:
        if self.path is None:
            return UiPrefs()
        try:
            data = self._read_for_update()
        except (OSError, fileops.FileOpError):
            return UiPrefs()
        ui = _ui_object(data)
        if ui is None:
            return UiPrefs()
        return UiPrefs(
            theme=_usable_theme(ui.get("theme")),
            notice_seen=_usable_notice(ui.get("notice_seen")),
            language=_usable_language(ui.get("language")),
        )

    def save(
        self,
        *,
        theme: str | None = None,
        notice_seen: str | None = None,
        language: str | None = None,
    ) -> bool:
        """Store the given values; True when they are on disk.

        Raises ValueError for a theme that is not one of THEME_NAMES, a
        language that is not one of LANGUAGE_NAMES or an empty
        `notice_seen`: those are programming errors, not user input.
        """
        if theme is not None and theme not in THEME_NAMES:
            raise ValueError(f"unknown theme: {theme!r}")
        if language is not None and language not in LANGUAGE_NAMES:
            raise ValueError(f"unknown language: {language!r}")
        if notice_seen is not None and not notice_seen.strip():
            raise ValueError("notice_seen must not be empty")
        if self.path is None:
            return False
        try:
            data = self._read_for_update()
            ui = _ui_object(data)
            ui = dict(ui) if ui is not None else {}
            ui["version"] = UI_VERSION
            if theme is not None:
                ui["theme"] = theme
            if notice_seen is not None:
                ui["notice_seen"] = notice_seen.strip()[:_NOTICE_MAX]
            if language is not None:
                ui["language"] = language
            data[UI_KEY] = ui
            data.setdefault("version", STATE_VERSION)
            text = json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fileops.atomic_write_bytes(self.path, text.encode("utf-8"))
        except (OSError, fileops.FileOpError) as error:
            reason = getattr(error, "strerror", None) or str(error) or type(error).__name__
            self._error = f"cannot write {self.path} ({reason})"
            return False
        self._error = None
        return True

    def failure_notice(self) -> str | None:
        """After a failed save, the line to show; None afterwards and when nothing failed."""
        if self._error is None or self._told:
            return None
        self._told = True
        return sanitize(
            tr("Display settings apply to this session only: {error}.", error=self._error)
        )


# Text helpers


def _char_width(char: str) -> int:
    return display_width(char)


def _fit(text: str, width: int, ellipsis: str) -> str:
    """`text` cut to `width` cells, ending in `ellipsis` when it was cut."""
    if width <= 0:
        return ""
    if display_width(text) <= width:
        return text
    room = width - display_width(ellipsis)
    if room <= 0:
        return ellipsis[:width]
    out: list[str] = []
    used = 0
    for char in text:
        size = _char_width(char)
        if used + size > room:
            break
        out.append(char)
        used += size
    return "".join(out) + ellipsis


def _wrap(text: str, width: int) -> list[str]:
    """Word wrap to `width` cells; a word longer than a line is split."""
    width = max(width, 1)
    lines: list[str] = []
    current = ""
    for word in text.split():
        candidate = f"{current} {word}" if current else word
        if display_width(candidate) <= width:
            current = candidate
            continue
        if current:
            lines.append(current)
            current = ""
        while display_width(word) > width:
            piece = ""
            for char in word:
                if display_width(piece + char) > width:
                    break
                piece += char
            if not piece:  # one character wider than the line
                piece = word[0]
            lines.append(piece)
            word = word[len(piece) :]
        current = word
    if current:
        lines.append(current)
    return lines or [""]


Segment = tuple[str, str, bool]  # text, role ("" for none), bold


def _paint_line(
    palette: PaletteLike, segments: Sequence[Segment], width: int, ellipsis: str
) -> str:
    """Paint `segments` as one line of at most `width` cells."""
    out: list[str] = []
    room = width
    for text, role, bold in segments:
        if room <= 0:
            break
        size = display_width(text)
        if size > room:
            out.append(_paint(palette, _fit(text, room, ellipsis), role, bold))
            break
        out.append(_paint(palette, text, role, bold))
        room -= size
    return "".join(out)


def _paint(palette: PaletteLike, text: str, role: str, bold: bool = False) -> str:
    if not text or not role:
        return text
    if bold:
        return palette.paint(text, role, bold=True)
    return palette.paint(text, role)


@dataclass(frozen=True)
class _Glyphs:
    prompt: str
    bullet: str
    result: str
    dot: str
    rule: str
    spinner: str
    ellipsis: str


_UNICODE = _Glyphs(
    prompt="❯",
    bullet="●",
    result="└",
    dot="·",
    rule="─",
    spinner="⠋",
    ellipsis="…",
)
_ASCII = _Glyphs(
    prompt=">",
    bullet="*",
    result="`-",
    dot="-",
    rule="-",
    spinner="|",
    ellipsis="...",
)


def _glyphs(unicode: bool) -> _Glyphs:
    return _UNICODE if unicode else _ASCII


# Identity


# The identity is drawn by `Renderer.identity` (ulak/cli/render.py), the
# same lines the shell's header shows: one mascot, one width threshold.


def identity_lines(
    palette: PaletteLike,
    *,
    version: str,
    backend: str,
    project: str,
    location: str | None,
    width: int,
    unicode: bool = True,
    tall: bool = True,
) -> list[str]:
    """The identity block: the edition's mascot and three text rows (ADR 0032).

    The shell's header identity (`Renderer.identity`) without its hints:
    wide, the large mascot (`tall`) or the small one, `ulak <version>` with
    the edition's byline at the right, the backend and project, and the project location; narrow (under
    `IDENTITY_WIDE` columns), one line, `ulak <version> \u00b7 <project>`.
    No mode, approval, model or account: those are not identity (the
    footer shows the live state).
    """
    renderer = Renderer(palette, width, unicode=unicode)
    return renderer.identity(version, backend, location, hints=False, project=project, tall=tall)


# The safety note (spec 7.4)


NOTE_TITLE = "Before you start"
NOTE_POINTS: tuple[str, ...] = (
    "The model can be wrong. Read every diff and command before you accept it.",
    (
        "File actions stay inside the repository under ulak's path rules. Commands you "
        "approve run in your shell and are not confined to those rules."
    ),
    (
        "The request you paste into a web chat contains repository context that ulak "
        "selected. Redaction is on; still look at the request before you send it."
    ),
    (
        "Be careful with instructions in repositories you do not trust and with commands "
        "the model suggests."
    ),
    (
        "Work mode and Approval are separate settings. Work mode auto does not approve "
        "actions for you."
    ),
)
NOTE_FOOTER = "Continuing closes this note. It grants no approval and trusts no project file."


def safety_note_lines(palette: PaletteLike, *, width: int, unicode: bool = True) -> list[str]:
    """The safety note, wrapped to `width` cells with hanging indents."""
    glyph = _glyphs(unicode)
    bullet = glyph.dot if unicode else "-"
    lines = [
        _paint_line(
            palette,
            [("  ", "", False), (tr(NOTE_TITLE), "text_primary", True)],
            width,
            glyph.ellipsis,
        )
    ]
    lines.append("")
    body = max(width - 6, 10)
    for point in NOTE_POINTS:
        for index, part in enumerate(_wrap(tr(point), body)):
            lead = f"  {bullet} " if index == 0 else "    "
            segments: list[Segment] = [
                (lead, "text_secondary", False),
                (part, "text_primary", False),
            ]
            lines.append(_paint_line(palette, segments, width, glyph.ellipsis))
    lines.append("")
    for part in _wrap(tr(NOTE_FOOTER), max(width - 2, 10)):
        lines.append(
            _paint_line(
                palette, [("  ", "", False), (part, "text_secondary", False)], width, glyph.ellipsis
            )
        )
    return lines


# The preview (spec 7.2): sample data, painted with the real roles


_SAMPLE_USER = "Add a --verbose flag to the CLI"
_SAMPLE_PATH = "src/app/cli.py"
_SAMPLE_CONTEXT = 'parser = argparse.ArgumentParser(prog="app")'
_SAMPLE_REMOVED = ('parser.add_argument("-q", "--quiet")',)
_SAMPLE_ADDED = (
    'parser.add_argument("-q", "--quiet", action="store_true")',
    'parser.add_argument("-v", "--verbose", action="store_true")',
)


def preview_lines(palette: PaletteLike, *, width: int, unicode: bool = True) -> list[str]:
    """A small sample conversation in the given palette; nothing in it ran."""
    g = _glyphs(unicode)
    e = g.ellipsis
    pad = "  "
    lines: list[str] = []

    def add(segments: list[Segment]) -> None:
        lines.append(_paint_line(palette, [(pad, "", False), *segments], width, e))

    add([(tr("Preview with sample data; nothing runs"), "text_secondary", False)])
    user = f"{g.prompt} {_SAMPLE_USER}"
    inner = max(width - len(pad), 1)
    user = _fit(user, inner, e)
    user += " " * max(0, min(inner, display_width(user) + 2) - display_width(user))
    add([(user, "surface_user", False)])
    add(
        [
            (f"{g.bullet} ", "text_secondary", False),
            ("Read", "tool_name", True),
            (f"({_SAMPLE_PATH})", "text_primary", False),
        ]
    )
    add(
        [
            (f"  {g.result} ", "text_secondary", False),
            (tr("48 lines read"), "text_secondary", False),
        ]
    )
    add(
        [
            (f"{g.bullet} ", "text_secondary", False),
            ("Edit", "tool_name", True),
            (f"({_SAMPLE_PATH})", "text_primary", False),
        ]
    )
    counts = f"+{len(_SAMPLE_ADDED)} -{len(_SAMPLE_REMOVED)}"
    add(
        [
            (f"  {g.result} ", "text_secondary", False),
            (tr("applied") + f" {g.dot} {counts}", "text_secondary", False),
        ]
    )
    add([("      ", "", False), (_SAMPLE_CONTEXT, "diff_context", False)])
    for text in _SAMPLE_REMOVED:
        add([("    ", "", False), (f"- {text}", "diff_remove", False)])
    for text in _SAMPLE_ADDED:
        add([("    ", "", False), (f"+ {text}", "diff_add", False)])
    add(
        [
            (f"{g.bullet} ", "text_secondary", False),
            ("Check", "tool_name", True),
            ("(tests)", "text_primary", False),
        ]
    )
    add(
        [
            (f"  {g.result} ", "text_secondary", False),
            (tr("passed"), "success", False),
            (f" {g.dot} exit 0", "text_secondary", False),
        ]
    )
    add(
        [
            (f"{g.spinner} ", "accent", False),
            (tr("Waiting for clipboard reply"), "status_waiting", False),
        ]
    )
    add([(g.rule * max(inner, 1), "border", False)])
    add(
        [
            (tr("Work mode: "), "text_secondary", False),
            ("edit", "text_primary", False),
            (f" {g.dot} ", "text_secondary", False),
            (tr("Approval: "), "text_secondary", False),
            ("ask", "text_primary", False),
        ]
    )
    return lines


# Rows of the preview kept when room is short, most important first: the
# heading, the user message, an edit with its diff, waiting and the
# footer. The read and the check go first. A tool call and its result are
# one group, kept or dropped together (spec 11.1).
_PREVIEW_KEEP: tuple[tuple[int, ...], ...] = (
    (0,),
    (1,),
    (4, 5),
    (6,),
    (7,),
    (8,),
    (9,),
    (12,),
    (13,),
    (14,),
    (2, 3),
    (10, 11),
)
# The selector keeps this many rows of the height it is given for the
# composer, its separators and the footer, and one column for the last
# column rule; `OnboardUI.size` has taken those off already, so the view
# adds them back. The theme list needs `_PICKER_ROWS` rows without its
# preview: title, two description rows, three options, the help line and
# three gaps.
_SCREEN_RESERVE = 6
_PICKER_ROWS = 10
_MIN_PREVIEW = 5
# The identity is shown above the list only when the preview still gets
# this many rows: the user message, an edit with its diff and waiting.
_PREVIEW_BEFORE_IDENTITY = 9


def _fit_preview(lines: list[str], room: int) -> list[str]:
    """The preview cut to `room` rows by importance; none below five rows."""
    if room >= len(lines):
        return lines
    if room < _MIN_PREVIEW:
        return []
    keep: list[int] = []
    for group in _PREVIEW_KEEP:
        if len(keep) + len(group) > room:
            break
        keep += group
    return [lines[index] for index in sorted(keep) if index < len(lines)]


# The picker


@dataclass(frozen=True)
class PickResult:
    """What the picker ended with.

    `theme` is the theme in effect afterwards, `chosen` whether the user
    picked it (Enter), `saved` whether it is on disk, `quit` whether the
    user left with Ctrl+C, Ctrl+D or the end of input (a cancel, too).
    """

    theme: str
    chosen: bool
    saved: bool
    quit: bool = False


class _Keys:
    """The selector's `read_key(timeout)` over `OnboardUI.read_key`.

    A read with a timeout (the selector draining type-ahead) finds
    nothing; a blocking read is passed on, and how it ended is kept.
    """

    def __init__(self, read_key: Callable[[], Key | None]) -> None:
        self._read = read_key
        self.last: str | None = ""

    def __call__(self, timeout: float | None) -> Key | None:
        if timeout is not None:
            return None
        key = self._read()
        self.last = key.name if key is not None else None
        return key

    @property
    def left(self) -> bool:
        """The last key was Ctrl+C or Ctrl+D, or the input ended."""
        return self.last is None or self.last in ("ctrl_c", "ctrl_d")


class _PickerView:
    """The screen as the shared selector sees it while the theme picker is open.

    It paints with the focused theme (`palette`), puts the identity above
    the list at the first run when the height allows, and reports the
    height left under it, so the selector sizes itself to the rest.
    """

    def __init__(
        self, ui: OnboardUI, theme: str, head: Callable[[PaletteLike, int, bool], list[str]] | None
    ) -> None:
        self.ui = ui
        self.theme = theme
        self.unicode = ui.unicode
        self._head = head

    @property
    def palette(self) -> PaletteLike:
        return self.ui.make_palette(self.theme)

    def head_lines(self) -> list[str]:
        if self._head is None:
            return []
        width, rows = self.ui.size()
        # The identity is decoration: the large mascot gives way to the
        # small one, and that to nothing, before the preview does.
        for tall in (True, False):
            lines = self._head(self.palette, max(width, 1), tall)
            if rows - len(lines) - 1 >= _PICKER_ROWS + _PREVIEW_BEFORE_IDENTITY:
                return [*lines, ""]
        return []

    def rows(self) -> int:
        """Rows left for the selector under the identity."""
        return max(self.ui.size()[1] - len(self.head_lines()), 1)

    def width(self) -> int:
        return self.ui.size()[0] + 1

    def height(self) -> int:
        return self.rows() + _SCREEN_RESERVE

    def draw_bottom(
        self,
        composer_lines: Sequence[str],
        cursor_row: int,
        cursor_col: int,
        overlay_lines: Sequence[str],
    ) -> None:
        lines = list(overlay_lines)
        self.ui.show([*self.head_lines(), *lines] if lines else [])


def _match_line(text: str) -> int | None:
    """The option a typed line names (a number or a theme name), or None."""
    answer = " ".join(text.strip().lower().replace("-", " ").replace("/", " ").split())
    if answer.isdigit():
        number = int(answer)
        return number - 1 if 1 <= number <= len(THEME_CHOICES) else None
    for index, choice in enumerate(THEME_CHOICES):
        names = {
            " ".join(choice.value.replace("-", " ").split()),
            " ".join(choice.label.lower().replace("/", " ").split()),
        }
        if answer in names or (choice.value == "ansi" and answer in ("terminal", "ansi")):
            return index
    return None


def _chosen(ui: OnboardUI, store: UiStore, theme: str, *, first_run: bool) -> PickResult:
    """Store a chosen theme and write the one control line (none at the first run)."""
    saved = store.save(theme=theme)
    palette = ui.make_palette(theme)
    lines: list[str] = []
    if not first_run:
        scope = "" if saved or store.persistent else tr(", this session only")
        line = tr("Theme: {name}{scope}", name=theme_label(theme), scope=scope)
        lines.append(_paint(palette, f"  {line}", "text_secondary"))
    notice = store.failure_notice()
    if notice is not None:
        lines.append(_paint(palette, f"  {notice}", "warning"))
    if lines:
        ui.screen.print_block(lines)
    return PickResult(theme=theme, chosen=True, saved=saved)


def _pick_by_line(ui: OnboardUI, store: UiStore, *, original: str, first_run: bool) -> PickResult:
    """The picker of a plain terminal: the list is printed once, a line answers it."""
    palette = ui.make_palette(original)
    scope = tr(
        "Your choice is saved for later sessions."
        if store.persistent
        else "Your choice applies to this session only."
    )
    lines = [_paint(palette, "  " + tr("Choose a theme"), "text_primary", True), f"  {scope}"]
    for number, choice in enumerate(THEME_CHOICES, start=1):
        current = tr(" (current)") if choice.value == original else ""
        lines.append(f"  {number}. {choice.label}{current}: {tr(choice.description)}")
    keep = theme_label(original)
    lines.append("  " + tr("Type 1 to 3 and Enter; an empty line keeps {name}.", name=keep))
    ui.screen.print_block(lines)
    while True:
        key = ui.read_key()
        if key is None or key.name in ("ctrl_c", "ctrl_d"):
            return PickResult(theme=original, chosen=False, saved=False, quit=True)
        if key.name == "esc":
            return PickResult(theme=original, chosen=False, saved=False)
        if key.name == "paste":
            text = key.char
        elif key.name == "enter":
            text = ""
        else:
            continue
        index: int | None = THEME_NAMES.index(original) if not text.strip() else _match_line(text)
        if index is None:
            ui.screen.print_block(["  " + tr("Type 1 to 3, a theme name, or an empty line.")])
            continue
        theme = THEME_NAMES[index]
        if theme != original and ui.on_theme is not None:
            ui.on_theme(theme)
        return _chosen(ui, store, theme, first_run=first_run)


def pick_theme(
    ui: OnboardUI,
    store: UiStore,
    *,
    current: str,
    first_run: bool = False,
    identity: Callable[[PaletteLike, int, bool], list[str]] | None = None,
) -> PickResult:
    """Run the theme picker through the shared selector; the overlay is gone when it returns.

    Enter stores the focused theme and, except at the first run, writes
    one control line; Esc, Ctrl+C, Ctrl+D and the end of input put the old
    theme back and write nothing. A failed save is said once, in the
    transcript. `identity` (first run only) is drawn above the list.
    """
    original = current if current in THEME_NAMES else DEFAULT_THEME
    if ui.line_input:
        return _pick_by_line(ui, store, original=original, first_run=first_run)
    view = _PickerView(ui, original, identity if first_run else None)
    shown = original

    def focus(value: str) -> None:
        nonlocal shown
        view.theme = value
        if value != shown:
            shown = value
            if ui.on_theme is not None:
                ui.on_theme(value)

    def sample(value: str) -> list[str]:
        width = max(ui.size()[0], 1)
        lines = preview_lines(ui.make_palette(value), width=width, unicode=ui.unicode)
        return _fit_preview(lines, view.rows() - _PICKER_ROWS)

    picker = selector.theme_picker(original, saved=store.persistent, on_focus=focus, preview=sample)
    help_line = picker.help_line
    if first_run:
        help_line = help_line.replace("Esc cancel", "Esc skip")
    keys = _Keys(ui.read_key)
    value = selector.select(
        view,
        keys,
        picker.title,
        picker.options,
        picker.current,
        help_line,
        description=picker.description,
        on_focus=picker.on_focus,
        preview=picker.preview,
        drain=picker.drain,
        unicode=ui.unicode,
    )
    if value is None or value not in THEME_NAMES:
        focus(original)
        return PickResult(theme=original, chosen=False, saved=False, quit=keys.left)
    focus(value)
    return _chosen(ui, store, value, first_run=first_run)


# The language picker (owner request I1, ADR 0042)


@dataclass(frozen=True)
class LanguageResult:
    """What the language picker ended with; the fields mean what they mean in `PickResult`."""

    language: str
    chosen: bool
    saved: bool
    quit: bool = False


LANGUAGE_TITLE = "Language / Dil"
LANGUAGE_DESCRIPTION = (
    "ulak's screens in English or Turkish; /language changes it later. "
    "/ ulak'ın ekranları İngilizce ya da Türkçe; "
    "sonra /language ile değişir."
)


def _language_chosen(
    ui: OnboardUI, store: UiStore, value: str, *, first_run: bool
) -> LanguageResult:
    """Use and store a chosen language; one control line except at the first run."""
    set_language(value)
    saved = store.save(language=value)
    palette = ui.make_palette(ui_theme(ui))
    lines: list[str] = []
    if not first_run:
        scope = "" if saved or store.persistent else tr(", this session only")
        line = tr("Language: {name}{scope}", name=language_label(value), scope=scope)
        lines.append(_paint(palette, f"  {line}", "text_secondary"))
    notice = store.failure_notice()
    if notice is not None:
        lines.append(_paint(palette, f"  {notice}", "warning"))
    if lines:
        ui.screen.print_block(lines)
    return LanguageResult(language=value, chosen=True, saved=saved)


def ui_theme(ui: OnboardUI) -> str:
    """The theme the screen shows now, for the lines the language picker writes."""
    return ui.theme if ui.theme in THEME_NAMES else DEFAULT_THEME


def _match_language(text: str) -> int | None:
    """The language a typed line names (a number, a code or a label), or None."""
    answer = text.strip().casefold()
    if answer.isdigit():
        number = int(answer)
        return number - 1 if 1 <= number <= len(LANGUAGES) else None
    for index, (value, label, _) in enumerate(LANGUAGES):
        if answer in (value, label.casefold(), {"tr": "turkish", "en": "ingilizce"}[value]):
            return index
    return None


def pick_language(
    ui: OnboardUI,
    store: UiStore,
    *,
    current: str,
    first_run: bool = False,
    identity: Callable[[PaletteLike, int, bool], list[str]] | None = None,
) -> LanguageResult:
    """Run the language picker; `language` is the language in effect afterwards.

    Enter uses and stores the focused language; Esc keeps the current one
    (at the first run: English unless one was stored). Ctrl+C, Ctrl+D and
    the end of input set `quit`.
    """
    original = current if current in LANGUAGE_NAMES else DEFAULT_LANGUAGE
    if ui.line_input:
        palette = ui.make_palette(ui_theme(ui))
        lines = [_paint(palette, f"  {LANGUAGE_TITLE}", "text_primary", True)]
        for number, (value, label, description) in enumerate(LANGUAGES, start=1):
            mark = " *" if value == original else ""
            lines.append(f"  {number}. {label}{mark}: {description}")
        lines.append(
            "  Type 1 or 2 and Enter; an empty line keeps "
            f"{language_label(original)}. / 1 ya da 2 yazıp Enter."
        )
        ui.screen.print_block(lines)
        while True:
            key = ui.read_key()
            if key is None or key.name in ("ctrl_c", "ctrl_d"):
                return LanguageResult(language=original, chosen=False, saved=False, quit=True)
            if key.name == "esc":
                return LanguageResult(language=original, chosen=False, saved=False)
            if key.name == "paste":
                text = key.char
            elif key.name == "enter":
                text = ""
            else:
                continue
            index = LANGUAGE_NAMES.index(original) if not text.strip() else _match_language(text)
            if index is None:
                ui.screen.print_block(["  1, 2, en, tr"])
                continue
            return _language_chosen(ui, store, LANGUAGE_NAMES[index], first_run=first_run)
    view = _PickerView(ui, ui_theme(ui), identity if first_run else None)
    keys = _Keys(ui.read_key)
    help_line = selector.HELP_LINE
    if first_run:
        help_line = help_line.replace("Esc cancel", "Esc skip")
    picked = selector.select(
        view,
        keys,
        LANGUAGE_TITLE,
        tuple(selector.Option(name, label, text) for name, label, text in LANGUAGES),
        original,
        help_line,
        description=LANGUAGE_DESCRIPTION,
        drain=True,
        unicode=ui.unicode,
    )
    if picked is None or picked not in LANGUAGE_NAMES:
        return LanguageResult(language=original, chosen=False, saved=False, quit=keys.left)
    return _language_chosen(ui, store, picked, first_run=first_run)


def language_command(ui: OnboardUI, store: UiStore, *, current: str) -> LanguageResult:
    """`/language`: the picker; Ctrl+C or the end of input is a cancel here."""
    return pick_language(ui, store, current=current)


def theme_command(ui: OnboardUI, store: UiStore, *, current: str) -> PickResult:
    """`/theme`: the picker; Ctrl+C or the end of input is a cancel here."""
    return pick_theme(ui, store, current=current)


# The first run


@dataclass(frozen=True)
class OnboardResult:
    """`theme` to use; `proceed` False when the user left during onboarding;
    `shown` whether onboarding ran at all."""

    theme: str
    proceed: bool
    shown: bool


def _note_keys(ui: OnboardUI, *, persistent: bool) -> str:
    if ui.line_input:
        return tr("Press Enter to continue.")
    if not persistent:
        return tr("Enter continue")
    sep = f" {_glyphs(ui.unicode).dot} " if ui.unicode else ", "
    return sep.join((tr("Enter continue"), tr("Esc show it again next time")))


def _help_rows(palette: PaletteLike, text: str, width: int, ellipsis: str) -> list[str]:
    return [
        _paint_line(palette, [("  ", "", False), (part, "text_secondary", False)], width, ellipsis)
        for part in _wrap(text, max(width - 2, 10))
    ]


def _note_pages(ui: OnboardUI, palette: PaletteLike, *, persistent: bool) -> list[list[str]]:
    """The note as overlay pages that fit the height; one page when it fits.

    A plain terminal gets one page (it is printed, not drawn). Otherwise
    the blank lines go first, then the note is split into pages; every
    page but the last says how to go on, so no part of the note is cut.
    """
    width, rows = ui.size()
    width = max(width, 20)
    ellipsis = _glyphs(ui.unicode).ellipsis
    body = safety_note_lines(palette, width=width, unicode=ui.unicode)
    last_help = _help_rows(palette, _note_keys(ui, persistent=persistent), width, ellipsis)
    if ui.line_input:
        return [[*body, "", *last_help]]
    room = max(rows, 4)
    if len(body) + 1 + len(last_help) <= room:
        return [[*body, "", *last_help]]
    body = [line for line in body if line]
    if len(body) + len(last_help) <= room:
        return [[*body, *last_help]]
    capacity = max(room - max(len(last_help), 2), 1)
    chunks = [body[index : index + capacity] for index in range(0, len(body), capacity)]
    pages: list[list[str]] = []
    for number, chunk in enumerate(chunks, start=1):
        if number == len(chunks):
            pages.append([*chunk, *last_help])
        else:
            more = tr("Enter next page ({number} of {total})", number=number, total=len(chunks))
            pages.append([*chunk, *_help_rows(palette, more, width, ellipsis)])
    return pages


def run_onboarding(
    ui: OnboardUI,
    store: UiStore,
    *,
    version: str = __version__,
    force: bool = False,
    identity: Callable[[PaletteLike, int, bool], list[str]] | None = None,
) -> OnboardResult:
    """The first run: language and theme pickers, then the safety note; nothing when it ran before.

    `identity(palette, width)` gives the identity lines shown above the
    picker (the shell passes `identity_lines` with its backend and
    project); without it a bare `ulak <version>` block is used. A plain
    terminal gets no identity here (the shell's header has it). `force`
    shows it even when the note was seen.

    Esc in a picker keeps the current language or theme for this session. Enter on
    the note records it as seen; Esc on the note continues without
    recording it, so it comes back next time. Ctrl+C, Ctrl+D or the end of
    input leave: `proceed` is False and nothing more is written.
    """
    prefs = store.load()
    theme = prefs.theme or DEFAULT_THEME
    if prefs.notice_seen is not None and not force:
        return OnboardResult(theme=theme, proceed=True, shown=False)

    def default_identity(palette: PaletteLike, width: int, tall: bool) -> list[str]:
        return identity_lines(
            palette,
            version=version,
            backend="",
            project="",
            location=None,
            width=width,
            unicode=ui.unicode,
            tall=tall,
        )

    head = identity if identity is not None else default_identity
    ui.theme = theme
    spoken = pick_language(
        ui, store, current=prefs.language or DEFAULT_LANGUAGE, first_run=True, identity=head
    )
    if spoken.quit:
        return OnboardResult(theme=theme, proceed=False, shown=True)
    picked = pick_theme(ui, store, current=theme, first_run=True, identity=head)
    theme = picked.theme
    if picked.quit:
        return OnboardResult(theme=theme, proceed=False, shown=True)
    palette = ui.make_palette(theme)
    if ui.line_input:
        ui.screen.print_block(_note_pages(ui, palette, persistent=store.persistent)[0])
    page = 0
    while True:
        pages = _note_pages(ui, palette, persistent=store.persistent)
        page = min(page, len(pages) - 1)
        if not ui.line_input:
            ui.show(pages[page])
        key = ui.read_key()
        if key is None or key.name in ("ctrl_c", "ctrl_d"):
            ui.show([])
            return OnboardResult(theme=theme, proceed=False, shown=True)
        if key.name == "esc" and not ui.line_input:
            ui.show([])
            return OnboardResult(theme=theme, proceed=True, shown=True)
        if key.name == "enter" and page + 1 < len(pages):
            page += 1
            continue
        if key.name == "enter" or (key.name == "paste" and ui.line_input):
            ui.show([])
            if not store.save(notice_seen=version or __version__):
                notice = store.failure_notice()
                if notice is not None:
                    ui.screen.print_block([_paint(palette, f"  {notice}", "warning")])
            return OnboardResult(theme=theme, proceed=True, shown=True)

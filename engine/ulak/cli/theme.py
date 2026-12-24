"""Semantic colour tokens of the ulak shell and its themes.

Nothing in the shell names a colour. Code asks a `Palette` to paint text
in a role (`text_secondary`, `tool_name`, `diff_add`, ...); the palette
looks the role up in the chosen theme and writes the escape codes for
the colour depth the terminal has. With depth "none" painting is the
identity, so colour never leaks into plain output.

Themes: the edition's own (ulak/brands/<edition>/terminal.py, ADR 0047)
and `ansi`, the terminal's own 16-colour palette and attributes, readable
on dark and light profiles alike; it never writes RGB values. The
edition's themes come first in `THEME_ORDER`, `ansi` last.

Colour depth (`detect_depth`): `term.color_wanted` decides whether there
is colour at all (ULAK_COLOR=1 or 0 first, then a non-empty NO_COLOR or
TERM=dumb, then whether the stream is a terminal). The depth then comes
from the environment only, with no query to the terminal and nothing
that can block: COLORTERM=truecolor or 24bit, a TERM ending in -direct,
or WT_SESSION (Windows Terminal) give truecolor; a TERM containing
256color gives 256; a Windows console without TERM gives 256; anything
else 16. A user whose terminal shows truecolor but is not detected sets
COLORTERM=truecolor, the convention other tools read too.

Assumption (not verified on a Windows machine at implementation time):
Windows Terminal sets WT_SESSION and renders 24-bit colour; the console
host of Windows 10 and later renders the 256-colour palette once virtual
terminal processing is on.

The 256-colour mapping is computed centrally (`rgb_to_256`: the nearest
entry of the xterm colour cube or grey ramp); the 16-colour codes are
chosen by hand per role in each theme. A choice of dark or light says
which mapping to use; it does not claim the terminal profile is dark or
light.

Terminal colours (ADR 0032): the edition's themes carry `TerminalColors`,
the background, text, cursor and 16 palette colours the shell sets on
the terminal (OSC 11, 10, 12 and 4, written by `Screen`) while the theme
is on and puts back (OSC 111, 110, 112, 104) when it leaves or the
theme changes. So the whole window takes the theme's background, not
only the cells ulak draws. The ANSI theme carries none and leaves the terminal alone.
Verified 2026-10-18 on the owner's Windows Terminal: OSC 11 and OSC 111
(docs/verified-facts.md). Assumption: OSC 10, 12, 4 and their resets
behave the same there; a terminal that does not know a sequence ignores
it.

The mascot (ulak/cli/mascot.py) is drawn in the theme's `ink` colours
through `Palette.ink`; the edition's mascot names the inks (`INK_KEYS`).
"""

from __future__ import annotations

import sys
from collections.abc import Mapping

from ulak import brand
from ulak.cli.term import RESET, color_wanted
from ulak.cli.theme_parts import (
    _BOLD,
    _BRIGHT_BLACK,
    _CYAN,
    _DIM,
    _GREEN,
    _ITALIC,
    _RED,
    _REVERSE,
    _ROLE_SET,
    _YELLOW,
    BOLD,
    BRIGHT_BLACK,
    CYAN,
    DEPTHS,
    DIM,
    GREEN,
    INK_KEYS,
    ITALIC,
    RED,
    REVERSE,
    ROLES,
    YELLOW,
    Ink,
    RoleStyle,
    TerminalColors,
    Theme,
)

__all__ = [
    "BOLD",
    "BRIGHT_BLACK",
    "CYAN",
    "DEFAULT_THEME",
    "DEPTHS",
    "DIM",
    "GREEN",
    "INK_KEYS",
    "ITALIC",
    "RED",
    "RESET",
    "REVERSE",
    "ROLES",
    "THEMES",
    "THEME_CHOICES",
    "THEME_ORDER",
    "Ink",
    "Palette",
    "RoleStyle",
    "TerminalColors",
    "Theme",
    "YELLOW",
    "contrast_ratio",
    "depth_for_terminal",
    "detect_depth",
    "normalize_theme",
    "rgb_to_256",
    "xterm_256_rgb",
]


def _ansi(ink: Mapping[str, Ink]) -> Theme:
    dim = RoleStyle(ansi=(_DIM,))
    yellow = RoleStyle(ansi=(_YELLOW,))
    green = RoleStyle(ansi=(_GREEN,))
    red = RoleStyle(ansi=(_RED,))
    return Theme(
        "ansi",
        "Terminal / ANSI",
        "The terminal's own colours, for any profile.",
        None,
        {
            "surface": RoleStyle(),
            "surface_selected": RoleStyle(ansi=(_REVERSE,)),
            "surface_user": RoleStyle(ansi=(_BOLD,)),
            "text_primary": RoleStyle(),
            "text_secondary": dim,
            "border": dim,
            "accent": yellow,
            "selection_marker": RoleStyle(ansi=(_BOLD, _YELLOW)),
            "code": RoleStyle(ansi=(_CYAN,)),
            "tool_name": RoleStyle(ansi=(_BOLD,)),
            "success": green,
            "warning": yellow,
            "error": red,
            "diff_add": green,
            "diff_remove": red,
            "diff_context": dim,
            "status_idle": dim,
            "status_waiting": yellow,
            "status_busy": yellow,
            "status_paused": RoleStyle(ansi=(_CYAN,)),
        },
        rgb=False,
        ink=ink,
    )


# The edition's themes (ADR 0047); its module builds them with the classes
# above, so it is imported only here.
_EDITION = brand.module("terminal")
THEMES: dict[str, Theme] = {
    item.name: item for item in (*_EDITION.THEMES, _ansi(_EDITION.ANSI_INK))
}
THEME_ORDER: tuple[str, ...] = tuple(THEMES)
# (value, label, description) of each theme for the pickers, in THEME_ORDER.
THEME_CHOICES: tuple[tuple[str, str, str], ...] = tuple(_EDITION.CHOICES)
# The theme used before a choice exists and for a stored value that names
# no theme. ulak cannot tell whether the terminal profile is dark or light,
# and only the terminal's own palette is readable on both; the edition's
# themes are an explicit choice.
DEFAULT_THEME = "ansi"


def normalize_theme(value: object) -> str | None:
    """The theme name `value` stands for, or None when it names none.

    Lenient for stored values: case and surrounding spaces are ignored;
    anything that is not a string naming a theme gives None.
    """
    if not isinstance(value, str):
        return None
    name = value.strip().lower()
    return name if name in THEMES else None


# Colour arithmetic.


def _rgb(colour: str) -> tuple[int, int, int]:
    text = colour.lstrip("#")
    if len(text) != 6:
        raise ValueError(f"not a #RRGGBB colour: {colour!r}")
    return int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)


def _luminance(colour: str) -> float:
    def channel(value: int) -> float:
        c = value / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = _rgb(colour)
    return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)


def contrast_ratio(foreground: str, background: str) -> float:
    """The WCAG contrast ratio of two "#RRGGBB" colours (1.0 to 21.0)."""
    high, low = sorted((_luminance(foreground), _luminance(background)), reverse=True)
    return (high + 0.05) / (low + 0.05)


_CUBE = (0, 95, 135, 175, 215, 255)


def xterm_256_rgb(index: int) -> tuple[int, int, int]:
    """The RGB value of xterm colour `index` (16 to 255: the cube and grey ramp)."""
    if 16 <= index <= 231:
        value = index - 16
        return _CUBE[value // 36], _CUBE[(value // 6) % 6], _CUBE[value % 6]
    if 232 <= index <= 255:
        grey = 8 + 10 * (index - 232)
        return grey, grey, grey
    raise ValueError(f"not an xterm cube or grey index: {index}")


def rgb_to_256(colour: str) -> int:
    """The xterm colour (16 to 255) nearest to "#RRGGBB".

    Indexes 0 to 15 are left out: terminal profiles redefine them.
    """
    r, g, b = _rgb(colour)
    best_index = 16
    best_distance = -1
    for index in range(16, 256):
        cr, cg, cb = xterm_256_rgb(index)
        distance = (r - cr) ** 2 + (g - cg) ** 2 + (b - cb) ** 2
        if best_distance < 0 or distance < best_distance:
            best_index, best_distance = index, distance
    return best_index


# Depth detection.


def _environment_depth(environ: Mapping[str, str], platform: str) -> str:
    colorterm = environ.get("COLORTERM", "").strip().lower()
    term_name = environ.get("TERM", "").strip().lower()
    if colorterm in ("truecolor", "24bit") or term_name.endswith("-direct"):
        return "truecolor"
    if environ.get("WT_SESSION"):
        return "truecolor"
    if "256color" in term_name:
        return "256"
    if platform == "win32" and not term_name:
        return "256"
    return "16"


def detect_depth(env: Mapping[str, str], is_tty: bool, *, platform: str | None = None) -> str:
    """The colour depth to write: "none", "16", "256" or "truecolor".

    "none" exactly when `term.color_wanted(is_tty, env)` says no colour,
    so ULAK_COLOR, NO_COLOR and TERM=dumb keep their precedence.
    Otherwise the depth follows the environment (module docstring). No
    query is sent to the terminal and nothing blocks. `platform` (default
    `sys.platform`) lets tests ask for another system's rule.
    """
    if not color_wanted(is_tty, env):
        return "none"
    return _environment_depth(env, platform if platform is not None else sys.platform)


def depth_for_terminal(
    color: bool, environ: Mapping[str, str], *, platform: str | None = None
) -> str:
    """The depth for an opened terminal whose `color` flag is already decided.

    `Terminal.color` already applies `color_wanted` and the Windows console
    rule (no colour when virtual terminal processing was refused).
    """
    if not color:
        return "none"
    return _environment_depth(environ, platform if platform is not None else sys.platform)


# Painting.


class Palette:
    """Paints text in a role of `theme` at colour `depth`.

    `paint` wraps each line separately, so a background never runs across
    a line break (a scrolling terminal would fill the new row with it),
    and re-opens its style after a reset inside the text, so painting an
    already painted piece inside a larger one keeps the outer style.
    Text is painted as given: sanitize text from outside ulak first
    (`term.sanitize`).
    """

    def __init__(self, theme: str = DEFAULT_THEME, depth: str = "16") -> None:
        if theme not in THEMES:
            raise ValueError(f"unknown theme: {theme!r}")
        if depth not in DEPTHS:
            raise ValueError(f"unknown colour depth: {depth!r}")
        self.theme = theme
        self.depth = depth
        self._theme = THEMES[theme]
        self._cache: dict[tuple[str, bool, bool], str] = {}

    @property
    def enabled(self) -> bool:
        """Whether painting writes escape codes at all."""
        return self.depth != "none"

    @property
    def reset(self) -> str:
        """The sequence that ends every style ("" without colour)."""
        return RESET if self.enabled else ""

    def style_of(self, role: str) -> RoleStyle:
        """The `RoleStyle` of `role` in this palette's theme."""
        if role not in _ROLE_SET:
            raise ValueError(f"unknown role: {role!r}")
        return self._theme[role]

    def sgr(self, role: str, *, bold: bool = False, italic: bool = False) -> str:
        """The escape sequence that starts `role` ("" when there is nothing to write)."""
        style = self.style_of(role)
        if not self.enabled:
            return ""
        key = (role, bold, italic)
        cached = self._cache.get(key)
        if cached is None:
            codes = self._codes(style, bold=bold, italic=italic)
            cached = f"\x1b[{';'.join(codes)}m" if codes else ""
            self._cache[key] = cached
        return cached

    def _codes(self, style: RoleStyle, *, bold: bool, italic: bool) -> list[str]:
        if self.depth == "16" or not self._theme.rgb:
            attributes = {code for code in style.ansi if code < 10}
            if bold:
                attributes.add(_BOLD)
            if italic:
                attributes.add(_ITALIC)
            colours = [code for code in style.ansi if code >= 10]
            return [str(code) for code in (*sorted(attributes), *colours)]
        codes: list[str] = []
        if bold or style.bold:
            codes.append(str(_BOLD))
        if style.dim:
            codes.append(str(_DIM))
        if italic or style.italic:
            codes.append(str(_ITALIC))
        if style.fg is not None:
            codes.append(self._colour(style.fg, foreground=True))
        if style.bg is not None:
            codes.append(self._colour(style.bg, foreground=False))
        return codes

    def _colour(self, colour: str, *, foreground: bool) -> str:
        lead = "38" if foreground else "48"
        if self.depth == "truecolor":
            r, g, b = _rgb(colour)
            return f"{lead};2;{r};{g};{b}"
        return f"{lead};5;{rgb_to_256(colour)}"

    @property
    def terminal(self) -> TerminalColors | None:
        """The terminal colours this palette asks for; None without colour or for ANSI."""
        return self._theme.terminal if self.enabled else None

    def ink(self, text: str, foreground: str, background: str | None = None) -> str:
        """`text` (mascot cells) in the inks `foreground` and `background` (INK_KEYS).

        The text itself when there is no colour: the caller then leaves
        the mascot out, a silhouette without its eye says nothing.
        """
        if not self.enabled or not text:
            return text
        inks = self._theme.ink
        front = inks[foreground]
        back = inks[background] if background is not None else None
        if self.depth == "16" or not self._theme.rgb:
            codes = [str(front.ansi)]
            if back is not None:
                codes.append(str(back.ansi + 10))
        else:
            codes = [self._colour(front.rgb, foreground=True)]
            if back is not None:
                codes.append(self._colour(back.rgb, foreground=False))
        return f"\x1b[{';'.join(codes)}m{text}{RESET}"

    def paint(self, text: str, role: str, *, bold: bool = False, italic: bool = False) -> str:
        """`text` in `role`; the text itself when there is no colour."""
        opening = self.sgr(role, bold=bold, italic=italic)
        if not opening or not text:
            return text
        lines = []
        for line in text.split("\n"):
            if line:
                line = opening + line.replace(RESET, RESET + opening) + RESET
            lines.append(line)
        return "\n".join(lines)

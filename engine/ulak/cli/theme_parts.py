"""The building blocks of the shell's themes (ulak/cli/theme.py, ADR 0047).

The roles, the colour depths, the SGR codes of the 16-colour fallbacks,
`TerminalColors`, `Ink`, `RoleStyle` and `Theme`. The editions' theme
modules (ulak/brands/<edition>/terminal.py) build their themes with
these; ulak/cli/theme.py joins them with the ANSI theme. This module
imports no theme, so either side can be imported first.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass

from ulak import brand

__all__ = [
    "BOLD",
    "BRIGHT_BLACK",
    "CYAN",
    "DEPTHS",
    "DIM",
    "GREEN",
    "INK_KEYS",
    "ITALIC",
    "RED",
    "REVERSE",
    "ROLES",
    "YELLOW",
    "Ink",
    "RoleStyle",
    "TerminalColors",
    "Theme",
]

ROLES: tuple[str, ...] = (
    "surface",
    "surface_selected",
    "surface_user",
    "text_primary",
    "text_secondary",
    "border",
    "accent",
    "selection_marker",
    "code",
    "tool_name",
    "success",
    "warning",
    "error",
    "diff_add",
    "diff_remove",
    "diff_context",
    "status_idle",
    "status_waiting",
    "status_busy",
    "status_paused",
)

_ROLE_SET = frozenset(ROLES)

DEPTHS: tuple[str, ...] = ("none", "16", "256", "truecolor")

# SGR attribute and 16-colour codes used in the per-role fallbacks; the
# editions' themes use them too.
BOLD, DIM, ITALIC, REVERSE = 1, 2, 3, 7
RED, GREEN, YELLOW, CYAN = 31, 32, 33, 36
BRIGHT_BLACK = 90
_BOLD, _DIM, _ITALIC, _REVERSE = BOLD, DIM, ITALIC, REVERSE
_RED, _GREEN, _YELLOW, _CYAN = RED, GREEN, YELLOW, CYAN
_BRIGHT_BLACK = BRIGHT_BLACK


@dataclass(frozen=True)
class TerminalColors:
    """The terminal's own colours while one of the edition's themes is on (ADR 0032).

    `background`, `foreground` and `cursor` are the terminal defaults
    (OSC 11, 10 and 12); `ansi` are the 16 palette entries (OSC 4), so
    the output of commands ulak runs and every 16-colour code match the
    theme too. All "#RRGGBB".
    """

    background: str
    foreground: str
    cursor: str
    ansi: tuple[str, ...]

    def __post_init__(self) -> None:
        if len(self.ansi) != 16:
            raise ValueError("a terminal palette has 16 colours")


@dataclass(frozen=True)
class Ink:
    """One colour of the mascot: "#RRGGBB" for RGB depths, an SGR foreground code for 16."""

    rgb: str
    ansi: int


# The mascot's colour keys: the edition's mascot draws with them.
INK_KEYS: tuple[str, ...] = tuple(brand.module("mascot").INK_KEYS)


@dataclass(frozen=True)
class RoleStyle:
    """How one role looks in one theme.

    `fg` and `bg` are "#RRGGBB" (or None for the terminal's own colour)
    and are used at the truecolor and 256 depths together with `bold`,
    `italic` and `dim`. `ansi` is the complete list of SGR codes used at
    the 16-colour depth, and at every depth by a theme that keeps the
    terminal palette.
    """

    fg: str | None = None
    bg: str | None = None
    bold: bool = False
    italic: bool = False
    dim: bool = False
    ansi: tuple[int, ...] = ()


class Theme(Mapping[str, RoleStyle]):
    """A theme: a mapping of every role to its `RoleStyle`.

    `background` is the colour the theme is designed to be read on (the
    contrast checks use it); None for a theme that follows the terminal.
    `rgb` says whether the theme writes RGB colours at the truecolor and
    256 depths (False: the 16-colour codes at every depth).
    """

    def __init__(
        self,
        name: str,
        label: str,
        description: str,
        background: str | None,
        roles: Mapping[str, RoleStyle],
        *,
        rgb: bool,
        ink: Mapping[str, Ink],
        terminal: TerminalColors | None = None,
    ) -> None:
        missing = set(ROLES) - set(roles)
        extra = set(roles) - set(ROLES)
        if missing or extra:
            raise ValueError(f"theme {name}: missing {sorted(missing)}, unknown {sorted(extra)}")
        if set(ink) != set(INK_KEYS):
            raise ValueError(f"theme {name}: the mascot inks are {INK_KEYS}")
        self.name = name
        self.label = label
        self.description = description
        self.background = background
        self.rgb = rgb
        self.ink = dict(ink)
        # The terminal's colours while the theme is on; None keeps the
        # terminal's own (the ANSI theme).
        self.terminal = terminal
        self._roles = dict(roles)

    def __getitem__(self, role: str) -> RoleStyle:
        return self._roles[role]

    def __iter__(self) -> Iterator[str]:
        return iter(ROLES)

    def __len__(self) -> int:
        return len(ROLES)

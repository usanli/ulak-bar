"""The shell themes of the Ulak edition: Ulak Dark and Ulak Light.

- `ulak-dark`: the Ulak brand on a dark terminal. Ivory text, Mist
  secondary text, Steel separators and selected rows, Amber for the
  selection marker, the accent and the waiting/busy status only.
- `ulak-light`: the brand on a light terminal. Navy text, Steel
  secondary text. Mist and Amber are too faint as text on Ivory (2.29:1
  and 1.91:1), so Amber appears as a surface under Navy text (8.11:1) and
  the accent text uses a derived dark amber.

Derived tokens (not brand colours, chosen for contrast, each listed with
its ratio against the background it is drawn on):

| Token | Value | Use | Ratio |
|---|---|---|---|
| USER_DARK | #283A4F | user message row, dark (Steel 70% over Navy) | Ivory 10.3:1 |
| CODE_DARK | #C5D3E3 | inline code, dark | 11.49:1 on Navy |
| SUCCESS_DARK | #86C79A | passed, additions, dark | 8.87:1 on Navy |
| ERROR_DARK | #F2877B | failed, removals, dark | 7.1:1 on Navy |
| USER_LIGHT | #E3E7EC | user message row, light | Navy 14.07:1 |
| AMBER_DEEP | #8A5A12 | accent text and marker, light | 5.25:1 on Ivory |
| CODE_LIGHT | #2F5D8A | inline code, light | 6.1:1 on Ivory |
| SUCCESS_LIGHT | #1F6B43 | passed, additions, light | 5.75:1 on Ivory |
| ERROR_LIGHT | #B42318 | failed, removals, light | 5.83:1 on Ivory |
| BORDER_LIGHT | #6F8198 | separators, light (a line, not text) | 3.54:1 on Ivory |

The themes carry `TerminalColors` (ADR 0032), so the whole window is
navy or ivory while one is on. The pigeon's inks follow each theme.
"""

from __future__ import annotations

from ulak.cli.theme_parts import (
    BOLD,
    BRIGHT_BLACK,
    CYAN,
    GREEN,
    RED,
    REVERSE,
    YELLOW,
    Ink,
    RoleStyle,
    TerminalColors,
    Theme,
)

__all__ = [
    "AMBER",
    "AMBER_DEEP",
    "ANSI_DARK",
    "ANSI_INK",
    "ANSI_LIGHT",
    "CHOICES",
    "IVORY",
    "MIST",
    "NAVY",
    "STEEL",
    "THEMES",
]

# The Ulak brand colours.
NAVY = "#0E1A2B"
AMBER = "#E8A33D"
IVORY = "#F5F1E8"
STEEL = "#33475E"
MIST = "#8FA3BC"

# Derived tokens; see the table in the module docstring.
USER_DARK = "#283A4F"
CODE_DARK = "#C5D3E3"
SUCCESS_DARK = "#86C79A"
ERROR_DARK = "#F2877B"
USER_LIGHT = "#E3E7EC"
AMBER_DEEP = "#8A5A12"
CODE_LIGHT = "#2F5D8A"
SUCCESS_LIGHT = "#1F6B43"
ERROR_LIGHT = "#B42318"
BORDER_LIGHT = "#6F8198"

# The 16 terminal colours of the Ulak themes (OSC 4), in the order black,
# red, green, yellow, blue, magenta, cyan, white, then the bright ones.
# On their own background every entry but black (dark) and bright white
# (light), which are the background's neighbours by convention, reads at
# 4.5:1 or more (tests/test_theme.py checks it).
ANSI_DARK: tuple[str, ...] = (
    "#1B2B40", "#E06C5F", "#7DBF8E", AMBER, "#6E9BD1", "#B98EC4", "#6FB8C4", "#C9CFD8",
    "#7890AE", ERROR_DARK, SUCCESS_DARK, "#F2C26B", "#93B8E6", "#D2A9DB", "#9AD3DC", IVORY,
)  # fmt: skip
ANSI_LIGHT: tuple[str, ...] = (
    NAVY, ERROR_LIGHT, SUCCESS_LIGHT, AMBER_DEEP, CODE_LIGHT, "#7A3E8F", "#1B6670", "#4A5A6E",
    STEEL, "#9E2A1F", "#24724A", "#7A4F0F", "#28527C", "#6C3680", "#175B64", USER_LIGHT,
)  # fmt: skip


def _ink(
    body: str, tip: str, head: str, eye: str, beak: str, foot: str, letter: str
) -> dict[str, Ink]:
    """The mascot inks of an RGB theme; the 16-colour codes are the same for both."""
    return {
        "body": Ink(body, 37),
        "tip": Ink(tip, 90),
        "head": Ink(head, 97),
        "eye": Ink(eye, 30),
        "beak": Ink(beak, 33),
        "foot": Ink(foot, 33),
        "letter": Ink(letter, 97),
    }


def _dark() -> Theme:
    ivory = RoleStyle(fg=IVORY)
    mist = RoleStyle(fg=MIST, ansi=(BRIGHT_BLACK,))
    amber = RoleStyle(fg=AMBER, ansi=(YELLOW,))
    success = RoleStyle(fg=SUCCESS_DARK, ansi=(GREEN,))
    error = RoleStyle(fg=ERROR_DARK, ansi=(RED,))
    return Theme(
        "ulak-dark",
        "Ulak Dark",
        "Ivory on navy with amber marks, for a dark terminal.",
        NAVY,
        {
            "surface": RoleStyle(fg=IVORY, bg=NAVY),
            "surface_selected": RoleStyle(fg=IVORY, bg=STEEL, ansi=(REVERSE,)),
            "surface_user": RoleStyle(fg=IVORY, bg=USER_DARK, ansi=(BOLD,)),
            "text_primary": ivory,
            "text_secondary": mist,
            "border": RoleStyle(fg=STEEL, ansi=(BRIGHT_BLACK,)),
            "accent": amber,
            "selection_marker": RoleStyle(fg=AMBER, bold=True, ansi=(BOLD, YELLOW)),
            "code": RoleStyle(fg=CODE_DARK, ansi=(CYAN,)),
            "tool_name": RoleStyle(fg=IVORY, bold=True, ansi=(BOLD,)),
            "success": success,
            "warning": amber,
            "error": error,
            "diff_add": success,
            "diff_remove": error,
            "diff_context": mist,
            "status_idle": mist,
            "status_waiting": amber,
            "status_busy": amber,
            "status_paused": RoleStyle(fg=IVORY, ansi=(CYAN,)),
        },
        rgb=True,
        ink=_ink(MIST, "#5B7290", IVORY, NAVY, AMBER, "#B97A1E", "#FFFFFF"),
        terminal=TerminalColors(NAVY, IVORY, AMBER, ANSI_DARK),
    )


def _light() -> Theme:
    navy = RoleStyle(fg=NAVY)
    steel = RoleStyle(fg=STEEL, ansi=(BRIGHT_BLACK,))
    amber = RoleStyle(fg=AMBER_DEEP, ansi=(YELLOW,))
    success = RoleStyle(fg=SUCCESS_LIGHT, ansi=(GREEN,))
    error = RoleStyle(fg=ERROR_LIGHT, ansi=(RED,))
    return Theme(
        "ulak-light",
        "Ulak Light",
        "Navy on ivory, amber only as a surface, for a light terminal.",
        IVORY,
        {
            "surface": RoleStyle(fg=NAVY, bg=IVORY),
            "surface_selected": RoleStyle(fg=NAVY, bg=AMBER, ansi=(REVERSE,)),
            "surface_user": RoleStyle(fg=NAVY, bg=USER_LIGHT, ansi=(BOLD,)),
            "text_primary": navy,
            "text_secondary": steel,
            "border": RoleStyle(fg=BORDER_LIGHT, ansi=(BRIGHT_BLACK,)),
            "accent": RoleStyle(fg=AMBER_DEEP, ansi=(BOLD, YELLOW)),
            "selection_marker": RoleStyle(fg=AMBER_DEEP, bold=True, ansi=(BOLD, YELLOW)),
            "code": RoleStyle(fg=CODE_LIGHT, ansi=(CYAN,)),
            "tool_name": RoleStyle(fg=NAVY, bold=True, ansi=(BOLD,)),
            "success": success,
            "warning": amber,
            "error": error,
            "diff_add": success,
            "diff_remove": error,
            "diff_context": steel,
            "status_idle": steel,
            "status_waiting": amber,
            "status_busy": amber,
            "status_paused": RoleStyle(fg=NAVY, ansi=(CYAN,)),
        },
        rgb=True,
        ink=_ink("#6F8198", STEEL, "#9AA9BB", NAVY, AMBER, AMBER_DEEP, "#FFFFFF"),
        terminal=TerminalColors(IVORY, NAVY, AMBER_DEEP, ANSI_LIGHT),
    )


THEMES: tuple[Theme, ...] = (_dark(), _light())

# The pigeon in the ANSI theme: the 16-colour codes, the RGB values unused.
ANSI_INK: dict[str, Ink] = {
    "body": Ink(MIST, 37),
    "tip": Ink(STEEL, 90),
    "head": Ink(IVORY, 97),
    "eye": Ink(NAVY, 30),
    "beak": Ink(AMBER, 33),
    "foot": Ink(AMBER, 33),
    "letter": Ink(IVORY, 97),
}

# (value, label, description) of each theme of the picker, the ANSI theme last.
CHOICES: tuple[tuple[str, str, str], ...] = (
    ("ulak-dark", "Ulak Dark", "brand colours for a dark terminal background"),
    ("ulak-light", "Ulak Light", "readable colours for a light terminal background"),
    ("ansi", "Terminal / ANSI", "your terminal's own 16 colours"),
)

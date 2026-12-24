"""The ulak mascot in the terminal: the edition's pixel art (ADR 0032, ADR 0047).

The edition's mascot module (ulak/brands/<edition>/mascot.py) holds the
pixels; this module draws them with half blocks: each terminal cell
shows two pixels, the upper one as the foreground of `▀` and the lower
one as its background (or `▄` when only the lower pixel is set). The
colours are the theme's inks (`theme.Theme.ink`, painted by
`Palette.ink`), so the mascot follows every theme and the terminal's own
ANSI colours. No emoji and no font-dependent picture characters.

Two sizes:

- `sitting(palette)`: the large mascot, `SITTING_WIDTH` cells wide, for
  the identity at the top of the shell and the first run.
- `small(palette, frame, left=...)`: 2 rows of `SMALL_WIDTH` cells; the
  relay card (ulak/cli/render.py) moves it along a dotted path while ulak
  waits for the clipboard, one place a frame, to the place `track` gives.
  An edition whose mascot walks back turns at the end of the path and
  faces left on the way back (`left`).

`drawable(palette, unicode)` says whether the mascot can be shown: it
needs colour (without it the eye and the marks are lost) and an output
encoding with the block characters. Callers leave the mascot out
otherwise; nothing else depends on it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Protocol

from ulak import brand

__all__ = [
    "SITTING",
    "SITTING_WIDTH",
    "SMALL",
    "SMALL_WIDTH",
    "drawable",
    "half_blocks",
    "sitting",
    "small",
    "track",
]

_EDITION = brand.module("mascot")
SITTING: tuple[str, ...] = tuple(_EDITION.SITTING)
SITTING_WIDTH: int = _EDITION.SITTING_WIDTH
SMALL: tuple[tuple[str, ...], ...] = tuple(tuple(frame) for frame in _EDITION.SMALL)
SMALL_WIDTH: int = _EDITION.SMALL_WIDTH
_LETTERS: Mapping[str, str] = dict(_EDITION.LETTERS)
_WALKS_BACK: bool = bool(_EDITION.WALKS_BACK)

_UPPER = "▀"
_LOWER = "▄"
_FULL = "█"


class InkPalette(Protocol):
    """What the mascot needs from `ulak.cli.theme.Palette`."""

    @property
    def enabled(self) -> bool: ...

    def ink(self, text: str, foreground: str, background: str | None = None) -> str: ...


def drawable(palette: object, unicode: bool) -> bool:
    """Whether the mascot can be drawn: a palette with inks and colour, and Unicode output."""
    return (
        unicode
        and callable(getattr(palette, "ink", None))
        and getattr(palette, "enabled", False) is True
    )


def half_blocks(
    pixels: Sequence[str], palette: InkPalette, letters: Mapping[str, str] | None = None
) -> list[str]:
    """`pixels` (rows of equal length, an even count) as painted terminal rows.

    `letters` maps a pixel letter to its ink (default: the edition's).
    Every row has exactly the pixel width in cells: an empty cell is a
    space with the terminal's own background.
    """
    inks = _LETTERS if letters is None else letters
    width = max((len(row) for row in pixels), default=0)
    rows = [row.ljust(width, ".") for row in pixels]
    if len(rows) % 2:
        rows.append("." * width)
    lines: list[str] = []
    for top_row, bottom_row in zip(rows[0::2], rows[1::2], strict=True):
        # (character, foreground ink, background ink) per cell; runs of the
        # same inks are painted as one piece.
        cells: list[tuple[str, str | None, str | None]] = []
        for top, bottom in zip(top_row, bottom_row, strict=True):
            upper = inks.get(top)
            lower = inks.get(bottom)
            if upper is None and lower is None:
                cells.append((" ", None, None))
            elif upper == lower:
                cells.append((_FULL, upper, None))
            elif upper is None:
                cells.append((_LOWER, lower, None))
            else:
                cells.append((_UPPER, upper, lower))
        pieces: list[str] = []
        start = 0
        while start < len(cells):
            _char, front, back = cells[start]
            end = start
            while end < len(cells) and cells[end][1:] == (front, back):
                end += 1
            text = "".join(char for char, _front, _back in cells[start:end])
            pieces.append(text if front is None else palette.ink(text, front, back))
            start = end
        lines.append("".join(pieces))
    return lines


def sitting(palette: InkPalette) -> list[str]:
    """The large mascot: `SITTING_WIDTH` cells wide."""
    return half_blocks(SITTING, palette)


def small(palette: InkPalette, frame: int, *, left: bool = False) -> list[str]:
    """The small mascot at `frame`, mirrored with `left`: 2 rows of `SMALL_WIDTH` cells."""
    pixels = SMALL[frame % len(SMALL)]
    if left:
        pixels = tuple(row[::-1] for row in pixels)
    return half_blocks(pixels, palette)


def track(frame: int, span: int) -> tuple[int, bool]:
    """The small mascot's place on a path of `span` + 1 places at `frame`, and whether it faces left.

    One place a frame. A mascot that walks back turns at the end and comes
    back facing left; the others start again at the beginning.
    """
    if span <= 0:
        return 0, False
    if not _WALKS_BACK:
        return frame % (span + 1), False
    step = frame % (2 * span)
    return (step, False) if step < span else (2 * span - step, True)

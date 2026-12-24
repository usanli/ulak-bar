"""The mascot of the Ulak edition: a carrier pigeon with an amber scarf (ADR 0032).

ulak carries messages between the terminal and a web chat, as a carrier
pigeon carries a letter between two places. ulak/cli/mascot.py draws the
pixels below with half blocks in the theme's inks.

- `SITTING`: 18 by 14 pixels, the pigeon sitting, for the identity at
  the top of the shell and the first run.
- `SMALL`: 7 by 4 pixels, the pigeon in flight with two wing positions;
  the relay card moves it along a dotted path from the terminal to the
  chat while ulak waits for the clipboard, always to the right.
"""

from __future__ import annotations

__all__ = [
    "INK_KEYS",
    "LETTERS",
    "SITTING",
    "SITTING_WIDTH",
    "SMALL",
    "SMALL_WIDTH",
    "WALKS_BACK",
]

# The pigeon's colour keys; every theme gives an ink for each.
INK_KEYS: tuple[str, ...] = ("body", "tip", "head", "eye", "beak", "foot", "letter")

# Pixel letters and the ink each one is drawn in; "." is no pixel.
LETTERS: dict[str, str] = {
    "M": "body",
    "T": "tip",
    "I": "head",
    "k": "eye",
    "A": "beak",
    "D": "foot",
    "B": "letter",
}

# The pigeon sitting, facing right: ivory head and breast, mist wings
# with darker tips, amber beak and scarf, deep amber feet.
SITTING: tuple[str, ...] = (
    "..................",
    "...........III....",
    "..........IIIII...",
    "..........IIkIIAA.",
    "..........IIIII...",
    "........AAAAAAA...",
    ".....AAMMIIIIII...",
    "..MMMMMMMMIIIII...",
    ".MMMTTMMMMMIIII...",
    "MMTTMMMMMMMIIII...",
    "...TTMMMMMMMII....",
    ".....MMMMMM.......",
    ".......D..D.......",
    "......DD.DD.......",
)
SITTING_WIDTH = 18

# The small pigeon in flight: wings down, wings up.
SMALL: tuple[tuple[str, ...], ...] = (
    ("....IIA", "MMMMII.", ".TMMM..", "..D.D.."),
    (".MM.IIA", "..MMII.", ".TMMM..", "..D.D.."),
)
SMALL_WIDTH = 7

# The pigeon flies one way, from the terminal to the chat, and starts over.
WALKS_BACK = False

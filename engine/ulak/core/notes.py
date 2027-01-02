"""Notes of versions before the memory, in `.ulak/notes.md` of the project folder.

They are only read, to move them to memory. One note per line, as a Markdown
list; a blank line and a heading are no notes. The file is read only where it
really is: a link to another file could bring that one into the chat.
"""

from __future__ import annotations

import re
from pathlib import Path

NOTES_FILE = ".ulak/notes.md"
MAX_BYTES = 1_000_000
_BULLET = re.compile(r"^(?:[-*\u2022]\s+)")


def one_line(text: str) -> str:
    """`text` as a note: one line, without a bullet or quotes around it.

    Backticks stay: a line that is one command is written in them.
    """
    text = _BULLET.sub("", " ".join(text.split()))
    if len(text) > 1 and text[0] == text[-1] and text[0] in "\"'" and text[0] not in text[1:-1]:
        text = text[1:-1].strip()
    return text


def is_item(line: str) -> bool:
    """Whether `line` is an item of a list."""
    return _BULLET.match(line.strip()) is not None


def read(root: Path) -> list[str]:
    """The notes, the oldest first; none when the file cannot be read."""
    path = root / NOTES_FILE
    try:
        if path.resolve() != root.resolve() / NOTES_FILE or not path.is_file():
            return []
        if path.stat().st_size > MAX_BYTES:
            return []
        lines = path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    except OSError:
        return []
    return [note for line in lines if not line.lstrip().startswith("#") and (note := one_line(line))]

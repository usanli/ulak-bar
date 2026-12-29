"""The notes of a project: lines the model keeps for later chats, in `.ulak/notes.md`.

One note per line, as a Markdown list, so that the user can change the file by
hand. A blank line and a heading are no notes. The file is read only where it
really is: a link to another file could bring that one into the chat.
"""

from __future__ import annotations

import re
from pathlib import Path

from ulak.core.session import ensure_ulak_dir, ulak_dir
from ulak.core.types import UlakError
from ulak.platform import fileops

NOTES_FILE = "notes.md"
MAX_NOTES = 30
MAX_NOTE_CHARS = 1_000
_MAX_BYTES = 100_000
_BULLET = re.compile(r"^(?:[-*\u2022]\s+)")


def one_line(text: str) -> str:
    """`text` as a note: one line, without a bullet or quotes around it."""
    text = _BULLET.sub("", " ".join(text.split()))
    if len(text) > 1 and text[0] == text[-1] and text[0] in "\"'`" and text[0] not in text[1:-1]:
        text = text[1:-1].strip()
    return text


def is_item(line: str) -> bool:
    """Whether `line` is an item of a list."""
    return _BULLET.match(line.strip()) is not None


def read(root: Path) -> list[str]:
    """The notes, the oldest first; none when the file cannot be read."""
    return [note for line in _lines(root) if (note := _note(line))]


def add(root: Path, text: str) -> None:
    ensure_ulak_dir(root)
    _write(root, [*_lines(root, strict=True), f"- {text}"])


def remove(root: Path, note: str) -> None:
    _write(root, [line for line in _lines(root, strict=True) if _note(line) != note])


def _note(line: str) -> str:
    return "" if line.lstrip().startswith("#") else one_line(line)


def _path(root: Path) -> Path:
    return ulak_dir(root) / NOTES_FILE


def _lines(root: Path, *, strict: bool = False) -> list[str]:
    """The lines of the file. `strict`: raise when it is there and cannot be read."""
    path = _path(root)
    try:
        if not path.exists() and not path.is_symlink():
            return []
        if path.resolve() != root.resolve() / path.relative_to(root) or not path.is_file():
            raise UlakError(f"{path.relative_to(root).as_posix()} is not a file of its own")
        if path.stat().st_size > _MAX_BYTES:
            raise UlakError(f"{path.relative_to(root).as_posix()} is too long")
        return path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    except (OSError, UlakError):
        if strict:
            raise
        return []


def _write(root: Path, lines: list[str]) -> None:
    fileops.atomic_write_bytes(_path(root), ("\n".join(lines) + "\n").encode("utf-8"))

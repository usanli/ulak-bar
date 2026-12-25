"""Documents such as Word files and PDFs, read as Markdown.

The reader is a folder next to the packed engine (`documents`, built by
engine/documents/build.py), or the one ULAK_DOCUMENTS names. It runs as a
process of its own that has a time limit and, on macOS, neither network nor
the right to write files. What it returns is kept in memory only.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import textwrap
from collections import OrderedDict
from collections.abc import Sequence
from pathlib import Path

from ulak.core.types import UlakError

EXTENSIONS = frozenset(
    ".doc .docx .docm .dotx .rtf .odt .xlsx .xlsm .xltx .xls .pptx .pptm .ppsx .pdf .msg .epub .zip".split()
)
TIMEOUT_S = 90
MAX_BYTES = 100 * 1024 * 1024
MAX_CHARS = 20_000_000
# A longer line (a paragraph) is wrapped, so that a range of lines can hold part of it.
WRAP = 1000

_SANDBOX = "/usr/bin/sandbox-exec"
_PROFILE = "(version 1)(allow default)(deny network*)(deny file-write*)"
_KEPT = 4
_kept: OrderedDict[str, tuple[str, ...]] = OrderedDict()

_MARK = re.compile(r"<!-- (?:Page|Slide number:) (\d+) -->")
_HEADING = re.compile(r"(#{1,6}) +(.+)")


class DocumentError(UlakError):
    """A document that could not be read; the message is one line for people."""


def folder() -> Path | None:
    """Where the reader is, or None when this engine came without one."""
    named = os.environ.get("ULAK_DOCUMENTS")
    if named:
        found = Path(named)
    else:
        packed = next((p for p in Path(__file__).parents if p.is_file()), None)
        if packed is None:
            return None
        found = packed.parent / "documents"
    return found if (found / "read.py").is_file() else None


def is_document(rel: str) -> bool:
    """Whether `rel` is sent as Markdown rather than as it is."""
    return os.path.splitext(rel)[1].lower() in EXTENSIONS and folder() is not None


def read(path: Path, sha256: str) -> tuple[str, ...]:
    """The lines of the document as Markdown; `sha256` is that of the file now."""
    if sha256 in _kept:
        _kept.move_to_end(sha256)
        return _kept[sha256]
    lines = _lines(_convert(path))
    _kept[sha256] = lines
    while len(_kept) > _KEPT:
        _kept.popitem(last=False)
    return lines


def _convert(path: Path) -> str:
    reader = folder()
    if reader is None:
        raise DocumentError("this copy of ulak has no document reader")
    if path.stat().st_size > MAX_BYTES:
        raise DocumentError(f"the document is larger than {MAX_BYTES // 1024 // 1024} MB")
    command = [sys.executable, "-I", str(reader / "read.py"), str(path)]
    if sys.platform == "darwin" and os.path.exists(_SANDBOX):
        command = [_SANDBOX, "-p", _PROFILE, *command]
    try:
        done = subprocess.run(
            command, stdin=subprocess.DEVNULL, capture_output=True, timeout=TIMEOUT_S, check=False
        )
    except subprocess.TimeoutExpired:
        raise DocumentError(f"reading it took longer than {TIMEOUT_S} seconds") from None
    except OSError as error:
        raise DocumentError(f"the document reader did not start: {error.strerror}") from None
    if done.returncode != 0:
        said = done.stderr.decode("utf-8", "replace").strip().splitlines()
        reason = said[-1] if done.returncode == 3 and said else "the document reader failed"
        raise DocumentError(reason)
    text = done.stdout.decode("utf-8", "replace")
    if len(text) > MAX_CHARS:
        raise DocumentError(f"it has more than {MAX_CHARS:,} characters of text")
    return text


def _lines(text: str) -> tuple[str, ...]:
    lines: list[str] = []
    for line in text.replace("\x00", "").splitlines():
        if len(line) > WRAP and not line.startswith("|"):
            lines.extend(textwrap.wrap(line, WRAP, break_on_hyphens=False) or [""])
        else:
            lines.append(line)
    if all(not line.strip() or _MARK.fullmatch(line.strip()) for line in lines):
        return ()
    while not lines[-1].strip():
        lines.pop()
    return tuple(lines)


def headings(lines: Sequence[str]) -> list[tuple[int, str]]:
    """Where the pages, slides, sheets and chapters begin: line number and title."""
    found: list[tuple[int, str]] = []
    for number, line in enumerate(lines, 1):
        mark = _MARK.fullmatch(line.strip())
        if mark is not None:
            word = "slide" if "Slide" in line else "page"
            following = (text.strip(" #|") for text in lines[number : number + 6])
            title = next((text for text in following if text), "")
            found.append((number, f"{word} {mark[1]}: {title}".rstrip(": ")))
            continue
        heading = _HEADING.fullmatch(line.strip())
        if heading is not None and not (found and "slide" in found[-1][1][:5]):
            found.append((number, f"{heading[1]} {heading[2].strip()}"))
    return found

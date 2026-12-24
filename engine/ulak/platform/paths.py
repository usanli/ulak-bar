"""Platform path helpers for the path sandbox (DESIGN.md section 11.1).

Decoration stripping, Windows reserved names, the long path prefix and the
case collision check. The rules themselves are applied by
`ulak.core.policy.PathPolicy`; this module only knows about names and the
file system.
"""

from __future__ import annotations

import os
import sys
import tempfile
import unicodedata
from pathlib import Path

# Above this many characters an absolute path gets the \\?\ prefix on
# Windows (MAX_PATH is 260; the margin leaves room for temp file names).
LONG_PATH_LIMIT = 240

# Backticks and quotes a model or a chat UI puts around a path, including
# the typographic quotes some chat UIs substitute.
_DECORATION = "`'\"\u2018\u2019\u201c\u201d"

_RESERVED_STEMS = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {"COM" + c for c in "0123456789\u00b9\u00b2\u00b3"}
    | {"LPT" + c for c in "0123456789\u00b9\u00b2\u00b3"}
)


def strip_decoration(raw: str) -> str:
    """Remove surrounding whitespace, backticks and quotes; may return ""."""
    text = raw
    while True:
        stripped = text.strip().strip(_DECORATION)
        if stripped == text:
            return text
        text = stripped


def is_reserved_segment(segment: str) -> bool:
    """True for a Windows device name or a segment ending with a space or a dot.

    The device name is the stem before the first dot, compared
    case-insensitively, so `com1.txt` and `CON` are reserved. The check is
    applied on every platform so that a repository stays portable. The
    segments "." and ".." also end with a dot; callers remove them first.
    """
    if segment.endswith((" ", ".")):
        return True
    stem = segment.split(".", 1)[0].rstrip(" ")
    return stem.upper() in _RESERVED_STEMS


def _add_long_prefix(path: str) -> str:
    """The \\\\?\\ form of an absolute Windows path (UNC paths use \\\\?\\UNC\\)."""
    if path.startswith(("\\\\?\\", "\\\\.\\")):
        return path
    if path.startswith("\\\\"):
        return "\\\\?\\UNC\\" + path[2:]
    return "\\\\?\\" + path


def long_path(p: Path) -> Path:
    """`p` with the \\\\?\\ prefix on Windows when it is longer than 240 characters.

    On other platforms, and for shorter paths, `p` is returned unchanged.
    The prefixed form needs an absolute path with backslashes and no "." or
    ".." segments, so the path is made absolute and normalised first.
    """
    if sys.platform != "win32":
        return p
    text = os.path.abspath(str(p))
    if len(text) <= LONG_PATH_LIMIT:
        return p
    return Path(_add_long_prefix(text))


def _fold(name: str) -> str:
    return unicodedata.normalize("NFC", name).casefold()


def case_insensitive_sibling(parent: Path, name: str) -> str | None:
    """An entry of `parent` that differs from `name` only in case, or None.

    Entries are compared after NFC normalisation and case folding, so a
    name written in a different Unicode form counts as the same name. An
    entry spelled exactly as `name` is not reported. A missing or unreadable
    parent gives None.
    """
    try:
        entries = os.listdir(parent)
    except OSError:
        return None
    wanted = _fold(name)
    for entry in sorted(entries):
        if entry != name and _fold(entry) == wanted:
            return entry
    return None


def filesystem_is_case_insensitive(probe_dir: Path) -> bool:
    """Probe whether the file system holding `probe_dir` ignores case.

    Creates a temporary file with a lowercase name in `probe_dir`, checks
    whether the uppercase spelling names the same file, and removes it.
    When the probe file cannot be created, the platform default is
    returned (True on Windows and macOS), which errs towards the extra
    collision check.
    """
    try:
        fd, lower = tempfile.mkstemp(prefix="ulak-case-probe-", dir=probe_dir)
    except OSError:
        return sys.platform in ("win32", "darwin")
    try:
        os.close(fd)
        head, tail = os.path.split(lower)
        upper = os.path.join(head, tail.upper())
        try:
            return os.path.samefile(lower, upper)
        except OSError:
            return False
    finally:
        try:
            os.unlink(lower)
        except OSError:
            pass

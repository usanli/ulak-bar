"""Which files of the project a command changed, as far as git shows it.

`look` notes the files that differ from HEAD with their size and time;
`between` compares two looks. Files git ignores do not count, secret files are
left out (`GitInfo.changed_paths`), and nothing is read. A file that a command
changed and committed at once is not named: the command says that itself.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from ulak.core.context.repo_map import clean
from ulak.core.gitinfo import GitInfo
from ulak.platform.paths import long_path

# With more changed files than this a look costs too much.
MAX_FILES = 3_000
_Stamp = tuple[int, int, int]


@dataclass(frozen=True)
class Look:
    root: Path
    commit: str
    files: dict[str, _Stamp | None]  # None: the file is not there
    new: frozenset[str]  # those HEAD does not have


def look(root: Path, git: GitInfo | None) -> Look | None:
    """The changed files now; None without git."""
    found = git.changed_paths() if git is not None else None
    if git is None or found is None or len(found) > MAX_FILES:
        return None
    return Look(
        root,
        git.commit(),
        {path: _stamp(root, path) for path, _ in found},
        frozenset(path for path, in_head in found if not in_head),
    )


def between(before: Look, after: Look) -> list[str]:
    """What changed from one look to the other: `a.py`, `b.py (new)`, `c.py (deleted)`."""
    found: dict[str, str] = {}
    for path, stamp in after.files.items():
        if path in before.files:
            old = before.files[path]
            if old != stamp:
                found[path] = " (deleted)" if stamp is None else " (new)" if old is None else ""
        elif before.commit == after.commit:
            # With another commit checked out, a file can differ from it untouched.
            found[path] = " (deleted)" if stamp is None else " (new)" if path in after.new else ""
    for path, old in before.files.items():
        if path not in after.files:
            # Like HEAD again, or an untracked file that is gone.
            stamp = _stamp(after.root, path)
            if stamp != old:
                found[path] = " (deleted)" if stamp is None else " (new)" if old is None else ""
    return [clean(path) + what for path, what in sorted(found.items())]


def _stamp(root: Path, path: str) -> _Stamp | None:
    try:
        found = os.lstat(long_path(root / path))
    except (OSError, ValueError):
        return None
    return found.st_size, found.st_mtime_ns, found.st_ino

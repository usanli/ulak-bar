"""Session baseline: the changes a session found when it started (decision 0028).

Windows trial, 2026-10-18: after `new-chat` the model saw an uncommitted
label change from an earlier session in a diff against HEAD, took it for
stray work of this session, put the committed text back, and said in DONE
that the label was kept. The checks passed. Nothing in the requests said
which changes were there before the session.

`record_baseline(session, git)` runs once when a session is created. It
lists the files below the root that differ from git HEAD (modified,
staged, deleted and untracked files; secret files left out), hashes each
regular file with SHA-256 (the bytes are not copied anywhere), saves the
result as `SessionState.baseline` and logs one `baseline_recorded` event.
A path that resolves outside the root (through a linked directory) is
not read. Without
git, or outside a repository, it records no files and the baseline's
`note` says why; `baseline_line` gives the user one line about either
case, once, at the start.

The context builder lists the baseline files in every bootstrap (DESIGN.md
9.6). `find_reverts` is the check the step machine runs after a write to a
baseline file: it finds the places where the edit turned lines that
differed between HEAD and the baseline back to their HEAD text. It warns;
it never refuses. The baseline content it needs is the undo snapshot of
ulak's first write to the file, which `objects/` holds under the same
hash when the file had not changed since the start. `net_changes` and
`net_change_lines` are the session's net diff against its start, shown at
DONE and by `ulak status`: for each file ulak wrote, the content before
its first change in the session (the undo snapshot) against the file now;
a baseline file ulak did not write is listed when its hash changed,
without line counts.

Line comparisons work on bytes split at LF with a trailing CR removed, so
a CRLF working tree compares equal to an LF blob in HEAD, and any
ASCII-compatible encoding works. Files larger than `MAX_COMPARE_BYTES` are
not compared (no revert check, no line counts), and neither are two
versions whose diff would take more than `MAX_DIFF_STEPS` (see `_opcodes`).
The revert check also counts how often each changed block occurs, against
a budget of its own, `MAX_REVERT_STEPS` (see `_Occurrences`); past it the
file is not compared either.
"""

from __future__ import annotations

import bisect
import difflib
import hashlib
import os
import stat
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, TypeAlias

from ulak.core.context.repo_map import _clean
from ulak.core.gitinfo import GitInfo, find_git
from ulak.core.policy import _real, _Unresolvable, _within
from ulak.core.session import Baseline, BaselineChange, BaselineFile, Session
from ulak.core.types import UlakError
from ulak.platform.paths import long_path

__all__ = [
    "BASELINE_NOTE_NO_GIT",
    "BASELINE_NOTE_NO_REPOSITORY",
    "BASELINE_NOTE_STATUS_FAILED",
    "MAX_BASELINE_FILES",
    "MAX_COMPARE_BYTES",
    "NetChange",
    "Revert",
    "baseline_entry",
    "baseline_line",
    "find_reverts",
    "net_change_lines",
    "net_changes",
    "record_baseline",
    "reverts_of_write",
]

# At most this many changed files are recorded; the rest are counted.
MAX_BASELINE_FILES = 200
# Files up to this size are hashed; larger ones are recorded by path only.
MAX_HASH_BYTES = 32 * 1024 * 1024
# Files up to this size are compared line by line (revert check, net diff).
MAX_COMPARE_BYTES = 1024 * 1024
# One line diff stops after this many steps (lines looked at, roughly) and
# the files count as not compared; well under a second in CPython.
MAX_DIFF_STEPS = 2_000_000
# The block counts of one revert check stop after this many steps (lines
# compared, roughly) and the file counts as not compared.
MAX_REVERT_STEPS = 2_000_000
# A gap of the anchored diff with at most this many line pairs goes to difflib.
MAX_DENSE_PAIRS = 10_000

BASELINE_NOTE_NO_GIT = "git was not found"
BASELINE_NOTE_NO_REPOSITORY = "the project is not in a git repository"
BASELINE_NOTE_STATUS_FAILED = "git status failed"

_CASE_INSENSITIVE = sys.platform in ("win32", "darwin")

NetStatus: TypeAlias = Literal["modified", "created", "deleted"]


def _key(path: str) -> str:
    return path.casefold() if _CASE_INSENSITIVE else path


# Recording


def record_baseline(session: Session, git: GitInfo) -> Baseline:
    """Record, save and log the files that differ from HEAD below the session's root.

    Call once, right after `Session.create`. Returns the baseline also
    when nothing could be recorded (its `note` says why).
    """
    root = session.root
    note = ""
    files: list[BaselineFile] = []
    more = 0
    if find_git(root) is None:
        note = BASELINE_NOTE_NO_GIT
    elif not git.available():
        note = BASELINE_NOTE_NO_REPOSITORY
    else:
        changed = git.changed_paths()
        if changed is None:
            note = BASELINE_NOTE_STATUS_FAILED
        else:
            more = max(0, len(changed) - MAX_BASELINE_FILES)
            real_root = _real_root(root)
            for rel, in_head in changed[:MAX_BASELINE_FILES]:
                files.append(_record_file(root, real_root, rel, in_head))
    baseline = Baseline(files=tuple(files), more=more, note=note)
    session.state.baseline = baseline
    session.save_state()
    if note:
        session.append_event("baseline_recorded", files=0, note=note)
    else:
        session.append_event("baseline_recorded", files=len(files), more=more)
    return baseline


def _record_file(root: Path, real_root: Path | None, rel: str, in_head: bool) -> BaselineFile:
    """The baseline record of one changed file: its hash only, never a copy of the bytes."""
    change: BaselineChange = "modified" if in_head else "added"
    path = _local(root, real_root, rel)
    if path is None:
        # Through a link that leaves the root: git sees no file there.
        return BaselineFile(rel, None, "deleted" if in_head else change)
    try:
        info = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return BaselineFile(rel, None, "deleted")
    except (OSError, ValueError):
        return BaselineFile(rel, None, change)
    if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_HASH_BYTES:
        return BaselineFile(rel, None, change)
    try:
        with open(path, "rb") as handle:
            data = handle.read(MAX_HASH_BYTES + 1)
    except OSError:
        return BaselineFile(rel, None, change)
    if len(data) > MAX_HASH_BYTES:
        return BaselineFile(rel, None, change)
    return BaselineFile(rel, hashlib.sha256(data).hexdigest(), change)


def _real_root(root: Path) -> Path | None:
    try:
        return _real(root)
    except _Unresolvable:
        return None


def _local(root: Path, real_root: Path | None, rel: str, *, follow: bool = False) -> Path | None:
    """`rel` below `root` for I/O; None when it resolves outside the root.

    git does not follow symlinks, but the file system does: a tracked
    directory replaced by a link to a directory outside the root would
    otherwise make ulak read, and report on, a file outside the root. The
    directory holding `rel` must resolve inside the root; with `follow`
    (the caller opens the file and so follows a link in the last
    component) the whole path must.
    """
    joined = root.joinpath(*rel.split("/"))
    if real_root is None:
        return None
    try:
        if not _within(_real(joined if follow else joined.parent), real_root):
            return None
    except _Unresolvable:
        return None
    return long_path(joined)


def baseline_line(baseline: Baseline | None) -> str | None:
    """One line for the user about the baseline just recorded; None for a clean tree."""
    if baseline is None:
        return None
    if baseline.note:
        return (
            f"note: no baseline of earlier changes was recorded ({baseline.note}), so the "
            "model is not told which files were changed before this session"
        )
    count = len(baseline.files) + baseline.more
    if count == 0:
        return None
    names = ", ".join(_clean(f.path) for f in baseline.files[:3])
    if count > 3:
        names += ", ..."
    noun = "file" if count == 1 else "files"
    return (
        f"baseline: {count} {noun} already changed before this session ({names}); the model "
        "is asked to keep those changes"
    )


def baseline_entry(baseline: Baseline | None, path: str) -> BaselineFile | None:
    """The baseline record of `path`, or None (case-insensitive on Windows and macOS)."""
    if baseline is None:
        return None
    key = _key(path)
    for entry in baseline.files:
        if _key(entry.path) == key:
            return entry
    return None


# Comparing lines


def _lines(data: bytes | None) -> list[bytes]:
    """Lines without their LF and a trailing CR; [] for None (an absent file)."""
    if not data:
        return []
    lines = data.split(b"\n")
    if lines[-1] == b"":
        lines.pop()
    return [line[:-1] if line.endswith(b"\r") else line for line in lines]


Opcode: TypeAlias = tuple[str, int, int, int, int]


class _OverBudget(Exception):
    """The line diff ran out of `MAX_DIFF_STEPS`."""


def _opcodes(a: Sequence[bytes], b: Sequence[bytes]) -> list[Opcode] | None:
    """The diff of `a` into `b` as difflib-style opcodes; None when it would cost too much.

    difflib alone is quadratic or worse on files with many repeated lines
    (a package-lock.json near `MAX_COMPARE_BYTES` took minutes). This is an
    anchored diff in the manner of patience diff: the common head and tail
    are stripped, lines that occur exactly once on both sides are matched
    in order (longest increasing subsequence) and the gaps between those
    anchors are diffed the same way. A small gap goes to difflib; a large
    gap without an anchor is one replaced block. Every step counts against
    `MAX_DIFF_STEPS`; past it the files are not compared (None).
    """
    budget = [MAX_DIFF_STEPS]

    def spend(steps: int) -> None:
        budget[0] -= steps
        if budget[0] < 0:
            raise _OverBudget

    hunks: list[tuple[int, int, int, int]] = []
    stack: list[tuple[int, int, int, int]] = [(0, len(a), 0, len(b))]
    try:
        while stack:
            alo, ahi, blo, bhi = stack.pop()
            spend(1)
            while alo < ahi and blo < bhi and a[alo] == b[blo]:
                alo += 1
                blo += 1
            while alo < ahi and blo < bhi and a[ahi - 1] == b[bhi - 1]:
                ahi -= 1
                bhi -= 1
            spend((ahi - alo) + (bhi - blo))
            if alo == ahi or blo == bhi:
                if alo < ahi or blo < bhi:
                    hunks.append((alo, ahi, blo, bhi))
                continue
            pairs = (ahi - alo) * (bhi - blo)
            if pairs <= MAX_DENSE_PAIRS:
                # Small: difflib, whose cost the size bounds.
                spend(pairs)
                matcher = difflib.SequenceMatcher(None, a[alo:ahi], b[blo:bhi], autojunk=False)
                for tag, i1, i2, j1, j2 in matcher.get_opcodes():
                    if tag != "equal":
                        hunks.append((alo + i1, alo + i2, blo + j1, blo + j2))
                continue
            anchors = _anchors(a, alo, ahi, b, blo, bhi)
            spend(len(anchors) * 2)
            if not anchors:
                hunks.append((alo, ahi, blo, bhi))
                continue
            # Push the gaps in reverse so that they are handled left to right.
            gaps: list[tuple[int, int, int, int]] = []
            i, j = alo, blo
            for ai, bj in anchors:
                gaps.append((i, ai, j, bj))
                i, j = ai + 1, bj + 1
            gaps.append((i, ahi, j, bhi))
            stack.extend(reversed(gaps))
    except _OverBudget:
        return None
    hunks.sort(key=lambda hunk: (hunk[0], hunk[2]))
    codes: list[Opcode] = []
    i = j = 0
    for i1, i2, j1, j2 in hunks:
        if codes and codes[-1][0] != "equal" and (i1, j1) == (i, j):
            # Two hunks that touch are one, as difflib would report them.
            _tag_before, i1, _i2, j1, _j2 = codes.pop()
        elif (i1, j1) != (i, j):
            codes.append(("equal", i, i1, j, j1))
        codes.append((_tag(i1, i2, j1, j2), i1, i2, j1, j2))
        i, j = i2, j2
    if (i, j) != (len(a), len(b)):
        codes.append(("equal", i, len(a), j, len(b)))
    return codes


def _tag(i1: int, i2: int, j1: int, j2: int) -> str:
    if i1 == i2:
        return "insert"
    if j1 == j2:
        return "delete"
    return "replace"


def _anchors(
    a: Sequence[bytes], alo: int, ahi: int, b: Sequence[bytes], blo: int, bhi: int
) -> list[tuple[int, int]]:
    """Lines unique on both sides of the ranges, matched in order: (index in a, index in b)."""
    count_a: dict[bytes, int] = {}
    for i in range(alo, ahi):
        count_a[a[i]] = count_a.get(a[i], 0) + 1
    where_b: dict[bytes, int] = {}
    for j in range(blo, bhi):
        line = b[j]
        if count_a.get(line) == 1:
            where_b[line] = -1 if line in where_b else j
    pairs = [
        (i, where_b[a[i]])
        for i in range(alo, ahi)
        if count_a[a[i]] == 1 and where_b.get(a[i], -1) >= 0
    ]
    # The longest run of pairs whose b index rises (patience sorting).
    tails: list[int] = []  # b index of the last pair of each pile
    tops: list[int] = []  # index into pairs of that pair
    back: list[int] = []
    for n, (_i, j) in enumerate(pairs):
        pile = bisect.bisect_left(tails, j)
        back.append(tops[pile - 1] if pile else -1)
        if pile == len(tails):
            tails.append(j)
            tops.append(n)
        else:
            tails[pile] = j
            tops[pile] = n
    chain: list[tuple[int, int]] = []
    n = tops[-1] if tops else -1
    while n >= 0:
        chain.append(pairs[n])
        n = back[n]
    chain.reverse()
    return chain


def _hunks(a: Sequence[bytes], b: Sequence[bytes]) -> list[tuple[int, int]] | None:
    """The ranges of `a` that differ in `b` (an insertion is an empty range); None: not compared."""
    codes = _opcodes(a, b)
    if codes is None:
        return None
    return [(i1, i2) for tag, i1, i2, _j1, _j2 in codes if tag != "equal"]


class _Hunks:
    """The ranges of one side that differ, sorted, for `touched` lookups in log time."""

    def __init__(self, hunks: Sequence[tuple[int, int]]) -> None:
        self.hunks = list(hunks)
        self.ends = [a2 for _a1, a2 in self.hunks]

    def touched(self, start: int, end: int) -> bool:
        """True when a hunk changes the range [start, end) of HEAD, or inserts at `start`.

        For an empty range (lines inserted before the session at `start`) a
        hunk that reaches `start` counts, also at its edge. For a non-empty
        range a hunk counts when it overlaps it, or inserts strictly inside
        it. The hunks are sorted and do not overlap, so only those from the
        first one ending at or after `start` need a look.
        """
        k = bisect.bisect_left(self.ends, start)
        while k < len(self.hunks) and self.hunks[k][0] <= end:
            a1, a2 = self.hunks[k]
            k += 1
            if start == end:
                if a1 <= start <= a2:
                    return True
            elif a1 == a2:
                if start < a1 < end:
                    return True
            elif a1 < end and start < a2:
                return True
        return False


class _Occurrences:
    """Counts how often a block of lines occurs in `lines`, within a step budget.

    The places of every line are indexed once. A block of one line is a
    lookup. A longer block is compared at each place of its rarest line,
    and the count is kept per block, so a block that changed in many
    places (a blank line a formatter added after every statement) costs
    one scan. Each comparison counts its lines against `budget`, shared
    by the counters of one check; past it `_OverBudget` is raised.
    """

    def __init__(self, lines: Sequence[bytes], budget: list[int]) -> None:
        self.lines = lines
        self.budget = budget
        self.places: dict[bytes, list[int]] = {}
        for i, line in enumerate(lines):
            self.places.setdefault(line, []).append(i)
        self.known: dict[tuple[bytes, ...], int] = {}

    def count(self, block: Sequence[bytes]) -> int:
        size = len(block)
        if size == 0 or size > len(self.lines):
            return 0
        if size == 1:
            return len(self.places.get(block[0], ()))
        key = tuple(block)
        known = self.known.get(key)
        if known is not None:
            return known
        self._spend(size)
        offset, rarest = min(
            enumerate(self.places.get(line, ()) for line in key), key=lambda item: len(item[1])
        )
        self._spend(len(rarest) * size)
        found = 0
        end = len(self.lines)
        for place in rarest:
            start = place - offset
            if (
                start >= 0
                and start + size <= end
                and tuple(self.lines[start : start + size]) == key
            ):
                found += 1
        self.known[key] = found
        return found

    def _spend(self, steps: int) -> None:
        self.budget[0] -= steps
        if self.budget[0] < 0:
            raise _OverBudget


def _map_line(opcodes: Sequence[Opcode], starts: Sequence[int], index: int) -> int:
    """Where line `index` of the old side lands on the new side (0-based).

    `starts` is the old-side start of each opcode, for the lookup.
    """
    if not opcodes:
        return 0
    k = max(0, bisect.bisect_right(starts, index) - 1)
    # An empty opcode (an insertion) at `index` comes before the one holding it.
    while k > 0 and opcodes[k - 1][1] == opcodes[k - 1][2] == index:
        k -= 1
    for tag, i1, i2, j1, _j2 in opcodes[k:]:
        if tag == "equal" and i1 <= index < i2:
            return j1 + (index - i1)
        if i1 <= index < i2 or (i1 == i2 == index):
            return j1
        if i1 > index:
            break
    return opcodes[-1][4]


def _too_large(*items: bytes | None) -> bool:
    return any(item is not None and len(item) > MAX_COMPARE_BYTES for item in items)


@dataclass(frozen=True)
class Revert:
    """A change made before the session that an edit turned back to its HEAD text."""

    line: int  # 1-based line in the file after the edit where the HEAD text now stands
    earlier: tuple[str, ...]  # the lines as they were before the session (UTF-8, replaced)
    head: tuple[str, ...] = ()  # the HEAD lines that stand there now (UTF-8, replaced)


def find_reverts(
    head: bytes | None, base: bytes | None, before: bytes | None, after: bytes | None
) -> list[Revert]:
    """The changes of `base` against `head` that `before` -> `after` turned back to `head`.

    `head` is the file in HEAD (None: not in HEAD), `base` the file when
    the session started, `before` and `after` the file around one write
    (None: absent). A change counts when `before` still differed from HEAD
    at its place and `after` holds the HEAD text there, and the earlier
    text is gone from the file (or, for lines deleted before the session,
    the HEAD lines are back) compared with `base`, not with `before`: a
    revert done in two writes (the earlier text changed first, the HEAD
    text put back later) is found at the second. Files larger than
    `MAX_COMPARE_BYTES`, files whose diff exceeds `MAX_DIFF_STEPS`, and
    files whose block counts exceed `MAX_REVERT_STEPS` are not compared.
    """
    if _too_large(head, base, before, after):
        return []
    head_lines, base_lines = _lines(head), _lines(base)
    before_lines, after_lines = _lines(before), _lines(after)
    base_codes = _opcodes(head_lines, base_lines)
    if base_codes is None:
        return []
    changed = [(i1, i2, j1, j2) for tag, i1, i2, j1, j2 in base_codes if tag != "equal"]
    if not changed:
        return []
    before_ranges = _hunks(head_lines, before_lines)
    after_codes = _opcodes(head_lines, after_lines)
    if before_ranges is None or after_codes is None:
        return []
    before_hunks = _Hunks(before_ranges)
    after_hunks = _Hunks([(i1, i2) for tag, i1, i2, _j1, _j2 in after_codes if tag != "equal"])
    after_starts = [code[1] for code in after_codes]
    budget = [MAX_REVERT_STEPS]
    in_after, in_base = _Occurrences(after_lines, budget), _Occurrences(base_lines, budget)
    found: list[Revert] = []
    for i1, i2, j1, j2 in changed:
        if not before_hunks.touched(i1, i2) or after_hunks.touched(i1, i2):
            continue
        earlier = base_lines[j1:j2]
        restored = head_lines[i1:i2]
        try:
            if earlier:
                # The earlier text is gone from the file.
                if in_after.count(earlier) >= in_base.count(earlier):
                    continue
            elif in_after.count(restored) <= in_base.count(restored):
                # Lines deleted before the session are not back.
                continue
        except _OverBudget:
            return []
        found.append(
            Revert(
                line=_map_line(after_codes, after_starts, i1) + 1,
                earlier=tuple(line.decode("utf-8", "replace") for line in earlier),
                head=tuple(line.decode("utf-8", "replace") for line in restored),
            )
        )
    return found


def reverts_of_write(
    session: Session,
    root: Path,
    git: GitInfo,
    entry: BaselineFile,
    before_sha: str | None,
    after_sha: str | None,
) -> list[Revert]:
    """`find_reverts` for one write of ulak to the baseline file `entry`.

    `before_sha` and `after_sha` are the hashes of the write (the
    `FileChange`); the bytes come from the undo snapshot and from the file
    on disk. Returns [] whenever a side cannot be had: HEAD unknown to git,
    baseline content not kept (too large), a snapshot missing, or the file
    already changed again.
    """
    if entry.change == "added":
        head: bytes | None = None
    else:
        head = git.head_file(entry.path, max_bytes=MAX_COMPARE_BYTES)
        if head is None:
            return []
    if entry.change == "deleted":
        base: bytes | None = None
    else:
        base = _object(session, entry.sha256)
        if base is None:
            return []
    before = _object(session, before_sha)
    if before_sha is not None and before is None:
        return []
    after: bytes | None = None
    if after_sha is not None:
        after = _read_now(root, entry.path, _real_root(root))
        if after is None or hashlib.sha256(after).hexdigest() != after_sha:
            return []
    return find_reverts(head, base, before, after)


# The session's net diff


@dataclass(frozen=True)
class NetChange:
    """How one file differs now from the start of the session."""

    path: str
    status: NetStatus
    added: int | None  # lines; None when the file was not compared
    removed: int | None
    before_session: bool = False  # the file was in the baseline
    reverted: int = 0  # baseline changes now back to their HEAD text
    by_ulak: bool = True  # False: ulak never wrote it; something else changed it


def _read_now(root: Path, rel: str, real_root: Path | None) -> bytes | None:
    """The file's bytes now; None when absent, outside the root, not a regular file or too large."""
    path = _local(root, real_root, rel, follow=True)
    if path is None:
        return None
    try:
        info = os.stat(path)
    except (OSError, ValueError):
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_HASH_BYTES:
        return None
    try:
        with open(path, "rb") as handle:
            return handle.read()
    except OSError:
        return None


def _exists(root: Path, rel: str, real_root: Path | None) -> bool:
    """True when `rel` exists below the root (a dangling link counts; a path outside does not)."""
    path = _local(root, real_root, rel)
    if path is None:
        return False
    try:
        return os.path.lexists(path)
    except (OSError, ValueError):
        return False


def _object(session: Session, sha: str | None) -> bytes | None:
    if sha is None:
        return None
    try:
        data = session.read_object(sha)
    except UlakError:
        return None
    return data if hashlib.sha256(data).hexdigest() == sha else None


def _counts(old: bytes | None, new: bytes | None) -> tuple[int | None, int | None]:
    if _too_large(old, new):
        return None, None
    codes = _opcodes(_lines(old), _lines(new))
    if codes is None:
        return None, None
    added = removed = 0
    for tag, i1, i2, j1, j2 in codes:
        if tag != "equal":
            removed += i2 - i1
            added += j2 - j1
    return added, removed


def _first_states(session: Session) -> dict[str, tuple[str, str | None]]:
    """For each file ulak changed: (path as logged, hash before its first change)."""
    first: dict[str, tuple[str, str | None]] = {}
    for event in session.events():
        if event.get("type") not in ("file_written", "file_deleted", "undo"):
            continue
        if event.get("type") == "undo" and event.get("status") not in ("restored", "deleted"):
            continue
        path = event.get("path")
        before = event.get("before")
        if not isinstance(path, str) or not path:
            continue
        if before is not None and not isinstance(before, str):
            continue
        first.setdefault(_key(path), (path, before))
    return first


def net_changes(session: Session, root: Path, git: GitInfo | None) -> list[NetChange]:
    """The session's net changes against its start, in the order first changed.

    Files ulak wrote, from the undo snapshots; a file whose content is
    back to where it started is left out. Baseline files that ulak never
    wrote are listed when their content differs from the baseline hash
    (`by_ulak` False: a command, a check or another program changed them),
    without line counts: only the hash of their start is kept.
    `git` gives the HEAD content for counting baseline changes that are
    back to HEAD; None skips that count.
    """
    baseline = session.state.baseline
    changes: list[NetChange] = []
    first = _first_states(session)
    real_root = _real_root(root)
    for path, start_sha in first.values():
        now = _read_now(root, path, real_root)
        exists = now is not None or _exists(root, path, real_root)
        now_sha = hashlib.sha256(now).hexdigest() if now is not None else None
        if not exists and start_sha is None:
            continue
        if now is not None and now_sha == start_sha:
            continue
        start = _object(session, start_sha)
        status: NetStatus = (
            "created" if start_sha is None else "deleted" if not exists else "modified"
        )
        if (start_sha is not None and start is None) or (exists and now is None):
            added, removed = None, None
        else:
            added, removed = _counts(start, now)
        entry = baseline_entry(baseline, path)
        changes.append(
            NetChange(
                path=path,
                status=status,
                added=added,
                removed=removed,
                before_session=entry is not None,
                reverted=_reverted(session, entry, now, exists, git),
            )
        )
    if baseline is not None:
        for entry in baseline.files:
            if _key(entry.path) in first:
                continue
            now = _read_now(root, entry.path, real_root)
            exists = now is not None or _exists(root, entry.path, real_root)
            if entry.change == "deleted":
                if not exists:
                    continue
                status = "created"
            elif not exists:
                status = "deleted"
            elif entry.sha256 is None or now is None:
                continue  # not hashed at the start, or too large now: cannot tell
            elif hashlib.sha256(now).hexdigest() == entry.sha256:
                continue
            else:
                status = "modified"
            start = _object(session, entry.sha256)
            if (entry.sha256 is not None and start is None) or (exists and now is None):
                added, removed = None, None
            else:
                added, removed = _counts(start, now)
            changes.append(
                NetChange(
                    path=entry.path,
                    status=status,
                    added=added,
                    removed=removed,
                    before_session=True,
                    reverted=_reverted(session, entry, now, exists, git),
                    by_ulak=False,
                )
            )
    return changes


def _reverted(
    session: Session,
    entry: BaselineFile | None,
    now: bytes | None,
    exists: bool,
    git: GitInfo | None,
) -> int:
    """How many changes of the baseline file are back to their HEAD text now."""
    if entry is None or git is None or (exists and now is None):
        return 0
    if entry.change == "deleted":
        base: bytes | None = None
    else:
        base = _object(session, entry.sha256)
        if base is None:
            return 0
    if entry.change == "added":
        head: bytes | None = None
    else:
        head = git.head_file(entry.path, max_bytes=MAX_COMPARE_BYTES)
        if head is None:
            return 0
    return len(find_reverts(head, base, base, now))


def net_change_lines(changes: Sequence[NetChange]) -> list[str]:
    """The net diff for the terminal: a total line, then one line per file."""
    if not changes:
        return ["net changes of this session: none"]
    added = sum(c.added or 0 for c in changes)
    removed = sum(c.removed or 0 for c in changes)
    noun = "file" if len(changes) == 1 else "files"
    lines = [
        (
            f"net changes of this session (against its start): {len(changes)} {noun}, "
            f"+{added} -{removed}"
        )
    ]
    for change in changes:
        counts: str
        if change.added is None or change.removed is None:
            counts = "changed" if change.status == "modified" else change.status
        elif change.status == "created":
            counts = f"created, +{change.added}"
        elif change.status == "deleted":
            counts = f"deleted, -{change.removed}"
        else:
            counts = f"+{change.added} -{change.removed}"
        notes: list[str] = []
        if not change.by_ulak:
            notes.append("not written by ulak")
        if change.before_session:
            notes.append("changed before the session too")
        if change.reverted:
            earlier = "change is" if change.reverted == 1 else "changes are"
            notes.append(f"{change.reverted} earlier {earlier} back to the last commit")
        suffix = f" ({'; '.join(notes)})" if notes else ""
        lines.append(f"  {_clean(change.path)}: {counts}{suffix}")
    return lines

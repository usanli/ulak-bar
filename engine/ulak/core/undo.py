"""Undo snapshots and restore (DESIGN 12, decision 0010).

Before a step writes or deletes a file, the applier calls `snapshot`, which
stores the file's current bytes in the session's `objects/` and returns
their SHA-256 (None for a file that does not exist). After the write it
calls `record` with the `FileChange`, which appends a `file_written` event
(`file_deleted` when the file was deleted), both carrying `path`, `before`,
`after`, `level`, `diff_ref`, `note` and `mode` (the POSIX mode bits of the
file before the change, used to recreate a deleted file; null on Windows).

Undo reads the event log, so it works in a later process. Reversing one
change: when the file's current hash equals the change's `after` hash (None
for an absent file), the `before` bytes are written back exactly, or the
file is deleted when `before` is None; otherwise the file is left alone and
reported as a `conflict`, unless `force` is given. A snapshot that is no
longer in `objects/` (or no longer has its hash) is reported as `missing`
and nothing is written.

Undo is itself a step: one call of `undo_step` or `undo_session` gets the
id `u<K>` (K counts up through the session's log) and appends one `undo`
event per file with `step`, `undone`, `path`, `status`, `before`, `after`,
`mode` and `detail`. Its writes are snapshotted like any other, so
`undo_step("u<K>")` reverses an undo. `steps_with_changes` lists both kinds
of step.

A `file_written` or `file_deleted` event that repeats the previous change
of the same turn and path (same before and after hashes, for example one
from `record` and one written by a caller) counts once. A transition that
comes back later (A to B, B to A, A to B) is a real change and counts each
time; `undo` events are never merged, because undo writes exactly one per
reversed change.

`in_effect` lists the changes of turns that no undo has reversed, and
`reverse` undoes any of them as one step: the app undoes single files and
only what came after the last commit (ADR 0051).

Events hold hashes and paths, never file content; only `objects/` holds
the user's bytes (DESIGN 11.5).
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, TypeAlias

from ulak.core.session import Session
from ulak.core.textfile import TextFileStore, _store_error
from ulak.core.types import FileChange, UlakError
from ulak.platform import fileops
from ulak.platform.fileops import FileOpError

UndoStatus: TypeAlias = Literal["restored", "deleted", "conflict", "missing"]

UNDO_STEP_PREFIX = "u"

_TURN_RE = re.compile(r"t\d+")
_UNDO_RE = re.compile(r"u(\d+)")
_STEP_RE = re.compile(r"[tu]\d+")
_SHA_RE = re.compile(r"[0-9a-f]{64}")
_FILE_EVENTS = ("file_written", "file_deleted")
_CHANGED = ("restored", "deleted")


@dataclass(frozen=True)
class UndoOutcome:
    """What undo did to one file of one reversed change."""

    turn: str  # the step whose change was reversed: "t<N>", or "u<K>" for an undo
    path: str
    status: UndoStatus
    detail: str = ""  # one line for the user
    undo_id: str = ""  # the id of the undo step that produced this outcome


@dataclass(frozen=True)
class Change:
    """One change of one file by a turn ("t<N>") or an undo step ("u<K>")."""

    step: str
    path: str
    before: str | None
    after: str | None
    mode: int | None
    seq: int
    undone: str = ""  # for an undo step: the step it reversed


@dataclass
class _Log:
    changes: list[Change]
    last_undo: int  # largest K of the "u<K>" ids in the log, 0 for none


class UndoStore:
    """Snapshots before writes, the record of every change, and undo by bytes."""

    def __init__(self, session: Session, files: TextFileStore) -> None:
        self.session = session
        self.files = files
        # POSIX mode bits seen by `snapshot`, by resolved path, for `record`.
        self._modes: dict[str, int | None] = {}

    # Recording

    def snapshot(self, rel: str) -> str | None:
        """Store the current bytes of `rel` in objects/ and return their SHA-256.

        Returns None when the file does not exist. The path goes through the
        policy as for a write (PolicyRefusal when refused).
        """
        resolved = self.files.policy.resolve(rel, for_write=True)
        try:
            raw = self.files.read(resolved.rel).raw
        except FileNotFoundError:
            self._modes[resolved.rel] = None
            return None
        self._modes[resolved.rel] = _mode_of(resolved.abs)
        return self.session.store_object(raw)

    def record(self, turn_id: str, change: FileChange, *, diff_ref: str | None = None) -> None:
        """Log `change` as made by turn `turn_id` ("t<N>").

        Appends `file_written`, or `file_deleted` when `change.after_sha` is
        None. `diff_ref` is the session path of the change's diff
        (`turns/t<N>/diff-<k>.patch`), when there is one.
        """
        if not _TURN_RE.fullmatch(turn_id):
            raise UlakError(f"not a turn id: {turn_id!r}")
        mode = self._modes.get(change.path)
        self.session.append_event(
            "file_deleted" if change.after_sha is None else "file_written",
            turn=turn_id,
            path=change.path,
            before=change.before_sha,
            after=change.after_sha,
            level=change.level,
            diff_ref=diff_ref,
            note=change.note,
            mode=mode,
        )

    # Reading the log

    def steps_with_changes(self) -> list[str]:
        """Ids of the steps that changed files ("t<N>" and "u<K>"), oldest first.

        Steps are ordered by their last change in the log.
        """
        last: dict[str, int] = {}
        for change in self._log().changes:
            last[change.step] = change.seq
        return sorted(last, key=last.__getitem__)

    def in_effect(self) -> list[Change]:
        """The changes of turns that are not undone, oldest first; one brought back counts."""
        changes = self._log().changes
        on = dict.fromkeys(range(len(changes)), True)
        # The change each undo event reversed, by index.
        target: dict[int, int] = {}

        def switch(index: int, value: bool) -> None:
            on[index] = value
            if index in target:
                switch(target[index], not value)

        for index, change in enumerate(changes):
            if not change.undone:
                continue
            for earlier in range(index - 1, -1, -1):
                old = changes[earlier]
                if (
                    on[earlier]
                    and (old.step, old.path) == (change.undone, change.path)
                    and old.before == change.after
                ):
                    switch(earlier, False)
                    target[index] = earlier
                    break
        return [c for index, c in enumerate(changes) if on[index] and not c.undone]

    def reverse(self, changes: Sequence[Change], *, force: bool) -> list[UndoOutcome]:
        """Reverse `changes` (from `in_effect`, oldest first) as one undo step, the latest first."""
        return self._reverse_all(list(changes), self._log(), force)

    def _log(self) -> _Log:
        changes: list[Change] = []
        # The index in `changes` of the last change of each (turn, path).
        previous: dict[tuple[str, str], int] = {}
        last_undo = 0
        for event in self.session.events():
            kind = event.get("type")
            if kind == "undo":
                match = _UNDO_RE.fullmatch(_text(event.get("step")))
                if match is None:
                    continue
                last_undo = max(last_undo, int(match.group(1)))
                if event.get("status") not in _CHANGED:
                    continue
                step = match.group(0)
                undone = _text(event.get("undone"))
            elif kind in _FILE_EVENTS:
                step = _text(event.get("turn"))
                if not _TURN_RE.fullmatch(step):
                    continue
                undone = ""
            else:
                continue
            path = event.get("path")
            before = _sha_or_none(event.get("before"))
            after = _sha_or_none(event.get("after"))
            if not isinstance(path, str) or not path or before is False or after is False:
                continue
            if before == after:
                continue
            mode = event.get("mode")
            if isinstance(mode, bool) or not isinstance(mode, int):
                mode = None
            index = previous.get((step, path)) if kind != "undo" else None
            if index is not None:
                old = changes[index]
                if (old.before, old.after) == (before, after):
                    # The same change logged twice in a row: count it once.
                    if old.mode is None and mode is not None:
                        changes[index] = Change(
                            old.step, old.path, old.before, old.after, mode, old.seq
                        )
                    continue
            seq = event.get("seq")
            previous[(step, path)] = len(changes)
            changes.append(
                Change(step, path, before, after, mode, seq if isinstance(seq, int) else 0, undone)
            )
        return _Log(changes, last_undo)

    # Undo

    def undo_step(self, turn_id: str, *, force: bool) -> list[UndoOutcome]:
        """Reverse every change of step `turn_id`, the latest change first.

        A step without changes gives [] and logs nothing. Raises UlakError
        for an id that is neither "t<N>" nor "u<K>", and TextFileError when
        a file cannot be written or deleted (the files reversed before it
        stay reversed and are logged).
        """
        if not _STEP_RE.fullmatch(turn_id):
            raise UlakError(f"not a step id: {turn_id!r}")
        log = self._log()
        return self._reverse_all([c for c in log.changes if c.step == turn_id], log, force)

    def undo_session(self, *, force: bool) -> list[UndoOutcome]:
        """Reverse every change of the session, the latest first, as one undo step."""
        log = self._log()
        return self._reverse_all(log.changes, log, force)

    def undo_since(self, seq: int, *, force: bool) -> list[UndoOutcome]:
        """Reverse every change logged after event `seq`, the latest first, as one undo step (G5).

        Changes of undo steps after `seq` are reversed too, so the files
        end as they were when event `seq` was written.
        """
        log = self._log()
        return self._reverse_all([c for c in log.changes if c.seq > seq], log, force)

    def _reverse_all(self, changes: list[Change], log: _Log, force: bool) -> list[UndoOutcome]:
        if not changes:
            return []
        undo_id = f"{UNDO_STEP_PREFIX}{log.last_undo + 1}"
        return [self._reverse(change, undo_id, force) for change in reversed(changes)]

    def _reverse(self, change: Change, undo_id: str, force: bool) -> UndoOutcome:
        resolved = self.files.policy.resolve(change.path, for_write=True)
        raw: bytes | None = None
        current: str | None = None
        try:
            on_disk = self.files.read(resolved.rel)
        except FileNotFoundError:
            pass
        else:
            raw, current = on_disk.raw, on_disk.sha256
        mode = None if raw is None else _mode_of(resolved.abs)
        result = current
        step = change.step

        status: UndoStatus
        if current != change.after and not force:
            status = "conflict"
            detail = f"{_changed_since(current, change)}; left as it is (`ulak undo --force` overwrites it)"
        elif change.before is None:
            status = "deleted"
            if raw is None:
                detail = f"already absent; {step} created it"
            else:
                self.session.store_object(raw)
                self.files.delete(resolved.rel)
                result = None
                detail = f"deleted; {step} created it"
        elif current == change.before:
            status = "restored"
            detail = f"already has its content from before {step}"
        else:
            data = self._snapshot_bytes(change.before)
            if data is None:
                status = "missing"
                detail = (
                    f"the snapshot from before {step} ({change.before[:12]}) is missing"
                    " from the session; left as it is"
                )
            else:
                if raw is not None:
                    self.session.store_object(raw)
                self._write_bytes(
                    resolved.rel, resolved.abs, data, None if raw is not None else change.mode
                )
                result = change.before
                status = "restored"
                if raw is None:
                    detail = f"recreated with its content from before {step}"
                else:
                    detail = f"restored to its content from before {step}"

        self.session.append_event(
            "undo",
            step=undo_id,
            undone=step,
            path=resolved.rel,
            status=status,
            before=current,
            after=result,
            mode=mode,
            detail=detail,
        )
        return UndoOutcome(step, resolved.rel, status, detail, undo_id)

    def _snapshot_bytes(self, sha: str) -> bytes | None:
        """The stored bytes for `sha`, or None when missing or not matching the hash."""
        try:
            data = self.session.read_object(sha)
        except UlakError:
            return None
        if hashlib.sha256(data).hexdigest() != sha:
            return None
        return data

    def _write_bytes(self, rel: str, target: Path, data: bytes, mode: int | None) -> None:
        """Write `data` exactly, atomically; `mode` applies on POSIX to a recreated file."""
        target.parent.mkdir(parents=True, exist_ok=True)
        wanted = mode if sys.platform != "win32" else None
        try:
            fileops.atomic_write_bytes(target, data, mode=wanted)
        except FileOpError as error:
            raise _store_error(rel, target, error, "restore") from error


def _mode_of(path: Path) -> int | None:
    """POSIX mode bits of `path`, None on Windows or when it cannot be read."""
    if sys.platform == "win32":
        return None
    try:
        return stat.S_IMODE(os.stat(path).st_mode)
    except OSError:
        return None


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _sha_or_none(value: Any) -> str | None | Literal[False]:
    """A hex SHA-256 or None as logged; False for anything else."""
    if value is None:
        return None
    if isinstance(value, str) and _SHA_RE.fullmatch(value):
        return value
    return False


def _changed_since(current: str | None, change: Change) -> str:
    step = change.step
    if current is None:
        return f"the file was deleted after {step}"
    if change.after is None:
        return f"the file exists again after {step} deleted it"
    return f"the file changed after {step}"

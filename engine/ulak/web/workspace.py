"""The workspace panel of `ulak gui` (G7): the folder's files and the chat's changes.

Three read-only views of the open folder, for the page's Files and
Changes tabs:

- `list_dir` lists one directory: the entries the repository map would
  walk there (DESIGN 9.2: ignored entries and links to directories are
  left out), each marked when its name is on the never-send list.
- `read_file` returns one text file for the viewer. The path goes
  through `PathPolicy.resolve` as a model's READ does (DESIGN 11.1), so
  a protected or never-send file, a path outside the folder and a link
  that leaves it are refused with the policy's own message. Files over
  `VIEW_MAX_BYTES` are not read.
- `changes` returns the open chat's net changes against its start
  (`ulak.core.baseline.net_changes`, as DONE and `ulak status` report
  them) with a unified diff per file when both sides are at hand, small
  enough and the path passes the policy.

Nothing here writes, runs a command or sends anything to a backend; the
text stays between the server and the page on this computer.
"""

from __future__ import annotations

import difflib
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from ulak.core.baseline import NetChange, net_changes
from ulak.core.config import Config
from ulak.core.context.ignore import IgnoreRules
from ulak.core.policy import PathPolicy
from ulak.core.redact.rules import SECRET_FILE_PATTERNS
from ulak.core.session import Session
from ulak.core.textfile import TextFileStore
from ulak.core.types import PolicyRefusal, UlakError

__all__ = [
    "MAX_DIFF_LINES",
    "MAX_ENTRIES",
    "VIEW_MAX_BYTES",
    "WorkspaceError",
    "changes",
    "list_dir",
    "read_file",
]

# The largest file the viewer reads.
VIEW_MAX_BYTES = 2 * 1024 * 1024
# The most entries one directory listing returns.
MAX_ENTRIES = 5000
# A side of a diff larger than this is not compared.
MAX_DIFF_BYTES = 512 * 1024
# The most lines of one file's diff; the rest is counted, not sent.
MAX_DIFF_LINES = 4000
_BINARY_SNIFF = 8192


class WorkspaceError(UlakError):
    """A workspace request that cannot be answered; `status` is the HTTP status."""

    def __init__(self, message: str, status: int) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class _Tools:
    policy: PathPolicy
    rules: IgnoreRules


def _secret_patterns(config: Config) -> tuple[str, ...]:
    return (*SECRET_FILE_PATTERNS, *config.redact.extra_secret_files)


def _policy(root: Path, config: Config) -> PathPolicy:
    return PathPolicy(root, config.core.protected_paths, _secret_patterns(config))


def _tools(root: Path, config: Config) -> _Tools:
    rules = IgnoreRules.load(
        root,
        extra_excludes=config.context.exclude,
        ignore_file=config.core.ignore_file,
        secret_patterns=_secret_patterns(config),
    )
    return _Tools(_policy(root, config), rules)


def _parts(rel: str) -> list[str]:
    return [part for part in rel.replace("\\", "/").split("/") if part not in ("", ".")]


def list_dir(root: Path, config: Config, rel: str) -> dict[str, Any]:
    """One directory of the folder: `{"path", "entries", "truncated"}`.

    `rel` is relative to the root, "" for the root itself. Each entry is
    `{"name", "path", "dir", "secret"}`; directories come first, then
    files, each in the walk's order. A directory that the policy refuses,
    that the ignore rules leave out or that is not a directory raises
    WorkspaceError.
    """
    tools = _tools(root, config)
    parts = _parts(rel)
    if parts:
        try:
            resolved = tools.policy.resolve("/".join(parts))
        except PolicyRefusal as refusal:
            raise WorkspaceError(str(refusal), 403) from None
        if tools.rules.is_ignored(resolved.rel, True).ignored:
            raise WorkspaceError(f"{resolved.rel} is ignored (DESIGN 9.2)", 403)
        try:
            info = os.lstat(resolved.abs)
        except (OSError, ValueError):
            raise WorkspaceError(f"{resolved.rel} is not a folder", 404) from None
        attributes: int = getattr(info, "st_file_attributes", 0)
        if not stat.S_ISDIR(info.st_mode) or attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            # A link or junction to a folder is not entered, as the walk does not.
            raise WorkspaceError(f"{resolved.rel} is not a folder", 404)
        parts = resolved.rel.split("/")
    try:
        found = tools.rules.children(parts)
    except PermissionError:
        raise WorkspaceError(
            f"cannot read {'/'.join(parts) or '.'}: permission denied", 403
        ) from None
    except OSError as error:
        raise WorkspaceError(
            f"cannot read {'/'.join(parts) or '.'}: {error.strerror or error}", 404
        ) from None
    prefix = "/".join(parts)
    entries: list[dict[str, Any]] = []
    for name, is_dir in sorted(found, key=lambda item: not item[1]):
        path = f"{prefix}/{name}" if prefix else name
        entries.append(
            {
                "name": name,
                "path": path,
                "dir": is_dir,
                "secret": not is_dir and tools.rules.is_secret_file(path),
            }
        )
        if len(entries) >= MAX_ENTRIES:
            break
    return {"path": prefix, "entries": entries, "truncated": len(found) > len(entries)}


def read_file(root: Path, config: Config, rel: str) -> dict[str, Any]:
    """One file for the viewer: `{"path", "kind", "text", "size", "encoding"}`.

    `kind` is "text" (with `text`), "binary", "unsupported" (an encoding
    ulak does not read) or "too_large" (over VIEW_MAX_BYTES; not read).
    A path the policy refuses raises WorkspaceError 403, a missing one 404.
    """
    policy = _policy(root, config)
    try:
        resolved = policy.resolve(rel)
    except PolicyRefusal as refusal:
        raise WorkspaceError(str(refusal), 403) from None
    try:
        info = os.stat(resolved.abs)
    except FileNotFoundError:
        raise WorkspaceError(f"{resolved.rel} does not exist", 404) from None
    except (OSError, ValueError) as error:
        raise WorkspaceError(f"cannot read {resolved.rel}: {error}", 404) from None
    if not stat.S_ISREG(info.st_mode):
        raise WorkspaceError(f"{resolved.rel} is not a file", 404)
    result: dict[str, Any] = {
        "path": resolved.rel,
        "kind": "too_large",
        "text": None,
        "size": info.st_size,
        "encoding": "",
    }
    if info.st_size > VIEW_MAX_BYTES:
        return result
    store = TextFileStore(root, policy, config.files.fallback_encoding, VIEW_MAX_BYTES)
    try:
        found = store.read(resolved.rel)
    except PolicyRefusal as refusal:
        raise WorkspaceError(str(refusal), 403) from None
    except FileNotFoundError:
        raise WorkspaceError(f"{resolved.rel} does not exist", 404) from None
    except (UlakError, OSError) as error:
        raise WorkspaceError(f"cannot read {resolved.rel}: {error}", 404) from None
    result["kind"] = found.kind
    result["encoding"] = found.encoding
    if found.kind == "text":
        result["text"] = "\n".join(found.lines)
    return result


def changes(session: Session | None, root: Path, config: Config) -> dict[str, Any]:
    """The open chat's net changes: `{"session", "files"}`.

    Each file is `{"path", "status", "added", "removed", "by_ulak",
    "diff", "note"}`; `diff` is a unified diff (None when it cannot be
    shown, `note` then says why) and `more` counts the lines left out
    past MAX_DIFF_LINES. Without an open chat `files` is empty.
    """
    if session is None:
        return {"session": None, "files": []}
    policy = _policy(root, config)
    files = [
        _change_json(session, root, policy, change) for change in net_changes(session, root, None)
    ]
    return {"session": session.id, "files": files}


def _change_json(
    session: Session, root: Path, policy: PathPolicy, change: NetChange
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "path": change.path,
        "status": change.status,
        "added": change.added,
        "removed": change.removed,
        "by_ulak": change.by_ulak,
        "diff": None,
        "more": 0,
        "note": None,
    }
    try:
        resolved = policy.resolve(change.path)
    except PolicyRefusal as refusal:
        entry["note"] = str(refusal)
        return entry
    before = _start_bytes(session, root, change)
    if before is False:
        entry["note"] = "the content at the start of the chat is not kept"
        return entry
    after = _now_bytes(resolved.abs) if change.status != "deleted" else None
    if after is False:
        entry["note"] = "the file is too large to compare"
        return entry
    if (before is not None and len(before) > MAX_DIFF_BYTES) or (
        after is not None and len(after) > MAX_DIFF_BYTES
    ):
        entry["note"] = "the file is too large to compare"
        return entry
    if _binary(before) or _binary(after):
        entry["note"] = "binary file"
        return entry
    old = _lines(before)
    new = _lines(after)
    diff = list(
        difflib.unified_diff(
            old, new, fromfile=f"a/{change.path}", tofile=f"b/{change.path}", lineterm="", n=3
        )
    )
    entry["diff"] = "\n".join(diff[:MAX_DIFF_LINES])
    entry["more"] = max(len(diff) - MAX_DIFF_LINES, 0)
    return entry


def _start_bytes(session: Session, root: Path, change: NetChange) -> bytes | None | Literal[False]:
    """The file at the chat's start: bytes, None when it did not exist, False when not kept."""
    if change.status == "created":
        return None
    sha = _start_sha(session, change)
    if sha is None:
        return False
    try:
        return session.read_object(sha)
    except UlakError:
        return False


def _start_sha(session: Session, change: NetChange) -> str | None:
    """The hash of the file before the chat changed it, from the events or the baseline."""
    key = change.path.replace("\\", "/")
    for event in session.events():
        if event.get("type") not in ("file_written", "file_deleted", "undo"):
            continue
        if event.get("type") == "undo" and event.get("status") not in ("restored", "deleted"):
            continue
        path = event.get("path")
        if isinstance(path, str) and path.replace("\\", "/") == key:
            before = event.get("before")
            return before if isinstance(before, str) else None
    baseline = session.state.baseline
    if baseline is not None:
        for item in baseline.files:
            if item.path.replace("\\", "/") == key:
                return item.sha256
    return None


def _now_bytes(path: Path) -> bytes | None | Literal[False]:
    """The file now: bytes, None when it is gone, False when it is too large to compare."""
    try:
        info = os.stat(path)
    except (OSError, ValueError):
        return None
    if not stat.S_ISREG(info.st_mode):
        return None
    if info.st_size > MAX_DIFF_BYTES:
        return False
    try:
        with open(path, "rb") as handle:
            return handle.read()
    except OSError:
        return None


def _binary(data: bytes | None) -> bool:
    return data is not None and b"\x00" in data[:_BINARY_SNIFF]


def _lines(data: bytes | None) -> list[str]:
    if not data:
        return []
    text = data.decode("utf-8", errors="replace")
    text = text.removeprefix("\ufeff")
    return text.splitlines()

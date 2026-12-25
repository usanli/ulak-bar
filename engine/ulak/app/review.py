"""What the open chat changed since the last commit: look at it, undo it, commit it.

`overview` lists two groups of files. `files` are those ulak wrote for
this chat, each against its content before the chat's first change to it
after the last commit made here. `others` is everything else git reports
as changed: work from before the chat, or changes by a command or by the
user. ulak keeps no earlier content of those, so they can be committed
and not undone.

`undo`, `redo` and `commit` change something and never run while a reply is
carried out. Undo goes through the
session's snapshots and can be undone. `commit` refuses files
that changed after the user saw them (`stamp`).

The chat does not see an undo. `undo_note` words what it has to know, for
the user to paste.
"""

from __future__ import annotations

import difflib
import hashlib
import os
import re
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from ulak.core.baseline import MAX_HASH_BYTES, _key
from ulak.core.config import PROJECT_FILE, Config
from ulak.core.gitcommit import commit_files
from ulak.core.gitinfo import GitInfo
from ulak.core.policy import PathPolicy, PolicyRefusal
from ulak.core.redact.rules import SECRET_FILE_PATTERNS
from ulak.core.session import ULAK_DIR, Session
from ulak.core.textfile import TextFileStore
from ulak.core.types import UlakError
from ulak.core.undo import Change, UndoStore

# A file over this size, or a diff over this many lines, is not shown whole.
MAX_DIFF_BYTES = 512 * 1024
MAX_DIFF_LINES = 4000
_BINARY_SNIFF = 8192
MAX_OTHERS = 200
MAX_SUBJECT = 72
MAX_SAID = 6000
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


class ReviewError(UlakError):
    """A review request that cannot be answered; `status` is the HTTP status."""

    def __init__(self, message: str, status: int) -> None:
        super().__init__(message)
        self.status = status


class Review:
    """The open chat's changes; made anew for each request, because files change outside."""

    def __init__(self, session: Session, root: Path, config: Config) -> None:
        self.session = session
        self.root = root
        self.config = config
        patterns = (*SECRET_FILE_PATTERNS, *config.redact.extra_secret_files)
        self.policy = PathPolicy(root, config.core.protected_paths, patterns)
        # ulak's own files in the project are nobody's change.
        self.own = {_key(PROJECT_FILE), _key(config.core.ignore_file)}
        self.git = GitInfo(root, secret_patterns=patterns)
        self.store = UndoStore(
            session,
            TextFileStore(
                root, self.policy, config.files.fallback_encoding, config.context.max_file_chars
            ),
        )
        self.events = list(session.events())
        # For each path, the last commit made here that holds it.
        self.committed: dict[str, int] = {}
        self.last_commit = 0
        for event in self.events:
            if event.get("type") == "committed":
                self.last_commit = _seq(event)
                for path in event.get("paths") or ():
                    self.committed[_key(str(path))] = _seq(event)
        self.changes = [c for c in self.store.in_effect() if self._open(c.path, c.seq)]

    def _open(self, path: str, seq: int) -> bool:
        return seq > self.committed.get(_key(path), 0)

    # Reading

    def overview(self) -> dict[str, Any]:
        branch = self.git.head()
        dirty = None if branch is None else self.git.changed_paths()
        dirty_keys = {_key(path) for path, _ in dirty or ()}
        last_step = max(self.changes, key=lambda c: c.seq).step if self.changes else None
        last_paths = {_key(c.path) for c in self.changes if c.step == last_step}
        files: list[dict[str, Any]] = []
        mine: set[str] = set()
        for path, before, after in self._written():
            entry = self._compare(path, before)
            if entry is None:
                continue
            key = _key(path)
            if dirty is not None and key not in dirty_keys:
                if not self._shown_when_clean(path):
                    continue
                entry["commit"] = False
            else:
                entry["commit"] = dirty is not None
            mine.add(key)
            entry["undo"] = any(_key(c.path) == key for c in self.changes)
            active = [c.after for c in self.changes if _key(c.path) == key]
            entry["later"] = entry["sha"] != (active[-1] if active else after)
            entry["before"] = self._dirty_at_start(key) and key not in self.committed
            entry["last"] = key in last_paths
            files.append(entry)
        others = [path for path, _ in dirty or () if _key(path) not in mine | self.own]
        others = [path for path in others if not path.startswith(f"{ULAK_DIR}/")]
        return {
            "session": self.session.id,
            "git": None if branch is None else {"branch": branch[0], "merging": branch[1]},
            "files": files,
            "others": [self._other(path) for path in others[:MAX_OTHERS]],
            "others_more": max(0, len(others) - MAX_OTHERS),
            "message": self._message(files),
            "redo": self._redo(),
        }

    def _written(self) -> list[tuple[str, str | None, str | None]]:
        """(path, hash at the start, hash ulak left) of each file written since its last commit."""
        found: dict[str, tuple[str, str | None, str | None]] = {}
        for event in self.events:
            kind = event.get("type")
            if kind not in ("file_written", "file_deleted", "undo"):
                continue
            if kind == "undo" and event.get("status") not in ("restored", "deleted"):
                continue
            path = event.get("path")
            if not isinstance(path, str) or not path or not self._open(path, _seq(event)):
                continue
            before, after = event.get("before"), event.get("after")
            first = found.get(_key(path))
            found[_key(path)] = (path, first[1] if first else before, after)
        return list(found.values())

    def _shown_when_clean(self, path: str) -> bool:
        """Whether a file git does not list still belongs here: ignored, secret or put back by hand.

        Otherwise it was committed outside ulak and is done with.
        """
        return (
            self.git.is_secret(path)
            or self.git.ignored(path) is not False
            or self._dirty_at_start(_key(path))
        )

    def _dirty_at_start(self, key: str) -> bool:
        baseline = self.session.state.baseline
        return baseline is not None and any(_key(item.path) == key for item in baseline.files)

    def _compare(self, path: str, before_sha: str | None) -> dict[str, Any] | None:
        """The file against its snapshot `before_sha`; None when nothing differs."""
        try:
            resolved = self.policy.resolve(path)
        except PolicyRefusal:
            return None
        now, sha = _read(resolved.abs)
        if sha == before_sha:
            return None
        entry = _entry(path, sha)
        entry["status"] = (
            "created" if before_sha is None else "deleted" if sha is None else "modified"
        )
        before: bytes | None = None
        if before_sha is not None:
            try:
                before = self.session.read_object(before_sha)
            except UlakError:
                entry["why"] = "missing"
                return entry
        if sha is not None and now is None:
            entry["why"] = "large"
            return entry
        _add_diff(entry, before, now)
        return entry

    def _other(self, path: str) -> dict[str, Any]:
        """A file ulak did not write, without its diff: `diff` reads that when it is looked at."""
        _, sha = _read(self.root / path)
        entry = _entry(path, sha)
        entry["commit"] = True
        entry["before"] = self._dirty_at_start(_key(path))
        entry["status"] = "modified" if os.path.lexists(self.root / path) else "deleted"
        return entry

    def diff(self, path: str) -> dict[str, Any]:
        """The diff of one of `others` against the last commit."""
        found = {name: in_head for name, in_head in self.git.changed_paths() or ()}
        if path not in found:
            raise ReviewError(f"{path} has no change", 404)
        try:
            resolved = self.policy.resolve(path)
        except PolicyRefusal as refusal:
            raise ReviewError(str(refusal), 403) from None
        now, sha = _read(resolved.abs)
        entry = self._other(path)
        before = self.git.head_file(path, max_bytes=MAX_DIFF_BYTES) if found[path] else None
        if (found[path] and before is None) or (sha is not None and now is None):
            entry["why"] = "large"
            return entry
        if not found[path]:
            entry["status"] = "created"
        elif before is not None and now is not None and b"\r\n" not in before:
            # git may check a file out with other line ends than it stores.
            now = now.replace(b"\r\n", b"\n")
        _add_diff(entry, before, now)
        return entry

    def _redo(self) -> dict[str, Any] | None:
        """The last undo when nothing came after it: `{"step", "files"}`."""
        step = ""
        paths: set[str] = set()
        turns_back: dict[str, bool] = {}
        for event in self.events:
            kind = event.get("type")
            if kind in ("file_written", "file_deleted", "committed"):
                step = ""
            elif kind == "undo" and event.get("status") in ("restored", "deleted"):
                here, undone = str(event.get("step")), str(event.get("undone"))
                turns_back[here] = not turns_back.get(undone, False)
                if here != step:
                    step, paths = here, set()
                if event.get("before") != event.get("after"):
                    paths.add(_key(str(event.get("path"))))
        if not step or not turns_back[step] or not paths:
            return None
        return {"step": step, "files": len(paths)}

    def _message(self, files: Sequence[Mapping[str, Any]]) -> str:
        """The commit message to start from: what the model said with DONE, or the file names."""
        said: list[str] = []
        since = self.last_commit
        for event in self.events:
            seq = _seq(event)
            text = event.get("summary")
            if seq <= self.last_commit or event.get("type") != "state_changed":
                continue
            if not isinstance(text, str):
                continue
            subject = _subject(text)
            if subject and any(since < c.seq < seq for c in self.changes):
                if subject not in said:
                    said.append(subject)
            since = seq
        if len(said) == 1:
            return said[0]
        if said:
            return said[-1] + "\n\n" + "\n".join(f"- {line}" for line in said)
        ready = [f for f in files if f["commit"]]
        ready = [f for f in ready if not f["before"]] or ready
        if not ready:
            return ""
        verbs = {"created": "Add", "deleted": "Delete"}
        kinds = {f["status"] for f in ready}
        verb = verbs.get(kinds.pop(), "Update") if len(kinds) == 1 else "Update"
        name = str(ready[0]["path"]).rsplit("/", 1)[-1]
        more = len(ready) - 1
        rest = f" and {more} more file{'s' if more > 1 else ''}" if more else ""
        return f"{verb} {name}{rest}"

    # Changing

    def undo(self, what: str, paths: Sequence[str], force: bool) -> list[dict[str, str]]:
        """Undo `what`: "all", the last "step", or the "files" in `paths`.

        A file that something else changed after ulak is left alone and
        reported as "conflict", unless `force`; then its content of now is
        kept as a snapshot too, so `redo` brings it back.
        """
        chosen: list[Change]
        if what == "all":
            chosen = self.changes
        elif what == "step":
            last = max(self.changes, key=lambda c: c.seq).step if self.changes else ""
            chosen = [c for c in self.changes if c.step == last]
        elif what == "files":
            wanted = {_key(path) for path in paths}
            chosen = [c for c in self.changes if _key(c.path) in wanted]
        else:
            raise ReviewError("undo what: all, step or files", 400)
        return _outcomes(self.store.reverse(chosen, force=force))

    def redo(self, step: str) -> list[dict[str, str]]:
        """Bring back what undo step `step` took away; only right after it."""
        open_step = self._redo()
        if open_step is None or open_step["step"] != step:
            raise ReviewError("there is nothing to bring back any more", 409)
        return _outcomes(self.store.undo_step(step, force=False))

    def commit(
        self, stamps: Mapping[str, str], message: str, redact: Callable[[str], str]
    ) -> dict[str, Any]:
        """Commit the files in `stamps` (path to the stamp shown); `failed` has git's words."""
        overview = self.overview()
        if overview["git"] is None:
            raise ReviewError("the folder is not in a git repository", 409)
        known = {f["path"]: f for f in (*overview["files"], *overview["others"]) if f["commit"]}
        if not stamps or not message.strip():
            raise ReviewError("a commit needs files and a message", 400)
        for path, stamp in stamps.items():
            if path not in known or known[path]["stamp"] != stamp:
                raise ReviewError(f"{path} changed in the meantime", 409)
        result = commit_files(self.root, list(stamps), message)
        if result.commit is None:
            said = redact(_ANSI_RE.sub("", result.said).strip())[-MAX_SAID:] or "git commit failed"
            return {"commit": None, "failed": said, "note": _failure_note(said)}
        self.session.append_event(
            "committed",
            commit=result.commit,
            subject=redact(message.strip().split("\n", 1)[0]),
            paths=list(stamps),
        )
        return {"commit": result.commit, "failed": None, "note": None}


def act(
    found: Review, payload: Mapping[str, Any], redact: Callable[[str], str]
) -> dict[str, Any]:
    """Undo, bring back or commit as `payload` asks; the result with the new overview."""
    action = payload.get("action")
    result: dict[str, Any]
    if action == "commit":
        stamps = payload.get("stamps")
        if not isinstance(stamps, dict):
            raise ReviewError("stamps must be an object", 400)
        shown = {str(path): str(stamp) for path, stamp in stamps.items()}
        result = found.commit(shown, str(payload.get("message", "")), redact)
    elif action == "redo":
        result = {"files": found.redo(str(payload.get("step", "")))}
    elif action == "undo":
        paths = payload.get("paths")
        listed = [str(path) for path in paths] if isinstance(paths, list) else []
        files = found.undo(str(payload.get("what", "")), listed, payload.get("force") is True)
        result = {"files": files}
    else:
        raise ReviewError("action must be undo, redo, commit or diff", 400)
    if action != "commit":
        result["note"] = undo_note(found.session, found.root)
    result["review"] = Review(found.session, found.root, found.config).overview()
    return result


def undo_note(session: Session, root: Path) -> str | None:
    """What the chat has to know about the undos since the last reply; None for nothing.

    Several undos in a row give one text, and an undo that was brought back none.
    """
    first: dict[str, tuple[str, str | None]] = {}
    for event in reversed(list(session.events())):
        if event.get("type") not in ("undo", "committed"):
            break
        path = event.get("path")
        if isinstance(path, str) and event.get("status") in ("restored", "deleted"):
            first[path] = (path, event.get("before"))
    lines: list[str] = []
    for path, before in first.values():
        _, sha = _read(root / path)
        if sha != before:
            lines.append(f"- {path}" + (" (the file is gone)" if sha is None else ""))
    if not lines:
        return None
    return (
        "I undid changes of yours in these files on my computer:\n"
        + "\n".join(sorted(lines))
        + "\nWhat you last saw of them is out of date: READ a file again before you change it, "
        "and do not redo the undone change unless I ask for it."
    )


def _failure_note(said: str) -> str:
    fence = "`" * max(4, 1 + max((len(run) for run in re.findall("`+", said)), default=0))
    return (
        "I tried to commit your changes and git refused. This is what git and the project's "
        f"hooks said:\n{fence}\n{said}\n{fence}\nPlease fix the cause. I commit again myself."
    )


def _outcomes(found: Sequence[Any]) -> list[dict[str, str]]:
    """One entry per file: "conflict" or "missing" when any of its changes could not be undone."""
    status: dict[str, str] = {}
    for outcome in found:
        old = status.get(outcome.path)
        if old not in ("conflict", "missing"):
            status[outcome.path] = outcome.status
    return [{"path": path, "status": value} for path, value in status.items()]


def _seq(event: Mapping[str, Any]) -> int:
    seq = event.get("seq")
    return seq if isinstance(seq, int) else 0


def _subject(text: str) -> str:
    """The first line of what the model said, shortened to a commit's first line."""
    line = next((line.strip() for line in text.splitlines() if line.strip()), "")
    line = line.lstrip("#*- ").strip()
    if len(line) > MAX_SUBJECT:
        line = re.split(r"(?<=[.!?])\s", line, maxsplit=1)[0]
    return line.rstrip(".")


def _entry(path: str, sha: str | None) -> dict[str, Any]:
    return {
        "path": path,
        "status": "modified",
        "added": None,
        "removed": None,
        "diff": None,
        "more": 0,
        "why": None,  # no diff: "binary", "large" or "missing"
        "undo": False,
        "commit": False,
        "later": False,  # something else changed it after ulak
        "before": False,  # it had changes of the user before the chat
        "last": False,  # the last step changed it
        "sha": sha,
        "stamp": sha or "gone",
    }


def _add_diff(entry: dict[str, Any], before: bytes | None, now: bytes | None) -> None:
    if len(before or b"") > MAX_DIFF_BYTES or len(now or b"") > MAX_DIFF_BYTES:
        entry["why"] = "large"
        return
    if _binary(before) or _binary(now):
        entry["why"] = "binary"
        return
    lines = list(difflib.unified_diff(_lines(before), _lines(now), lineterm="", n=3))[2:]
    entry["added"] = sum(line.startswith("+") for line in lines)
    entry["removed"] = sum(line.startswith("-") for line in lines)
    entry["diff"] = "\n".join(lines[:MAX_DIFF_LINES])
    entry["more"] = max(len(lines) - MAX_DIFF_LINES, 0)


def _read(path: Path) -> tuple[bytes | None, str | None]:
    """(content, stamp) of a file; no content past MAX_HASH_BYTES, no stamp without a file."""
    try:
        info = path.stat()
        if not path.is_file():
            return None, None
        if info.st_size > MAX_HASH_BYTES:
            return None, f"{info.st_size}-{info.st_mtime_ns}"
        data = path.read_bytes()
    except (OSError, ValueError):
        return None, None
    return data, hashlib.sha256(data).hexdigest()


def _binary(data: bytes | None) -> bool:
    return data is not None and b"\x00" in data[:_BINARY_SNIFF]


def _lines(data: bytes | None) -> list[str]:
    if not data:
        return []
    return data.decode("utf-8", errors="replace").removeprefix("\ufeff").splitlines()

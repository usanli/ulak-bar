"""Session store: state, event log, turn files and snapshots.

A session is the directory `sessions/<id>/` in what ulak keeps about the
project folder (`home.state_dir`), never in that folder itself:

    state.json           SessionState, written atomically
    events.jsonl         one JSON object per line, append-only
    turns/t<N>/          request, parts, reply, command output, diffs
    objects/<sha256>     content-addressed snapshots of file bytes
    redaction-map.json   placeholder map, deleted when the session finishes

The store does not redact. Callers pass text that is already redacted;
only `objects/` and the redaction map hold clear text.
"""

from __future__ import annotations

import dataclasses
import functools
import hashlib
import json
import os
import re
import secrets
import shutil
import time
import types
import typing
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, TypeAlias

from ulak.core.home import state_dir
from ulak.core.types import (
    Action,
    ActionBase,
    ActionResult,
    LedgerEntry,
    Mode,
    Submission,
    UlakError,
)
from ulak.platform import fileops

StateName: TypeAlias = Literal[
    "NEW", "AWAITING_REPLY", "APPLIED", "IDLE", "DONE", "STOPPED"
]

FINISHED_STATES: frozenset[str] = frozenset({"DONE", "STOPPED"})

# Where versions before the memory kept sessions, in the project folder.
ULAK_DIR = ".ulak"
SESSIONS_DIR = "sessions"
STATE_FILE = "state.json"
EVENTS_FILE = "events.jsonl"
TURNS_DIR = "turns"
OBJECTS_DIR = "objects"
REDACTION_MAP_FILE = "redaction-map.json"
MAX_SESSIONS = 50
MAX_SESSION_DAYS = 90

_ID_TIME_FORMAT = "%Y%m%dT%H%M%SZ"
_TS_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
_ID_RE = re.compile(r"\d{8}T\d{6}Z-[0-9a-f]{4}")
_TURN_RE = re.compile(r"t\d+")
_SHA_RE = re.compile(r"[0-9a-f]{64}")
_ID_ATTEMPTS = 1000
# A new id's suffix is drawn from the `_ID_SPREAD` values above the largest
# suffix already used in the same second, so id order is creation order.
_ID_SPREAD = 0x100
_ID_SUFFIX_LIMIT = 0x10000

# Keys every event carries; callers cannot pass them as fields.
_RESERVED_EVENT_FIELDS = frozenset({"seq", "ts"})

# The type tag of an action in JSON is its class name. The built-in action
# types are the members of the `Action` union in ulak.core.types.
_ACTION_TAG = "type"
_ACTION_TYPES: Mapping[str, type[ActionBase]] = types.MappingProxyType(
    {cls.__name__: cls for cls in typing.get_args(Action)}
)

BaselineChange: TypeAlias = Literal["modified", "added", "deleted"]


@dataclass(frozen=True)
class BaselineFile:
    """One file that differed from git HEAD when the session started."""

    path: str  # relative to the root, forward slashes
    # SHA-256 of the bytes on disk at the start; None for a deleted file and
    # for one that was not hashed (not a regular file, or too large).
    sha256: str | None
    change: BaselineChange  # "added": not in HEAD (untracked or newly staged)


@dataclass(frozen=True)
class Baseline:
    """The files that already differed from git HEAD when the session started.

    `files` is empty for a clean tree and when nothing could be recorded;
    `note` then says why (git missing, not a repository). `more` counts the
    changed files beyond the recorded ones.
    """

    files: tuple[BaselineFile, ...] = ()
    more: int = 0
    note: str = ""


@dataclass(frozen=True)
class RefusedBlock:
    """A block the last consumed reply had refused.

    The identity of a block is its verb, its path and the reason it was
    refused: the parse problem kind, or the reason of a refused write (a
    matcher or path policy reason); the step machine compares paths by the
    file they name. `times` counts the consumed replies in a row that
    refused a block with this identity, the last one included.
    """

    verb: str
    path: str | None  # redacted, `\` read as `/`; None when the block named none
    reason: str
    times: int = 1


@dataclass
class SessionState:
    session_id: str
    mode: Mode
    backend: str
    task: str
    state: StateName
    turn: int  # last prepared turn number
    submission: Submission | None
    iteration: int  # turns that contained write actions
    turns_total: int
    max_iterations: int
    max_turns: int
    pending_results: list[ActionResult]  # for the next text
    ledger: dict[str, LedgerEntry]
    chat_turns: int  # turns in the current chat
    consumed_reply_hashes: list[str]
    session_allow: list[str]  # commands approved with "a" for the rest of the session
    last_check_passed: bool | None
    user_message: str | None = None  # the current message after the first (redacted)
    message_pending: bool = False  # user_message has not gone out in a request yet
    iteration_base: int = 0  # `iteration` when the current user message started
    turns_base: int = 0  # `turns_total` when the current user message started
    chat_mode: Mode | None = None  # the mode the current chat was last told
    # The files that differed from git HEAD when the session started.
    # None: not recorded (a session from before the
    # baseline, or one created without it); a state.json without the key
    # loads as None.
    baseline: Baseline | None = None
    # The refused blocks of the last consumed reply, with the number of
    # replies in a row that refused each. A state.json
    # without the key loads as [].
    refused_blocks: list[RefusedBlock] = field(default_factory=list)
    # Parts of the texts about memory and the commands that wait for a later text.
    memory_repeat_pending: bool = False
    rules_repeat_pending: bool = False
    # How often a memory command was refused in this chat, by command, file and reason.
    memory_refusals: dict[str, int] = field(default_factory=dict)
    # What the user took back of memory since the last reply, as the model is told.
    memory_undone: list[str] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        """A JSON-ready dict; actions carry a "type" tag with their class name."""
        result = _to_jsonable(self)
        assert isinstance(result, dict)
        return result

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> SessionState:
        """Rebuild the state from `to_json` output; raises UlakError on bad data."""
        try:
            state = _decode(_current(data), cls, "state")
        except _DecodeError as exc:
            raise UlakError(f"invalid session state: {exc}") from None
        assert isinstance(state, SessionState)
        return state


# What sessions of earlier versions stored and this one has no use for.
_RETIRED = frozenset(
    {
        "pending_question", "dry_run", "usage_total", "pinned", "conversation",
        "pending_images", "rewind_note",
    }
)  # fmt: skip


def _current(data: Mapping[str, Any]) -> dict[str, Any]:
    """A stored state in this version's form."""
    state = {key: value for key, value in data.items() if key not in _RETIRED}
    if state.get("state") == "NEEDS_USER":
        # The question went out with the reply; the next text is due.
        state["state"] = "APPLIED"
    results = state.get("pending_results")
    if isinstance(results, list):
        state["pending_results"] = [r for r in results if not _retired_result(r)]
        for result in state["pending_results"]:
            if isinstance(result, dict) and isinstance(result.get("action"), dict):
                result["action"].pop("call_id", None)
    submission = state.get("submission")
    if isinstance(submission, dict):
        state["submission"] = {k: v for k, v in submission.items() if k != "extra"}
    return state


def _retired_result(result: Any) -> bool:
    action = result.get("action") if isinstance(result, dict) else None
    return isinstance(action, dict) and action.get(_ACTION_TAG) in ("AskUser", "PlanText")


@dataclass(frozen=True)
class SessionSummary:
    id: str
    created: datetime  # UTC, from the session id
    mode: Mode
    state: StateName
    turn: int


class Session:
    """One session directory. Construct with `create` or `load`."""

    id: str
    root: Path
    dir: Path
    state: SessionState

    def __init__(
        self,
        root: Path,
        session_id: str,
        state: SessionState,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.id = session_id
        self.root = root
        self.dir = sessions_dir(root) / session_id
        self.state = state
        self._clock: Callable[[], datetime] = clock or _utc_now
        self._seq = _last_seq(self.dir / EVENTS_FILE)

    # Construction

    @classmethod
    def create(
        cls,
        root: Path,
        *,
        mode: Mode,
        backend: str,
        task: str,
        max_iterations: int,
        max_turns: int,
        now: datetime | None = None,
    ) -> Session:
        """Create the session directory, write state.json and log `session_created`.

        A naive `now` is taken as UTC.
        """
        created = _as_utc(now) if now is not None else _utc_now()
        base = sessions_dir(root)
        base.mkdir(parents=True, exist_ok=True)
        session_id = _claim_id(base, created)
        session_dir = base / session_id
        try:
            return cls._fill_new(
                root,
                session_id,
                created,
                mode=mode,
                backend=backend,
                task=task,
                max_iterations=max_iterations,
                max_turns=max_turns,
            )
        except BaseException:
            # Leave no half-made session behind: list_sessions would skip it
            # without a word.
            shutil.rmtree(session_dir, ignore_errors=True)
            raise

    @classmethod
    def _fill_new(
        cls,
        root: Path,
        session_id: str,
        created: datetime,
        *,
        mode: Mode,
        backend: str,
        task: str,
        max_iterations: int,
        max_turns: int,
    ) -> Session:
        session_dir = sessions_dir(root) / session_id
        (session_dir / TURNS_DIR).mkdir()
        (session_dir / OBJECTS_DIR).mkdir()
        state = SessionState(
            session_id=session_id,
            mode=mode,
            backend=backend,
            task=task,
            state="NEW",
            turn=0,
            submission=None,
            iteration=0,
            turns_total=0,
            max_iterations=max_iterations,
            max_turns=max_turns,
            pending_results=[],
            ledger={},
            chat_turns=0,
            consumed_reply_hashes=[],
            session_allow=[],
            last_check_passed=None,
        )
        session = cls(root, session_id, state)
        session.save_state()
        fields: dict[str, Any] = {
            "mode": mode,
            "backend": backend,
            "max_iterations": max_iterations,
            "max_turns": max_turns,
        }
        session._append_event_at(created, "session_created", fields)
        return session

    @classmethod
    def load(cls, root: Path, session_id: str) -> Session:
        """Load a session by id; raises UlakError when it is missing or unreadable."""
        if not _ID_RE.fullmatch(session_id):
            raise UlakError(f"not a session id: {session_id!r}")
        session_dir = sessions_dir(root) / session_id
        state = _read_state(session_dir / STATE_FILE, session_id)
        if state.session_id != session_id:
            raise UlakError(
                f"session {session_id}: state.json names a different session ({state.session_id})"
            )
        return cls(root, session_id, state)

    @classmethod
    def list_sessions(cls, root: Path) -> list[SessionSummary]:
        """Every readable session, newest first.

        Entries whose name is not a session id (including an impossible
        date) are ignored, and so are sessions whose state.json is missing
        or unreadable. Sessions created in the same second
        are ordered by their suffix, which `create` makes increase with
        creation order.
        """
        base = sessions_dir(root)
        try:
            entries = list(base.iterdir())
        except (FileNotFoundError, NotADirectoryError):
            return []
        summaries: list[SessionSummary] = []
        for entry in entries:
            if not _ID_RE.fullmatch(entry.name) or not entry.is_dir():
                continue
            try:
                created = _created_from_id(entry.name)
            except ValueError:
                continue
            try:
                state = _read_state(entry / STATE_FILE, entry.name)
            except UlakError:
                continue
            summaries.append(
                SessionSummary(
                    id=entry.name,
                    created=created,
                    mode=state.mode,
                    state=state.state,
                    turn=state.turn,
                )
            )
        summaries.sort(key=lambda s: (s.created, s.id), reverse=True)
        return summaries

    # State

    def save_state(self) -> None:
        """Write state.json atomically through fileops."""
        data = _json_utf8(self.state.to_json(), indent=2)
        fileops.atomic_write_bytes(self.dir / STATE_FILE, data + b"\n")

    @property
    def redaction_map_path(self) -> Path:
        return self.dir / REDACTION_MAP_FILE

    # Events

    def append_event(self, type: str, **fields: Any) -> int:
        """Append one event and return its seq.

        The line holds seq, ts (UTC), turn (when given and not None), type,
        then the other fields in the order given. Dataclass values are
        serialised like state.json. The line is flushed and fsynced.
        """
        return self._append_event_at(self._clock(), type, fields)

    def events(self) -> Iterator[dict[str, Any]]:
        """The events in file order.

        A last line without a newline is an interrupted write and is
        skipped; any other line that is not a JSON object raises UlakError.
        """
        path = self.dir / EVENTS_FILE
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            return
        # The last element is b"" when the file ends with a newline, or the
        # torn remains of an interrupted write otherwise; either way it is not
        # an event.
        lines = raw.split(b"\n")[:-1]
        for number, line in enumerate(lines, start=1):
            if not line.strip():
                continue
            event = _parse_event(line)
            if event is None:
                raise UlakError(f"session {self.id}: events.jsonl line {number} is not valid")
            yield event

    def _append_event_at(self, when: datetime, type: str, fields: Mapping[str, Any]) -> int:
        reserved = sorted(_RESERVED_EVENT_FIELDS.intersection(fields))
        if reserved:
            raise ValueError(f"reserved event field(s): {', '.join(reserved)}")
        turn = fields.get("turn")
        body: dict[str, Any] = {"turn": turn} if turn is not None else {}
        body["type"] = type
        for name, value in fields.items():
            if name != "turn":
                body[name] = _to_jsonable(value)
        path = self.dir / EVENTS_FILE
        # Binary append mode: the line ends in LF on every platform.
        with open(path, "a+b") as handle:
            _drop_torn_tail(handle)
            # Another Session object (the gui and the shell on one chat, or
            # another process) may have appended since this one last did:
            # continue after the last line on disk, never reuse a seq. Two
            # writers at the same instant are not supported (no lock).
            seq = max(self._seq, _tail_seq(handle)) + 1
            event: dict[str, Any] = {"seq": seq, "ts": _as_utc(when).strftime(_TS_FORMAT)}
            event.update(body)
            handle.write(_json_utf8(event) + b"\n")
            handle.flush()
            os.fsync(handle.fileno())
        self._seq = seq
        return seq

    # Turn files and snapshots

    def turn_dir(self, turn_id: str) -> Path:
        """`turns/<turn_id>/`, created when missing. turn_id is `t<N>`."""
        if not _TURN_RE.fullmatch(turn_id):
            raise UlakError(f"not a turn id: {turn_id!r}")
        path = self.dir / TURNS_DIR / turn_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    def store_object(self, data: bytes) -> str:
        """Store bytes under objects/<sha256> unless already there; return the hash."""
        digest = hashlib.sha256(data).hexdigest()
        path = self.dir / OBJECTS_DIR / digest
        if not path.is_file():
            path.parent.mkdir(parents=True, exist_ok=True)
            fileops.atomic_write_bytes(path, data)
        return digest

    def read_object(self, sha256: str) -> bytes:
        """The bytes stored under `sha256`; raises UlakError when missing."""
        if not _SHA_RE.fullmatch(sha256):
            raise UlakError(f"not a sha256 hex digest: {sha256!r}")
        try:
            return (self.dir / OBJECTS_DIR / sha256).read_bytes()
        except FileNotFoundError:
            raise UlakError(f"session {self.id}: snapshot {sha256} is missing") from None

    def write_text_artifact(self, turn_id: str, name: str, text: str) -> str:
        """Write `text` as UTF-8 to turns/<turn_id>/<name>; return "turns/<turn_id>/<name>".

        The text is written as given: no newline translation. A character
        that UTF-8 cannot encode (a lone surrogate, e.g. from a POSIX argv
        byte or a UTF-16 pair cut in half) is written as its `\\udXXX` escape.
        """
        if (
            not name
            or name in (".", "..")
            or "/" in name
            or "\\" in name
            or ":" in name
            or "\0" in name
        ):
            raise UlakError(f"not a plain file name: {name!r}")
        path = self.turn_dir(turn_id) / name
        fileops.atomic_write_bytes(path, text.encode("utf-8", "backslashreplace"))
        return f"{TURNS_DIR}/{turn_id}/{name}"


# Directory helpers


def ulak_dir(root: Path) -> Path:
    return root / ULAK_DIR


def sessions_dir(root: Path) -> Path:
    return state_dir(root) / SESSIONS_DIR


def is_session_id(name: str) -> bool:
    return _ID_RE.fullmatch(name) is not None


def prune(root: Path, keep: str = "", *, now: float | None = None) -> list[str]:
    """Delete the sessions nobody used for long, as they hold copies of files.

    The last `MAX_SESSIONS` used within `MAX_SESSION_DAYS` stay, and `keep`.
    """
    used: list[tuple[float, str]] = []
    try:
        for entry in sessions_dir(root).iterdir():
            if _ID_RE.fullmatch(entry.name) and entry.is_dir() and entry.name != keep:
                state = entry / STATE_FILE
                used.append(((state if state.exists() else entry).stat().st_mtime, entry.name))
    except OSError:
        return []
    used.sort(reverse=True)
    oldest = (time.time() if now is None else now) - MAX_SESSION_DAYS * 86_400
    room = MAX_SESSIONS - (1 if keep else 0)
    gone = [name for n, (at, name) in enumerate(used) if n >= room or at < oldest]
    for name in gone:
        shutil.rmtree(sessions_dir(root) / name, ignore_errors=True)
    return gone


# Ids and time


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _created_from_id(session_id: str) -> datetime:
    stamp = session_id.split("-", 1)[0]
    return datetime.strptime(stamp, _ID_TIME_FORMAT).replace(tzinfo=UTC)


def _claim_id(base: Path, created: datetime) -> str:
    """Pick an unused id and create its directory; mkdir is the claim.

    The 4 hex suffix is random but larger than every suffix already used
    with the same timestamp, so sorting ids sorts sessions by creation
    even within one second. No other folder's session has the id either:
    the history of the memory, which folders share, goes by it.
    """
    stamp = created.strftime(_ID_TIME_FORMAT)
    prefix = f"{stamp}-"
    for _ in range(_ID_ATTEMPTS):
        used = [
            int(name[len(prefix) :], 16)
            for name in os.listdir(base)
            if name.startswith(prefix) and _ID_RE.fullmatch(name)
        ]
        low = max(used) + 1 if used else 0
        if low >= _ID_SUFFIX_LIMIT:
            break
        high = min(low + _ID_SPREAD, _ID_SUFFIX_LIMIT)
        session_id = f"{prefix}{low + secrets.randbelow(high - low):04x}"
        if any(base.parent.parent.glob(f"*/{SESSIONS_DIR}/{session_id}")):
            continue
        try:
            (base / session_id).mkdir()
        except FileExistsError:
            continue
        return session_id
    raise UlakError(f"could not find a free session id for {stamp}")


# state.json and events.jsonl


def _read_state(path: Path, session_id: str) -> SessionState:
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        raise UlakError(f"session {session_id} not found") from None
    except OSError as exc:
        raise UlakError(f"session {session_id}: cannot read state.json ({exc.strerror})") from None
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise UlakError(f"session {session_id}: state.json is not valid JSON") from None
    if not isinstance(data, dict):
        raise UlakError(f"session {session_id}: state.json is not a JSON object")
    try:
        return SessionState.from_json(data)
    except UlakError as exc:
        raise UlakError(f"session {session_id}: {exc}") from None


def _parse_event(line: bytes) -> dict[str, Any] | None:
    try:
        event = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    return event if isinstance(event, dict) else None


def _json_utf8(value: Any, *, indent: int | None = None) -> bytes:
    """`value` as UTF-8 JSON; falls back to ASCII escapes for lone surrogates.

    UTF-8 cannot encode a lone surrogate, but its `\\udXXX` JSON escape is
    ASCII and json.loads turns it back into the same string.
    """
    try:
        return json.dumps(value, ensure_ascii=False, indent=indent, allow_nan=False).encode("utf-8")
    except UnicodeEncodeError:
        return json.dumps(value, ensure_ascii=True, indent=indent, allow_nan=False).encode("ascii")


def _last_seq(path: Path) -> int:
    """The highest seq in the log, 0 when there is none; unreadable lines are skipped.

    Like `Session.events`, a last line without a newline is not an event:
    the next append cuts it off.
    """
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return 0
    return _max_seq(raw)


def _max_seq(raw: bytes) -> int:
    """The highest seq on the complete lines of `raw`; 0 when there is none."""
    last = 0
    for line in raw.split(b"\n")[:-1]:
        if not line.strip():
            continue
        event = _parse_event(line)
        if event is None:
            continue
        seq = event.get("seq")
        if isinstance(seq, int) and not isinstance(seq, bool) and seq > last:
            last = seq
    return last


def _drop_torn_tail(handle: Any) -> None:
    """Cut a last line that has no newline: the remains of an interrupted append."""
    handle.seek(0, os.SEEK_END)
    size = handle.tell()
    if size == 0:
        return
    handle.seek(size - 1)
    if handle.read(1) == b"\n":
        return
    # Walk back to the previous newline in blocks.
    end = size
    keep = 0
    block = 4096
    while end > 0:
        start = max(0, end - block)
        handle.seek(start)
        chunk = handle.read(end - start)
        index = chunk.rfind(b"\n")
        if index >= 0:
            keep = start + index + 1
            break
        end = start
    handle.truncate(keep)
    handle.seek(0, os.SEEK_END)


def _tail_seq(handle: Any) -> int:
    """The seq of the last line of an events file that ends in a newline; 0 if none.

    Called after `_drop_torn_tail`, so the last line is complete. When
    that line is blank or not an event with an integer seq, the whole file
    is scanned instead (rare), so a stale object never falls back to its
    own older seq.
    """
    handle.seek(0, os.SEEK_END)
    size = handle.tell()
    if size == 0:
        return 0
    # Walk back from before the final newline to the previous one, in blocks.
    end = size - 1
    start = end
    block = 4096
    while start > 0:
        begin = max(0, start - block)
        handle.seek(begin)
        index = handle.read(start - begin).rfind(b"\n")
        if index >= 0:
            start = begin + index + 1
            break
        start = begin
    handle.seek(start)
    line = handle.read(end - start)
    handle.seek(0, os.SEEK_END)
    event = _parse_event(line) if line.strip() else None
    seq = event.get("seq") if event is not None else None
    if isinstance(seq, int) and not isinstance(seq, bool):
        return seq
    handle.seek(0)
    raw = handle.read()
    handle.seek(0, os.SEEK_END)
    return _max_seq(raw)


# JSON encoding and decoding of the state dataclasses


def _to_jsonable(value: Any) -> Any:
    """Dataclasses to dicts (actions tagged), tuples to lists, mappings to dicts."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        out: dict[str, Any] = {}
        if isinstance(value, ActionBase):
            out[_ACTION_TAG] = type(value).__name__
        for f in dataclasses.fields(value):
            out[f.name] = _to_jsonable(getattr(value, f.name))
        return out
    if isinstance(value, Mapping):
        return {str(k): _to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_jsonable(item) for item in value]
    if isinstance(value, (frozenset, set)):
        return sorted(_to_jsonable(item) for item in value)
    return value


class _DecodeError(Exception):
    pass


@functools.cache
def _hints(cls: type) -> dict[str, Any]:
    return typing.get_type_hints(cls)


def _decode(value: Any, hint: Any, where: str) -> Any:
    if hint is Any:
        return value
    if hint is None or hint is type(None):
        if value is not None:
            raise _DecodeError(f"{where}: expected null")
        return None
    origin = typing.get_origin(hint)
    args = typing.get_args(hint)
    if origin is typing.Union or origin is types.UnionType:
        return _decode_union(value, args, where)
    if origin is Literal:
        if not any(type(value) is type(arg) and value == arg for arg in args):
            raise _DecodeError(f"{where}: {value!r} is not one of {list(args)}")
        return value
    if origin is tuple:
        if not isinstance(value, list):
            raise _DecodeError(f"{where}: expected a list")
        if len(args) == 2 and args[1] is Ellipsis:
            return tuple(
                _decode(item, args[0], f"{where}[{i}]") for i, item in enumerate(value)
            )
        if len(value) != len(args):
            raise _DecodeError(f"{where}: expected {len(args)} items")
        return tuple(
            _decode(item, a, f"{where}[{i}]") for i, (item, a) in enumerate(zip(value, args))
        )
    if origin is list:
        if not isinstance(value, list):
            raise _DecodeError(f"{where}: expected a list")
        return [_decode(item, args[0], f"{where}[{i}]") for i, item in enumerate(value)]
    if origin in (dict, Mapping):
        if not isinstance(value, dict):
            raise _DecodeError(f"{where}: expected an object")
        return {
            _decode(k, args[0], f"{where} key"): _decode(v, args[1], f"{where}[{k!r}]")
            for k, v in value.items()
        }
    if isinstance(hint, type) and dataclasses.is_dataclass(hint):
        if issubclass(hint, ActionBase):
            return _decode_action(value, where)
        return _decode_dataclass(value, hint, where, ())
    if hint is bool:
        if not isinstance(value, bool):
            raise _DecodeError(f"{where}: expected a boolean")
        return value
    if hint is int:
        if not isinstance(value, int) or isinstance(value, bool):
            raise _DecodeError(f"{where}: expected an integer")
        return value
    if hint is float:
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            raise _DecodeError(f"{where}: expected a number")
        return float(value)
    if hint is str:
        if not isinstance(value, str):
            raise _DecodeError(f"{where}: expected a string")
        return value
    raise _DecodeError(f"{where}: cannot decode type {hint!r}")


def _decode_union(
    value: Any, args: tuple[Any, ...], where: str
) -> Any:
    if value is None and type(None) in args:
        return None
    options = [a for a in args if a is not type(None)]
    if all(isinstance(a, type) and issubclass(a, ActionBase) for a in options):
        return _decode_action(value, where)
    if len(options) == 1:
        return _decode(value, options[0], where)
    errors = []
    for option in options:
        try:
            return _decode(value, option, where)
        except _DecodeError as exc:
            errors.append(str(exc))
    raise _DecodeError("; ".join(errors))


def _decode_action(value: Any, where: str) -> ActionBase:
    if not isinstance(value, Mapping):
        raise _DecodeError(f"{where}: expected an object")
    tag = value.get(_ACTION_TAG)
    if not isinstance(tag, str):
        raise _DecodeError(f"{where}: missing action type")
    cls = _ACTION_TYPES.get(tag)
    if cls is None:
        raise _DecodeError(f"{where}: unknown action type {tag!r}")
    result = _decode_dataclass(value, cls, where, (_ACTION_TAG,))
    assert isinstance(result, ActionBase)
    return result


def _decode_dataclass(
    value: Any,
    cls: type,
    where: str,
    skip: tuple[str, ...],
) -> Any:
    if not isinstance(value, Mapping):
        raise _DecodeError(f"{where}: expected an object")
    hints = _hints(cls)
    fields = {f.name: f for f in dataclasses.fields(cls)}
    unknown = sorted(str(k) for k in value if k not in fields and k not in skip)
    if unknown:
        raise _DecodeError(f"{where}: unknown field(s) {', '.join(unknown)}")
    kwargs: dict[str, Any] = {}
    for name, f in fields.items():
        if name not in value:
            if f.default is dataclasses.MISSING and f.default_factory is dataclasses.MISSING:
                raise _DecodeError(f"{where}: missing field {name}")
            continue
        kwargs[name] = _decode(value[name], hints[name], f"{where}.{name}")
    return cls(**kwargs)


__all__ = [
    "FINISHED_STATES",
    "Baseline",
    "BaselineChange",
    "BaselineFile",
    "RefusedBlock",
    "Session",
    "SessionState",
    "SessionSummary",
    "StateName",
    "prune",
    "sessions_dir",
    "ulak_dir",
]

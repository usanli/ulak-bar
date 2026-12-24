"""Session store: state, event log, turn files and snapshots (DESIGN.md section 12).

A session is the directory `.ulak/sessions/<id>/` under the project root:

    state.json           SessionState (DESIGN 6.1), written atomically
    events.jsonl         one JSON object per line, append-only
    turns/t<N>/          request, parts, reply, command output, diffs
    objects/<sha256>     content-addressed snapshots of file bytes
    redaction-map.json   placeholder map, deleted when the session finishes

The store does not redact. Callers pass text that is already redacted
(DESIGN 11.5); only `objects/` and the redaction map hold clear text.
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
import types
import typing
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, TypeAlias

from ulak.backends.base import Submission
from ulak.core.types import (
    Action,
    ActionBase,
    ActionResult,
    LedgerEntry,
    Mode,
    UlakError,
    Usage,
)
from ulak.platform import fileops

StateName: TypeAlias = Literal[
    "NEW", "AWAITING_REPLY", "APPLIED", "NEEDS_USER", "IDLE", "DONE", "STOPPED"
]

FINISHED_STATES: frozenset[str] = frozenset({"DONE", "STOPPED"})

ULAK_DIR = ".ulak"
SESSIONS_DIR = "sessions"
STATE_FILE = "state.json"
EVENTS_FILE = "events.jsonl"
TURNS_DIR = "turns"
OBJECTS_DIR = "objects"
REDACTION_MAP_FILE = "redaction-map.json"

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

# The action types a caller may add when it decodes: the plugin action types
# of the active tool registry (DESIGN.md 17.2), by class name.
ActionTypes: TypeAlias = Mapping[str, type]


def _known_types(extra: ActionTypes | None) -> Mapping[str, type[ActionBase]]:
    """The built-in action types plus `extra`; raises UlakError on a conflict.

    The JSON tag of an action is its class name, so every key of `extra`
    must be the name of its class, every class an ActionBase dataclass, and
    no name may stand for two classes (a plugin class named like a built-in
    one would decode as the built-in one).
    """
    if not extra:
        return _ACTION_TYPES
    known: dict[str, type[ActionBase]] = dict(_ACTION_TYPES)
    for name, cls in extra.items():
        if not (
            isinstance(cls, type) and issubclass(cls, ActionBase) and dataclasses.is_dataclass(cls)
        ):
            raise UlakError(f"action type {name!r} is not an action dataclass")
        if cls.__name__ != name:
            raise UlakError(f"action type {cls.__name__} is listed under the name {name!r}")
        if known.get(name, cls) is not cls:
            raise UlakError(f"action type name {name} is used by two different classes")
        known[name] = cls
    return known


BaselineChange: TypeAlias = Literal["modified", "added", "deleted"]


@dataclass(frozen=True)
class BaselineFile:
    """One file that differed from git HEAD when the session started (decision 0028)."""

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
    """A block the last consumed reply had refused (decision 0031).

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
    pending_question: str | None  # ASK text, when NEEDS_USER
    pending_results: list[ActionResult]  # results to include in the next request
    ledger: dict[str, LedgerEntry]
    chat_turns: int  # turns in the current chat (relay and Chat API)
    dry_run: bool  # session default; go/apply/watch may override per invocation
    consumed_reply_hashes: list[str]
    session_allow: list[str]  # commands approved with "a" for the rest of the session
    last_check_passed: bool | None
    usage_total: Usage
    # Files pinned with `--pin` for the whole session, after `[context]
    # pinned` (priority 0). A state.json without the key loads as [].
    pinned: list[str] = field(default_factory=list)
    # Conversation sessions (the interactive shell, ADR 0029). A state.json
    # without these keys loads as a plain session.
    conversation: bool = False  # DONE and the limits lead to IDLE, not DONE or STOPPED
    user_message: str | None = None  # the current user message after the first (redacted)
    message_pending: bool = False  # user_message has not gone out in a request yet
    iteration_base: int = 0  # `iteration` when the current user message started
    turns_base: int = 0  # `turns_total` when the current user message started
    chat_mode: Mode | None = None  # the mode the current chat was last told
    # The files that differed from git HEAD when the session started
    # (decision 0028). None: not recorded (a session from before the
    # baseline, or one created without it); a state.json without the key
    # loads as None.
    baseline: Baseline | None = None
    # The refused blocks of the last consumed reply, with the number of
    # replies in a row that refused each (decision 0031). A state.json
    # without the key loads as [].
    refused_blocks: list[RefusedBlock] = field(default_factory=list)
    # Images of the user's message not sent yet: file names under the
    # session's `images/` folder (ADR 0034). A state.json without the key
    # loads as [].
    pending_images: list[str] = field(default_factory=list)
    # G5: what the next request tells the model after the user rewound the
    # conversation (`StepMachine.rewind`); None otherwise. A state.json
    # without the key loads as None.
    rewind_note: str | None = None

    def to_json(self) -> dict[str, Any]:
        """A JSON-ready dict; actions carry a "type" tag with their class name."""
        result = _to_jsonable(self)
        assert isinstance(result, dict)
        return result

    @classmethod
    def from_json(
        cls, data: Mapping[str, Any], *, action_types: ActionTypes | None = None
    ) -> SessionState:
        """Rebuild the state from `to_json` output; raises UlakError on bad data.

        `action_types` adds action types to the built-in ones by class name
        (the plugin tools of the active registry); an action whose tag is
        in neither is bad data.
        """
        kinds = _known_types(action_types)
        try:
            state = _decode(data, cls, "state", kinds)
        except _DecodeError as exc:
            raise UlakError(f"invalid session state: {exc}") from None
        assert isinstance(state, SessionState)
        return state


@dataclass(frozen=True)
class SessionSummary:
    id: str
    created: datetime  # UTC, from the session id
    mode: Mode
    state: StateName
    turn: int


def action_to_json(action: Action) -> dict[str, Any]:
    """An action as a JSON-ready dict with a "type" tag, e.g. {"type": "EditFile", ...}."""
    result = _to_jsonable(action)
    assert isinstance(result, dict)
    return result


def action_from_json(data: Mapping[str, Any], *, action_types: ActionTypes | None = None) -> Action:
    """Rebuild an action from `action_to_json` output; raises UlakError on bad data.

    `action_types` adds action types by class name, as in
    `SessionState.from_json`.
    """
    kinds = _known_types(action_types)
    try:
        action = _decode_action(data, "action", kinds)
    except _DecodeError as exc:
        raise UlakError(f"invalid action: {exc}") from None
    return typing.cast(Action, action)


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
        dry_run: bool,
        now: datetime | None = None,
        pinned: Sequence[str] = (),
        conversation: bool = False,
    ) -> Session:
        """Create the session directory, write state.json and log `session_created`.

        Also creates `.ulak/.gitignore` with `*` when it is missing. A naive
        `now` is taken as UTC. `pinned` (from `--pin`, repeats dropped) is
        kept in the state for the whole session. `conversation` makes a
        conversation session (the interactive shell, ADR 0029): the model
        finishing a message leads to IDLE instead of DONE.
        """
        created = _as_utc(now) if now is not None else _utc_now()
        ensure_ulak_dir(root)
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
                dry_run=dry_run,
                pinned=list(dict.fromkeys(pinned)),
                conversation=conversation,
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
        dry_run: bool,
        pinned: list[str],
        conversation: bool,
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
            pending_question=None,
            pending_results=[],
            ledger={},
            chat_turns=0,
            dry_run=dry_run,
            consumed_reply_hashes=[],
            session_allow=[],
            last_check_passed=None,
            usage_total=Usage(),
            pinned=pinned,
            conversation=conversation,
        )
        session = cls(root, session_id, state)
        session.save_state()
        fields: dict[str, Any] = {
            "mode": mode,
            "backend": backend,
            "dry_run": dry_run,
            "max_iterations": max_iterations,
            "max_turns": max_turns,
        }
        if conversation:
            fields["conversation"] = True
        session._append_event_at(created, "session_created", fields)
        return session

    @classmethod
    def load(
        cls, root: Path, session_id: str, *, action_types: ActionTypes | None = None
    ) -> Session:
        """Load a session by id; raises UlakError when it is missing or unreadable.

        `action_types`: the plugin action types of the active tool registry,
        so that results of plugin verbs in state.json can be read.
        """
        if not _ID_RE.fullmatch(session_id):
            raise UlakError(f"not a session id: {session_id!r}")
        session_dir = sessions_dir(root) / session_id
        state = _read_state(session_dir / STATE_FILE, session_id, action_types)
        if state.session_id != session_id:
            raise UlakError(
                f"session {session_id}: state.json names a different session ({state.session_id})"
            )
        return cls(root, session_id, state)

    @classmethod
    def list_sessions(
        cls, root: Path, *, action_types: ActionTypes | None = None
    ) -> list[SessionSummary]:
        """Every readable session, newest first.

        Entries whose name is not a session id (including an impossible
        date) are ignored, and so are sessions whose state.json is missing
        or unreadable (a state holding a plugin action whose type is not in
        `action_types` is unreadable). Sessions created in the same second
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
                state = _read_state(entry / STATE_FILE, entry.name, action_types)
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

    @classmethod
    def latest_unfinished(
        cls, root: Path, *, action_types: ActionTypes | None = None
    ) -> Session | None:
        """The newest session not in DONE or STOPPED, or None (IDLE counts as unfinished)."""
        for summary in cls.list_sessions(root, action_types=action_types):
            if summary.state not in FINISHED_STATES:
                return cls.load(root, summary.id, action_types=action_types)
        return None

    # State

    def save_state(self) -> None:
        """Write state.json atomically through fileops."""
        data = _json_utf8(self.state.to_json(), indent=2)
        fileops.atomic_write_bytes(self.dir / STATE_FILE, data + b"\n")

    def finish(self, state: Literal["DONE", "STOPPED"]) -> None:
        """Set the final state, save it, then delete redaction-map.json if present.

        The state is saved first: if the process dies in between, the map
        is left behind for `ulak redact purge` rather than lost while the
        session could still need it.
        """
        self.state.state = state
        self.save_state()
        try:
            self.redaction_map_path.unlink()
        except FileNotFoundError:
            pass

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
    return root / ULAK_DIR / SESSIONS_DIR


def ensure_ulak_dir(root: Path) -> Path:
    """Create `.ulak/` and its `.gitignore` (content `*`) when missing."""
    path = ulak_dir(root)
    path.mkdir(parents=True, exist_ok=True)
    gitignore = path / ".gitignore"
    if not gitignore.exists():
        fileops.atomic_write_bytes(gitignore, b"*\n")
    return path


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
    even within one second.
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
        try:
            (base / session_id).mkdir()
        except FileExistsError:
            continue
        return session_id
    raise UlakError(f"could not find a free session id for {stamp}")


# state.json and events.jsonl


def _read_state(
    path: Path, session_id: str, action_types: ActionTypes | None = None
) -> SessionState:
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
        return SessionState.from_json(data, action_types=action_types)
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


def _decode(value: Any, hint: Any, where: str, kinds: Mapping[str, type[ActionBase]]) -> Any:
    if hint is Any:
        return value
    if hint is None or hint is type(None):
        if value is not None:
            raise _DecodeError(f"{where}: expected null")
        return None
    origin = typing.get_origin(hint)
    args = typing.get_args(hint)
    if origin is typing.Union or origin is types.UnionType:
        return _decode_union(value, args, where, kinds)
    if origin is Literal:
        if not any(type(value) is type(arg) and value == arg for arg in args):
            raise _DecodeError(f"{where}: {value!r} is not one of {list(args)}")
        return value
    if origin is tuple:
        if not isinstance(value, list):
            raise _DecodeError(f"{where}: expected a list")
        if len(args) == 2 and args[1] is Ellipsis:
            return tuple(
                _decode(item, args[0], f"{where}[{i}]", kinds) for i, item in enumerate(value)
            )
        if len(value) != len(args):
            raise _DecodeError(f"{where}: expected {len(args)} items")
        return tuple(
            _decode(item, a, f"{where}[{i}]", kinds) for i, (item, a) in enumerate(zip(value, args))
        )
    if origin is list:
        if not isinstance(value, list):
            raise _DecodeError(f"{where}: expected a list")
        return [_decode(item, args[0], f"{where}[{i}]", kinds) for i, item in enumerate(value)]
    if origin in (dict, Mapping):
        if not isinstance(value, dict):
            raise _DecodeError(f"{where}: expected an object")
        return {
            _decode(k, args[0], f"{where} key", kinds): _decode(
                v, args[1], f"{where}[{k!r}]", kinds
            )
            for k, v in value.items()
        }
    if isinstance(hint, type) and dataclasses.is_dataclass(hint):
        if issubclass(hint, ActionBase):
            return _decode_action(value, where, kinds)
        return _decode_dataclass(value, hint, where, (), kinds)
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
    value: Any, args: tuple[Any, ...], where: str, kinds: Mapping[str, type[ActionBase]]
) -> Any:
    if value is None and type(None) in args:
        return None
    options = [a for a in args if a is not type(None)]
    if all(isinstance(a, type) and issubclass(a, ActionBase) for a in options):
        return _decode_action(value, where, kinds)
    if len(options) == 1:
        return _decode(value, options[0], where, kinds)
    errors = []
    for option in options:
        try:
            return _decode(value, option, where, kinds)
        except _DecodeError as exc:
            errors.append(str(exc))
    raise _DecodeError("; ".join(errors))


def _decode_action(value: Any, where: str, kinds: Mapping[str, type[ActionBase]]) -> ActionBase:
    if not isinstance(value, Mapping):
        raise _DecodeError(f"{where}: expected an object")
    tag = value.get(_ACTION_TAG)
    if not isinstance(tag, str):
        raise _DecodeError(f"{where}: missing action type")
    cls = kinds.get(tag)
    if cls is None:
        raise _DecodeError(f"{where}: unknown action type {tag!r}")
    result = _decode_dataclass(value, cls, where, (_ACTION_TAG,), kinds)
    assert isinstance(result, ActionBase)
    return result


def _decode_dataclass(
    value: Any,
    cls: type,
    where: str,
    skip: tuple[str, ...],
    kinds: Mapping[str, type[ActionBase]],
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
        kwargs[name] = _decode(value[name], hints[name], f"{where}.{name}", kinds)
    return cls(**kwargs)


__all__ = [
    "FINISHED_STATES",
    "ActionTypes",
    "Baseline",
    "BaselineChange",
    "BaselineFile",
    "RefusedBlock",
    "Session",
    "SessionState",
    "SessionSummary",
    "StateName",
    "action_from_json",
    "action_to_json",
    "ensure_ulak_dir",
    "sessions_dir",
    "ulak_dir",
]

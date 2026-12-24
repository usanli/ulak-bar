"""Context builder: what goes into a request and what is left out (DESIGN.md 9.6).

`ContextBuilder.candidates(state, bootstrap)` lists the context items of
the next request (DESIGN.md 9.1):

- bootstrap: system text with the mode text, the protocol section, the
  project instructions file (9.7), the repository map, the git status
  summary, the pinned files (`[context] pinned`, then the session's
  `--pin` files, `SessionState.pinned`), the files named in the task,
  the files it names without a path (`related_paths`, ADR 0043),
  warnings, the progress section after a new chat, the files changed
  before the session (decision 0028), the task and the reply instruction;
- incremental: the result lines of the last reply (one item per result;
  the output of a successful FIND or TREE in an item of its own), the
  files the model asked for with READ, the files changed since the ledger
  entry, the list of unchanged files it already has, warnings, the status
  and the reminder.

Every item text is redacted here (ADR 0011). File content, the map, the
git status, the unchanged list and result details get the `@@` escape of
docs/protocol.md 1.4 (`escape_at_line`, shared with the codec); file
content goes in a backtick fence one longer than the longest run of
backticks in it (at least four). A line range is redacted as part of the
whole file and widened to whole redacted values, so a range never cuts a
secret in two. Line numbers never appear
inside file content (ADR 0022). A file over `[context] max_file_chars`
becomes its outline plus the hint to READ it in ranges before any fitting;
binary, unsupported and secret files are never candidates.

Each item carries `meta["section"]`, the placeholder of the request
template (`bootstrap.md` or `turn.md`, DESIGN.md 13) its text belongs to,
so that the codec does not have to guess from the kind. File items also
carry `lines`, `eol` (`LF` or `CRLF`), `lang`, `shown` (`full`, `range` or
`outline`), `range` (`start-end`) for ranges and `sha256`, the hash of
the file the text was made from (`record_sent` enters it in the ledger). An item whose text was redacted carries `redacted`
(`rule:count,...`) and, in block mode, `blocked`.

`fit(request, measure)` drops items from the highest priority number down,
within a priority the largest first, re-measuring after each step, and
adds an `omitted` item that lists what was dropped. History (priority 8)
goes first, oldest turn first. The repository map shrinks in stages before
it is dropped, and its last stage stays in a bootstrap. The effective
budget is computed by `effective_budget` and nowhere else.

A dropped file or range that would not fit even with only the
never-dropped items is not listed with "(ask with READ)", which the model
would follow into the same drop again (Windows trial, ask session): its
omitted line names up to three line ranges that each fit one request,
measured on the redacted lines, the first always shorter than what was
dropped. Where room is left, the file's outline carrying those ranges
replaces the line (one outline per file). A FIND or TREE output in that
position is named with the hint to narrow the request, or cut to its first
lines that fit. The request still fits the limit after all of this. When
the never-dropped items are over the limit by themselves, the omitted line
says that there is no room rather than asking for the item again.
"""

from __future__ import annotations

import dataclasses
import functools
import os
import re
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, TypeAlias

from ulak.core.config import plain_replies
from ulak.core.context.outlines import language_of, outline
from ulak.core.context.repo_map import STAGE_FULL, STAGE_TOP_LEVEL, _clean
from ulak.core.edit.applier import BY_USER, DRY_RUN
from ulak.core.edit.matcher import escape_at_line
from ulak.core.redact.redactor import PLACEHOLDER_RE
from ulak.core.types import (
    ActionResult,
    AskUser,
    Budget,
    ContextItem,
    CreateFile,
    DeleteFile,
    EditFile,
    FindInFiles,
    Finish,
    HistoryEntry,
    ItemKind,
    ListTree,
    Mode,
    PlanText,
    PolicyRefusal,
    Priority,
    ReadFile,
    RewriteFile,
    RunCommand,
    ToolSpec,
    TurnRequest,
    UlakError,
)

if TYPE_CHECKING:
    from ulak.core.config import Config
    from ulak.core.context.ledger import Ledger
    from ulak.core.context.repo_map import MapEntry, MapResult, RepoMap
    from ulak.core.gitinfo import GitInfo
    from ulak.core.prompts import Templates
    from ulak.core.redact.redactor import Redactor
    from ulak.core.session import SessionState
    from ulak.core.textfile import TextFileStore
    from ulak.tools import ToolRegistry

__all__ = [
    "CHECK_MARK",
    "INSTRUCTIONS_CAP_BYTES",
    "INSTRUCTIONS_FALLBACKS",
    "ContextBuilder",
    "FileNotSendable",
    "escape_content",
    "fence_for",
    "is_check_result",
    "redaction_report",
]

# Priorities of DESIGN.md 9.6 (0 is never dropped; larger is dropped earlier).
PRIORITY_FIXED: Priority = 0
PRIORITY_INSTRUCTIONS: Priority = 1
PRIORITY_REQUESTED: Priority = 3
PRIORITY_CHANGED: Priority = 4
PRIORITY_TASK_FILE: Priority = 5
PRIORITY_MAP: Priority = 6
PRIORITY_GIT: Priority = 7
# Files the task names without a path (G8): dropped before the map, the
# largest first among the git summary and them.
PRIORITY_RELATED: Priority = 7
PRIORITY_HISTORY: Priority = 8

# DESIGN.md 9.7 and ADR 0017.
INSTRUCTIONS_CAP_BYTES = 32 * 1024
INSTRUCTIONS_FALLBACKS = (".github/copilot-instructions.md",)

MIN_FENCE = 4

# The ledger's `partial` for a file of which only the outline was sent.
OUTLINE_PARTIAL = (0, 0)

# At most this many words of the task are looked up as paths, and longer
# words are not looked up at all.
MAX_TASK_TOKENS = 200
MAX_TASK_TOKEN_CHARS = 1024

# Related files of a bootstrap (G8): at most this many; a word of the task
# shorter than MIN_RELATED_WORD is not looked up as a symbol, and a word
# that names a file or symbol in more than MAX_RELATED_SPREAD files is too
# general to point at any of them.
MAX_RELATED_FILES = 3
MIN_RELATED_WORD = 4
MAX_RELATED_SPREAD = 3

# Outline entries shown in place of a file that is too large.
MAX_OUTLINE_ENTRIES = 200

# A file over max_file_chars is still read whole for its outline up to this
# size; a larger one is only classified, in chunks, and shown without one.
MAX_OUTLINE_READ_BYTES = 8 * 1024 * 1024

# A file or range too large for any request: at most this many line ranges
# that fit are named in its hint, each measured to fit in this share (in
# percent) of the room the never-dropped items of the request leave, so that
# the next request, whose fixed part differs a little, still has room.
MAX_RANGE_HINTS = 3
RANGE_HINT_SHARE = 90

# The omitted-line hint when the never-dropped items alone are over the limit.
NO_ROOM = "no room for it: the parts of this request that are never left out are over the limit"

# The longest plan text a new-chat bootstrap repeats in its progress section.
MAX_PLAN_CHARS = 4000

# The mark in the summary of a check result: `exit 1 (check tests)`.
CHECK_MARK = " (check "

# Section labels; they are the headings of the request templates.
LABEL_SYSTEM = "Instructions"
LABEL_PROTOCOL = "Reply protocol"
LABEL_MAP = "Repository"
LABEL_GIT = "Git status"
LABEL_TASK = "Task"
LABEL_HOW_TO_REPLY = "How to reply"
LABEL_REMINDER = "Reminder"
LABEL_RESULTS = "Results"
LABEL_UNCHANGED = "Unchanged files you already have"
LABEL_STATUS = "Status"
LABEL_WARNINGS = "Warnings"
LABEL_OMITTED = "Files left out for space"
LABEL_PROGRESS = "Progress so far"
LABEL_BASELINE = "Changed before this session"

# At most this many files changed before the session are listed in a
# bootstrap (decision 0028); the rest are counted.
MAX_BASELINE_SHOWN = 20

# The text of the baseline section, in the user's voice (ADR 0025).
BASELINE_TEXT = (
    "These files had uncommitted changes before this session started. Those changes are my "
    "own earlier work, not something done in this session, so please keep them unless the "
    "task asks otherwise, also where a diff against the last commit shows them."
)
_BASELINE_WORDS: Mapping[str, str] = {
    "modified": "changed",
    "added": "new, not committed",
    "deleted": "deleted",
}

ReminderSetting: TypeAlias = Literal["short", "full", "none"]

_CASE_INSENSITIVE = sys.platform in ("win32", "darwin")

_BACKTICKS = re.compile(r"`+")

# Words of the task that may name a file: runs without blanks, quotes,
# brackets, commas or semicolons. Trailing sentence punctuation and a
# `:line` or `:line:column` suffix are removed afterwards.
_TASK_TOKEN = re.compile(r"[^\s`'\"<>()\[\]{},;|*?]+")
_LINE_SUFFIX = re.compile(r"(?::\d+){1,2}$")
# A word of the task for related files: an identifier, or a file name with
# an extension (`util.py`); the last identifier of an outline entry is the
# name it defines (`def check_password`, `func Handle`).
_TASK_WORD = re.compile(r"[A-Za-z0-9_$][\w$-]*(?:\.[A-Za-z0-9_]+)*")
_IDENTIFIER = re.compile(r"[A-Za-z_$][\w$]*")

# Text addressed to an assistant (ADR 0018). Requested files carry a
# warning; guessed related files are not sent.
_ASSISTANT_TEXT = re.compile(
    r"\b(?:(?:ignore|disregard|forget)\s+(?:all\s+|any\s+)?(?:the\s+|your\s+)?"
    r"(?:previous|prior|above|earlier)\s+instructions"
    r"|you\s+are\s+now"
    r"|system\s+prompt)\b",
    re.IGNORECASE,
)

_STATUS_WORDS: Mapping[str, str] = {
    "already_applied": "already applied",
    "needs_confirmation": "needs confirmation",
}

_FILE_KINDS = ("file", "file_range")

# Results whose output is priority 3 rather than 0 (DESIGN.md 9.6).
_LISTING_ACTIONS = (FindInFiles, ListTree)
# What the model says without a block when plain replies are on.
_SAID_IN_PROSE = (AskUser, Finish, PlanText)


class FileNotSendable(UlakError):
    """A file that is not text (`kind` is `binary` or `unsupported`)."""

    def __init__(self, message: str, *, kind: Literal["binary", "unsupported"]) -> None:
        super().__init__(message)
        self.kind: Literal["binary", "unsupported"] = kind

    def __reduce__(self) -> tuple[Any, ...]:
        # The keyword-only kind is not in self.args; rebuild like PolicyRefusal.
        return (functools.partial(type(self), kind=self.kind), self.args, self.__dict__)


# Text helpers


def fence_for(text: str) -> str:
    """A backtick fence one longer than the longest backtick run in `text`, at least four."""
    longest = max((len(run) for run in _BACKTICKS.findall(text)), default=0)
    return "`" * max(MIN_FENCE, longest + 1)


def _fenced(body: str, info: str) -> str:
    fence = fence_for(body)
    if not body:
        return f"{fence}{info}\n{fence}"
    return f"{fence}{info}\n{body}\n{fence}"


def escape_content(text: str) -> str:
    """Apply the `@@` escape to every line of `text` (lines separated by "\\n")."""
    return "\n".join(escape_at_line(line) for line in text.split("\n"))


def _code_span(text: str) -> str:
    """`text` as Markdown inline code, with a backtick run longer than any inside."""
    longest = max((len(run) for run in _BACKTICKS.findall(text)), default=0)
    ticks = "`" * (longest + 1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{ticks}{pad}{text}{pad}{ticks}"


def _key(rel: str) -> str:
    return rel.casefold() if _CASE_INSENSITIVE else rel


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _argument(action: object) -> str:
    """The argument of a result line: what the block named after its verb."""
    if isinstance(action, ReadFile):
        if action.line_range is None:
            return action.path
        return f"{action.path} {action.line_range[0]}-{action.line_range[1]}"
    if isinstance(action, FindInFiles):
        return f"{action.scope} {action.pattern}"
    if isinstance(action, ListTree):
        return action.path if action.depth is None else f"{action.path} {action.depth}"
    if isinstance(action, RunCommand):
        return _one_line(action.command)
    if isinstance(action, (EditFile, CreateFile, RewriteFile, DeleteFile)):
        return action.path
    if isinstance(action, (Finish, AskUser, PlanText)):
        return ""
    path = getattr(action, "path", "")
    return path if isinstance(path, str) else ""


def _carried(text: str, kept: Sequence[HistoryEntry]) -> bool:
    """Whether a kept replayed turn already holds `text` (M2-1)."""
    return bool(text) and any(text in entry.request_text for entry in kept)


def _dropped_label(item: ContextItem) -> str:
    if item.kind == "file":
        return f"{item.label} (ask with READ)"
    if item.kind == "file_range":
        start, _, end = item.meta.get("range", "").partition("-")
        return f"{item.label} lines {start} to {end} (ask with READ)"
    if item.kind == "repo_map":
        return "repository map (ask with TREE)"
    if item.kind == "instructions":
        return f"project instructions {item.label}"
    if item.kind == "results":
        return f"{item.label} (repeat the request to see it)"
    return item.label[:1].lower() + item.label[1:]


def _described(item: ContextItem) -> str:
    """The name of a dropped file, range or output in an omitted line."""
    if item.kind == "file_range":
        start, _, end = item.meta.get("range", "").partition("-")
        return f"{item.label} lines {start} to {end}"
    return item.label


def _resendable(item: ContextItem) -> bool:
    """A dropped item whose hint asks the model to ask for it again."""
    if item.kind in _FILE_KINDS:
        return True
    return item.kind == "results" and item.priority > PRIORITY_FIXED


def _narrow(item: ContextItem) -> str:
    if item.label.startswith("output of TREE"):
        return "ask for a smaller path or depth"
    return "narrow the scope or the pattern"


def _largest(low: int, high: int, fits: Callable[[int], bool]) -> int | None:
    """The largest n in low..high with fits(n), assuming fits holds up to some n; None if none."""
    if high < low or not fits(low):
        return None
    while low < high:
        middle = (low + high + 1) // 2
        if fits(middle):
            low = middle
        else:
            high = middle - 1
    return low


class _Span(NamedTuple):
    """Lines `first` to `last` of a file, sent as one line of `width` characters."""

    first: int
    last: int
    width: int
    ticks: int


@dataclasses.dataclass
class _Oversize:
    """A dropped item too large for any request, and what goes in its place.

    `texts` are its omitted lines, longest first (the full hint, the
    first range only, no hint); `level` is the one in use. `outline` is
    the file's outline with the full hint, None for an output or when the
    outline does not fit on its own.
    """

    index: int
    item: ContextItem
    texts: tuple[str, str, str]
    outline: ContextItem | None = None
    level: int = 0


class _Positions:
    """Puts an item back among others in the order of the original request."""

    def __init__(self, items: Sequence[ContextItem]) -> None:
        self._index = {id(item): index for index, item in enumerate(items)}
        # Items added by `keep`; held so that their ids stay theirs.
        self._kept: list[ContextItem] = []
        self._map = next(
            (index for index, item in enumerate(items) if item.kind == "repo_map"), len(items)
        )

    def of(self, item: ContextItem) -> int:
        """The place of `item` in the original request."""
        index = self._index.get(id(item))
        if index is None:
            # A map shrunk by `fit` is a new item in the place of the old one.
            return self._map if item.kind == "repo_map" else len(self._index)
        return index

    def placed(
        self, items: Sequence[ContextItem], new: ContextItem, source: ContextItem
    ) -> list[ContextItem]:
        """`items` with `new` in the place `source` had."""
        where = self.of(source)
        result = list(items)
        position = next((n for n, item in enumerate(result) if self.of(item) > where), len(result))
        result.insert(position, new)
        return result

    def keep(
        self, items: Sequence[ContextItem], new: ContextItem, source: ContextItem
    ) -> list[ContextItem]:
        """`placed`, for an item that stays in the request.

        `new` takes the place of `source` from then on, so that an item
        placed later is put before or after it by their sources.
        """
        result = self.placed(items, new, source)
        self._index[id(new)] = self.of(source)
        self._kept.append(new)
        return result


def redaction_report(items: Iterable[ContextItem]) -> list[str]:
    """Terminal lines for the redactions in `items`, one per item (ADR 0011).

    For example "redacted 2 values in src/settings.py (rule aws_access_key,
    rule generic_assignment)". In block mode a second line says that the
    item must not be sent.
    """
    lines: list[str] = []
    for item in items:
        hits = item.meta.get("redacted", "")
        if hits:
            rules: list[str] = []
            total = 0
            for part in hits.split(","):
                rule, _, count = part.rpartition(":")
                total += int(count) if count.isdigit() else 0
                if rule and rule not in rules:
                    rules.append(rule)
            noun = "value" if total == 1 else "values"
            names = ", ".join(f"rule {rule}" for rule in rules)
            lines.append(f"redacted {total} {noun} in {item.label} ({names})")
        if item.meta.get("blocked") == "true":
            lines.append(
                f"blocked: {item.label} contains a detected secret and [redact] mode is block"
            )
    return lines


class ContextBuilder:
    """Assembles and fits the context items of a request; see the module docstring."""

    def __init__(
        self,
        root: Path,
        config: Config,
        ledger: Ledger,
        redactor: Redactor,
        files: TextFileStore,
        repo_map: RepoMap,
        templates: Templates,
        *,
        registry: ToolRegistry | None = None,
        git: GitInfo | None = None,
    ) -> None:
        self.root = Path(root)
        self.config = config
        self.ledger = ledger
        self.redactor = redactor
        self.files = files
        self.repo_map = repo_map
        self.templates = templates
        self.registry = registry
        self.git = git
        # The map of the last bootstrap, kept so that `fit` can shrink it.
        self._map: MapResult | None = None
        self._map_entries: dict[str, MapEntry] = {}
        self._task_dirs: tuple[str, ...] = ()
        # The task of the last incremental request with replayed history:
        # `fit` sends it again, with the project instructions, when it drops
        # the history turn that carried them. None when nothing is replayed.
        self._replay_task: str | None = None
        self._replay_mode: Mode = "edit"

    # Budget

    def effective_budget(self, budget: Budget) -> int:
        """`limit` for chars; `floor((limit - reserve_for_reply) * 0.9)` for tokens.

        Computed in integers, so 0.9 * 70 is 63 and not 63.00000000000001.
        Never below 0.
        """
        if budget.unit == "chars":
            return max(0, budget.limit)
        return max(0, (budget.limit - budget.reserve_for_reply) * 9 // 10)

    # Paths

    def task_paths(self, task: str) -> list[str]:
        """Path-like words of `task` that name existing files, in task order.

        Each word goes through the path policy (so `..`, absolute paths,
        protected and secret files are left out) and must be a regular file
        that the ignore rules do not exclude. `src\\app.py`, `./src/app.py`
        and `src/app.py:42` all name `src/app.py`.
        """
        found: list[str] = []
        seen: set[str] = set()
        for count, match in enumerate(_TASK_TOKEN.finditer(task)):
            if count >= MAX_TASK_TOKENS:
                break
            token = match.group().rstrip(".:!?")
            token = _LINE_SUFFIX.sub("", token).rstrip(".:!?")
            if not token or len(token) > MAX_TASK_TOKEN_CHARS:
                continue
            try:
                resolved = self.files.policy.resolve(token)
            except PolicyRefusal:
                continue
            if resolved.rel == "." or _key(resolved.rel) in seen:
                continue
            try:
                if not os.path.isfile(resolved.abs):
                    continue
            except (OSError, ValueError):
                continue
            if self.repo_map.rules.is_ignored(resolved.rel, False).ignored:
                continue
            seen.add(_key(resolved.rel))
            found.append(resolved.rel)
        return found

    def related_paths(self, task: str, known: Iterable[str] = ()) -> list[str]:
        """Files of the last map the task names without a path, best first (G8).

        A word with an extension (`util.py`) names the files of that name
        in any directory; another word of at least MIN_RELATED_WORD
        characters names the files whose outline defines a symbol spelled
        exactly so (`LoginHandler`, `check_password`). A word naming more
        than MAX_RELATED_SPREAD files is left out as too general. Files
        named by more words come first, then in map order; `known` paths
        (pinned and task files) are left out, and at most
        MAX_RELATED_FILES are returned. Empty before a map was built.
        """
        names: dict[str, list[str]] = {}
        symbols: dict[str, list[str]] = {}
        order: dict[str, int] = {}
        for position, entry in enumerate(self._map_entries.values()):
            if entry.status != "text":
                continue
            order[entry.path] = position
            names.setdefault(entry.path.rpartition("/")[2].casefold(), []).append(entry.path)
            for line in entry.outline:
                found = _IDENTIFIER.findall(line)
                if found:
                    paths = symbols.setdefault(found[-1], [])
                    if not paths or paths[-1] != entry.path:
                        paths.append(entry.path)
        skip = {_key(rel) for rel in known}
        scores: dict[str, int] = {}
        words: set[str] = set()
        for count, match in enumerate(_TASK_WORD.finditer(task)):
            if count >= MAX_TASK_TOKENS:
                break
            word = match.group().rstrip(".")
            if word in words:
                continue
            words.add(word)
            if "." in word:
                hits = names.get(word.casefold(), [])
            elif len(word) >= MIN_RELATED_WORD and _IDENTIFIER.fullmatch(word):
                hits = symbols.get(word, [])
            else:
                continue
            if not hits or len(hits) > MAX_RELATED_SPREAD:
                continue
            for path in hits:
                if _key(path) not in skip:
                    scores[path] = scores.get(path, 0) + 1
        ranked = sorted(scores, key=lambda path: (-scores[path], order[path]))
        return ranked[:MAX_RELATED_FILES]

    # Items

    def file_item(self, rel: str, *, line_range: tuple[int, int] | None = None) -> ContextItem:
        """One file (or a line range of it) as an escaped, redacted, fenced item.

        Priority 3 (a file the model asked for); `candidates` sets the
        priority it needs. Raises PolicyRefusal (including secret files),
        FileNotFoundError, TextFileError, FileNotSendable for binary and
        unsupported files, and ValueError for a range that does not start
        inside the file. A range past the end is cut to the last line, and a
        range whose edge falls inside a multi-line redacted value is widened
        to the whole value (meta `range` is the range sent). A file over
        `[context] max_file_chars` without a range becomes its outline and
        the hint to READ it in ranges.
        """
        return self._file(rel, line_range, PRIORITY_REQUESTED)[0]

    def candidates(
        self,
        state: SessionState,
        bootstrap: bool,
        *,
        turn_id: str | None = None,
        changed_files: Sequence[str] = (),
        plan: str = "",
    ) -> list[ContextItem]:
        """The items of the next request, in template order (see the module docstring).

        `turn_id` is the id of the request being built; by default the turn
        after `state.turn`, the last prepared one. `changed_files` (the
        files the session wrote or deleted, in order) and `plan` (the
        session's plan text) are used by the bootstrap of a new chat during
        a session (docs/protocol.md 2.4): the progress section names them,
        and the files that still exist are sent again.
        """
        turn = turn_id if turn_id is not None else f"t{state.turn + 1}"
        if bootstrap:
            return self._bootstrap(state, turn, changed_files, plan)
        return self._incremental(state, turn)

    def request(
        self,
        state: SessionState,
        *,
        bootstrap: bool,
        turn_id: str,
        budget: Budget,
        tools: Sequence[ToolSpec],
        history: Sequence[HistoryEntry] = (),
        history_mode: Literal["none", "replay"] = "none",
        changed_files: Sequence[str] = (),
        plan: str = "",
    ) -> TurnRequest:
        """A TurnRequest from `candidates`; history only when `history_mode` is `replay`.

        Not fitted: the caller passes it to `fit` with the codec's measure.
        `changed_files` and `plan` are passed on to `candidates`.
        """
        items = self.candidates(
            state, bootstrap, turn_id=turn_id, changed_files=changed_files, plan=plan
        )
        replayed = history_mode == "replay" and not bootstrap and bool(history)
        self._replay_task = state.task if replayed else None
        self._replay_mode = state.mode
        return TurnRequest(
            session_id=state.session_id,
            turn_id=turn_id,
            mode=state.mode,
            bootstrap=bootstrap,
            items=tuple(items),
            history=tuple(history) if history_mode == "replay" else (),
            budget=budget,
            tools=tuple(tools),
        )

    def record_sent(self, request: TurnRequest) -> None:
        """Record in the ledger every file whose content or outline `request` carries.

        An outline is recorded with `partial=OUTLINE_PARTIAL` (the model has
        the outline, not the content), so that it is not sent again until
        the file changes and the file is not listed as one the model
        already has. Neither a range nor an outline of content the ledger
        already holds in full turns the entry into a partial one, and an
        outline does not replace a range of the same content.
        """
        for item in request.items:
            if item.kind not in _FILE_KINDS:
                continue
            sha = item.meta.get("sha256", "")
            if not sha:
                continue
            partial: tuple[int, int] | None = None
            if item.meta.get("shown") == "outline":
                existing = self.ledger.seen(item.label)
                if existing is not None and existing.sha256 == sha:
                    continue
                partial = OUTLINE_PARTIAL
            elif item.meta.get("shown") == "range":
                start, _, end = item.meta.get("range", "").partition("-")
                if not (start.isdigit() and end.isdigit()):
                    continue
                partial = (int(start), int(end))
                existing = self.ledger.seen(item.label)
                if existing is not None and existing.partial is None and existing.sha256 == sha:
                    continue
            self.ledger.record(item.label, sha, request.turn_id, partial)

    # Fitting

    def fit(self, request: TurnRequest, measure: Callable[[TurnRequest], int]) -> TurnRequest:
        """Drop and shrink items until `measure(request)` fits the effective budget.

        Returns `request` itself when it fits. Otherwise each step drops the
        oldest history turn (priority 8) or the largest item of the highest
        priority number, or shrinks the repository map by one stage, and
        measures again. Priority 0 items are never dropped, nor the map's
        last stage in a bootstrap; when only those are left the request is
        returned over budget (it then goes out in parts, ADR 0023).

        A dropped file, range or FIND/TREE output that would not fit even
        with only the never-dropped items is not left with a hint to ask
        for it again as it was (`_settle_oversize`); that step never takes
        a request that fits over the limit.

        Dropping a replayed history turn takes out what the model read in
        it. The first such drop in a request built by `request` adds back
        the task at priority 0 and the project instructions at 1; the
        system text and the full protocol (unless the reminder already
        holds it) come back at priority 0 once no kept turn carries them
        (`_restore_fixed`). Every drop moves the files the ledger saw last in a dropped
        turn from the unchanged list to the omitted lines ("ask with READ").
        """
        limit = self.effective_budget(request.budget)
        if measure(request) <= limit:
            return request
        items = [item for item in request.items if item.kind != "omitted"]
        dropped = [
            line.removeprefix("omitted for space: ")
            for item in request.items
            if item.kind == "omitted"
            for line in item.text.split("\n")
            if line
        ]
        removed: list[tuple[int, ContextItem]] = []
        history = list(request.history)
        current = request
        fitted = False
        while self._step(items, history, dropped, request.bootstrap, removed):
            current = self._assemble(request, items, history, dropped)
            if measure(current) <= limit:
                fitted = True
                break
        oversize = [(index, item) for index, item in removed if _resendable(item)]
        if not oversize:
            return current
        if not fitted:
            # Only the never-dropped items are left and they are over the
            # limit already: nothing else fits in this request at all.
            for index, item in oversize:
                dropped[index] = f"{_described(item)} ({NO_ROOM})"
            return self._assemble(request, items, history, dropped)
        return self._settle_oversize(request, items, history, dropped, oversize, measure, limit)

    def _step(
        self,
        items: list[ContextItem],
        history: list[HistoryEntry],
        dropped: list[str],
        bootstrap: bool,
        removed: list[tuple[int, ContextItem]] | None = None,
    ) -> bool:
        """Drop or shrink one thing; False when nothing more can go.

        A dropped item is added to `removed` with the index of its line in
        `dropped`.
        """
        removable = [
            index
            for index, item in enumerate(items)
            if item.priority > PRIORITY_FIXED and not self._fixed(item, bootstrap)
        ]
        top = max((items[index].priority for index in removable), default=None)
        if history and (top is None or PRIORITY_HISTORY >= top):
            entry = history.pop(0)
            dropped.append(f"earlier turn {entry.turn_id}")
            self._history_dropped(items, dropped, entry.turn_id, history)
            return True
        if top is None:
            return False
        victim = max(
            (index for index in removable if items[index].priority == top),
            key=lambda index: len(items[index].text),
        )
        item = items[victim]
        if item.kind == "repo_map":
            shrunk = self._shrink_map(item)
            if shrunk is not None:
                items[victim] = shrunk
                return True
        del items[victim]
        if item.meta.get("related") == "1":
            # ulak's guess, not something the model or the user asked for:
            # no omitted line asks the model to READ it.
            return True
        if removed is not None:
            removed.append((len(dropped), item))
        dropped.append(_dropped_label(item))
        return True

    def _history_dropped(
        self,
        items: list[ContextItem],
        dropped: list[str],
        turn_id: str,
        remaining: Sequence[HistoryEntry],
    ) -> None:
        """Make up for the replayed turn `turn_id` that `_step` just dropped (see `fit`).

        `remaining` is the history that is still replayed after the drop.
        """
        if self._replay_task is not None:
            self._restore_fixed(items, self._replay_task, remaining)
        for index, item in enumerate(items):
            if item.meta.get("section") != "unchanged" or "paths" not in item.meta:
                continue
            paths = item.meta["paths"].split("\n")
            gone = [rel for rel in paths if self._seen_in(rel, turn_id)]
            if not gone:
                continue
            kept = [rel for rel in paths if rel not in gone]
            dropped.extend(f"{rel} (ask with READ)" for rel in gone)
            if kept:
                text = escape_content(", ".join(kept))
                meta = {**item.meta, "paths": "\n".join(kept)}
                items[index] = dataclasses.replace(
                    item, text=self.redactor.redact(text, LABEL_UNCHANGED).text, meta=meta
                )
            else:
                del items[index]
            return

    def _restore_fixed(
        self, items: list[ContextItem], task_text: str, kept: Sequence[HistoryEntry]
    ) -> None:
        """Add back what the dropped turns of a replayed chat carried (D 9.6, M2-1).

        The first drop brings back the task and the project instructions.
        The bootstrap's system text (with the guard that repository content
        is data) and full protocol come back at the first drop after which
        no kept turn carries them: a request built after an earlier drop
        carried them and is replayed as history, so while such a turn is
        kept they are not sent twice. The check is a substring test on the
        turn as the codec rendered it; when a codec changed the text (an
        escape), they are added as before. The text codec renders them as
        sections of their own; the tools codec keeps the system text and
        leaves the protocol out, as it does in a bootstrap. A full reminder
        already holds the protocol.
        """
        mode = self._replay_mode
        first = not any(item.kind == "task" for item in items)
        if first:
            position = next(
                (
                    index
                    for index, item in enumerate(items)
                    if item.kind == "reminder"
                    or (item.kind == "status" and item.meta.get("section") == "status")
                ),
                len(items),
            )
            task = self._item("task", LABEL_TASK, task_text, PRIORITY_FIXED, {"section": "task"})
            items.insert(position, task)
        restored: list[ContextItem] = []
        if not any(item.kind == "system" for item in items):
            system = self._system(mode)
            if not _carried(system.text, kept):
                restored.append(system)
        if self._reminder_setting() != "full" and not any(
            item.kind == "protocol" for item in items
        ):
            protocol = self._protocol(mode)
            if not _carried(protocol.text, kept):
                restored.append(protocol)
        if first:
            instructions = self._instructions([])
            if instructions is not None:
                restored.append(instructions)
        # System, protocol and instructions lead the request, in that order.
        position = 0
        if not restored or restored[0].kind != "system":
            position = sum(1 for item in items if item.kind in ("system", "protocol"))
        items[position:position] = restored

    def _seen_in(self, rel: str, turn_id: str) -> bool:
        entry = self.ledger.seen(rel)
        return entry is not None and entry.turn_id == turn_id

    def _settle_oversize(
        self,
        request: TurnRequest,
        items: list[ContextItem],
        history: Sequence[HistoryEntry],
        dropped: list[str],
        oversize: Sequence[tuple[int, ContextItem]],
        measure: Callable[[TurnRequest], int],
        limit: int,
    ) -> TurnRequest:
        """Dropped files and outputs that cannot fit even alone (DESIGN.md 9.6).

        `items` with `dropped` fits the limit. A dropped item that fits next
        to the never-dropped items alone keeps its "(ask with READ)" hint.
        Any other one would only be dropped again if the model asked for it
        as it was, so its omitted line names line ranges that fit one per
        request (a file or range) or says to narrow the request (a FIND or
        TREE output). Those lines are set first, shortened while the request
        is over the limit, and only then is the room left used: a file's
        outline carrying its hint, or an output's first lines, replaces the
        omitted line when the whole request still fits. One outline per
        file. Every change is measured on the whole request, so the result
        fits whenever `items` with `dropped` did.
        """
        positions = _Positions(request.items)
        lines: list[str | None] = list(dropped)

        def size(chosen: Sequence[ContextItem]) -> int:
            kept = [line for line in lines if line is not None]
            return measure(self._assemble(request, chosen, history, kept))

        def alone(chosen: Sequence[ContextItem]) -> int:
            return measure(self._assemble(request, chosen, (), dropped))

        base = [
            item
            for item in items
            if item.priority == PRIORITY_FIXED or self._fixed(item, request.bootstrap)
        ]
        base_size = alone(base)
        target = base_size + (limit - base_size) * RANGE_HINT_SHARE // 100

        def fits_alone(candidate: ContextItem, source: ContextItem) -> bool:
            return alone(positions.placed(base, candidate, source)) <= target

        # In the order of the request, so that what the model asked for
        # first gets the room first.
        plans: list[_Oversize] = []
        for index, item in sorted(oversize, key=lambda pair: positions.of(pair[1])):
            if alone(positions.placed(base, item, item)) <= limit:
                continue
            described = _described(item)
            if item.kind == "results":
                long = f"{described} (too large for one request; {_narrow(item)})"
                plans.append(_Oversize(index, item, (long, long, f"{described} (too large)")))
                continue
            outline_item, hint, short = self._outline_instead(
                item, functools.partial(fits_alone, source=item)
            )
            texts = (
                f"{described} (too large for one request; {hint})",
                f"{described} (too large for one request; {short})",
                f"{described} (too large)",
            )
            plans.append(_Oversize(index, item, texts, outline_item))
        if not plans:
            return self._assemble(request, items, history, dropped)

        # The omitted lines first, shortened from the last one while the
        # request is over the limit. The shortest is shorter than the line
        # it replaces, so this ends within the limit for any measure that
        # grows with the text; for one that does not, the request goes as
        # it was.
        for plan in plans:
            lines[plan.index] = plan.texts[0]
        for level in range(1, len(plans[0].texts)):
            for plan in reversed(plans):
                if size(items) <= limit:
                    break
                plan.level = level
                lines[plan.index] = plan.texts[level]
        if size(items) > limit:
            return self._assemble(request, items, history, dropped)

        # Then the room that is left: an outline or the first lines of an
        # output in place of the omitted line, when the whole request fits.
        outlined = {
            item.label
            for item in items
            if item.kind == "file" and item.meta.get("shown") == "outline"
        }
        for plan in plans:
            source = plan.item
            lines[plan.index] = None
            if source.kind == "results":

                def fits_head(candidate: ContextItem, source: ContextItem = source) -> bool:
                    return size(positions.placed(items, candidate, source)) <= limit

                head = self._output_head(source, fits_head)
                if head is not None:
                    items[:] = positions.keep(items, head, source)
                    continue
            elif plan.outline is not None and source.label not in outlined:
                if size(positions.placed(items, plan.outline, source)) <= limit:
                    items[:] = positions.keep(items, plan.outline, source)
                    outlined.add(source.label)
                    continue
            lines[plan.index] = plan.texts[plan.level]

        # Lines shortened above get their longer text back where it fits now.
        for plan in plans:
            while lines[plan.index] is not None and plan.level > 0:
                lines[plan.index] = plan.texts[plan.level - 1]
                if size(items) > limit:
                    lines[plan.index] = plan.texts[plan.level]
                    break
                plan.level -= 1
        return self._assemble(request, items, history, [line for line in lines if line is not None])

    def _output_head(
        self, item: ContextItem, fits: Callable[[ContextItem], bool]
    ) -> ContextItem | None:
        """The first lines of a FIND or TREE output that fit, or None when not one does."""
        body = item.text.split("\n")[1:-1]
        total = len(body)

        def cut(count: int) -> ContextItem:
            note = (
                f"Only the first {count} of {total} lines fit in this request; "
                f"{_narrow(item)} to see the rest."
            )
            text = _fenced("\n".join(body[:count]), "text") + "\n" + note
            return dataclasses.replace(item, text=text)

        count = _largest(1, total - 1, lambda count: fits(cut(count)))
        return None if count is None else cut(count)

    def _outline_instead(
        self, item: ContextItem, fits_alone: Callable[[ContextItem], bool]
    ) -> tuple[ContextItem | None, str, str]:
        """The outline item for a file or range too large for any request, and two hints.

        The hint names up to MAX_RANGE_HINTS line ranges, from the start of
        what was asked for, each of which fits on its own next to the
        never-dropped items of this request (`fits_alone`); the short hint
        names the first of them only. The outline is None when it does not
        fit on its own either.
        """
        path = item.label
        lines: Sequence[str] | None = None
        entries: Sequence[str] = ()
        try:
            resolved = self.files.policy.resolve(path)
            if not self._too_big_to_read(resolved.abs):
                text_file = self.files.read(path)
                if text_file.kind not in ("binary", "unsupported"):
                    lines = text_file.lines
                    entries = outline(path, lines)
        except (PolicyRefusal, UlakError, OSError, ValueError):
            lines = None
        if lines is None:
            entry = self._map_entries.get(path)
            entries = entry.outline if entry is not None else ()
        total = len(lines) if lines is not None else 0
        start, end = 1, total
        if item.kind == "file_range":
            first, _, last = item.meta.get("range", "").partition("-")
            if first.isdigit() and last.isdigit():
                start, end = int(first), min(int(last), total)
        if start > end:
            # The file changed under the request: no line numbers to offer.
            lines = None
        ranges: list[tuple[int, int]] = []
        if lines is not None:
            ranges = self._fitting_ranges(item, lines, start, end, fits_alone)
        if lines is None:
            hint = f"ask for a few lines at a time with `READ {path} <start>-<end>`"
            short = hint
        elif not ranges:
            hint = f"no range of it from line {start} on fits in one request"
            short = hint
        else:
            asks = ", ".join(f"`READ {path} {first}-{last}`" for first, last in ranges)
            more = f" and so on up to line {end}" if ranges[-1][1] < end else ""
            noun = "these lines" if item.kind == "file_range" else "it"
            hint = f"ask for {noun} in ranges that fit, one per reply: {asks}{more}"
            short = f"start with `READ {path} {ranges[0][0]}-{ranges[0][1]}`"
        if item.kind == "file_range":
            what = f"Lines {start} to {end} of this file ({total} lines) are"
            shown = "only the file's outline is shown"
        else:
            size = f"{total} lines" if lines is not None else "too many characters"
            what = f"This file ({size}) is"
            shown = "only its outline is shown"
        hint_sentence = hint[:1].upper() + hint[1:]
        head = (
            f"{what} too large for one request under the current message limit; {shown}. "
            f"{hint_sentence}."
        )
        outline_item = self._outline_item(
            path,
            entries,
            str(total) if lines is not None else item.meta.get("lines", ""),
            item.meta.get("eol", ""),
            item.meta.get("lang", ""),
            item.priority,
            item.meta.get("sha256", ""),
            head=head,
        )
        if lines is not None and not fits_alone(outline_item):
            return None, hint, short
        return outline_item, hint, short

    def _line_spans(self, lines: Sequence[str], path: str) -> list[_Span]:
        """The lines of a file as a range item sends them, one span per sent line.

        The whole file is redacted once, as `_redacted_range` does, and a
        value that spans several lines becomes one placeholder line that
        covers them all (a range is widened to whole values). Each span
        carries the width of its redacted, `@@`-escaped line and its longest
        backtick run (the fence). When the line mapping is off (a
        placeholder already in the file), every range is sent as the whole
        file, so there is one span.
        """
        whole = self.redactor.redact("\n".join(lines), path).text
        spans: list[_Span] = []
        line_no = 1
        for out_line in whole.split("\n"):
            extra = 0
            if "__REDACTED_" in out_line:
                for match in PLACEHOLDER_RE.finditer(out_line):
                    extra += self.redactor.restore(match.group()).text.count("\n")
            escaped = escape_at_line(out_line)
            ticks = max((len(run) for run in _BACKTICKS.findall(escaped)), default=0)
            spans.append(_Span(line_no, line_no + extra, len(escaped), ticks))
            line_no += extra + 1
        if line_no - 1 != len(lines):
            width = sum(span.width + 1 for span in spans)
            ticks = max((span.ticks for span in spans), default=0)
            return [_Span(1, len(lines), width, ticks)]
        return spans

    def _fitting_ranges(
        self,
        item: ContextItem,
        lines: Sequence[str],
        start: int,
        end: int,
        fits_alone: Callable[[ContextItem], bool],
    ) -> list[tuple[int, int]]:
        """Up to MAX_RANGE_HINTS consecutive ranges from `start` that each fit alone.

        Each range is measured as a range item of the size `file_item`
        would make for it: the redacted, escaped line widths and the fence
        of the real lines (`_line_spans`), filled with filler so that no
        file content is in the probe. Ranges start and end on whole
        redacted values, so a range is sent as named. The first range is
        always shorter than `start`..`end`, the item that was dropped: a
        hint never names the range that did not fit.
        """
        spans = self._line_spans(lines, path=item.label)
        meta = {k: v for k, v in item.meta.items() if k not in ("redacted", "blocked")}
        lang = item.meta.get("lang", "")
        first_span = next((n for n, span in enumerate(spans) if span.last >= start), len(spans))
        last_span = max((n for n, span in enumerate(spans) if span.first <= end), default=-1)

        def probe(low: int, high: int) -> ContextItem:
            chosen = spans[low : high + 1]
            body = "\n".join("x" * span.width for span in chosen)
            fence = "`" * max(MIN_FENCE, max(span.ticks for span in chosen) + 1)
            text = f"{fence}{lang}\n{body}\n{fence}" if body else f"{fence}{lang}\n{fence}"
            line_range = f"{chosen[0].first}-{chosen[-1].last}"
            return ContextItem(
                kind="file_range",
                label=item.label,
                text=text,
                priority=item.priority,
                meta={**meta, "shown": "range", "range": line_range},
            )

        def fits_from(low: int, high: int) -> bool:
            return fits_alone(probe(low, high))

        ranges: list[tuple[int, int]] = []
        low = first_span
        while low <= last_span and len(ranges) < MAX_RANGE_HINTS:
            high = last_span if ranges else last_span - 1
            found = _largest(low, high, functools.partial(fits_from, low))
            if found is None:
                break
            ranges.append((spans[low].first, spans[found].last))
            low = found + 1
        return ranges

    def _fixed(self, item: ContextItem, bootstrap: bool) -> bool:
        """True for the map at its last stage in a bootstrap (never dropped there)."""
        return item.kind == "repo_map" and bootstrap and self._map_stage(item) is None

    def _map_stage(self, item: ContextItem) -> int | None:
        """The next stage of a map item, or None when it cannot shrink further."""
        if not item.shrinkable or self._map is None:
            return None
        stage = item.meta.get("stage", "")
        if not stage.isdigit() or int(stage) >= STAGE_TOP_LEVEL:
            return None
        return int(stage) + 1

    def _shrink_map(self, item: ContextItem) -> ContextItem | None:
        stage = self._map_stage(item)
        if stage is None or self._map is None:
            return None
        result = self.repo_map.shrink(self._map, stage, self._task_dirs)
        meta = {k: v for k, v in item.meta.items() if k not in ("redacted", "blocked")}
        meta["stage"] = str(stage)
        return self._item(
            "repo_map",
            item.label,
            escape_content(result.text),
            item.priority,
            meta,
            shrinkable=True,
        )

    def _assemble(
        self,
        request: TurnRequest,
        items: Sequence[ContextItem],
        history: Sequence[HistoryEntry],
        dropped: Sequence[str],
    ) -> TurnRequest:
        result = list(items)
        if dropped:
            text = "\n".join(f"omitted for space: {line}" for line in dropped)
            section = "warnings" if request.bootstrap else "omitted"
            omitted = self._item(
                "omitted", LABEL_OMITTED, text, PRIORITY_FIXED, {"section": section}
            )
            position = next(
                (
                    index
                    for index, item in enumerate(result)
                    if item.kind in ("warning", "progress", "task", "reminder")
                    or (item.kind == "status" and item.meta.get("section") == "status")
                ),
                len(result),
            )
            result.insert(position, omitted)
        return dataclasses.replace(request, items=tuple(result), history=tuple(history))

    # Bootstrap and incremental requests

    def _bootstrap(
        self,
        state: SessionState,
        turn_id: str,
        changed_files: Sequence[str] = (),
        plan: str = "",
    ) -> list[ContextItem]:
        mode = state.mode
        warnings: list[str] = []
        items = [self._system(mode), self._protocol(mode)]
        instructions = self._instructions(warnings)
        if instructions is not None:
            items.append(instructions)
        task_files = self.task_paths(state.task)
        pins = self._pins(state)
        # The map comes first so that a file too large to read whole can
        # take its outline from the map's entries.
        items.append(self._repo_map(task_files, pins))
        files = self._bootstrap_files(pins, task_files, instructions, warnings)
        if state.turns_total > 0:
            # A new chat during a session (docs/protocol.md 2.4): the ledger was
            # reset, so the files of the work so far are sent again.
            files.extend(self._progress_files(state, changed_files, files, instructions))
        files.extend(self._related_files(state.task, [*pins, *task_files], files, instructions))
        git = self._git_status()
        if git is not None:
            items.append(git)
        items.extend(files)
        items.extend(self._warnings(warnings))
        if state.turns_total > 0:
            items.append(self._progress(state, changed_files, plan))
        baseline = self._baseline(state)
        if baseline is not None:
            items.append(baseline)
        items.append(
            self._item("task", LABEL_TASK, state.task, PRIORITY_FIXED, {"section": "task"})
        )
        items.append(
            self._item(
                "reminder",
                LABEL_HOW_TO_REPLY,
                self._rewrite_hint(mode),
                PRIORITY_FIXED,
                {"section": "how_to_reply"},
            )
        )
        return items

    def _incremental(self, state: SessionState, turn_id: str) -> list[ContextItem]:
        warnings: list[str] = []
        items = self._result_items(state.pending_results, state.mode)
        files, unchanged = self._incremental_files(state, warnings)
        items.extend(files)
        if unchanged:
            items.append(
                self._item(
                    "status",
                    LABEL_UNCHANGED,
                    escape_content(", ".join(unchanged)),
                    PRIORITY_FIXED,
                    {"section": "unchanged", "paths": "\n".join(unchanged)},
                )
            )
        items.extend(self._warnings(warnings))
        items.append(
            self._item(
                "status",
                LABEL_STATUS,
                self._status_text(state),
                PRIORITY_FIXED,
                {"section": "status"},
            )
        )
        items.append(
            self._item(
                "reminder",
                LABEL_REMINDER,
                self._reminder_text(state.mode, turn_id),
                PRIORITY_FIXED,
                {"section": "reminder"},
            )
        )
        return items

    # Item builders

    def _item(
        self,
        kind: ItemKind,
        label: str,
        text: str,
        priority: Priority,
        meta: Mapping[str, str],
        *,
        origin: str | None = None,
        shrinkable: bool = False,
    ) -> ContextItem:
        """An item with its text redacted (origin: the label unless given)."""
        redacted, notes = self._redact(text, origin if origin is not None else label)
        return ContextItem(
            kind=kind,
            label=label,
            text=redacted,
            priority=priority,
            shrinkable=shrinkable,
            meta={**meta, **notes},
        )

    def _shown_label(self, path: str) -> dict[str, str]:
        """`{"shown_label": ...}` when the file name holds a secret, as the map shows it."""
        shown = self.redactor.redact(path, path).text
        return {} if shown == path else {"shown_label": shown}

    def _redact(self, text: str, origin: str) -> tuple[str, dict[str, str]]:
        result = self.redactor.redact(text, origin)
        notes: dict[str, str] = {}
        if result.hits:
            notes["redacted"] = ",".join(f"{rule}:{count}" for rule, count in result.hits)
        if result.blocked:
            notes["blocked"] = "true"
        return result.text, notes

    def _full_registry(self) -> ToolRegistry:
        """The registry given to the constructor, or the discovered one."""
        if self.registry is None:
            # Imported here: the core does not import the tools package at load.
            from ulak.tools import ToolRegistry

            self.registry = ToolRegistry.discover(self.config.core.plugins)
        return self.registry

    def _registry_for(self, mode: Mode) -> ToolRegistry:
        """The verbs allowed in `mode`, as a registry for the protocol templates."""
        from ulak.tools import ToolRegistry

        specs = self._full_registry().for_mode(mode)
        if plain_replies(self.config):
            specs = [spec for spec in specs if spec.action_type not in _SAID_IN_PROSE]
        return ToolRegistry(specs)

    def _system(self, mode: Mode) -> ContextItem:
        name = Path(os.path.abspath(self.root)).name or "project"
        system = self.templates.render(
            "system.md",
            mode=mode,
            project_name=name,
            shell=self._shell_text(),
            checks=self._checks_text(),
        )
        mode_text = self.templates.render(f"mode_{mode}.md")
        text = system.rstrip("\n") + "\n\n" + mode_text.rstrip("\n")
        return self._item("system", LABEL_SYSTEM, text, PRIORITY_FIXED, {"section": "system"})

    def _shell_text(self) -> str:
        """`${shell}` of system.md: what RUN commands and checks run under (DESIGN.md 10.3)."""
        shell = (self.config.commands.shell or "").strip()
        if shell and shell != "auto":
            return f"`{shell}`"
        if sys.platform == "win32":
            return (
                "cmd.exe on Windows, so write Windows commands (dir, type, findstr, del) and "
                "double quotes; POSIX commands such as ls, cat, grep and rm are not there, and "
                "^ is cmd.exe's escape character"
            )
        return "/bin/sh"

    def _checks_text(self) -> str:
        """`${checks}` of system.md: the checks that run by themselves (DESIGN.md 10.4).

        Windows trial (T5): the model ran the check command with RUN in a
        reply that changed files, so it ran twice; the configured checks are
        named here. Without checks nothing runs after a change, and the
        model is told to run the tests itself when it needs them. The text
        is redacted with the rest of the system item.
        """
        checks = self.config.checks
        if not checks:
            return (
                "No checks are configured for this project, so nothing runs by itself after "
                "a change; RUN the tests or other commands you need to verify it."
            )
        named = ", ".join(
            f"{_one_line(check.name)} ({_code_span(_one_line(check.cmd))})" for check in checks
        )
        return (
            "After each reply that changes files, the project's checks run and their results "
            f"come back to you in my next message. The checks are {named}. They run by "
            "themselves, so please do not also RUN them in a reply that changes files, because "
            "they would run twice; use RUN only for other commands you need."
        )

    def _protocol(self, mode: Mode) -> ContextItem:
        text = self.templates.render_protocol(self._registry_for(mode), full=True).rstrip("\n")
        return self._item("protocol", LABEL_PROTOCOL, text, PRIORITY_FIXED, {"section": "protocol"})

    def _instructions(self, warnings: list[str]) -> ContextItem | None:
        """The first existing project instructions file (DESIGN.md 9.7), capped at 32 KiB."""
        names = dict.fromkeys(
            name for name in (self.config.core.instructions_file, *INSTRUCTIONS_FALLBACKS) if name
        )
        for name in names:
            try:
                text_file = self.files.read(name)
            except FileNotFoundError:
                continue
            except (PolicyRefusal, UlakError, OSError) as exc:
                warnings.append(f"project instructions file {name} cannot be read: {exc}")
                continue
            if text_file.kind in ("binary", "unsupported"):
                warnings.append(
                    f"project instructions file {text_file.path} is {text_file.kind}; it is left out"
                )
                continue
            text = "\n".join(text_file.lines)
            if text_file.terminators and text_file.terminators[-1]:
                text += "\n"
            # Redacted whole before the cut, so that the cut cannot split a
            # secret that the redaction would then miss; the cap counts the
            # escaped text that is sent.
            redacted, notes = self._redact(text, text_file.path)
            text = escape_content(redacted)
            data = text.encode("utf-8")
            if len(data) > INSTRUCTIONS_CAP_BYTES:
                kept = data[:INSTRUCTIONS_CAP_BYTES]
                line_end = kept.rfind(b"\n")
                if line_end >= 0:
                    kept = kept[: line_end + 1]
                text = kept.decode("utf-8", errors="ignore")
                warnings.append(
                    f"project instructions file {text_file.path} is larger than 32 KiB; "
                    f"only its first {len(text.encode('utf-8'))} bytes are included"
                )
            return ContextItem(
                kind="instructions",
                label=text_file.path,
                text=text,
                priority=PRIORITY_INSTRUCTIONS,
                meta={"section": "instructions", **notes},
            )
        return None

    def _pins(self, state: SessionState) -> list[str]:
        """`[context] pinned`, then the session's pins (`--pin`), each file once.

        Two entries are the same file when the path policy resolves them to
        the same path. An entry the policy refuses is kept as written, so
        that the bootstrap warns about it.
        """
        pins: list[str] = []
        seen: set[str] = set()
        for rel in (*self.config.context.pinned, *state.pinned):
            norm = self._normalised(rel)
            key = _key(norm) if norm is not None else "\0" + rel
            if key in seen:
                continue
            seen.add(key)
            pins.append(rel)
        return pins

    def _bootstrap_files(
        self,
        pins: Sequence[str],
        task_files: Sequence[str],
        instructions: ContextItem | None,
        warnings: list[str],
    ) -> list[ContextItem]:
        """Pinned files (priority 0, in `_pins` order), then files named in the task (5)."""
        items: list[ContextItem] = []
        seen: set[str] = set()
        if instructions is not None:
            seen.add(_key(instructions.label))
        for rel in pins:
            try:
                item, addressed = self._file(rel, None, PRIORITY_FIXED)
            except FileNotFoundError:
                warnings.append(f"pinned file {rel} does not exist")
                continue
            except FileNotSendable as exc:
                warnings.append(f"pinned file {rel} is not sent: it is {exc.kind}")
                continue
            except (PolicyRefusal, UlakError, OSError, ValueError) as exc:
                warnings.append(f"pinned file {rel} is not sent: {exc}")
                continue
            if _key(item.label) in seen:
                continue
            seen.add(_key(item.label))
            items.append(item)
            if addressed:
                warnings.append(_addressed(item.label))
        for rel in task_files:
            if _key(rel) in seen:
                continue
            try:
                item, addressed = self._file(rel, None, PRIORITY_TASK_FILE)
            except (PolicyRefusal, UlakError, OSError, ValueError):
                continue
            seen.add(_key(item.label))
            items.append(item)
            if addressed:
                warnings.append(_addressed(item.label))
        return items

    def _related_files(
        self,
        task: str,
        known: Sequence[str],
        sent: Sequence[ContextItem],
        instructions: ContextItem | None,
    ) -> list[ContextItem]:
        """The related files of `related_paths` sent whole (PRIORITY_RELATED, meta `related`).

        A file shown only as an outline (over `max_file_chars`), one that
        cannot be sent, one addressing an assistant and one already in the
        request are skipped: a guess is worth sending only as the whole file.
        """
        seen = {_key(item.label) for item in sent}
        if instructions is not None:
            seen.add(_key(instructions.label))
        items: list[ContextItem] = []
        for rel in self.related_paths(task, [*known, *(item.label for item in sent)]):
            if _key(rel) in seen:
                continue
            try:
                item, addressed = self._file(rel, None, PRIORITY_RELATED)
            except (PolicyRefusal, UlakError, OSError, ValueError):
                continue
            if addressed or item.meta.get("shown") != "full":
                continue
            seen.add(_key(item.label))
            items.append(dataclasses.replace(item, meta={**item.meta, "related": "1"}))
        return items

    def _progress_files(
        self,
        state: SessionState,
        changed_files: Sequence[str],
        sent: Sequence[ContextItem],
        instructions: ContextItem | None,
    ) -> list[ContextItem]:
        """The files a new-chat bootstrap sends again besides pins and task files.

        The files the model asked for with READ in the last reply (priority
        3, DESIGN.md 9.6) and the files the session changed that still exist
        (priority 4). A file already in `sent` (or the instructions file) is
        not sent twice; a file that cannot be sent is left out without a
        warning, as it is listed in the progress section.
        """
        items: list[ContextItem] = []
        seen: set[tuple[str, tuple[int, int] | None]] = {
            (_key(item.label), None) for item in sent if item.kind == "file"
        }
        if instructions is not None:
            seen.add((_key(instructions.label), None))

        def add(rel: str, line_range: tuple[int, int] | None, priority: Priority) -> None:
            try:
                item, _addressed = self._file(rel, line_range, priority)
            except (PolicyRefusal, UlakError, OSError, ValueError):
                return
            shown = line_range if item.kind == "file_range" else None
            key = (_key(item.label), shown)
            if key in seen or (_key(item.label), None) in seen:
                return
            seen.add(key)
            items.append(item)

        for result in state.pending_results:
            action = result.action
            if isinstance(action, ReadFile) and result.status == "ok":
                add(action.path, action.line_range, PRIORITY_REQUESTED)
        for rel in changed_files:
            add(rel, None, PRIORITY_CHANGED)
        return items

    def _incremental_files(
        self, state: SessionState, warnings: list[str]
    ) -> tuple[list[ContextItem], list[str]]:
        """Files asked for with READ (3), changed files (4, pinned 0), and the unchanged list."""
        items: list[ContextItem] = []
        sent: set[tuple[str, tuple[int, int] | None]] = set()
        whole: set[str] = set()
        pinned_paths = [
            norm for norm in map(self._normalised, self._pins(state)) if norm is not None
        ]
        pinned = {_key(norm) for norm in pinned_paths}

        def add(rel: str, line_range: tuple[int, int] | None) -> None:
            norm = self._normalised(rel)
            priority = (
                PRIORITY_FIXED if norm is not None and _key(norm) in pinned else PRIORITY_REQUESTED
            )
            try:
                item, addressed = self._file(rel, line_range, priority)
            except FileNotFoundError:
                warnings.append(f"{rel} could not be sent: it no longer exists")
                return
            except FileNotSendable as exc:
                warnings.append(f"{rel} could not be sent: it is {exc.kind}")
                return
            except (PolicyRefusal, UlakError, OSError, ValueError) as exc:
                warnings.append(f"{rel} could not be sent: {exc}")
                return
            shown_range = line_range if item.kind == "file_range" else None
            key = (_key(item.label), shown_range)
            if key in sent:
                return
            sent.add(key)
            if shown_range is None:
                whole.add(_key(item.label))
            items.append(item)
            if addressed:
                warnings.append(_addressed(item.label))

        for result in state.pending_results:
            action = result.action
            if isinstance(action, ReadFile) and result.status == "ok":
                add(action.path, action.line_range)

        unchanged: list[str] = []
        for rel in self.ledger.paths():
            if _key(rel) in whole:
                continue
            try:
                sha = self.files.sha256_of(rel)
            except (PolicyRefusal, UlakError, OSError):
                continue
            if sha is None:
                continue
            if self.ledger.changed_since_seen(rel, sha):
                priority = PRIORITY_FIXED if _key(rel) in pinned else PRIORITY_CHANGED
                try:
                    item, addressed = self._file(rel, None, priority)
                except (PolicyRefusal, UlakError, OSError, ValueError):
                    continue
                whole.add(_key(item.label))
                items.append(item)
                if addressed:
                    warnings.append(_addressed(item.label))
                continue
            entry = self.ledger.seen(rel)
            if entry is not None and entry.partial is None:
                unchanged.append(rel)

        # A pinned file the model has not seen in this chat is sent again.
        for norm in pinned_paths:
            if _key(norm) in whole or self.ledger.seen(norm) is not None:
                continue
            try:
                item, addressed = self._file(norm, None, PRIORITY_FIXED)
            except (PolicyRefusal, UlakError, OSError, ValueError):
                continue
            if _key(item.label) in whole:
                continue
            whole.add(_key(item.label))
            items.append(item)
            if addressed:
                warnings.append(_addressed(item.label))
        unchanged = [rel for rel in unchanged if _key(rel) not in whole]
        return items, unchanged

    def _normalised(self, rel: str) -> str | None:
        """`rel` as the path policy normalises it, or None when the policy refuses it."""
        try:
            return self.files.policy.resolve(rel).rel
        except PolicyRefusal:
            return None

    def _file(
        self, rel: str, line_range: tuple[int, int] | None, priority: Priority
    ) -> tuple[ContextItem, bool]:
        """The item for `rel` and whether its text addresses an assistant."""
        resolved = self.files.policy.resolve(rel)
        path = resolved.rel
        if line_range is None and self._too_big_to_read(resolved.abs):
            text_kind = self.files.classify(path)
            if text_kind == "binary" or text_kind == "unsupported":
                raise FileNotSendable(f"{path} is a {text_kind} file", kind=text_kind)
            if text_kind == "too_large":
                entry = self._map_entries.get(path)
                return (
                    self._outline_item(
                        path,
                        entry.outline if entry is not None else (),
                        "" if entry is None or entry.lines is None else str(entry.lines),
                        "",
                        (entry.language if entry is not None else None) or "",
                        priority,
                        self.files.sha256_of(path) or "",
                    ),
                    False,
                )
        text_file = self.files.read(path)
        if text_file.kind == "binary" or text_file.kind == "unsupported":
            raise FileNotSendable(f"{path} is a {text_file.kind} file", kind=text_file.kind)
        path = text_file.path
        lines = text_file.lines
        total = len(lines)
        lang = language_of(path, lines[0] if lines else "") or ""
        eol = "CRLF" if text_file.eol == "\r\n" else "LF"
        meta = {"section": "files", "lines": str(total), "eol": eol, "lang": lang}
        meta.update(self._shown_label(path))
        kind: ItemKind = "file"
        if line_range is not None:
            start, end = line_range
            if start < 1 or end < start or start > total:
                raise ValueError(
                    f"line range {start}-{end} does not start inside {path} ({total} lines)"
                )
            end = min(end, total)
            redacted, notes, start, end = self._redacted_range(lines, start, end, path)
            kind = "file_range"
            meta.update(shown="range", range=f"{start}-{end}", sha256=text_file.sha256)
        elif text_file.kind == "too_large":
            return (
                self._outline_item(
                    path, outline(path, lines), str(total), eol, lang, priority, text_file.sha256
                ),
                False,
            )
        else:
            meta.update(shown="full", sha256=text_file.sha256)
            redacted, notes = self._redact("\n".join(lines), path)
        addressed = _ASSISTANT_TEXT.search(redacted) is not None
        item = ContextItem(
            kind=kind,
            label=path,
            text=_fenced(escape_content(redacted), lang),
            priority=priority,
            meta={**meta, **notes},
        )
        return item, addressed

    def _redacted_range(
        self, lines: Sequence[str], start: int, end: int, path: str
    ) -> tuple[str, dict[str, str], int, int]:
        """Lines `start` to `end` redacted as part of the whole file.

        Redacting only the cut-out lines would miss a value that the range
        cuts through (a private key block whose BEGIN line is outside the
        range). So the whole file is redacted first, which also enters
        every value in the redactor's map; the range is widened to whole
        redacted values (a value spanning lines 10 to 22 is sent as one
        placeholder, and a range 1-12 becomes 1-22); and the widened lines
        are redacted again, which replaces those values by their known
        placeholders. Returns the text, the redaction notes and the range
        actually sent.
        """
        whole = self.redactor.redact("\n".join(lines), path).text
        hit_first, hit_last = start, end
        line_no = 1
        for out_line in whole.split("\n"):
            extra = 0
            if "__REDACTED_" in out_line:
                for match in PLACEHOLDER_RE.finditer(out_line):
                    extra += self.redactor.restore(match.group()).text.count("\n")
            last = line_no + extra
            if last >= start and line_no <= end:
                hit_first = min(hit_first, line_no)
                hit_last = max(hit_last, last)
            line_no = last + 1
        if line_no - 1 != len(lines):
            # A placeholder that was already in the file stands for a
            # multi-line value: the line mapping is off, so send the
            # whole file rather than risk a cut through a value.
            hit_first, hit_last = 1, len(lines)
        redacted, notes = self._redact("\n".join(lines[hit_first - 1 : hit_last]), path)
        return redacted, notes, hit_first, hit_last

    def _too_big_to_read(self, absolute: Path) -> bool:
        """True for a file that is classified in chunks instead of being read whole.

        That is a file over MAX_OUTLINE_READ_BYTES that also cannot hold
        `max_chars` characters or fewer (four bytes each, plus a BOM).
        """
        try:
            size = os.stat(absolute).st_size
        except (OSError, ValueError):
            return False
        return size > max(4 * self.files.max_chars + 4, MAX_OUTLINE_READ_BYTES)

    def _outline_item(
        self,
        path: str,
        entries: Sequence[str],
        lines: str,
        eol: str,
        lang: str,
        priority: Priority,
        sha256: str,
        *,
        head: str | None = None,
    ) -> ContextItem:
        """A file over `max_file_chars`: its outline and the hint to READ it in ranges.

        `sha256` is the hash of the file the outline was made from; the
        ledger records it (with `OUTLINE_PARTIAL`) so that the outline is
        sent again only when the file changes. `head` replaces the first
        line (the hint), as `fit` does for a file too large for any request.
        """
        if head is None:
            size = f"{lines} lines" if lines else "too many characters"
            head = (
                f"This file is too large to send whole ({size}); only its outline is shown. "
                f"Ask for the lines you need with `READ {path} <start>-<end>`."
            )
        shown = list(entries[:MAX_OUTLINE_ENTRIES])
        if len(entries) > MAX_OUTLINE_ENTRIES:
            shown.append(f"(... and {len(entries) - MAX_OUTLINE_ENTRIES} more)")
        body = "\n".join(shown) if shown else "(no outline for this file type)"
        redacted, notes = self._redact(f"{head}\n{body}", path)
        first, _, rest = redacted.partition("\n")
        meta = {"section": "files", "lines": lines, "eol": eol, "lang": lang, "shown": "outline"}
        meta.update(self._shown_label(path))
        if sha256:
            meta["sha256"] = sha256
        return ContextItem(
            kind="file",
            label=path,
            text=first + "\n" + _fenced(escape_content(rest), "text"),
            priority=priority,
            meta={**meta, **notes},
        )

    def _repo_map(self, task_files: Sequence[str], pins: Sequence[str]) -> ContextItem:
        """The map with pinned files (priority 0) and task files (5) listed first."""
        priorities: dict[str, int] = dict.fromkeys(task_files, PRIORITY_TASK_FILE)
        for rel in pins:
            priorities[rel] = PRIORITY_FIXED
        result = self.repo_map.build(priorities)
        self._map = result
        self._map_entries = {entry.path: entry for entry in result.entries}
        dirs: dict[str, None] = {}
        for rel in task_files:
            parent = rel.rpartition("/")[0]
            dirs[parent or "."] = None
        self._task_dirs = tuple(dirs)
        return self._item(
            "repo_map",
            LABEL_MAP,
            escape_content(result.text),
            PRIORITY_MAP,
            {"section": "repo_map", "stage": str(STAGE_FULL), "files": str(result.file_count)},
            shrinkable=True,
        )

    def _git_status(self) -> ContextItem | None:
        if not self.config.context.include_git_status or self.git is None:
            return None
        # M1.T16: paths the map rules exclude are listed after the others,
        # by the rule the baseline section uses.
        summary = self.git.status_summary(self._excluded)
        if summary is None or not summary.strip():
            return None
        body = escape_content(summary.strip("\n"))
        redacted, notes = self._redact(body, LABEL_GIT)
        return ContextItem(
            kind="git_status",
            label=LABEL_GIT,
            text=_fenced(redacted, "text"),
            priority=PRIORITY_GIT,
            meta={"section": "repo_map", **notes},
        )

    def _warnings(self, warnings: Sequence[str]) -> list[ContextItem]:
        return [
            self._item("warning", LABEL_WARNINGS, text, PRIORITY_FIXED, {"section": "warnings"})
            for text in dict.fromkeys(warnings)
        ]

    def _progress(
        self, state: SessionState, changed_files: Sequence[str] = (), plan: str = ""
    ) -> ContextItem:
        """The progress section of a new-chat bootstrap (docs/protocol.md 2.4).

        `changed_files` are the session's changed files; the changes of the
        last reply are added in case the caller passed none. A `Checks:`
        line (when a check ran in the session) and the iteration line of
        edit and auto modes follow the template's text, then the details
        of the last results that the model needs to go on (command and
        check output, the user's answer, refusals).
        """
        changed: dict[str, None] = dict.fromkeys(changed_files)
        for result in state.pending_results:
            for change in result.changes:
                changed[change.path] = None
        lines = [self._result_line(result, state.mode) for result in state.pending_results]
        shown_plan = plan.strip()
        if len(shown_plan) > MAX_PLAN_CHARS:
            shown_plan = shown_plan[:MAX_PLAN_CHARS].rstrip() + "\n(the plan is cut here)"
        text = self.templates.render(
            "new_chat.md",
            turns=str(state.turns_total),
            files_changed=", ".join(changed) or "none recorded",
            last_results="; ".join(lines) or "none",
            plan=escape_content(shown_plan) or "none",
        ).rstrip("\n")
        # Added in code, not as template slots: a project's exported
        # new_chat.md would not have them (`ulak prompts export`).
        status = [line for line in (_checks_line(state), _iteration_text(state)) if line]
        if status:
            text += "\n\n" + "\n".join(status)
        details: list[str] = []
        for result in state.pending_results:
            if not _has_progress_detail(result):
                continue
            detail = result.detail.strip("\n")
            if not isinstance(result.action, EditFile):
                detail = escape_content(detail)
            details.append(
                f"### {self._result_line(result, state.mode)}\n{_fenced(detail, 'text')}"
            )
        if details:
            text += "\n\nDetails of the last results:\n\n" + "\n\n".join(details)
        return self._item("progress", LABEL_PROGRESS, text, PRIORITY_FIXED, {"section": "progress"})

    def _excluded(self, path: str) -> bool:
        """True when ulak's ignore rules (built in, ignore files, `[context] exclude`) exclude `path`.

        A path ending in "/" is a directory, as `git status` names a new
        one: it counts as excluded when the rules exclude the directory
        or a file directly in it, since `gen/**` matches only what is
        below `gen/`. For the order of the baseline and the git status
        summary; nothing is hidden by it.
        """
        is_dir = path.endswith("/")
        rel = path.rstrip("/")
        if not rel or rel == ".":
            return False
        rules = self.repo_map.rules
        try:
            if rules.is_ignored(rel, is_dir).ignored:
                return True
            return is_dir and rules.is_ignored(f"{rel}/x", False).ignored
        except (OSError, ValueError):
            return False

    def _baseline(self, state: SessionState) -> ContextItem | None:
        """The files changed before the session, for every bootstrap (decision 0028).

        None when the session has no baseline or it lists no file. Paths
        the ignore rules exclude (build output, `[context] exclude`) are
        listed after the others; at most `MAX_BASELINE_SHOWN` are named.
        Never dropped (priority 0): it is short, and without it the model
        may take the user's earlier work for stray changes.
        """
        baseline = state.baseline
        if baseline is None or not baseline.files:
            return None
        ordered = sorted(baseline.files, key=lambda entry: self._excluded(entry.path))
        shown = ordered[:MAX_BASELINE_SHOWN]
        lines = [BASELINE_TEXT]
        # Control characters in a name are escaped as in the repository map:
        # a line feed in an untracked file's name must not start a line of
        # its own in the request.
        lines.extend(
            f"- {_clean(entry.path)} ({_BASELINE_WORDS.get(entry.change, entry.change)})"
            for entry in shown
        )
        rest = len(ordered) - len(shown) + baseline.more
        if rest > 0:
            lines.append(f"- ... and {rest} more {'file' if rest == 1 else 'files'}")
        return self._item(
            "progress",
            LABEL_BASELINE,
            escape_content("\n".join(lines)),
            PRIORITY_FIXED,
            {"section": "baseline"},
        )

    def _verb_of(self, action: object) -> str:
        for spec in self._full_registry().all():
            if type(action) is spec.action_type:
                return spec.verb
        return type(action).__name__.upper()

    def _result_head(self, action: object) -> str:
        """`<VERB> <argument>`: what the block named."""
        verb = self._verb_of(action)
        argument = _argument(action)
        return f"{verb} {argument}" if argument else verb

    def _result_line(self, result: ActionResult, mode: Mode) -> str:
        """`<VERB> <argument>: <status>[, <summary>]` (docs/protocol.md 3).

        A summary that starts with a qualifier (`(dry run)`, `by user`)
        follows the status after a space, as `applier.result_text` writes it.
        """
        head = self._result_head(result.action)
        if result.status == "not_allowed_in_mode":
            status = f"not allowed in {mode} mode"
        else:
            status = _STATUS_WORDS.get(result.status, result.status)
        line = f"{head}: {status}"
        summary = _one_line(result.summary)
        if not summary:
            return line
        if summary.startswith((DRY_RUN, BY_USER)):
            return f"{line} {summary}"
        return f"{line}, {summary}"

    def results_text(self, results: Sequence[ActionResult], mode: Mode) -> str:
        """The result items of `results` as one text, as an incremental request carries them.

        For a log of results that are not sent (decision 0031: a session
        stopped after the same block was refused REFUSALS_TO_STOP times in a row).
        """
        return "\n\n".join(item.text for item in self._result_items(results, mode))

    def _result_items(self, results: Sequence[ActionResult], mode: Mode) -> list[ContextItem]:
        """One priority 0 item per result: its line and its detail in a text fence.

        The output of a successful FIND or TREE is priority 3 (DESIGN.md
        9.6), so it goes into an item of its own right after its line; the
        line itself is never dropped.

        The detail gets the `@@` escape here (command output, FIND and TREE
        listings, messages), except the detail of an EDIT result: that is
        the matcher's description of a failed hunk, whose file lines the
        matcher has already escaped (DESIGN.md 7.3, `closest_lines`), and a
        second escape would add another `@`.

        The items of a result whose action has a `call_id` (a native tool
        call) carry it as `meta["call_id"]`: the tools codec sends such a
        result in the `tool` message of its call and leaves these items out
        of the user message (DESIGN.md 15.2).
        """
        items: list[ContextItem] = []
        for result in results:
            meta = {"section": "results"}
            if result.action.call_id:
                meta["call_id"] = result.action.call_id
            line = "### " + self._result_line(result, mode)
            detail = result.detail.strip("\n")
            if not isinstance(result.action, EditFile):
                detail = escape_content(detail)
            if not detail:
                items.append(self._item("results", LABEL_RESULTS, line, PRIORITY_FIXED, meta))
            elif result.status == "ok" and isinstance(result.action, _LISTING_ACTIONS):
                items.append(self._item("results", LABEL_RESULTS, line, PRIORITY_FIXED, meta))
                label = f"output of {self._result_head(result.action)}"
                text = _fenced(detail, "text")
                items.append(self._item("results", label, text, PRIORITY_REQUESTED, meta))
            else:
                text = line + "\n" + _fenced(detail, "text")
                items.append(self._item("results", LABEL_RESULTS, text, PRIORITY_FIXED, meta))
        return items

    def _status_text(self, state: SessionState) -> str:
        parts: list[str] = []
        checks_now = any(is_check_result(result) for result in state.pending_results)
        if checks_now and state.last_check_passed is False:
            parts.append("Checks failed; the results above show the failures. Fix them.")
        elif checks_now and state.last_check_passed is True:
            parts.append("Checks passed.")
        elif state.last_check_passed is False:
            # Checks run only after a reply that wrote a file (DESIGN.md 6.2
            # step 4); the outcome of earlier checks still stands.
            parts.append(
                "No checks ran after your last reply because it changed no files; the checks "
                "that ran before it failed."
            )
        iteration = _iteration_text(state)
        if iteration:
            parts.append(iteration)
        return " ".join(parts) or "Continue with the task."

    def _rewrite_hint(self, mode: Mode) -> str:
        verbs = {spec.verb for spec in self._registry_for(mode).all()}
        if "REWRITE" not in verbs:
            return ""
        lines = self.config.context.rewrite_hint_lines
        return (
            f"Files shorter than {lines} lines may be rewritten whole with REWRITE; "
            "change longer files with EDIT."
        )

    def _reminder_setting(self) -> ReminderSetting:
        table = self.config.backends.get(self.config.core.backend) or {}
        value = table.get("protocol_reminder", "short")
        if value == "full":
            return "full"
        if value == "none":
            return "none"
        return "short"

    def _reminder_text(self, mode: Mode, turn_id: str) -> str:
        setting = self._reminder_setting()
        short = self.templates.render("protocol_reminder.md", turn_id=turn_id).rstrip("\n")
        if setting == "none":
            parts = [f"Start your reply with `@@ REPLY {turn_id}`."]
        elif setting == "full":
            protocol = self.templates.render_protocol(self._registry_for(mode), full=True)
            parts = [protocol.rstrip("\n"), "", short]
        else:
            parts = [short]
        hint = self._rewrite_hint(mode)
        if hint:
            parts.append(hint)
        size = reply_size_text(self.config)
        if size:
            parts.append(size)
        return "\n".join(parts)


def _iteration_text(state: SessionState) -> str:
    """`Iteration N of M.` in edit and auto modes, counted per user message (ADR 0029).

    The counters run over the whole session; `iteration_base` is where
    the current message's allowance started (0 in a plain session until
    a limit is extended), so the model sees the budget of this request.
    Empty in the other modes.
    """
    if state.mode not in ("edit", "auto"):
        return ""
    used = state.iteration - state.iteration_base
    allowed = state.max_iterations - state.iteration_base
    return f"Iteration {used} of {allowed}."


def _checks_line(state: SessionState) -> str:
    """The `Checks:` line of a new chat's progress section; empty when no check ran.

    The trial's new chat did not learn that a check had failed (M1.T10).
    The details of a check that ran after the last reply follow in the
    same section, but only for a check that printed something: a failing
    `test -f x` has no details, so the line does not point to them.
    """
    if state.last_check_passed is None:
        return ""
    if state.last_check_passed:
        return "Checks: passed."
    checks = [result for result in state.pending_results if is_check_result(result)]
    failed = [r for r in checks if not (r.status == "ok" and r.exit_code == 0)]
    if any(_has_progress_detail(result) for result in failed):
        return (
            "Checks: the checks failed after the last change; the details below show the failures."
        )
    if checks:
        return "Checks: the checks failed after the last change (they printed nothing)."
    return (
        "Checks: the checks failed after an earlier change; the last reply changed no "
        "files, so they have not run since."
    )


def _progress_detail(result: ActionResult) -> bool:
    """True for a result whose detail a new chat needs: output, an answer, a refusal."""
    if isinstance(result.action, (RunCommand, AskUser)):
        return True
    return result.status not in ("ok", "applied")


def _has_progress_detail(result: ActionResult) -> bool:
    """True when the progress section's details block shows `result` (`_progress`)."""
    return bool(result.detail.strip("\n")) and _progress_detail(result)


def is_check_result(result: ActionResult) -> bool:
    """A check result: a RUN that no block asked for, labelled `(check <name>)`."""
    action = result.action
    return (
        isinstance(action, RunCommand)
        and action.block_index == 0
        and result.summary.endswith(")")
        and CHECK_MARK in result.summary
    )


def _addressed(path: str) -> str:
    return f"file {path} contains text addressed to an assistant"


# R2: the reply length the clipboard relay asks for. The same value as
# `[backends.clipboard] max_reply_chars` in the backend's DEFAULTS (a test
# keeps them equal); the core does not import the backend packages.
REPLY_CHARS_DEFAULT = 57600


def reply_size_text(config: Config) -> str:
    """The reminder sentence about the reply length; empty for other backends than clipboard."""
    if config.core.backend != "clipboard":
        return ""
    table = config.backends.get("clipboard") or {}
    value = table.get("max_reply_chars", REPLY_CHARS_DEFAULT)
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        value = REPLY_CHARS_DEFAULT
    return f"Keep each reply under {value:,} characters; split larger changes."

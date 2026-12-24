"""Shared vocabulary of the core: actions, results, requests, tools, errors.

Every type here is the one written in DESIGN.md section 5 (and LedgerEntry
from section 9.4). Field names, order and defaults are part of the plan.
This module imports nothing from ulak.tools, ulak.codecs or any backend at
run time, so every other module can import it.
"""

from __future__ import annotations

import collections.abc
import dataclasses
import functools
import types
import typing
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Literal, TypeAlias

if TYPE_CHECKING:
    from ulak.tools.context import ToolContext

# 5.1 Actions

Mode: TypeAlias = Literal["ask", "plan", "edit", "auto"]


@dataclass(frozen=True)
class ActionBase:
    call_id: str | None = None  # set by the native tools codec; None for text protocol
    block_index: int = 0  # position in the reply, for result lines


@dataclass(frozen=True)
class ReadFile(ActionBase):
    path: str = ""
    line_range: tuple[int, int] | None = None  # 1-based inclusive


@dataclass(frozen=True)
class FindInFiles(ActionBase):
    scope: str = "."  # "." or a glob
    pattern: str = ""  # Python regex


@dataclass(frozen=True)
class ListTree(ActionBase):
    path: str = "."
    depth: int | None = None  # None = config default


@dataclass(frozen=True)
class RunCommand(ActionBase):
    command: str = ""


@dataclass(frozen=True)
class Hunk:
    search: str  # lines joined by "\n", no trailing newline
    replace: str


@dataclass(frozen=True)
class EditFile(ActionBase):
    path: str = ""
    hunks: tuple[Hunk, ...] = ()


@dataclass(frozen=True)
class CreateFile(ActionBase):
    path: str = ""
    content: str = ""  # always ends with "\n" unless empty


@dataclass(frozen=True)
class RewriteFile(ActionBase):
    path: str = ""
    content: str = ""


@dataclass(frozen=True)
class DeleteFile(ActionBase):
    path: str = ""


@dataclass(frozen=True)
class Finish(ActionBase):
    summary: str = ""


@dataclass(frozen=True)
class AskUser(ActionBase):
    question: str = ""


@dataclass(frozen=True)
class PlanText(ActionBase):
    text: str = ""


Action: TypeAlias = (
    ReadFile
    | FindInFiles
    | ListTree
    | RunCommand
    | EditFile
    | CreateFile
    | RewriteFile
    | DeleteFile
    | Finish
    | AskUser
    | PlanText
)

WRITE_ACTIONS = (EditFile, CreateFile, RewriteFile, DeleteFile)

# Where placeholders are restored (DESIGN 11.5). Read-only so that no caller
# can change the table for everyone else.
BODY_FIELDS: Mapping[type[Action], tuple[str, ...]] = MappingProxyType(
    {EditFile: ("hunks",), CreateFile: ("content",), RewriteFile: ("content",)}
)

# 5.2 Results and replies

Status: TypeAlias = Literal[
    "applied",
    "ok",
    "refused",
    "failed",
    "already_applied",
    "needs_confirmation",
    "not_allowed_in_mode",
    "skipped",
]


@dataclass(frozen=True)
class FileChange:
    path: str
    before_sha: str | None  # None = file did not exist
    after_sha: str | None  # None = file deleted
    level: int | None = None  # matching level used (edits only)
    note: str = ""  # e.g. "re-indented by 4 spaces"


@dataclass(frozen=True)
class ActionResult:
    action: Action
    status: Status
    summary: str  # one line, goes into the result line; already redacted
    detail: str = ""  # multi-line detail, truncated for the model; already redacted
    detail_ref: str | None = None  # path inside the session dir holding the full detail
    changes: tuple[FileChange, ...] = ()
    exit_code: int | None = None
    duration_s: float | None = None


ProblemKind: TypeAlias = Literal[
    "truncated",
    "missing_end",
    "malformed",
    "unknown_verb",
    "missing_reply_id",
    "fence_in_body",
    "suspect_early_end",
]


@dataclass(frozen=True)
class ParseProblem:
    kind: ProblemKind
    message: str
    line: int | None = None
    block_index: int | None = None
    # The path of the block the problem refuses, as its verb parses it; None
    # when the problem refuses no block or the block has no path.
    path: str | None = None


@dataclass(frozen=True)
class Usage:
    input_tokens: int | None = None
    output_tokens: int | None = None
    input_chars: int = 0
    output_chars: int = 0
    cost: float | None = None  # in the backend's configured currency unit


@dataclass(frozen=True)
class ModelReply:
    raw: str  # normalised, redacted text as logged ("" for native replies)
    prose: str  # text outside blocks
    actions: tuple[Action, ...]
    problems: tuple[ParseProblem, ...]
    reply_to: str | None  # normalised echoed turn id, e.g. "t7"; None when missing
    has_sentinels: bool  # at least one sentinel line was seen
    waiting: bool = False  # the only sentinels were an optional REPLY and WAITING
    usage: Usage | None = None
    finish_reason: str | None = None
    # Native replies only: the assistant message with its call ids filled in;
    # the step machine hashes, logs and replays it (DESIGN.md 7.6, 12.1).
    message: Mapping[str, Any] | None = None


# 5.3 Requests and context

Priority: TypeAlias = int  # 0 = never dropped; larger = dropped earlier

ItemKind: TypeAlias = Literal[
    "system",
    "protocol",
    "instructions",
    "task",
    "status",
    "results",
    "file",
    "file_range",
    "repo_map",
    "git_status",
    "progress",
    "reminder",
    "warning",
    "omitted",
]


@dataclass(frozen=True)
class ContextItem:
    kind: ItemKind
    label: str  # path for files, section title otherwise
    text: str  # already escaped (@@ rule) and redacted by the builder
    priority: Priority
    shrinkable: bool = False  # repo_map shrinks in stages instead of being dropped
    # e.g. {"lines": "44", "eol": "LF", "lang": "python"}
    meta: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ImageAttachment:
    """An image the user attached to a message (ADR 0034); sent as it is, never redacted."""

    name: str  # a display name: the file name, or "clipboard-1.png"
    media_type: str  # image/png, image/jpeg, image/gif or image/webp
    data: bytes = field(repr=False)
    width: int | None = None
    height: int | None = None


@dataclass(frozen=True)
class HistoryEntry:
    turn_id: str
    request_text: str  # content of that turn's user message as the active codec rendered it
    reply: ModelReply | None
    results: tuple[ActionResult, ...]
    images: tuple[ImageAttachment, ...] = ()  # the images sent with that turn's request


@dataclass(frozen=True)
class Budget:
    # The window ulak may fill, in the backend's unit: max_message_chars, or
    # max_context_tokens less what the backend sends outside the measured
    # messages (the tools codec's definitions, DESIGN.md 15.2).
    limit: int
    unit: Literal["chars", "tokens"]
    reserve_for_reply: int  # tokens kept for the model's output (0 for chars)
    # effective budget, computed by the builder and nowhere else:
    #   chars:  limit
    #   tokens: floor((limit - reserve_for_reply) * 0.9)


@dataclass(frozen=True)
class TurnRequest:
    session_id: str
    turn_id: str
    mode: Mode
    bootstrap: bool
    items: tuple[ContextItem, ...]
    history: tuple[HistoryEntry, ...]  # empty unless the backend's spec.history is "replay"
    budget: Budget
    tools: tuple[ToolSpec, ...]  # from the registry, filtered by mode
    # images of the user's message, sent with this turn (API backends; ADR 0034)
    images: tuple[ImageAttachment, ...] = ()


# 5.6 Errors (defined before the tool helpers, which raise ToolArgError)


class UlakError(Exception):
    """Base error; the message is user-facing and redacted before printing.

    Errors never carry secrets in their messages.
    """


class ConfigError(UlakError):
    """Invalid configuration; the message names the key."""


class PolicyRefusal(UlakError):
    """Refused by the path or command policy; `.rule` names the rule."""

    def __init__(self, message: str, *, rule: str) -> None:
        super().__init__(message)
        self.rule = rule

    def __reduce__(self) -> tuple[Any, ...]:
        # The keyword-only rule is not in self.args, so the default reduce
        # cannot rebuild the error. Rebuild the real class (subclasses too)
        # and restore the instance state, which holds `rule`, `__notes__` and
        # any other attribute.
        return (functools.partial(type(self), rule=self.rule), self.args, self.__dict__)


class ToolArgError(UlakError):
    """Bad arguments in a block."""


class BackendError(UlakError):
    """Transport failure; the step machine stays in AWAITING_REPLY."""


class AuthError(BackendError):
    """Authentication with the backend failed."""


class ConversationLost(BackendError):
    """The server-side conversation cannot be continued; the machine starts a new chat."""


class ProxyAuthRequired(BackendError):
    """HTTP 407 with a Negotiate or NTLM challenge."""


class TlsVerificationFailed(BackendError):
    """The TLS certificate of the backend could not be verified."""


class ContextLengthExceeded(BackendError):
    """The backend refused the request as longer than its context window."""


class FakeExpectationError(BackendError):
    """The fake backend's .expect file did not match the rendered request."""


# 5.4 Tools (verbs)

_INTERNAL_FIELDS = ("call_id", "block_index")


def _lists_to_tuples(value: Any) -> Any:
    """Turn every list (and nested list) into a tuple; other values are kept."""
    if isinstance(value, (list, tuple)):
        return tuple(_lists_to_tuples(item) for item in value)
    return value


def _field_hints(action_type: type[Action]) -> dict[str, Any]:
    """Resolved field annotations, or {} when they cannot be resolved.

    Under `from __future__ import annotations` the annotations are strings.
    A plugin whose annotations name something that only exists for type
    checkers cannot be resolved; its values then get the name check only.
    """
    try:
        return typing.get_type_hints(action_type)
    except (NameError, AttributeError, TypeError, SyntaxError):
        return {}


def _matches(value: Any, expected: Any) -> bool:
    """True when a JSON-derived value fits the annotation `expected`.

    Lists have already become tuples. bool is not accepted for int or float.
    A typing construct this function does not know is accepted.
    """
    if expected is Any:
        return True
    if expected is None or expected is type(None):
        return value is None
    origin = typing.get_origin(expected)
    args = typing.get_args(expected)
    if origin is typing.Union or origin is types.UnionType:
        return any(_matches(value, arg) for arg in args)
    if origin is Literal:
        return any(type(value) is type(arg) and value == arg for arg in args)
    if origin is tuple:
        if not isinstance(value, tuple):
            return False
        if len(args) == 2 and args[1] is Ellipsis:
            return all(_matches(item, args[0]) for item in value)
        if args == ((),):
            return value == ()
        if not args:
            return True
        return len(value) == len(args) and all(map(_matches, value, args))
    if origin in (list, collections.abc.Sequence):
        # The JSON list arrives as a tuple (DESIGN 5.4 converts lists).
        if not isinstance(value, (list, tuple)):
            return False
        return not args or all(_matches(item, args[0]) for item in value)
    if origin in (dict, collections.abc.Mapping):
        if not isinstance(value, Mapping):
            return False
        if len(args) != 2:
            return True
        return all(_matches(k, args[0]) and _matches(v, args[1]) for k, v in value.items())
    if origin is not None:
        return not isinstance(origin, type) or isinstance(value, origin)
    if expected is float:
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected is int:
        return isinstance(value, int) and not isinstance(value, bool)
    if isinstance(expected, type):
        return isinstance(value, expected)
    return True


def default_from_json(
    args: Mapping[str, Any], *, action_type: type[Action] | None = None
) -> Action:
    """Native tool arguments to an Action: `action_type(**args)` with lists as tuples.

    ToolSpec binds `action_type` when a spec keeps this default, so codecs call
    `spec.from_json(args)`. Raises ToolArgError for unknown names, the
    internal fields `call_id` and `block_index` (the codec sets those two
    itself), a missing argument without a default, and a value that does not
    fit the field's annotation (for example a list for a `str` field or null
    where None is not allowed).
    """
    if action_type is None:
        raise TypeError("default_from_json needs action_type")
    if not isinstance(args, Mapping):
        raise ToolArgError(f"tool arguments must be an object, got {type(args).__name__}")
    fields = [f for f in dataclasses.fields(action_type) if f.name not in _INTERNAL_FIELDS]
    allowed = {f.name for f in fields}
    unknown = sorted(str(name) for name in args if name not in allowed)
    if unknown:
        raise ToolArgError(
            f"unknown argument(s) {', '.join(unknown)}; expected: {', '.join(sorted(allowed))}"
        )
    missing = [
        f.name
        for f in fields
        if f.name not in args
        and f.default is dataclasses.MISSING
        and f.default_factory is dataclasses.MISSING
    ]
    if missing:
        raise ToolArgError(f"missing argument(s) {', '.join(missing)}")
    values = {str(name): _lists_to_tuples(value) for name, value in args.items()}
    hints = _field_hints(action_type)
    for f in fields:
        if f.name in values and f.name in hints and not _matches(values[f.name], hints[f.name]):
            written = f.type if isinstance(f.type, str) else repr(f.type)
            raise ToolArgError(
                f"argument {f.name} must be {written}, got {type(args[f.name]).__name__}"
            )
    return action_type(**values)


def default_to_json(action: Action) -> Mapping[str, Any]:
    """Action to native tool arguments: `dataclasses.asdict` without internal fields."""
    values = dataclasses.asdict(action)
    for name in _INTERNAL_FIELDS:
        values.pop(name, None)
    return values


@dataclass(frozen=True)
class _BoundFromJson:
    """`default_from_json` bound to one action type; compares by value."""

    action_type: type[Action]

    def __call__(self, args: Mapping[str, Any]) -> Action:
        return default_from_json(args, action_type=self.action_type)


@dataclass(frozen=True)
class ToolSpec:
    verb: str  # "READ"
    kind: Literal["single_line", "body", "edit"]  # grammar shape
    action_type: type[Action]
    modes: frozenset[Mode]  # where it is allowed
    description: str  # one line for prompts
    example: str  # protocol example for prompts
    json_schema: Mapping[str, Any]  # for native tool calling
    # (argument_text, body, hunks) -> Action; raises ToolArgError.
    # The codec parses SEARCH/REPLACE sections for kind "edit" and passes the
    # hunks; single_line and body verbs receive ().
    parse_args: Callable[[str, str, tuple[Hunk, ...]], Action]
    handle: Callable[[Action, ToolContext], ActionResult]
    # native tool arguments -> Action
    from_json: Callable[[Mapping[str, Any]], Action] = default_from_json
    # Action -> arguments (history replay)
    to_json: Callable[[Action], Mapping[str, Any]] = default_to_json

    def __post_init__(self) -> None:
        # default_from_json cannot know the action type on its own; bind it here
        # so that `spec.from_json(args)` works for specs that keep the default.
        # A binding carried over by dataclasses.replace is rebound as well, in
        # case the replacement changed action_type.
        if self.from_json is default_from_json or isinstance(self.from_json, _BoundFromJson):
            object.__setattr__(self, "from_json", _BoundFromJson(self.action_type))


# 9.4 Ledger entry (DESIGN declares it as a plain, mutable dataclass)


@dataclass
class LedgerEntry:
    sha256: str
    turn_id: str
    partial: tuple[int, int] | None  # line range if only a range was sent

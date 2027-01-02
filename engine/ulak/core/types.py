"""Shared vocabulary of the core: actions, results, replies, tools, errors.

This module imports nothing from ulak.tools at run time, so every other
module can import it.
"""

from __future__ import annotations

import functools
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Literal, TypeAlias

if TYPE_CHECKING:
    from ulak.tools.context import ToolContext

# Actions

Mode: TypeAlias = Literal["ask", "plan", "edit", "auto"]


@dataclass(frozen=True)
class ActionBase:
    block_index: int = 0  # position in the reply, for result lines


@dataclass(frozen=True)
class ReadFile(ActionBase):
    path: str = ""
    line_range: tuple[int, int] | None = None  # 1-based inclusive
    part: str = ""  # a definition or heading; the handler finds its lines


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
class CheckProject(ActionBase):
    """Run the project's checks or tests."""


@dataclass(frozen=True)
class UndoChange(ActionBase):
    path: str = ""  # "" = every file of the last change


@dataclass(frozen=True)
class SaveNote(ActionBase):
    text: str = ""
    forget: bool = False  # drop the note that has these words
    unescaped: bool = False  # as in MemoryCommand


@dataclass(frozen=True)
class MemoryCommand(ActionBase):
    """`MEM <sub> ...`. It has no field named `path`, which would mean a project file."""

    sub: str = ""  # FIND, READ, ADD, CHANGE, DROP, NEW, REWRITE
    mem_path: str = ""  # as written
    section: str = ""  # ADD: what stands after `#`
    words: str = ""  # the rest of the line
    lines: tuple[str, ...] = ()  # the lines below it
    unescaped: bool = False  # the chat had turned `<` into `&lt;` in the whole reply


@dataclass(frozen=True)
class ReportProgress(ActionBase):
    """What was tried in this session."""


@dataclass(frozen=True)
class Finish(ActionBase):
    summary: str = ""


Action: TypeAlias = (
    ReadFile
    | FindInFiles
    | ListTree
    | RunCommand
    | EditFile
    | CreateFile
    | RewriteFile
    | DeleteFile
    | CheckProject
    | UndoChange
    | SaveNote
    | MemoryCommand
    | ReportProgress
    | Finish
)

WRITE_ACTIONS = (EditFile, CreateFile, RewriteFile, DeleteFile)
MEMORY_WRITE_SUBS = frozenset({"ADD", "CHANGE", "DROP", "NEW", "REWRITE"})


def is_memory_write(action: Action) -> bool:
    return isinstance(action, SaveNote) or (
        isinstance(action, MemoryCommand) and action.sub in MEMORY_WRITE_SUBS
    )

# Where placeholders are restored. Read-only so that no caller
# can change the table for everyone else.
BODY_FIELDS: Mapping[type[Action], tuple[str, ...]] = MappingProxyType(
    {EditFile: ("hunks",), CreateFile: ("content",), RewriteFile: ("content",)}
)

# Results and replies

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
    code: str = ""  # why a memory command was refused, as in `memory.messages`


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
class ModelReply:
    raw: str  # normalised text
    prose: str  # text outside blocks
    actions: tuple[Action, ...]
    problems: tuple[ParseProblem, ...]
    reply_to: str | None  # normalised echoed turn id, e.g. "t7"; None when missing
    has_sentinels: bool  # at least one sentinel line was seen
    waiting: bool = False  # the only sentinels were an optional REPLY and WAITING
    unfenced: bool = False  # talk around the commands, but no code fence


@dataclass(frozen=True)
class Submission:
    """A text on its way to the chat, in one part or several."""

    turn_id: str
    parts: tuple[str, ...]
    part_index: int  # how many parts were handed over
    fingerprint: str  # of the part handed over last

    # effective budget, computed by the builder and nowhere else:
    #   chars:  limit
    #   tokens: floor((limit - reserve_for_reply) * 0.9)


# Errors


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


# Commands


@dataclass(frozen=True)
class ToolSpec:
    verb: str  # "READ"
    # Grammar shape. "open_line" is one line too, but text below it, up to
    # `@@ END`, belongs to it.
    kind: Literal["single_line", "open_line", "body", "edit"]
    action_type: type[Action]
    modes: frozenset[Mode]  # where it is allowed
    usage: str  # how to write it, for the list of commands
    description: str  # what it does, for the list of commands
    # (argument_text, body, hunks) -> Action; raises ToolArgError.
    # The parser reads the SEARCH/REPLACE sections for kind "edit" and passes the
    # hunks; single_line and body verbs receive ().
    parse_args: Callable[[str, str, tuple[Hunk, ...]], Action]
    # None for the commands that write files: `Applier` takes those of a reply together.
    handle: Callable[[Action, ToolContext], ActionResult] | None = None
    # For "open_line" without `@@ END`: whether the text so far needs the next line too.
    goes_on: Callable[[str], bool] | None = None
    listed: bool = True  # False: accepted, and not named to the model


@dataclass
class LedgerEntry:
    sha256: str
    turn_id: str
    partial: tuple[int, int] | None  # line range if only a range was sent

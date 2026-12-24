"""Applying the write actions of one reply (DESIGN.md section 7.4, ADR 0007).

`Applier.plan` resolves every write action through the path policy, groups
the actions by resolved file in reply order and evaluates them against an
in-memory copy of each file. It reads files and may ask for confirmations
(DELETE, a large REWRITE), but never writes. `Applier.commit` then writes
each file whose blocks all succeeded, atomically and once, after taking the
undo snapshots of every file it will write; a file with any refused block
is not written at all, and its other blocks are reported `skipped`.

Matching runs on the normalised form of the file (docs/protocol.md 1.6
point 3: U+00A0 becomes a space, zero-width characters are removed), the
form the reply was parsed in. Lines a hunk does not replace are written
back from the original text with their original terminators
(`TextFileStore.write` and the line map), so a file that holds a
non-breaking space keeps it.

Every summary, detail and diff is redacted when it is made (DESIGN.md
section 11.5), with the file's path as the redaction origin.

A summary is the text that follows the status in a result line
(docs/protocol.md section 3, `<status>[, <detail>]`): the count or the
reason, for example `1 hunk`, `conflicting` or `not written: block 2 for
this file was refused` (DESIGN.md section 7.4). It is empty when the status
says everything (`already applied`, `needs confirmation`). The two status
qualifiers lead the summary: `(dry run)` and `by user`. `result_text` joins
status and summary into the text after the colon of the result line.
"""

from __future__ import annotations

import bisect
import difflib
import os
import re
import sys
import unicodedata
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Literal, TypeAlias

from ulak.core.context.ignore import IgnoreRules
from ulak.core.edit.matcher import (
    Match,
    MatchFailure,
    find,
    reindent,
    trim_blank_lines,
)
from ulak.core.policy import Policies
from ulak.core.textfile import Eol, TextFile, TextFileError, TextFileStore, split_lines
from ulak.core.types import (
    Action,
    ActionResult,
    CreateFile,
    DeleteFile,
    EditFile,
    FileChange,
    PolicyRefusal,
    RewriteFile,
    Status,
    UlakError,
)
from ulak.platform.paths import (
    case_insensitive_sibling,
    filesystem_is_case_insensitive,
    long_path,
)

if TYPE_CHECKING:
    from ulak.core.redact.redactor import Redactor
    from ulak.core.undo import UndoStore

Preview: TypeAlias = Literal["never", "always", "ask"]
_Op: TypeAlias = Literal["edit", "create", "rewrite", "delete"]

# How many close paths a refusal lists (DESIGN.md section 7.2).
CLOSE_PATHS = 3
# The default repository walk for close paths stops after this many files.
CLOSE_PATHS_MAX_FILES = 20000
# `[core] ignore_file` default, for the default walk (DESIGN.md section 14).
DEFAULT_IGNORE_FILE = ".ulakignore"

# docs/protocol.md 1.6 point 3, applied to file lines before matching.
_NORMALISE = {0x00A0: " ", 0x200B: None, 0x200C: None, 0x200D: None, 0xFEFF: None}

_OK: frozenset[str] = frozenset({"applied", "already_applied"})
_DIFF_NAME = re.compile(r"diff-(\d+)\.patch")
# Summaries that qualify the status instead of following it after a comma.
DRY_RUN = "(dry run)"
BY_USER = "by user"
_QUALIFIERS = (DRY_RUN, BY_USER)


def normalise_line(line: str) -> str:
    """A file line in the form the matcher compares (docs/protocol.md 1.6 point 3)."""
    return line.translate(_NORMALISE)


def unified_diff(before: Sequence[str], after: Sequence[str], path: str) -> str:
    """A unified diff of two line lists (without terminators), "" when they are equal.

    The headers are `--- a/<path>` and `+++ b/<path>`; every line of the
    result ends with "\\n".
    """
    lines = difflib.unified_diff(
        list(before), list(after), fromfile=f"a/{path}", tofile=f"b/{path}", lineterm=""
    )
    return "".join(line + "\n" for line in lines)


# A line that is only a `<br>` element, raw or entity-escaped, in any case
# (PLAN.md M1.T4): a chat can put one in place of a blank line.
_BR_LINE = re.compile(r"(?:<|&lt;)br\s*/?(?:>|&gt;)", re.IGNORECASE)
# The entities a chat can write in place of the characters, with the characters.
_ENTITIES = (("&lt;", "<"), ("&gt;", ">"), ("&amp;", "&"))


def _br_line(line: str) -> bool:
    return _BR_LINE.fullmatch(line.strip()) is not None


def added_markup(
    action: Action, before: Sequence[str], *, entities: bool
) -> tuple[bool, tuple[str, ...]]:
    """The chat markup a write adds to a file (PLAN.md M1.T4).

    Returns whether it adds a `<br>` line and the entities it adds, in the
    order `&lt;`, `&gt;`, `&amp;`. `before` are the lines of the file
    before the reply (empty for a new file). The lines a write adds are
    the REPLACE bodies of an EDIT and the content of a CREATE or REWRITE;
    a DELETE adds none. A line that is only `<br>` (`<br/>`, `<br />`, any
    case, raw or as `&lt;br&gt;`) counts when no line of `before` is one.
    With `entities` (the `escape_angle_brackets` option off), `&lt;`,
    `&gt;` and `&amp;` count when `before` does not contain them; a
    `<br>` line is not searched for them.
    """
    if isinstance(action, EditFile):
        added = [line for hunk in action.hunks for line in hunk.replace.split("\n")]
    elif isinstance(action, (CreateFile, RewriteFile)):
        added = action.content.split("\n")
    else:
        return False, ()
    br = any(_br_line(line) for line in added) and not any(_br_line(line) for line in before)
    if not entities:
        return br, ()
    text = [line for line in added if not _br_line(line)]
    new = tuple(
        entity
        for entity, _ in _ENTITIES
        if any(entity in line for line in text) and not any(entity in line for line in before)
    )
    return br, new


def markup_warning(action: Action, before: Sequence[str], *, entities: bool) -> str | None:
    """The warning for the chat markup a write adds (`added_markup`), or None.

    The text goes at the end of the action's summary, the result line the
    model reads, like the revert warning of decision 0028. Nothing is
    refused: the model can correct the line.
    """
    br, new = added_markup(action, before, entities=entities)
    warnings: list[str] = []
    if br:
        warnings.append(
            "warning: this adds a line that is only `<br>`, and the file had none before; "
            "if it stands for a blank line, please replace it with an empty line"
        )
    if new:
        chars = dict(_ENTITIES)
        names = and_list([f"`{entity}`" for entity in new])
        shown = and_list([f"`{chars[entity]}`" for entity in new])
        warnings.append(
            f"warning: this adds {names}, which the file did not contain before; "
            f"if the chat escaped {shown}, please write the characters themselves"
        )
    return "; ".join(warnings) if warnings else None


def and_list(items: Sequence[str]) -> str:
    """`a`, `a and b`, `a, b and c`."""
    if len(items) == 1:
        return items[0]
    return f"{', '.join(items[:-1])} and {items[-1]}"


def result_text(result: ActionResult) -> str:
    """The text after the colon of a result line (docs/protocol.md section 3).

    The status as the protocol writes it (`already_applied` becomes
    `already applied`), then the summary: after a space when the summary
    starts with a qualifier (`(dry run)`, `by user`), after a comma
    otherwise, nothing when the summary is empty. For example `applied, 1
    hunk`, `applied (dry run), 1 hunk`, `refused by user`, `skipped, not
    written: block 2 for this file was refused`.
    """
    status = result.status.replace("_", " ")
    summary = result.summary
    if not summary:
        return status
    if summary.startswith(_QUALIFIERS):
        return f"{status} {summary}"
    return f"{status}, {summary}"


@dataclass(frozen=True)
class FilePlan:
    """What `commit` will do to one file, and the result of each of its blocks.

    `original` is the file as read during `plan` (None when it did not
    exist, and for a path the policy refused). `new_lines` is None for a
    DELETE and for a file none of whose blocks got as far as changing it.
    `results` are in reply order; a block that will be written has status
    `applied` and carries a provisional FileChange (level and note of that
    block, `after_sha` None) that `commit` replaces with the real one.
    """

    path: str
    original: TextFile | None  # None for CREATE
    new_lines: tuple[str, ...] | None  # None for DELETE
    # Per new line: the original index whose terminator is kept, or None.
    line_map: tuple[int | None, ...]
    results: tuple[ActionResult, ...]


@dataclass
class _Block:
    action: Action
    number: int  # block number for messages
    origin: str  # redaction origin
    status: Status = "applied"
    summary: str = ""
    detail: str = ""
    level: int | None = None
    note: str = ""


@dataclass
class _File:
    rel: str
    abs: Path | None
    original: TextFile | None
    read_status: Status = "failed"  # of read_error
    read_error: str | None = None  # the reason, as the summary of every block
    read_detail: str = ""
    op: _Op | None = None
    lines: list[str] = field(default_factory=list)
    norm: list[str] = field(default_factory=list)
    line_map: list[int | None] = field(default_factory=list)
    blocks: list[_Block] = field(default_factory=list)


def _line_changes(before: Sequence[str], after: Sequence[str]) -> tuple[int, int]:
    """Lines removed from `before` and added in `after`, for the REWRITE question.

    Linear in the number of lines (M1.F review: a SequenceMatcher took
    minutes on a long file with many equal lines, before the question was
    asked): the common first and last lines are skipped, and the rest is
    compared as multisets, so a line that only moved counts as kept. For
    an edit that does not move lines this is the count a diff gives.
    """
    start = 0
    limit = min(len(before), len(after))
    while start < limit and before[start] == after[start]:
        start += 1
    end = 0
    while end < limit - start and before[-1 - end] == after[-1 - end]:
        end += 1
    old = Counter(before[start : len(before) - end])
    new = Counter(after[start : len(after) - end])
    return sum((old - new).values()), sum((new - old).values())


# The longest changed middle of a hunk that _keep_unchanged aligns with difflib.
_KEEP_DIFF_LIMIT = 400


class _Refusal(Exception):
    """A block cannot be applied; carries the result fields."""

    def __init__(self, status: Status, summary: str, detail: str) -> None:
        super().__init__(summary)
        self.status: Status = status
        self.summary = summary
        self.detail = detail


class Applier:
    """Plans and writes the write actions of one reply (DESIGN.md section 7.4).

    Additions to the constructor of DESIGN.md section 7.4, all keyword-only:

    - `redactor` (required): every summary, detail and diff is redacted
      with it when made (DESIGN.md section 11.5).
    - `ask`: asks the user a question with a free answer, used by
      `preview="ask"` for the answers y, n, a and q; None means `confirm`
      is asked instead (y or n only). Either returning None means nobody
      can be asked.
    - `notify`: shows the user a text (the diff of `preview="always"` and
      `"ask"`); None shows nothing.
    - `newline`: the line ending of created files (`[files] newline` as
      resolved for the repository).
    - `repo_files`: the repository file list for the close paths of a
      refusal; None lists the root with `IgnoreRules.walk` (built-in
      exclusions, `.gitignore`, `.ulakignore`), without protected and
      secret paths.
    - `case_insensitive`: whether the file system ignores case; None probes
      in `.ulak/` once (or takes the platform default when it is missing).

    The diffs are stored in the undo store's session as
    `turns/t<N>/diff-<k>.patch`, where N is the session's current turn.
    """

    def __init__(
        self,
        root: Path,
        policies: Policies,
        undo: UndoStore,
        files: TextFileStore,
        confirm: Callable[[str], bool | None],
        strict: bool,
        dry_run: bool,
        preview: Preview,
        confirm_delete: bool,
        confirm_rewrite_over: int,
        *,
        redactor: Redactor,
        ask: Callable[[str], str | None] | None = None,
        notify: Callable[[str], None] | None = None,
        newline: Eol = "\n",
        repo_files: Callable[[], Sequence[str]] | None = None,
        case_insensitive: bool | None = None,
    ) -> None:
        if preview not in ("never", "always", "ask"):
            raise ValueError(f"preview must be never, always or ask, not {preview!r}")
        if newline not in ("\n", "\r\n"):
            raise ValueError(f"newline must be '\\n' or '\\r\\n', not {newline!r}")
        self.root = Path(root)
        self.policies = policies
        self.undo = undo
        self.files = files
        self.confirm = confirm
        self.strict = strict
        self.dry_run = dry_run
        self.preview: Preview = preview
        self.confirm_delete = confirm_delete
        self.confirm_rewrite_over = confirm_rewrite_over
        self.redactor = redactor
        self.ask = ask
        self.notify = notify
        self.newline: Eol = newline
        self._repo_files = repo_files
        self._case_insensitive = case_insensitive
        self._file_list: list[str] | None = None
        # Reply position of every action of the last plan, by identity, so
        # that commit returns the results in reply order.
        self._positions: dict[int, int] = {}

    # Planning

    def plan(self, actions: Sequence[Action]) -> list[FilePlan]:
        """Evaluate the write actions against in-memory copies; write nothing.

        Raises TypeError for an action that is not a write action.
        """
        self._file_list = None
        self._positions = {id(action): index for index, action in enumerate(actions)}
        states: dict[str, _File] = {}
        for index, action in enumerate(actions):
            if not isinstance(action, (EditFile, CreateFile, RewriteFile, DeleteFile)):
                raise TypeError(f"not a write action: {type(action).__name__}")
            number = action.block_index or index + 1
            try:
                resolved = self.policies.path.resolve(action.path, for_write=True)
            except PolicyRefusal as refusal:
                shown = action.path.strip().replace("\\", "/")
                block = _Block(action, number, shown)
                _refuse(
                    block,
                    "refused",
                    refusal.rule,
                    self._with_close(str(refusal), shown),
                )
                states[f"\0refused {index}"] = _File(action.path, None, None, blocks=[block])
                continue
            key = self.file_key(resolved.abs)
            state = states.get(key)
            if state is None:
                state = self._load(resolved.rel, resolved.abs)
                states[key] = state
            block = _Block(action, number, state.rel)
            earlier = list(state.blocks)
            state.blocks.append(block)
            if earlier and (
                not isinstance(action, EditFile)
                or any(not isinstance(b.action, EditFile) for b in earlier)
            ):
                first = earlier[0]
                _refuse(
                    block,
                    "refused",
                    "conflicting",
                    f"block {first.number} of this reply already writes {state.rel}; only"
                    " several EDIT blocks may name the same file. Send one REWRITE, or"
                    " EDIT blocks only, for this file",
                )
                continue
            try:
                self._evaluate(state, block)
            except _Refusal as refusal:
                _refuse(block, refusal.status, refusal.summary, refusal.detail)
        self._ask_confirmations(list(states.values()))
        return [self._file_plan(state) for state in states.values()]

    def _load(self, rel: str, absolute: Path) -> _File:
        state = _File(rel, absolute, None)
        try:
            state.original = self.files.read(rel)
        except FileNotFoundError:
            pass
        except TextFileError as error:
            state.read_error = error.reason
            state.read_detail = str(error)
        except PolicyRefusal as refusal:
            state.read_status = "refused"
            state.read_error = refusal.rule
            state.read_detail = str(refusal)
        except OSError as error:
            if os.path.isdir(absolute):
                state.read_status = "refused"
                state.read_error = "not_a_file"
                state.read_detail = f"{rel} is a directory, not a file"
            else:
                state.read_error = "os_error"
                state.read_detail = f"cannot read {rel}: {error.strerror or error}"
        return state

    def _evaluate(self, state: _File, block: _Block) -> None:
        action = block.action
        if state.read_error is not None:
            raise _Refusal(state.read_status, state.read_error, state.read_detail)
        if isinstance(action, CreateFile):
            self._plan_create(state, block, action)
            return
        original = state.original
        if original is None:
            raise _Refusal(
                "refused",
                "missing",
                self._with_close(f"{state.rel} does not exist", state.rel),
            )
        if isinstance(action, DeleteFile):
            state.op = "delete"
            block.summary = "deleted"
            return
        if original.kind in ("binary", "unsupported"):
            raise _Refusal(
                "refused",
                original.kind,
                f"{state.rel} is {_kind_text(original.kind)}; ulak edits text files only",
            )
        if isinstance(action, RewriteFile):
            lines = list(split_lines(action.content)[0])
            _check_encoding(state.rel, lines, original.encoding)
            state.op = "rewrite"
            state.lines = lines
            state.norm = [normalise_line(line) for line in lines]
            state.line_map = [None] * len(lines)
            block.summary = f"rewritten, {_count(len(lines), 'line')}"
            return
        assert isinstance(action, EditFile)
        if state.op is None:
            state.op = "edit"
            state.lines = list(original.lines)
            state.norm = [normalise_line(line) for line in original.lines]
            state.line_map = list(range(len(original.lines)))
        saved = (list(state.lines), list(state.norm), list(state.line_map))
        try:
            self._plan_edit(state, block, action, original.encoding)
        except _Refusal:
            state.lines, state.norm, state.line_map = saved
            raise

    def _plan_create(self, state: _File, block: _Block, action: CreateFile) -> None:
        # The case check comes first so that the message names the file as it
        # is spelled on disk (a case-insensitive system also reads it).
        if state.abs is not None and self._ignores_case():
            # The directory the requested name lives in is listed and compared
            # with the name as requested (C1). The resolved path does not
            # serve: on Windows realpath returns the case stored on disk, and
            # when the requested name is a link, the resolved path is its
            # target, in another directory and under another name.
            parent, _, requested = state.rel.rpartition("/")
            folder = self.root.joinpath(*parent.split("/")) if parent else self.root
            sibling = case_insensitive_sibling(long_path(folder), requested)
            if sibling is not None:
                existing = f"{parent}/{sibling}" if parent else sibling
                raise _Refusal(
                    "refused",
                    "exists",
                    f"{existing} already exists and differs from {state.rel} only in case,"
                    " which is the same file on this file system; EDIT or REWRITE it instead",
                )
        if state.original is not None:
            raise _Refusal(
                "refused",
                "exists",
                f"{state.rel} already exists; use EDIT or REWRITE to change it",
            )
        if state.abs is not None and os.path.lexists(state.abs):
            raise _Refusal("refused", "exists", f"{state.rel} already exists and is not a file")
        lines = list(split_lines(action.content)[0])
        _check_encoding(state.rel, lines, "utf-8")
        state.op = "create"
        state.lines = lines
        state.norm = [normalise_line(line) for line in lines]
        state.line_map = [None] * len(lines)
        block.summary = f"new file, {_count(len(lines), 'line')}"

    def _plan_edit(self, state: _File, block: _Block, action: EditFile, encoding: str) -> None:
        # Regions replaced by earlier hunks of this block, in current line
        # numbers; an empty region marks where lines were removed.
        regions: list[tuple[int, int]] = []
        notes: list[str] = []
        details: list[str] = []
        level = 0
        already = 0
        for number, hunk in enumerate(action.hunks, start=1):
            search = _hunk_lines(hunk.search)
            replace_lines = _hunk_lines(hunk.replace)
            norm_search = [normalise_line(line) for line in search]
            if not any(line.strip() for line in norm_search):
                raise _Refusal(
                    "refused",
                    "malformed",
                    f"hunk {number}: the SEARCH has no non-blank line; copy at least one "
                    "non-blank line of the file into it",
                )
            norm_replace = [normalise_line(line) for line in replace_lines]
            found = find(state.norm, norm_search, norm_replace)
            if isinstance(found, MatchFailure):
                if found.reason == "already_applied":
                    already += 1
                    details.append(f"hunk {number}: {found.detail}")
                    continue
                raise _Refusal("refused", found.reason, _failure_detail(number, found))
            if any(_overlaps(found, region) for region in regions):
                raise _Refusal(
                    "refused",
                    "overlapping",
                    f"hunk {number}: the search text matches {_line_range(found)}, which"
                    " overlaps text an earlier hunk of this block replaced; put both"
                    " changes in one hunk",
                )
            if found.blank_pass:
                replace_lines = trim_blank_lines(norm_search, replace_lines)[1]
            try:
                new_part = reindent(replace_lines, found)
            except ValueError:
                raise _Refusal(
                    "refused",
                    "indentation_inconsistent",
                    f"hunk {number}: the REPLACE lines do not all start with the"
                    " indentation the file lacks; copy the indentation exactly",
                ) from None
            _check_encoding(state.rel, new_part, encoding)
            region = slice(found.start, found.end)
            new_lines, new_map = _keep_unchanged(
                new_part, state.lines[region], state.norm[region], state.line_map[region]
            )
            state.lines[region] = new_lines
            state.norm[region] = [normalise_line(line) for line in new_part]
            state.line_map[region] = new_map
            shift = len(new_part) - (found.end - found.start)
            regions = [
                (start + shift, end + shift) if start >= found.end else (start, end)
                for start, end in regions
            ]
            regions.append((found.start, found.start + len(new_part)))
            hunk_notes = _match_notes(found, search)
            notes.extend(n for n in hunk_notes if n not in notes)
            level = max(level, found.level)
            details.append(
                f"hunk {number}: level {found.level}" + "".join(f", {note}" for note in hunk_notes)
            )
        block.detail = "\n".join(details)
        total = len(action.hunks)
        if already == total:
            block.status = "already_applied"
            block.summary = ""
            return
        block.level = level
        block.note = "; ".join(notes)
        block.summary = _count(total, "hunk")
        if already:
            block.summary += f" ({already} already applied)"

    def _ask_confirmations(self, states: Sequence[_File]) -> None:
        """Ask for DELETE and large REWRITE confirmations of files that will be written."""
        if self.dry_run:
            return
        refused_anywhere = any(b.status not in _OK for state in states for b in state.blocks)
        for state in states:
            if self.strict and refused_anywhere:
                return
            if any(b.status not in _OK for b in state.blocks):
                continue
            prompt: str | None = None
            if state.op == "delete" and self.confirm_delete:
                prompt = f"DELETE {state.rel}: delete this file?"
            elif state.op == "rewrite" and state.original is not None:
                count = len(state.original.lines)
                if count > self.confirm_rewrite_over:
                    removed, added = _line_changes(state.original.lines, state.lines)
                    prompt = (
                        f"REWRITE {state.rel}: replace all {count} lines of this file with "
                        f"{_count(len(state.lines), 'new line')} ({_count(removed, 'line')} removed, "
                        f"{added} added; `--preview` shows each diff before writing)?"
                    )
            if prompt is None:
                continue
            answer = self.confirm(prompt)
            if answer is True:
                continue
            refused_anywhere = True
            reason = (
                "nobody could be asked (non-interactive)"
                if answer is None
                else "the user answered no"
            )
            for b in state.blocks:
                if b.status == "applied" and not isinstance(b.action, EditFile):
                    _refuse(
                        b,
                        "needs_confirmation",
                        "",
                        f"{prompt.split(':', 1)[0]} needs confirmation and {reason};"
                        f" nothing was written to {state.rel}",
                    )

    def _file_plan(self, state: _File) -> FilePlan:
        new_lines: tuple[str, ...] | None = None
        if state.op in ("edit", "create", "rewrite"):
            new_lines = tuple(state.lines)
        before = state.original.sha256 if state.original is not None else None
        results = []
        for b in state.blocks:
            changes: tuple[FileChange, ...] = ()
            if b.status == "applied":
                changes = (FileChange(state.rel, before, None, b.level, b.note),)
            results.append(self._result(b, changes=changes))
        return FilePlan(
            path=state.rel,
            original=state.original,
            new_lines=new_lines,
            line_map=tuple(state.line_map) if new_lines is not None else (),
            results=tuple(results),
        )

    # Committing

    def commit(self, plans: Sequence[FilePlan]) -> list[ActionResult]:
        """Write every file whose blocks all succeeded; return results in reply order."""
        final: dict[int, ActionResult] = {}
        order: list[ActionResult] = [r for plan in plans for r in plan.results]

        def put(result: ActionResult) -> None:
            final[id(result.action)] = result

        refused_numbers = [self._number(r) for r in order if r.status not in _OK]
        if self.strict and refused_numbers:
            for result in order:
                if result.status in _OK:
                    put(self._skip(result, f"strict mode is on and {_blocks(refused_numbers)}"))
                else:
                    put(result)
            return self._ordered(order, final)

        writable: list[FilePlan] = []
        for plan in plans:
            numbers = [self._number(r) for r in plan.results if r.status not in _OK]
            if numbers:
                for result in plan.results:
                    if result.status in _OK:
                        put(
                            self._skip(
                                result,
                                _blocks(numbers, " for this file"),
                                resend=plan.path,
                            )
                        )
                    else:
                        put(result)
            elif any(r.status == "applied" for r in plan.results):
                writable.append(plan)
            else:
                for result in plan.results:
                    put(result)

        if self.dry_run:
            for plan in writable:
                self._dry_run(plan, put)
            return self._ordered(order, final)

        accepted = self._previewed(writable, put)
        if self.strict and len(accepted) < len(writable):
            kept = {id(plan) for plan in accepted}
            declined = [
                self._number(r) for plan in writable if id(plan) not in kept for r in plan.results
            ]
            for plan in accepted:
                for result in plan.results:
                    put(self._skip(result, f"strict mode is on and {_blocks(declined)}"))
            return self._ordered(order, final)

        # Snapshots of every file first (ADR 0007), then the writes.
        ready: list[FilePlan] = []
        refused_now: list[int] = []
        for plan in accepted:
            expected = plan.original.sha256 if plan.original is not None else None
            try:
                snapshot = self.undo.snapshot(plan.path)
            except (UlakError, OSError) as error:  # reported per file; other files go on
                self._fail_all(plan, error, put)
                refused_now.extend(self._number(r) for r in plan.results)
                continue
            if snapshot != expected:
                self._changed(plan, put)
                refused_now.extend(self._number(r) for r in plan.results)
                continue
            ready.append(plan)
        if self.strict and refused_now:
            # All-or-nothing (ADR 0007): no file has been written yet.
            for plan in ready:
                for result in plan.results:
                    put(self._skip(result, f"strict mode is on and {_blocks(refused_now)}"))
            return self._ordered(order, final)
        turn = f"t{self.undo.session.state.turn}"
        for plan in ready:
            self._write(plan, turn, put)
        return self._ordered(order, final)

    def _previewed(
        self, plans: Sequence[FilePlan], put: Callable[[ActionResult], None]
    ) -> list[FilePlan]:
        """The plans the user lets through (`preview`); the rest get their results."""
        if self.preview == "never":
            return list(plans)
        accepted: list[FilePlan] = []
        mode: Literal["ask", "all", "quit"] = "ask" if self.preview == "ask" else "all"
        for plan in plans:
            diff = self._diff(plan)
            if self.notify is not None and mode != "quit":
                self.notify(diff or f"{plan.path}: no textual change\n")
            if mode == "all":
                accepted.append(plan)
                continue
            if mode == "quit":
                answer: str | None = "n"
            else:
                answer = self._ask_preview(plan.path)
            if answer in ("y", "a"):
                accepted.append(plan)
                if answer == "a":
                    mode = "all"
                continue
            if answer == "q":
                mode = "quit"
            for result in plan.results:
                if answer is None:
                    put(
                        replace(
                            result,
                            status="needs_confirmation",
                            summary="",
                            detail=self._redact(
                                f"the preview needs an answer and nobody could be asked;"
                                f" nothing was written to {plan.path}",
                                plan.path,
                            ),
                            changes=(),
                        )
                    )
                else:
                    put(
                        replace(
                            result,
                            status="refused",
                            summary=BY_USER,
                            detail=self._redact(
                                f"the user declined the change to {plan.path} after the"
                                " preview; nothing was written",
                                plan.path,
                            ),
                            changes=(),
                        )
                    )
        return accepted

    def _ask_preview(self, path: str) -> str | None:
        if self.ask is not None:
            raw = self.ask(f"apply the changes to {path} shown above? [y/n/a/q]")
            if raw is None:
                return None
            answer = raw.strip().lower()[:1]
            return answer if answer in ("y", "n", "a", "q") else "n"
        confirmed = self.confirm(f"apply the changes to {path} shown above?")
        if confirmed is None:
            return None
        return "y" if confirmed else "n"

    def _dry_run(self, plan: FilePlan, put: Callable[[ActionResult], None]) -> None:
        diff = self._diff(plan)
        shown = plan.new_lines is not None  # a DELETE is skipped, not shown
        ref = self._store_diff(diff) if diff and shown else None
        for result in plan.results:
            if result.status != "applied":
                put(result)
                continue
            if isinstance(result.action, DeleteFile):
                put(
                    replace(
                        result,
                        status="skipped",
                        summary=self._redact(f"{DRY_RUN}, DELETE {plan.path}", plan.path),
                        detail="",
                        changes=(),
                    )
                )
                continue
            summary = f"{DRY_RUN}, {result.summary}" if result.summary else DRY_RUN
            detail = diff + ("\n" + result.detail if result.detail else "")
            put(
                replace(
                    result,
                    summary=self._redact(summary, plan.path),
                    detail=detail.rstrip("\n"),
                    detail_ref=ref,
                    changes=(),
                )
            )

    def _write(self, plan: FilePlan, turn: str, put: Callable[[ActionResult], None]) -> None:
        expected = plan.original.sha256 if plan.original is not None else None
        try:
            if self.files.sha256_of(plan.path) != expected:
                self._changed(plan, put)
                return
            after: str | None
            if plan.new_lines is None:
                self.files.delete(plan.path)
                after = None
            elif plan.original is None:
                # One "\n" per line keeps a trailing blank line; write_new
                # gives every line the configured ending.
                text = "".join(line + "\n" for line in plan.new_lines)
                written = self.files.write_new(plan.path, text, self.newline)
                after = written.sha256
            else:
                written = self.files.write(plan.path, plan.new_lines, plan.original, plan.line_map)
                after = written.sha256
        except (UlakError, OSError) as error:  # reported per file; other files go on
            self._fail_all(plan, error, put)
            return
        applied = [r for r in plan.results if r.status == "applied"]
        levels = [c.level for r in applied for c in r.changes if c.level is not None]
        notes: list[str] = []
        for r in applied:
            for c in r.changes:
                for note in c.note.split("; ") if c.note else ():
                    if note not in notes:
                        notes.append(note)
        change = FileChange(
            path=plan.path,
            before_sha=expected,
            after_sha=after,
            level=max(levels) if levels else None,
            note="; ".join(notes),
        )
        # The file is written: the change is recorded even when its diff
        # cannot be stored, so that undo can always reverse it.
        diff = self._diff(plan)
        ref = self._store_diff(diff) if diff else None
        self.undo.record(turn, change, diff_ref=ref)
        for result in plan.results:
            if result.status == "applied":
                put(replace(result, changes=(change,), detail_ref=ref))
            else:
                put(result)

    def _changed(self, plan: FilePlan, put: Callable[[ActionResult], None]) -> None:
        for result in plan.results:
            put(
                replace(
                    result,
                    status="refused",
                    summary="changed_during_apply",
                    detail=self._redact(
                        f"{plan.path} changed on disk while the reply was being applied;"
                        " nothing was written to it. READ it again and resend every block"
                        " for this file",
                        plan.path,
                    ),
                    changes=(),
                )
            )

    def _fail_all(
        self, plan: FilePlan, error: UlakError | OSError, put: Callable[[ActionResult], None]
    ) -> None:
        status: Status = "failed"
        message = str(error)
        if isinstance(error, PolicyRefusal):
            status, summary = "refused", error.rule
        elif isinstance(error, OSError):
            summary = "os_error"
            message = f"cannot write {plan.path}: {error.strerror or error}"
        else:
            # TextFileError and FileOpError carry a reason; other errors do not.
            summary = str(getattr(error, "reason", "error"))
        for result in plan.results:
            put(
                replace(
                    result,
                    status=status,
                    summary=summary,
                    detail=self._redact(f"{message}; nothing was written to it", plan.path),
                    changes=(),
                )
            )

    # Helpers

    def _skip(self, result: ActionResult, why: str, *, resend: str | None = None) -> ActionResult:
        detail = "nothing was written"
        if resend is not None:
            detail = f"nothing was written to {resend}; resend every block for this file"
        return replace(
            result,
            status="skipped",
            summary=f"not written: {why}",
            detail=self._redact(detail, resend or ""),
            changes=(),
        )

    def _ordered(
        self, order: Sequence[ActionResult], final: dict[int, ActionResult]
    ) -> list[ActionResult]:
        results = [final.get(id(r.action), r) for r in order]
        positions = self._positions
        return sorted(
            results,
            key=lambda r: positions.get(id(r.action), len(positions) + r.action.block_index),
        )

    def _number(self, result: ActionResult) -> int:
        block = result.action.block_index
        if block:
            return block
        return self._positions.get(id(result.action), 0) + 1

    def _result(self, block: _Block, *, changes: tuple[FileChange, ...]) -> ActionResult:
        return ActionResult(
            action=block.action,
            status=block.status,
            summary=self._redact(block.summary, block.origin),
            detail=self._redact(block.detail, block.origin),
            changes=changes,
        )

    def _redact(self, text: str, origin: str) -> str:
        return self.redactor.redact(text, origin).text

    def _diff(self, plan: FilePlan) -> str:
        """The redacted unified diff of a plan ("" when nothing changes)."""
        original = plan.original
        before: Sequence[str] = original.lines if original is not None else ()
        if plan.new_lines is None:
            if original is not None and original.kind in ("binary", "unsupported"):
                return f"Binary file {plan.path} deleted\n"
            text = unified_diff(before, (), plan.path)
        else:
            text = unified_diff(before, plan.new_lines, plan.path)
        return self._redact(text, plan.path)

    def _store_diff(self, diff: str) -> str | None:
        """Write the diff to the session as turns/t<N>/diff-<k>.patch; return its path.

        Returns None when the diff cannot be stored (the session directory
        is locked or full): a stored diff is a convenience for `ulak show`,
        and must not stop a file from being written or recorded.
        """
        session = self.undo.session
        turn = f"t{session.state.turn}"
        try:
            directory = session.turn_dir(turn)
            taken = [
                int(m.group(1))
                for m in (_DIFF_NAME.fullmatch(name) for name in os.listdir(directory))
                if m is not None
            ]
            name = f"diff-{max(taken, default=0) + 1}.patch"
            return session.write_text_artifact(turn, name, diff)
        except (UlakError, OSError):
            return None

    def _with_close(self, message: str, wanted: str) -> str:
        close = difflib.get_close_matches(wanted, self._repository_files(), n=CLOSE_PATHS)
        if not close:
            return f"{message}; no similar path exists"
        return f"{message}; closest existing paths: {', '.join(close)}"

    def _repository_files(self) -> list[str]:
        if self._file_list is None:
            if self._repo_files is not None:
                self._file_list = list(self._repo_files())
            else:
                self._file_list = self._walk()
        return self._file_list

    def _walk(self) -> list[str]:
        """The files `IgnoreRules.walk` lists, without protected and secret paths.

        The walk applies the built-in exclusions, `.gitignore` and the
        default ignore file, and never follows a symlink or junction to a
        directory (DESIGN.md section 9.2). A root that cannot be listed
        gives no paths.
        """
        policy = self.policies.path
        protected = {p.casefold() for p in policy.protected if "/" not in p}
        try:
            rules = IgnoreRules.load(
                self.root,
                extra_excludes=(),
                ignore_file=DEFAULT_IGNORE_FILE,
                secret_patterns=policy.secret_patterns,
            )
            walked, _truncated = rules.walk(self.root, CLOSE_PATHS_MAX_FILES)
        except (UlakError, OSError):
            return []
        return [
            rel
            for rel in walked
            if not any(part.casefold() in protected for part in rel.split("/"))
            and not policy.is_secret(rel)
        ]

    def _ignores_case(self) -> bool:
        if self._case_insensitive is None:
            probe = self.root / ".ulak"
            if probe.is_dir():
                self._case_insensitive = filesystem_is_case_insensitive(probe)
            else:
                self._case_insensitive = sys.platform in ("win32", "darwin")
        return self._case_insensitive

    def file_key(self, absolute: Path) -> str:
        """The grouping key of a resolved path: equal keys name the same file.

        `plan` groups the actions of a reply by it; the step machine uses it
        to find the write blocks of a file whose other block the parser
        refused (docs/protocol.md 1.7).

        An existing file is keyed by its identity (device and inode, which
        Windows fills for NTFS too), so two names are one file exactly when
        the file system says so: NTFS folds case but neither normalises
        Unicode nor folds `ß` to `ss`, APFS does both. A path that does not
        exist yet (or whose file system gives no inode) is keyed by its
        name, upper-cased on Windows (close to the NTFS upcase table, no
        normalisation) and NFC-normalised and case-folded on other
        case-insensitive systems.
        """
        try:
            st = os.stat(long_path(absolute))
        except (OSError, ValueError):
            st = None
        if st is not None and st.st_ino:
            return f"\0id {st.st_dev} {st.st_ino}"
        text = str(absolute)
        if not self._ignores_case():
            return text
        if sys.platform == "win32":
            return text.upper()
        return unicodedata.normalize("NFC", text).casefold()


# Module helpers


def _refuse(block: _Block, status: Status, summary: str, detail: str) -> None:
    block.status = status
    block.summary = summary
    block.detail = detail
    block.level = None
    block.note = ""


def _keep_unchanged(
    new_part: Sequence[str],
    old_lines: Sequence[str],
    old_norm: Sequence[str],
    old_map: Sequence[int | None],
) -> tuple[list[str], list[int | None]]:
    """The replacement lines, with the lines the REPLACE keeps taken from the file.

    A REPLACE line equal to the normalised form of a line of the matched
    region (aligned with difflib) is a kept context line: it is written
    from the file's own text with its own terminator, so a non-breaking
    space or zero-width character on it stays (docs/protocol.md 1.6 point
    3). The other lines are new and get the file's dominant ending.

    The work is bounded (M1.F review: difflib took minutes on a long hunk
    of changed lines separated by blank lines). The common first and last
    lines are paired directly; the lines between them are aligned with
    difflib only when both sides have at most `_KEEP_DIFF_LIMIT` lines,
    and otherwise with a greedy in-order pairing of equal lines, which
    may keep fewer lines than a diff would but never pairs unequal ones.
    """
    lines = list(new_part)
    line_map: list[int | None] = [None] * len(new_part)
    old_count = len(old_norm)
    new_count = len(lines)
    limit = min(old_count, new_count)
    start = 0
    while start < limit and old_norm[start] == lines[start]:
        start += 1
    end = 0
    while end < limit - start and old_norm[old_count - 1 - end] == lines[new_count - 1 - end]:
        end += 1
    pairs = [(index, index) for index in range(start)]
    pairs.extend((old_count - 1 - index, new_count - 1 - index) for index in range(end))
    old_middle = list(old_norm[start : old_count - end])
    new_middle = lines[start : new_count - end]
    if max(len(old_middle), len(new_middle)) <= _KEEP_DIFF_LIMIT:
        matcher = difflib.SequenceMatcher(None, old_middle, new_middle, autojunk=False)
        for old_start, new_start, size in matcher.get_matching_blocks():
            pairs.extend(
                (start + old_start + offset, start + new_start + offset) for offset in range(size)
            )
    else:
        positions: dict[str, list[int]] = {}
        for index, line in enumerate(old_middle):
            positions.setdefault(line, []).append(index)
        after = -1
        for new_index, line in enumerate(new_middle):
            found = positions.get(line)
            if not found:
                continue
            at = bisect.bisect_right(found, after)
            if at < len(found):
                after = found[at]
                pairs.append((start + after, start + new_index))
    for old_index, new_index in pairs:
        lines[new_index] = old_lines[old_index]
        line_map[new_index] = old_map[old_index]
    return lines, line_map


def _hunk_lines(text: str) -> list[str]:
    """The lines of a SEARCH or REPLACE ("" is no lines; a trailing "\\n" is a blank line)."""
    if not text:
        return []
    return text.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def _check_encoding(rel: str, lines: Sequence[str], encoding: str) -> None:
    codec = "utf-8" if encoding in ("utf-8-sig", "") else encoding
    for number, line in enumerate(lines, start=1):
        try:
            line.encode(codec)
        except UnicodeEncodeError as error:
            char = error.object[error.start]
            raise _Refusal(
                "refused",
                "encoding_error",
                f"new line {number} for {rel} has the character U+{ord(char):04X}, which the"
                f" file's encoding {encoding} cannot represent",
            ) from None


def _failure_detail(number: int, failure: MatchFailure) -> str:
    lines = [f"hunk {number}: {failure.detail}"]
    if failure.first_diff:
        lines.append(f"  {failure.first_diff}")
    if failure.closest_lines and failure.closest_start is not None:
        end = failure.closest_start + len(failure.closest_lines) - 1
        lines.append(f"lines {failure.closest_start} to {end} of the file:")
        lines.extend(failure.closest_lines)
    return "\n".join(lines)


def _overlaps(match: Match, region: tuple[int, int]) -> bool:
    start, end = region
    if start == end:  # lines were removed here
        return match.start < start < match.end
    return match.start < end and start < match.end


def _line_range(match: Match) -> str:
    if match.end - match.start <= 1:
        return f"line {match.start + 1}"
    return f"lines {match.start + 1} to {match.end}"


def _match_notes(match: Match, search: Sequence[str]) -> list[str]:
    notes: list[str] = []
    if match.reindent:
        notes.append(f"re-indented {_by(match.reindent)}")
    if match.dedent:
        lead = ""
        for line in search:
            if line.strip():
                lead = line[: len(line) - len(line.lstrip())]
                break
        unit = "\t" if lead.startswith("\t") else " "
        notes.append(f"dedented {_by(unit * match.dedent)}")
    if match.blank_pass:
        notes.append("blank lines at the ends of the SEARCH ignored")
    return notes


def _by(prefix: str) -> str:
    """'by 4 spaces' or 'by 1 tab'."""
    unit = "tab" if prefix.startswith("\t") else "space"
    return f"by {_count(len(prefix), unit)}"


def _count(n: int, unit: str) -> str:
    return f"{n} {unit}" if n == 1 else f"{n} {unit}s"


def _blocks(numbers: Sequence[int], where: str = "") -> str:
    """'block 2<where> was refused' or 'blocks 2 and 3<where> were refused'."""
    unique = sorted(set(numbers))
    if len(unique) == 1:
        return f"block {unique[0]}{where} was refused"
    listed = ", ".join(str(n) for n in unique[:-1]) + f" and {unique[-1]}"
    return f"blocks {listed}{where} were refused"


def _kind_text(kind: str) -> str:
    return "a binary file" if kind == "binary" else "in an encoding ulak cannot edit"

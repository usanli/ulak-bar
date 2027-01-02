"""Carrying out a reply, and the project's checks after it.

Placeholders are restored in edit bodies only, the mode policy and the
handlers decide each action, the writes of a reply go to one Applier,
confirmations are asked or answered, and the checks run after a write.
"""

from __future__ import annotations

import copy
import dataclasses
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ulak.core.baseline import Revert, baseline_entry, reverts_of_write
from ulak.core.edit.applier import BY_USER, Applier, added_markup, and_list, markup_warning
from ulak.core.edit.matcher import escape_at_line
from ulak.core.gitinfo import GitInfo
from ulak.core.memory.messages import Refusal
from ulak.core.policy import ALWAYS_ASKS
from ulak.core.project import test_commands
from ulak.core.redact.redactor import PLACEHOLDER_RE
from ulak.core.step_core import PROBLEM_VERB, MachineCore, _one_line, _refused_text
from ulak.core.step_types import REFUSALS_TO_STOP, REFUSALS_TO_WARN, Applied, TickOutcome
from ulak.core.text import argument
from ulak.core.types import (
    BODY_FIELDS,
    WRITE_ACTIONS,
    Action,
    ActionResult,
    CheckProject,
    CreateFile,
    EditFile,
    Hunk,
    MemoryCommand,
    ModelReply,
    ParseProblem,
    PolicyRefusal,
    ReadFile,
    RewriteFile,
    RunCommand,
    SaveNote,
    UlakError,
    is_memory_write,
)
from ulak.core.undo import UndoStore
from ulak.tools.context import ToolContext
from ulak.tools.edit import newline_for

if TYPE_CHECKING:
    from ulak.core.textfile import Eol


# The revert warning: at most this many places, lines per
# place and characters per line of the earlier text go into the detail.
MAX_REVERTS_SHOWN = 3
MAX_REVERT_LINES = 8
MAX_REVERT_LINE_CHARS = 200

# The lines of a test run that CHECK sends, each with those around it.
ERROR_FILTER = (
    r"(?i)error|fail|exception|traceback|assert|panic|fatal|expected|received|not ok|undefined"
    r"|warning: unused|^E  |^\s+at \S+ ?\(|^\s*File \"|[✕✗✘●×]|\.\w{1,5}:\d+"
)

_INTERNAL_FIELDS = ("block_index",)
_PLACEHOLDER_MARK = "__REDACTED_"


@dataclass
class _Entry:
    """One action of a reply while it is applied."""

    original: Action  # as parsed, placeholders not restored; goes into the results
    restored: Action  # what the handler or the Applier gets
    result: ActionResult | None = None
    unknown: int = 0  # placeholders in edit bodies the session map does not know


def _strings(value: Any) -> Iterator[str]:
    """Every string inside a field value (tuples, lists and dataclasses searched)."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, (tuple, list)):
        for item in value:
            yield from _strings(item)
    elif dataclasses.is_dataclass(value) and not isinstance(value, type):
        for f in dataclasses.fields(value):
            yield from _strings(getattr(value, f.name))


def _reverting_entry(group: Sequence[_Entry], revert: Revert) -> int:
    """The index in `group` of the action that most likely made the revert `revert`.

    The actions of `group` wrote one file in one write, so the write
    alone cannot tell them apart. An EDIT block scores one point for each
    line of the earlier text in its SEARCH and each HEAD line in its
    REPLACE (whitespace around lines ignored); the highest score wins, the
    later action on a tie, and the last action when no block scores (a
    whole-file write, or a match the blocks do not show).
    """
    earlier = {line.strip() for line in revert.earlier if line.strip()}
    restored = {line.strip() for line in revert.head if line.strip()}
    best, best_score = len(group) - 1, 0
    for index, entry in enumerate(group):
        action = entry.restored
        if not isinstance(action, EditFile):
            continue
        score = 0
        for hunk in action.hunks:
            score += sum(1 for line in hunk.search.split("\n") if line.strip() in earlier)
            score += sum(1 for line in hunk.replace.split("\n") if line.strip() in restored)
        if score and score >= best_score:
            best, best_score = index, score
    return best


def _line_list(lines: Sequence[int]) -> str:
    """`line 4`, `lines 4 and 12`, `lines 4, 12 and 30`."""
    if len(lines) == 1:
        return f"line {lines[0]}"
    numbers = [str(n) for n in lines]
    return f"lines {', '.join(numbers[:-1])} and {numbers[-1]}"


def _has_write(reply: ModelReply) -> bool:
    """A write action, applied or refused, counts for the iteration.

    A block the parser refused has no action; a problem with a path is such
    a block (the parser sets `path` only for a refused block whose verb has
    a path, which for the built-in verbs are EDIT, CREATE and REWRITE).
    """
    if any(isinstance(action, WRITE_ACTIONS) for action in reply.actions):
        return True
    return any(problem.path is not None for problem in reply.problems)


def _checked_last(results: Sequence[ActionResult]) -> bool:
    """Whether a CHECK of the reply already ran after its changes."""
    for result in reversed(results):
        if isinstance(result.action, WRITE_ACTIONS):
            return False
        if isinstance(result.action, CheckProject):
            return result.exit_code is not None
    return False


def _check_passed(result: ActionResult) -> bool:
    return result.status == "ok" and result.exit_code == 0


class ApplyMixin(MachineCore):
    """Consuming and applying a reply and running the checks; a part of StepMachine."""

    # Steps 2 (consume) to 5

    def _consume(self, reply: ModelReply, turn_id: str, digest: str) -> TickOutcome:
        state = self.state
        logged = self._redact(reply.raw)
        ref = self.session.write_text_artifact(turn_id, "reply.txt", logged)
        problems = [self._redact(_one_line(problem.message)) for problem in reply.problems]
        self.session.append_event(
            "reply_received",
            turn=turn_id,
            sha256=digest,
            reply=ref,
            reply_to=reply.reply_to,
            actions=len(reply.actions),
            problems=problems,
        )
        for problem in problems:
            self.io.notify(f"{turn_id}: {problem}")
        self.memory.begin_reply(turn_id, reply.actions, reply.problems, unfenced=reply.unfenced)
        try:
            results, checks = self._apply(reply.actions, turn_id, reply.problems)
        finally:
            remembered = self.memory.end_reply()
        self.applied = Applied(turn_id, tuple(results), tuple(checks), remembered)
        state.memory_undone.clear()
        state.consumed_reply_hashes.append(digest)
        state.submission = None
        state.pending_results = [*results, *checks]
        state.turns_total += 1
        if _has_write(reply):
            state.iteration += 1
        if checks:
            state.last_check_passed = all(_check_passed(result) for result in checks)
        state.refused_blocks = self._refused_blocks(reply.problems, results)
        for block in state.refused_blocks:
            if REFUSALS_TO_WARN <= block.times < REFUSALS_TO_STOP:
                self.io.notify(
                    f"{turn_id}: {_refused_text(block)} was refused {block.times} times in a "
                    f"row; the model is told (ulak stops at {REFUSALS_TO_STOP})"
                )
        state.state = "APPLIED"
        # The reply counts as taken on disk before anything else is asked:
        # a crash must not lead to carrying it out again.
        self._save()
        damaged = any(problem.kind != "missing_reply_id" for problem in reply.problems)
        if not reply.actions and not damaged:
            # Nothing to carry out: the prose is the answer, and the user speaks next.
            return self._end_message("DONE", self._redact(reply.prose.strip()))
        return self._decide()

    def _apply(
        self,
        actions: Sequence[Action],
        turn_id: str,
        problems: Sequence[ParseProblem] = (),
    ) -> tuple[list[ActionResult], list[ActionResult]]:
        """Step 3 and step 4: the results in reply order, and the check results.

        `problems` are the reply's parse problems: a block the parser
        refused stops every write action of the reply for the same file.
        """
        ctx = self.context.for_turn(turn_id)
        mode = self.state.mode
        entries: list[_Entry] = []
        for action in actions:
            restored, unknown, outside = self._restore(action)
            entry = _Entry(original=action, restored=restored, unknown=unknown)
            if outside and isinstance(action, (MemoryCommand, SaveNote)):
                entry.result = self.memory.refuse(action, Refusal("R-PLACEHOLDER"))
            elif outside:
                entry.result = ActionResult(
                    action=action,
                    status="refused",
                    summary="placeholder_outside_edit",
                    detail=(
                        "a redaction placeholder stands outside an edit body; it is only "
                        "restored inside SEARCH, REPLACE, CREATE and REWRITE bodies, so "
                        "this block was not run"
                    ),
                )
            elif not self.policies.mode.allowed(action, mode, self.tools):
                entry.result = ActionResult(
                    action=action,
                    status="not_allowed_in_mode",
                    summary="",
                    detail=f"{self._verb(action)} is not allowed in {mode} mode",
                )
            entries.append(entry)
        writes = [e for e in entries if e.result is None and isinstance(e.restored, WRITE_ACTIONS)]
        writes_done = False
        for entry in entries:
            if entry.result is not None:
                continue
            if not is_memory_write(entry.restored):
                # Nothing else runs while the memory is locked.
                self.memory.close_group()
            if isinstance(entry.restored, (RunCommand, CheckProject)):
                # On the files as they were it would show nothing, or do harm.
                missing = self._missing_change(entry, entries, problems)
                if missing:
                    entry.result = ActionResult(
                        action=entry.restored,
                        status="skipped",
                        summary="",
                        detail=f"{missing} before it was not carried out; send this again with it",
                    )
                    continue
            if isinstance(entry.restored, WRITE_ACTIONS):
                if not writes_done:
                    self._apply_writes(writes, ctx, turn_id, problems)
                    writes_done = True
                continue
            entry.result = self._handle(entry.restored, ctx, turn_id)
        self.memory.close_group()
        results = [self._final_result(entry) for entry in entries]
        self._log_results(turn_id, results)
        wrote = any(
            isinstance(r.action, WRITE_ACTIONS) and r.status == "applied" for r in results
        )
        checks: list[ActionResult] = []
        if wrote and mode in ("edit", "auto") and not _checked_last(results):
            checks = self._run_checks(ctx, turn_id)
        return results, checks

    def _missing_change(
        self, entry: _Entry, entries: Sequence[_Entry], problems: Sequence[ParseProblem]
    ) -> str:
        """The first change above `entry` in the reply that could not be made, as text.

        Not one the user said no to: they are asked about each command too.
        """
        at = entry.original.block_index
        for problem in problems:
            if problem.path is None or problem.block_index is None or problem.block_index >= at:
                continue
            verb = PROBLEM_VERB.match(problem.message)
            if verb is not None and verb["verb"] in ("EDIT", "CREATE", "REWRITE", "DELETE"):
                return f"{verb['verb']} {self._redact(problem.path)}"
        for other in entries:
            if other is entry:
                break
            result = other.result
            if (
                isinstance(other.original, WRITE_ACTIONS)
                and result is not None
                and result.status not in ("applied", "already_applied", "needs_confirmation")
                and not result.summary.startswith(BY_USER)
            ):
                return f"{self._verb(other.original)} {self._redact(argument(other.original))}"
        return ""

    def _final_result(self, entry: _Entry) -> ActionResult:
        """The result with the action as parsed, every text field redacted.

        Results go into state.json and the next text, which never hold a
        secret in the clear: neither a restored value nor a secret-looking
        value the model wrote itself. The handlers redact their summary and
        detail at creation.
        """
        result = entry.result
        assert result is not None
        summary = result.summary
        if entry.unknown:
            noun = "placeholder" if entry.unknown == 1 else "placeholders"
            note = f"{entry.unknown} {noun} this session does not know left as written"
            summary = f"{summary}; {note}" if summary else note
        action = self._redacted_action(entry.original)
        if isinstance(action, ReadFile) and isinstance(result.action, ReadFile):
            # With the path and the lines the handler found.
            action = self._redacted_action(result.action)
        if isinstance(action, MemoryCommand) and isinstance(result.action, MemoryCommand):
            action = self._redacted_action(result.action)
        return dataclasses.replace(result, action=action, summary=summary)

    def _redacted_action(self, action: Action) -> Action:
        changes: dict[str, Any] = {}
        for f in dataclasses.fields(action):
            if f.name in _INTERNAL_FIELDS:
                continue
            value = getattr(action, f.name)
            new = self._redacted_value(value)
            if new != value:
                changes[f.name] = new
        return dataclasses.replace(action, **changes) if changes else action

    def _redacted_value(self, value: Any) -> Any:
        if isinstance(value, str):
            return self._redact(value) if value else value
        if isinstance(value, Hunk):
            return Hunk(self._redact(value.search), self._redact(value.replace))
        if isinstance(value, tuple):
            return tuple(self._redacted_value(item) for item in value)
        return value

    def _restore(self, action: Action) -> tuple[Action, int, bool]:
        """Restore placeholders in edit bodies.

        Returns the action to run, the number of placeholders in its bodies
        that the session map does not know, and True when a placeholder
        stands in any other field (the action is then refused). Outside the
        bodies every placeholder-shaped token counts, whether the map knows
        it or not.
        """
        body_fields = BODY_FIELDS.get(type(action), ())
        for f in dataclasses.fields(action):
            if f.name in _INTERNAL_FIELDS or f.name in body_fields:
                continue
            for text in _strings(getattr(action, f.name)):
                if _PLACEHOLDER_MARK in text and PLACEHOLDER_RE.search(text) is not None:
                    return action, 0, True
        unknown = 0
        changes: dict[str, Any] = {}

        def restore(text: str) -> str:
            nonlocal unknown
            if _PLACEHOLDER_MARK not in text:
                return text
            result = self.redactor.restore(text)
            unknown += result.unknown_placeholders
            return result.text

        for name in body_fields:
            value = getattr(action, name)
            if isinstance(value, str):
                new = restore(value)
                if new != value:
                    changes[name] = new
            elif isinstance(value, tuple) and all(isinstance(h, Hunk) for h in value):
                hunks = tuple(Hunk(restore(h.search), restore(h.replace)) for h in value)
                if hunks != value:
                    changes[name] = hunks
        if not changes:
            return action, unknown, False
        return dataclasses.replace(action, **changes), unknown, False

    def _apply_writes(
        self,
        entries: Sequence[_Entry],
        ctx: ToolContext,
        turn_id: str,
        problems: Sequence[ParseProblem] = (),
    ) -> None:
        """All write actions of the reply through one Applier.

        A write action for a file whose other block the parser refused is
        `skipped` before the Applier sees it:
        the reply's blocks for that file are incomplete, so none of them is
        written and the model is told to resend them.
        """
        apply = self.config.apply
        actions = [entry.restored for entry in entries]
        newline: Eol = "\n"
        if any(isinstance(action, CreateFile) for action in actions):
            newline = self._newline_for(ctx)
        applier = Applier(
            ctx.root,
            self.policies,
            UndoStore(self.session, ctx.files),
            ctx.files,
            self._confirm,
            apply.confirm_delete,
            apply.confirm_rewrite_over,
            redactor=self.redactor,
            newline=newline,
            repo_files=ctx.repository_files,
        )
        entries = self._skip_refused_files(entries, applier, problems, ctx)
        actions = [entry.restored for entry in entries]
        plans = applier.plan(actions)
        # The file each action wrote, as it was before the reply.
        before = {
            id(result.action): plan.original.lines if plan.original is not None else ()
            for plan in plans
            for result in plan.results
        }
        by_action = {id(r.action): r for r in applier.commit(plans)}
        for entry in entries:
            result = by_action[id(entry.restored)]
            entry.result = dataclasses.replace(
                result,
                summary=ctx.withhold_blocked(result.summary),
                detail=ctx.withhold_blocked(result.detail),
            )
        self._warn_markup(entries, before, ctx, turn_id)
        self._warn_reverts(entries, ctx, turn_id)
        self._update_ledger(turn_id, [e.result for e in entries if e.result is not None])

    def _warn_markup(
        self,
        entries: Sequence[_Entry],
        before: Mapping[int, Sequence[str]],
        ctx: ToolContext,
        turn_id: str,
    ) -> None:
        """Warn when an applied write adds chat markup the file did not have.

        A line that is only `<br>`, and `&lt;`, `&gt;` or `&amp;`. The
        warning goes at the end of the action's summary and the user is told
        at once. Nothing is refused or undone.
        """
        for entry in entries:
            result = entry.result
            if result is None or result.status != "applied" or not result.changes:
                continue
            original = before.get(id(entry.restored))
            if original is None:
                continue
            warning = markup_warning(entry.restored, original, entities=True)
            if warning is None:
                continue
            summary = f"{result.summary}; {warning}" if result.summary else warning
            entry.result = dataclasses.replace(result, summary=ctx.withhold_blocked(summary))
            br, added = added_markup(entry.restored, original, entities=True)
            found = (["a line that is only `<br>`"] if br else []) + [f"`{e}`" for e in added]
            path = result.changes[0].path
            self.io.notify(
                f"warning: {turn_id} {self._verb(result.action)} {path} adds "
                f"{and_list(found)}, which the file did not have before; the model is told; "
                "check the file"
            )

    def _warn_reverts(self, entries: Sequence[_Entry], ctx: ToolContext, turn_id: str) -> None:
        """Warn when a write turns a change made before the session back to HEAD.

        Only for files of the session's baseline. The actions of a reply
        that wrote one file in one write (several EDIT blocks for it share
        one `FileChange`) are checked once. Each place found goes to the
        action that put the HEAD text there (`_reverting_entry`); that
        result gets the warning at the end of its summary (the result line
        the model and the terminal read), naming the file and line, and the
        earlier lines in its detail. The user is told at once, and a
        `baseline_reverted` event names the lines. Nothing is refused or
        undone.
        """
        baseline = self.state.baseline
        if baseline is None or not baseline.files:
            return
        writes: dict[tuple[str, str | None, str | None], list[_Entry]] = {}
        for entry in entries:
            result = entry.result
            if result is None or result.status != "applied" or not result.changes:
                continue
            change = result.changes[0]
            if baseline_entry(baseline, change.path) is None:
                continue
            writes.setdefault((change.path, change.before_sha, change.after_sha), []).append(entry)
        git: GitInfo | None = None
        for (path, before_sha, after_sha), group in writes.items():
            record = baseline_entry(baseline, path)
            assert record is not None
            if git is None:
                git = GitInfo(ctx.root, secret_patterns=self.policies.path.secret_patterns)
            reverts = reverts_of_write(self.session, ctx.root, git, record, before_sha, after_sha)
            if not reverts:
                continue
            deleted = after_sha is None
            assigned: dict[int, list[Revert]] = {}
            for revert in reverts:
                assigned.setdefault(_reverting_entry(group, revert), []).append(revert)
            for index, found in assigned.items():
                entry = group[index]
                assert entry.result is not None
                entry.result = self._revert_warning(entry.result, path, found, ctx, deleted)
            lines = [revert.line for revert in reverts]
            first = group[0].result
            assert first is not None
            head = f"warning: {turn_id} {self._verb(first.action)} {path}"
            if deleted:
                what = "deletes a file that was new before this session"
            else:
                count = "a change" if len(reverts) == 1 else f"{len(reverts)} changes"
                what = (
                    f"turns {count} made before this session back to the last commit "
                    f"({_line_list(lines)})"
                )
            self.io.notify(
                f"{head} {what}; the model is told; check it before you trust the result, "
                "or undo the reply"
            )
            self.session.append_event("baseline_reverted", turn=turn_id, path=path, lines=lines)

    def _revert_warning(
        self,
        result: ActionResult,
        path: str,
        reverts: Sequence[Revert],
        ctx: ToolContext,
        deleted: bool,
    ) -> ActionResult:
        """`result` with the revert warning in its summary and the earlier lines in its detail.

        `deleted`: the write deleted a file that was new before the session.
        """
        if deleted:
            warning = (
                "warning: this deletes a file I created before this session; unless the task "
                "asks for that, please restore it"
            )
        else:
            where = _line_list([revert.line for revert in reverts])
            verb = "is" if len(reverts) == 1 else "are"
            warning = (
                f"warning: after this, {path} {where} {verb} back to the last commit, but I "
                "changed those lines before this session; unless the task asks for that, "
                "please restore my earlier change"
            )
        summary = f"{result.summary}; {warning}" if result.summary else warning
        escape = isinstance(result.action, EditFile)
        parts: list[str] = []
        for revert in reverts[:MAX_REVERTS_SHOWN]:
            if not revert.earlier:
                parts.append(
                    f"Before this session the lines at line {revert.line} were deleted; "
                    "the edit brought them back."
                )
                continue
            shown = [
                escape_at_line(line[:MAX_REVERT_LINE_CHARS])
                if escape
                else line[:MAX_REVERT_LINE_CHARS]
                for line in revert.earlier[:MAX_REVERT_LINES]
            ]
            if len(revert.earlier) > MAX_REVERT_LINES:
                shown.append(f"(... and {len(revert.earlier) - MAX_REVERT_LINES} more lines)")
            where = "the file" if deleted else f"the text at line {revert.line}"
            parts.append(f"Before this session {where} read:\n" + "\n".join(shown))
        if len(reverts) > MAX_REVERTS_SHOWN:
            parts.append(f"(... and {len(reverts) - MAX_REVERTS_SHOWN} more places)")
        added = self.redactor.redact("\n\n".join(parts), path).text
        detail = f"{result.detail}\n\n{added}" if result.detail else added
        return dataclasses.replace(
            result,
            summary=ctx.withhold_blocked(summary),
            detail=ctx.withhold_blocked(detail),
        )

    def _skip_refused_files(
        self,
        entries: Sequence[_Entry],
        applier: Applier,
        problems: Sequence[ParseProblem],
        ctx: ToolContext,
    ) -> list[_Entry]:
        """Give `skipped` to the entries for a file of a refused block; return the others.

        A refused block's path (`ParseProblem.path`) and the path of a
        write action name the same file when both resolve and the Applier's
        grouping key is equal, so `./a.py`, `a.py` and, on a case-insensitive
        file system, `A.py` are one file. A path the policy refuses matches
        nothing: the Applier refuses that action on its own.
        """
        refused: dict[str, ParseProblem] = {}
        for problem in problems:
            if problem.path is None:
                continue
            key = self._file_key(applier, problem.path)
            if key is not None and key not in refused:
                refused[key] = problem
        if not refused:
            return list(entries)
        kept: list[_Entry] = []
        for entry in entries:
            action = entry.restored
            assert isinstance(action, WRITE_ACTIONS)
            key = self._file_key(applier, action.path)
            cause = refused.get(key) if key is not None else None
            if cause is None:
                kept.append(entry)
                continue
            block = cause.block_index if cause.block_index is not None else "?"
            shown = action.path.strip().replace("\\", "/")
            entry.result = ActionResult(
                action=action,
                status="skipped",
                summary=ctx.redact(
                    f"not written: block {block} for this file was refused ({cause.kind})"
                ),
                detail=ctx.redact(
                    f"nothing was written to {shown}; resend every block for this file"
                ),
            )
        return kept

    def _file_key(self, applier: Applier, path: str) -> str | None:
        try:
            resolved = self.policies.path.resolve(path, for_write=True)
        except PolicyRefusal:
            return None
        return applier.file_key(resolved.abs)

    def _update_ledger(self, turn_id: str, results: Sequence[ActionResult]) -> None:
        """The model knows what it wrote, unless what was written differs from its text.

        A file the model had seen in the content the edit started from, or
        wrote whole (CREATE, REWRITE), is recorded with its new hash. A file
        whose edit was re-indented (matching level 3) is not: the next text
        says that it changed.
        """
        ledger = self.texts.ledger
        for result in results:
            if result.status != "applied":
                continue
            for change in result.changes:
                if change.after_sha is None:
                    ledger.forget(change.path)
                    continue
                if change.level is not None and change.level >= 3:
                    continue
                entry = ledger.seen(change.path)
                if isinstance(result.action, (CreateFile, RewriteFile)):
                    ledger.record(change.path, change.after_sha, turn_id)
                elif entry is not None and entry.sha256 == change.before_sha:
                    ledger.record(change.path, change.after_sha, turn_id, entry.partial)

    def _newline_for(self, ctx: ToolContext) -> Eol:
        """`[files] newline`, sampled once per process for "auto"."""
        if self._newline is None:
            self._newline = newline_for(ctx)
        return self._newline

    def _handle(self, action: Action, ctx: ToolContext, turn_id: str) -> ActionResult:
        spec = self._spec_for(action)
        if spec is None or spec.handle is None:  # the mode policy refuses these first
            return ActionResult(action=action, status="refused", summary="unknown_verb")
        if isinstance(action, RunCommand):
            ctx = dataclasses.replace(ctx, confirm=self._run_confirm(action.command))
        elif isinstance(action, CheckProject):
            ctx = dataclasses.replace(ctx, checks=lambda: self._checks_or_tests(ctx, turn_id))
        try:
            return spec.handle(action, ctx)
        except UlakError as error:
            return ctx.result(action, "failed", "error", str(error))

    def _confirm(self, prompt: str) -> bool | None:
        """The answer to a DELETE or a large REWRITE.

        Approval "auto" says yes to both, "most" to a large REWRITE. It is
        read at each question: the app can change it while a reply is
        carried out.
        """
        if self.approval == "auto" or (self.approval == "most" and prompt.startswith("REWRITE ")):
            return True
        return self.io.confirm(prompt)

    def _run_confirm(self, command: str) -> Callable[[str], bool | None]:
        """Confirmation of one RUN: `y`, `n`, or `a` to allow it for the session."""

        def confirm(prompt: str) -> bool | None:
            if self.approval == "auto" or (
                self.approval == "most" and not self.policies.command.asks_in_most(command)
            ):
                return True
            if self.policies.command.explain(command).startswith(ALWAYS_ASKS):
                # The always-confirm list and the git rule come before the
                # commands allowed for the session, so "a" could not apply;
                # it is not offered.
                return self.io.confirm(
                    f"{prompt} (`a` is not offered: this command asks every time)"
                )
            answer = self.io.ask(f"{prompt} [y/N/a]")
            if answer is None:
                return None
            word = answer.strip().lower()[:1]
            if word == "a":
                self.policies.command.allow_for_session(command)
                return True
            return word == "y"

        return confirm

    def _checks_or_tests(self, ctx: ToolContext, turn_id: str) -> list[ActionResult]:
        """`[[checks]]`; without any, the test commands ulak finds, asked about like a RUN."""
        if self.config.checks:
            return self._run_checks(ctx, turn_id)
        runner = copy.copy(ctx.runner)
        runner.output_filter = runner.output_filter or ERROR_FILTER
        # Without git: what tests leave behind is no news.
        ctx = dataclasses.replace(ctx, runner=runner, git=None)
        results: list[ActionResult] = []
        for command in test_commands(ctx.root):
            results.append(self._handle(RunCommand(command=command), ctx, turn_id))
            if results[-1].status != "ok" or results[-1].exit_code != 0:
                break
        self._log_commands(turn_id, results)
        return results

    def _run_checks(self, ctx: ToolContext, turn_id: str) -> list[ActionResult]:
        """`[[checks]]` in order; stop at the first failure unless `run_all`."""
        options = self.config.checks_options
        results: list[ActionResult] = []
        for check in self.config.checks:
            # The result keeps the command redacted: it goes into state.json.
            action = RunCommand(command=self._redact(check.cmd))
            label = f"check {check.name}"
            timeout = ctx.runner.timeout_s if check.timeout is None else float(check.timeout)
            try:
                output = ctx.runner.run(check.cmd, timeout, output_filter=check.filter or None)
            except (UlakError, OSError) as error:
                reason = str(error) if isinstance(error, UlakError) else "os_error"
                result = ctx.result(
                    action, "failed", f"{reason} ({label})", f"the check could not run: {error}"
                )
                passed = started = False
            else:
                started = True
                passed = not output.timed_out and output.exit_code == 0
                if output.timed_out:
                    outcome = f"timed out after {timeout:g} s"
                else:
                    outcome = f"exit {output.exit_code}"
                shown = not passed or options.show_passing_output
                result = ctx.result(
                    action,
                    "ok",
                    f"{outcome} ({label})",
                    output.truncated_for_model if shown else "",
                    detail_ref=output.full_output_ref,
                    exit_code=output.exit_code,
                    duration_s=output.duration_s,
                )
            self.session.append_event(
                "check_run",
                turn=turn_id,
                name=check.name,
                command=action.command,
                exit_code=result.exit_code,
                passed=passed,
                output=result.detail_ref,
                # False when the program could not start: nothing ran, so
                # the finish and undo lines do not name it.
                started=started,
            )
            results.append(result)
            if not passed and not options.run_all:
                break
        return results

    def _log_results(self, turn_id: str, results: Sequence[ActionResult]) -> None:
        self._log_commands(turn_id, results)
        for result in results:
            action = result.action
            fields: dict[str, Any] = {
                "block": action.block_index,
                "verb": self._verb(action),
                "target": argument(action),
                "status": result.status,
                "summary": result.summary,
            }
            self.session.append_event("action_result", turn=turn_id, **fields)

    def _log_commands(self, turn_id: str, results: Sequence[ActionResult]) -> None:
        for result in results:
            action = result.action
            if isinstance(action, RunCommand) and (
                result.status == "ok" or result.exit_code is not None
            ):
                self.session.append_event(
                    "command_run",
                    turn=turn_id,
                    command=self._redact(action.command),
                    exit_code=result.exit_code,
                    duration_s=result.duration_s,
                    output=result.detail_ref,
                )

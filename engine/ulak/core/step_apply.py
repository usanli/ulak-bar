"""Steps 2 (consume) to 4 of the tick: apply a reply and run the checks.

Placeholders are restored in edit bodies only (DESIGN.md 11.5), the mode
policy and the handlers decide each action, the writes of a reply go to
one Applier (DESIGN.md 7.4), confirmations are asked or answered
(decision 0026), and the checks run after a successful write. The
decision of step 5 is DecideMixin's (ulak/core/step_decide.py).
"""

from __future__ import annotations

import dataclasses
import typing
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ulak.core.baseline import Revert, baseline_entry, reverts_of_write
from ulak.core.config import plain_replies
from ulak.core.edit.applier import Applier, added_markup, and_list, markup_warning
from ulak.core.edit.matcher import escape_at_line
from ulak.core.gitinfo import GitInfo
from ulak.core.policy import ALWAYS_ASKS
from ulak.core.redact.redactor import PLACEHOLDER_RE
from ulak.core.step_core import MachineCore, _one_line, _refused_text
from ulak.core.step_types import PLAN_FILE, REFUSALS_TO_STOP, REFUSALS_TO_WARN, Applied, TickOutcome
from ulak.core.types import (
    BODY_FIELDS,
    WRITE_ACTIONS,
    Action,
    ActionResult,
    AskUser,
    CreateFile,
    DeleteFile,
    EditFile,
    Finish,
    Hunk,
    ModelReply,
    ParseProblem,
    PlanText,
    PolicyRefusal,
    ReadFile,
    RewriteFile,
    RunCommand,
    UlakError,
    Usage,
)
from ulak.core.undo import UndoStore
from ulak.platform import fileops
from ulak.tools.context import ToolContext
from ulak.tools.edit import newline_for

if TYPE_CHECKING:
    from ulak.core.textfile import Eol


# The revert warning of decision 0028: at most this many places, lines per
# place and characters per line of the earlier text go into the detail.
MAX_REVERTS_SHOWN = 3
MAX_REVERT_LINES = 8
MAX_REVERT_LINE_CHARS = 200

# The problem line of a consumed reply that carried no action block
# (docs/protocol.md 1.10); it goes to the user and into the next request.
NO_ACTIONS = (
    "the reply has no action blocks, so nothing was done; write every action as a `@@` "
    "block, and a whole file as `@@ REWRITE <path>`"
)

# The first line of the detail of an action whose confirmation the machine
# answered itself (`[commands] approval = "auto"`, decision 0026).
AUTO_APPROVED = "approved automatically ([commands] approval = auto)"

_INTERNAL_FIELDS = ("call_id", "block_index")
# The built-in action types; a plugin's results are redacted again (DESIGN.md 11.5).
_BUILTIN_ACTIONS: frozenset[type] = frozenset(typing.get_args(Action))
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


def _auto_approved(result: ActionResult, note: str) -> ActionResult:
    """`result` with `note` as the first line of its detail."""
    detail = f"{note}\n{result.detail}" if result.detail else note
    return dataclasses.replace(result, detail=detail)


def _has_write(reply: ModelReply) -> bool:
    """A write action, applied or refused, counts for the iteration (DESIGN.md 6.5).

    A block the parser refused has no action; a problem with a path is such
    a block (the codec sets `path` only for a refused block whose verb has
    a path, which for the built-in verbs are EDIT, CREATE and REWRITE).
    """
    if any(isinstance(action, WRITE_ACTIONS) for action in reply.actions):
        return True
    return any(problem.path is not None for problem in reply.problems)


def _check_passed(result: ActionResult) -> bool:
    return result.status == "ok" and result.exit_code == 0


def _add_int(a: int | None, b: int | None) -> int | None:
    return b if a is None else a if b is None else a + b


def _add_float(a: float | None, b: float | None) -> float | None:
    return b if a is None else a if b is None else a + b


class ApplyMixin(MachineCore):
    """Consuming and applying a reply and running the checks; a part of StepMachine."""

    # Steps 2 (consume) to 5

    def _consume(
        self, reply: ModelReply, turn_id: str, digest: str | None, prepare_next: bool
    ) -> TickOutcome:
        state = self.state
        dry_run = self._dry_run()
        logged = self._logged_reply(reply, self.redactor)
        ref = self.session.write_text_artifact(turn_id, "reply.txt", logged)
        problems = [self._redact(_one_line(problem.message)) for problem in reply.problems]
        if not reply.actions and not any(p.block_index is not None for p in reply.problems):
            # docs/protocol.md 1.10: prose, a plain code block or a diff gives
            # zero actions; the user and the model are told so.
            if not (plain_replies(self.config) and not reply.problems):
                problems.append(NO_ACTIONS)
        self.session.append_event(
            "reply_received",
            turn=turn_id,
            sha256=digest,
            reply=ref,
            reply_to=reply.reply_to,
            actions=len(reply.actions),
            problems=problems,
            dry_run=dry_run,
        )
        for problem in problems:
            self.io.notify(f"{turn_id}: {problem}")
        if reply.usage is not None and not dry_run:
            self._add_usage(turn_id, reply.usage)
        results, checks = self._apply(reply.actions, turn_id, dry_run, reply.problems)
        applied = Applied(turn_id, tuple(results), tuple(checks))
        self.applied = applied
        if dry_run:
            # The same turn stays open; nothing of the reply is recorded.
            self._save()
            return applied
        self._problems = (turn_id, problems)
        if digest is not None:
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
                    f"{turn_id}: {_refused_text(block)} was refused {block.times} times in "
                    f"a row; the next request points it out to the model (ulak stops at "
                    f"{REFUSALS_TO_STOP})"
                )
        for result in results:
            if isinstance(result.action, AskUser) and result.status == "ok":
                state.pending_question = self._redact(result.action.question)
                break
        self._save_plan(results)
        state.state = "APPLIED"
        # The reply counts as consumed on disk before anything asks the
        # user: Ctrl+C at the ASK or failing-checks prompt must not leave
        # AWAITING_REPLY behind, or the next tick would apply it again.
        self._save()
        if not prepare_next:
            return applied
        if plain_replies(self.config) and not reply.actions and not problems:
            # Nothing to carry out: the prose is the answer, and the user speaks next.
            return self._end_message("DONE", self._redact(reply.prose.strip()))
        return self._decide(ask_on_failed_checks=True)

    def _apply(
        self,
        actions: Sequence[Action],
        turn_id: str,
        dry_run: bool,
        problems: Sequence[ParseProblem] = (),
    ) -> tuple[list[ActionResult], list[ActionResult]]:
        """Step 3 and step 4: the results in reply order, and the check results.

        `problems` are the reply's parse problems: a block the parser
        refused stops every write action of the reply for the same file.
        """
        ctx = dataclasses.replace(self.context.for_turn(turn_id), dry_run=dry_run)
        mode = self.state.mode
        entries: list[_Entry] = []
        for action in actions:
            restored, unknown, outside = self._restore(action)
            entry = _Entry(original=action, restored=restored, unknown=unknown)
            if outside:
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
            if isinstance(entry.restored, WRITE_ACTIONS):
                if not writes_done:
                    self._apply_writes(writes, ctx, turn_id, dry_run, problems)
                    writes_done = True
                continue
            entry.result = self._handle(entry.restored, ctx)
        results = [self._final_result(entry) for entry in entries]
        self._log_results(turn_id, results)
        self._hint_known_reads(results)
        wrote = not dry_run and any(
            isinstance(r.action, WRITE_ACTIONS) and r.status == "applied" for r in results
        )
        checks: list[ActionResult] = []
        if wrote and mode in ("edit", "auto"):
            checks = self._run_checks(ctx, turn_id)
        return results, checks

    def _final_result(self, entry: _Entry) -> ActionResult:
        """The result with the action as parsed, every text field redacted.

        Results go into state.json and the next request, which never hold a
        secret in the clear (DESIGN.md 11.5): neither a restored value nor
        a secret-looking value the model wrote itself. The built-in handlers
        redact their summary and detail at creation (with the file's path
        as origin where `[redact] allow_paths` applies); a plugin handler
        may return an ActionResult it built itself (DESIGN.md 17.2), so the
        summary and detail of every result of a plugin verb (keyed on the
        action dispatched, whatever action the handler put into its result)
        are redacted here as `ctx.result` would.
        """
        result = entry.result
        assert result is not None
        if type(entry.original) not in _BUILTIN_ACTIONS:
            result = dataclasses.replace(
                result,
                summary=self.context.redact(result.summary),
                detail=self.context.redact(result.detail),
            )
        summary = result.summary
        if entry.unknown:
            noun = "placeholder" if entry.unknown == 1 else "placeholders"
            note = f"{entry.unknown} {noun} this session does not know left as written"
            summary = f"{summary}; {note}" if summary else note
        action = self._redacted_action(entry.original)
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
        """Restore placeholders in edit bodies (DESIGN.md 11.5).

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
        dry_run: bool,
        problems: Sequence[ParseProblem] = (),
    ) -> None:
        """All write actions of the reply through one Applier (DESIGN.md 7.4).

        A write action for a file whose other block the parser refused is
        `skipped` before the Applier sees it (docs/protocol.md 1.7 row 1):
        the reply's blocks for that file are incomplete, so none of them is
        written and the model is told to resend them.
        """
        apply = self.config.apply
        strict = apply.strict if self.overrides.strict is None else self.overrides.strict
        preview = apply.preview if self.overrides.preview is None else self.overrides.preview
        actions = [entry.restored for entry in entries]
        newline: Eol = "\n"
        if any(isinstance(action, CreateFile) for action in actions):
            newline = self._newline_for(ctx)
        # DELETE and large REWRITE confirmations; the preview asks through
        # `ask`, never through this callback.
        approved: list[str] = []
        applier = Applier(
            ctx.root,
            self.policies,
            UndoStore(self.session, ctx.files),
            ctx.files,
            self._confirm(approved),
            strict,
            dry_run,
            preview,
            apply.confirm_delete,
            apply.confirm_rewrite_over,
            redactor=self.redactor,
            ask=self.io.ask,
            notify=self.io.notify,
            newline=newline,
            repo_files=ctx.repository_files,
        )
        entries = self._skip_refused_files(entries, applier, problems, ctx)
        actions = [entry.restored for entry in entries]
        plans = applier.plan(actions)
        # The file each action wrote, as it was before the reply (M1.T4).
        before = {
            id(result.action): plan.original.lines if plan.original is not None else ()
            for plan in plans
            for result in plan.results
        }
        by_action = {id(r.action): r for r in applier.commit(plans)}
        for entry in entries:
            result = by_action[id(entry.restored)]
            if approved and self._approved_write(entry.restored, result, approved):
                result = _auto_approved(result, ctx.redact(AUTO_APPROVED))
            entry.result = dataclasses.replace(
                result,
                summary=ctx.withhold_blocked(result.summary),
                detail=ctx.withhold_blocked(result.detail),
            )
        if not dry_run:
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
        """Warn when an applied write adds chat markup the file did not have (PLAN.md M1.T4).

        A line that is only `<br>` always counts; `&lt;`, `&gt;` and
        `&amp;` count only while the codec's `escape_angle_brackets` option
        is off (with it on, the reply was unescaped before parsing; a codec
        without the option counts as off). The warning goes at the end of
        the action's summary, like the revert warning of decision 0028, and
        the user is told at once. Nothing is refused or undone.
        """
        entities = not getattr(self.backend.codec, "escape_angle_brackets", False)
        for entry in entries:
            result = entry.result
            if result is None or result.status != "applied" or not result.changes:
                continue
            original = before.get(id(entry.restored))
            if original is None:
                continue
            warning = markup_warning(entry.restored, original, entities=entities)
            if warning is None:
                continue
            summary = f"{result.summary}; {warning}" if result.summary else warning
            entry.result = dataclasses.replace(result, summary=ctx.withhold_blocked(summary))
            br, added = added_markup(entry.restored, original, entities=entities)
            found = (["a line that is only `<br>`"] if br else []) + [f"`{e}`" for e in added]
            path = result.changes[0].path
            self.io.notify(
                f"warning: {turn_id} {self._verb(result.action)} {path} adds "
                f"{and_list(found)}, which the file did not have before; the model is told; "
                "check the file"
            )

    def _warn_reverts(self, entries: Sequence[_Entry], ctx: ToolContext, turn_id: str) -> None:
        """Warn when a write turns a change made before the session back to HEAD (decision 0028).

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
        """The model knows what it wrote (ADR 0020), unless the apply deviated.

        A file the model had seen whole in the content the edit started
        from, or wrote whole (CREATE, REWRITE), is recorded with its new
        hash. A file whose edit was re-indented (matching level 3) is not:
        it differs from the model's text and is sent again.
        """
        ledger = self.builder.ledger
        for result in results:
            if result.status != "applied":
                continue
            for change in result.changes:
                if change.after_sha is None:
                    continue
                if change.level is not None and change.level >= 3:
                    continue
                entry = ledger.seen(change.path)
                whole = isinstance(result.action, (CreateFile, RewriteFile))
                seen = (
                    entry is not None
                    and entry.partial is None
                    and entry.sha256 == change.before_sha
                )
                if whole or seen:
                    ledger.record(change.path, change.after_sha, turn_id)

    def _newline_for(self, ctx: ToolContext) -> Eol:
        """`[files] newline`, sampled once per process for "auto" (ADR 0019)."""
        if self._newline is None:
            self._newline = newline_for(ctx)
        return self._newline

    def _handle(self, action: Action, ctx: ToolContext) -> ActionResult:
        spec = self._spec_for(action)
        if spec is None:  # the mode policy refuses actions without a spec first
            return ActionResult(action=action, status="refused", summary="unknown_verb")
        approved: list[str] = []
        if isinstance(action, RunCommand):
            ctx = dataclasses.replace(ctx, confirm=self._run_confirm(action.command, approved))
        try:
            result = spec.handle(action, ctx)
        except UlakError as error:
            return ctx.result(action, "failed", "error", str(error))
        if approved and isinstance(action, RunCommand):
            reason = self.policies.command.explain(action.command)
            result = _auto_approved(result, ctx.redact(f"{AUTO_APPROVED}: {reason}"))
        return result

    def _confirm(self, approved: list[str]) -> Callable[[str], bool | None]:
        """`io.confirm`, or with approval "auto" a yes that records the prompt in `approved`.

        Approval "most" says yes to a large REWRITE and asks for a DELETE (ADR 0049).
        """

        def confirm(prompt: str) -> bool | None:
            # Read at each question: an app can change it while a reply is carried out.
            if self.approval == "ask" or (
                self.approval == "most" and not prompt.startswith("REWRITE ")
            ):
                return self.io.confirm(prompt)
            approved.append(prompt)
            return True

        return confirm

    def _approved_write(
        self, action: Action, result: ActionResult, approved: Sequence[str]
    ) -> bool:
        """True when the machine answered the DELETE or REWRITE question of `action`."""
        if result.status != "applied" or not isinstance(action, (DeleteFile, RewriteFile)):
            return False
        try:
            rel = self.policies.path.resolve(action.path, for_write=True).rel
        except PolicyRefusal:
            return False
        verb = "DELETE" if isinstance(action, DeleteFile) else "REWRITE"
        return any(prompt.startswith(f"{verb} {rel}: ") for prompt in approved)

    def _run_confirm(self, command: str, approved: list[str]) -> Callable[[str], bool | None]:
        """Confirmation of one RUN: `y`, `n`, or `a` to allow it for the session (ADR 0012).

        With approval "auto" the answer is yes without asking, and the
        prompt goes into `approved` (decision 0026).
        """

        def confirm(prompt: str) -> bool | None:
            if self.approval == "auto" or (
                self.approval == "most" and not self.policies.command.asks_in_most(command)
            ):
                approved.append(prompt)
                return True
            if self.policies.command.explain(command).startswith(ALWAYS_ASKS):
                # The always-confirm list and the git rule come before the
                # commands allowed for the session (DESIGN.md 10.2), so "a"
                # could not apply; it is not offered.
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

    def _run_checks(self, ctx: ToolContext, turn_id: str) -> list[ActionResult]:
        """`[[checks]]` in order; stop at the first failure unless `run_all` (DESIGN.md 10.4)."""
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
                # the finish and undo lines do not name it (M1.T16).
                started=started,
            )
            results.append(result)
            if not passed and not options.run_all:
                break
        return results

    def _log_results(self, turn_id: str, results: Sequence[ActionResult]) -> None:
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
            fields: dict[str, Any] = {
                "block": action.block_index,
                "verb": self._verb(action),
                "status": result.status,
                "summary": result.summary,
            }
            if action.call_id:
                # The `tool` message of a native call replays it in later
                # turns of the chat (`_history`); the detail is redacted.
                fields["detail"] = result.detail
            self.session.append_event("action_result", turn=turn_id, **fields)

    def _hint_known_reads(self, results: Sequence[ActionResult]) -> None:
        """ADR 0020: READ of files the model already has in this chat suggests a new chat."""
        known: list[str] = []
        ledger = self.builder.ledger
        for result in results:
            action = result.action
            if not isinstance(action, ReadFile) or action.line_range is not None:
                continue
            if result.status != "ok":
                continue
            try:
                rel = self.policies.path.resolve(action.path).rel
                sha = self.builder.files.sha256_of(rel)
            except (UlakError, OSError):
                continue
            entry = ledger.seen(rel)
            if entry is not None and entry.partial is None and entry.sha256 == sha:
                # M1.T16 (d): name the turn that sent it, so the user can
                # tell whether that turn belongs to the chat they are in.
                known.append(f"{rel}, sent in {entry.turn_id}")
        if known:
            self.io.notify(
                f"the model asked for files it already received unchanged in this chat "
                f"({'; '.join(known)}); if you started a new chat, run `ulak new-chat`"
            )

    def _save_plan(self, results: Sequence[ActionResult]) -> None:
        """PLAN text goes to the session's plan.md (DESIGN.md 6.4)."""
        texts = [
            r.action.text for r in results if isinstance(r.action, PlanText) and r.status == "ok"
        ]
        if not texts and self.state.mode == "plan":
            texts = [
                r.action.summary
                for r in results
                if isinstance(r.action, Finish) and r.status == "ok"
            ]
        if not texts:
            return
        text = self._redact("\n\n".join(t.strip("\n") for t in texts)) + "\n"
        path = self.session.dir / PLAN_FILE
        fileops.atomic_write_bytes(path, text.encode("utf-8", "backslashreplace"))
        self.io.notify(f"plan saved to {path}")

    def _add_usage(self, turn_id: str, usage: Usage) -> None:
        total = self.state.usage_total
        self.state.usage_total = Usage(
            input_tokens=_add_int(total.input_tokens, usage.input_tokens),
            output_tokens=_add_int(total.output_tokens, usage.output_tokens),
            input_chars=total.input_chars + usage.input_chars,
            output_chars=total.output_chars + usage.output_chars,
            cost=_add_float(total.cost, usage.cost),
        )
        self.session.append_event(
            "usage",
            turn=turn_id,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            input_chars=usage.input_chars,
            output_chars=usage.output_chars,
            cost=usage.cost,
        )

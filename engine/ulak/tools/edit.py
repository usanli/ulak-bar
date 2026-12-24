"""EDIT: replace exact text in an existing file.

Grammar (docs/protocol.md section 1.2): `@@ EDIT <path>` followed by one or
more `@@ SEARCH` / `@@ REPLACE` sections and `@@ END`. The codec parses the
sections and passes the hunks; `parse_args` only reads the path. Native tool
arguments are `path` and `hunks`, a list of `{"search", "replace"}` objects.

This module also holds `apply_single`, the handler of every write verb
(EDIT, CREATE, REWRITE, DELETE) for a context that applies one action on its
own. The step machine groups the write actions of a reply per file and calls
the Applier once per reply (DESIGN.md section 6.2 step 3); a handler that
runs alone builds an Applier for its one action from the ToolContext, so
both paths share the matching, the per-file atomicity, the confirmations,
dry run, the undo record and redaction.
"""

from __future__ import annotations

import dataclasses
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ulak.core.context.ignore import IgnoreRules
from ulak.core.edit.applier import Applier
from ulak.core.textfile import Eol, TextFileStore
from ulak.core.types import (
    WRITE_ACTIONS,
    Action,
    ActionResult,
    CreateFile,
    EditFile,
    Hunk,
    ToolArgError,
    ToolSpec,
    UlakError,
)
from ulak.core.undo import UndoStore
from ulak.platform.paths import long_path
from ulak.tools import check_arguments, nonblank, single_path
from ulak.tools.context import ToolContext

# `[files] newline = "auto"` samples this many text files (ADR 0019).
NEWLINE_SAMPLE_FILES = 200
# The walk for the sample stops after this many files of any kind, so that a
# repository of binaries does not make every CREATE list the whole tree.
_NEWLINE_WALK_FACTOR = 10

JSON_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "properties": {
        "path": {"type": "string", "description": "Existing file relative to the repository root."},
        "hunks": {
            "type": "array",
            "minItems": 1,
            "description": "Replacements applied in order.",
            "items": {
                "type": "object",
                "properties": {
                    "search": {
                        "type": "string",
                        "description": "Exact lines to find; must occur once in the file.",
                    },
                    "replace": {"type": "string", "description": "Lines to put in their place."},
                },
                "required": ["search", "replace"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["path", "hunks"],
    "additionalProperties": False,
}


def parse_args(argument: str, body: str, hunks: tuple[Hunk, ...]) -> EditFile:
    path = single_path("EDIT", argument)
    if not hunks:
        raise ToolArgError(f"EDIT {path} needs at least one @@ SEARCH / @@ REPLACE section")
    return EditFile(path=path, hunks=tuple(hunks))


def _hunk(index: int, value: Any) -> Hunk:
    where = f"EDIT: hunks[{index}]"
    if not isinstance(value, Mapping):
        raise ToolArgError(f"{where} must be an object with search and replace")
    check_arguments(where, value, ("search", "replace"), ("search", "replace"))
    search, replace = value["search"], value["replace"]
    if not isinstance(search, str) or not isinstance(replace, str):
        raise ToolArgError(f"{where}: search and replace must be strings")
    if not search.strip():
        raise ToolArgError(f"{where}: search must contain at least one non-blank line")
    return Hunk(search=search, replace=replace)


def from_json(args: Mapping[str, Any]) -> EditFile:
    check_arguments("EDIT", args, ("path", "hunks"), ("path", "hunks"))
    path, hunks = nonblank("EDIT", "path", args["path"]), args["hunks"]
    if not isinstance(hunks, (list, tuple)) or not hunks:
        raise ToolArgError("EDIT: hunks must be a non-empty list of {search, replace} objects")
    return EditFile(path=path, hunks=tuple(_hunk(i, h) for i, h in enumerate(hunks)))


def to_json(action: Action) -> Mapping[str, Any]:
    assert isinstance(action, EditFile)
    return {
        "path": action.path,
        "hunks": [{"search": h.search, "replace": h.replace} for h in action.hunks],
    }


def handle(action: Action, ctx: ToolContext) -> ActionResult:
    if not isinstance(action, EditFile):
        raise TypeError(f"EDIT handler got {type(action).__name__}")
    return apply_single(action, ctx)


def apply_single(action: Action, ctx: ToolContext) -> ActionResult:
    """Apply one write action through the Applier, as the step machine would.

    The Applier gets `[apply]` strict, preview, confirm_delete and
    confirm_rewrite_over from `ctx.config`, `ctx.dry_run`, `ctx.confirm`,
    `ctx.redactor` (every summary, detail and diff is redacted with it), an
    UndoStore on `ctx.session` (snapshot before the write, `file_written` or
    `file_deleted` event for turn `t<session.state.turn>`), the line ending
    for a CREATE from `[files] newline`, and `ctx.repository_files` (the
    walk of the configured ignore rules without the paths the path policy
    refuses) for the close paths of a refusal.

    Handlers never print. With `preview = "ask"` the diff the Applier would
    show is put in front of the confirmation prompt, so the user sees what
    they are asked about; with `preview = "always"` there is nowhere to show
    it, and the change is applied as with "never" (the diff is still stored
    in the session as the result's `detail_ref`).

    In `[redact] mode = "block"` a summary or detail that holds a
    placeholder for a detected secret becomes `context.WITHHELD`
    (`ctx.withhold_blocked`), as for every other handler.

    Raises TypeError for an action that is not a write action.
    """
    if not isinstance(action, WRITE_ACTIONS):
        raise TypeError(f"not a write action: {type(action).__name__}")
    apply = ctx.config.apply
    shown: list[str] = []

    def confirm(prompt: str) -> bool | None:
        text = "".join(shown) + prompt
        shown.clear()
        return ctx.confirm(text)

    applier = Applier(
        ctx.root,
        ctx.policies,
        UndoStore(ctx.session, ctx.files),
        ctx.files,
        confirm,
        apply.strict,
        ctx.dry_run,
        apply.preview,
        apply.confirm_delete,
        apply.confirm_rewrite_over,
        redactor=ctx.redactor,
        notify=shown.append,
        newline=newline_for(ctx) if isinstance(action, CreateFile) else "\n",
        repo_files=ctx.repository_files,
    )
    results = applier.commit(applier.plan([action]))
    if len(results) != 1:  # pragma: no cover - the Applier returns one result per action
        raise AssertionError(f"expected one result, got {len(results)}")
    result = results[0]
    # The Applier has redacted with the file's path as origin (so `[redact]
    # allow_paths` applies); only block mode changes anything here.
    return dataclasses.replace(
        result,
        summary=ctx.withhold_blocked(result.summary),
        detail=ctx.withhold_blocked(result.detail),
    )


def newline_for(ctx: ToolContext) -> Eol:
    """The line ending of a created file: `[files] newline`, "auto" sampled (ADR 0019)."""
    setting = ctx.config.files.newline
    if setting == "crlf":
        return "\r\n"
    if setting == "lf":
        return "\n"
    return repository_newline(ctx.root, ctx.repo_map.rules, ctx.files)


def repository_newline(
    root: Path, rules: IgnoreRules, files: TextFileStore, limit: int = NEWLINE_SAMPLE_FILES
) -> Eol:
    """The dominant line ending of the repository, for `[files] newline = "auto"`.

    Samples up to `limit` text files in walk order (the ignore rules apply;
    secret files are never read; binary, unsupported and too large files and
    files without any line terminator do not count) and returns "\r\n" when
    more of them have CRLF as their dominant ending than LF, "\n" otherwise
    (also for an empty repository).

    A file of more than `4 * files.max_chars + 4` bytes is skipped by its
    size, never read: it has more than `max_chars` characters even in UTF-8
    at four bytes each, so it is too large and would not count anyway.
    """
    walked, _truncated = rules.walk(root, max(limit, 1) * _NEWLINE_WALK_FACTOR)
    max_bytes = 4 * files.max_chars + 4
    crlf = lf = counted = 0
    for rel in walked:
        if counted >= limit:
            break
        if rules.is_secret_file(rel) or files.policy.is_secret(rel):
            continue
        try:
            if os.stat(long_path(root / rel)).st_size > max_bytes:
                continue
            text = files.read(rel)
        except (UlakError, OSError):
            continue
        if text.kind != "text" or not any(text.terminators):
            continue
        counted += 1
        if text.eol == "\r\n":
            crlf += 1
        else:
            lf += 1
    return "\r\n" if crlf > lf else "\n"


SPEC = ToolSpec(
    verb="EDIT",
    kind="edit",
    action_type=EditFile,
    modes=frozenset({"edit", "auto"}),
    description="Replace exact text in an existing file; each SEARCH must match once.",
    example=(
        "@@ EDIT src/app/util.py\n@@ SEARCH\ndef helper(x):\n@@ REPLACE\ndef add_one(x):\n@@ END"
    ),
    json_schema=JSON_SCHEMA,
    parse_args=parse_args,
    handle=handle,
    from_json=from_json,
    to_json=to_json,
)

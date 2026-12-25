"""EDIT: replace exact text in an existing file.

Grammar: `@@ EDIT <path>` followed by one or
more `@@ SEARCH` / `@@ REPLACE` sections and `@@ END`. The parser reads the
sections and passes the hunks; `parse_args` only reads the path. Native tool
arguments are `path` and `hunks`, a list of `{"search", "replace"}` objects.

This module also holds `apply_single`, the handler of every write verb
(EDIT, CREATE, REWRITE, DELETE) for a context that applies one action on its
own. The step machine groups the write actions of a reply per file and calls
the Applier once per reply; a handler that
runs alone builds an Applier for its one action from the ToolContext, so
both paths share the matching, the per-file atomicity, the confirmations,
dry run, the undo record and redaction.
"""

from __future__ import annotations

import os
from pathlib import Path

from ulak.core.context.ignore import IgnoreRules
from ulak.core.textfile import Eol, TextFileStore
from ulak.core.types import EditFile, Hunk, ToolArgError, ToolSpec, UlakError
from ulak.platform.paths import long_path
from ulak.tools import single_path
from ulak.tools.context import ToolContext

# `[files] newline = "auto"` samples this many text files.
NEWLINE_SAMPLE_FILES = 200
# The walk for the sample stops after this many files of any kind, so that a
# repository of binaries does not make every CREATE list the whole tree.
_NEWLINE_WALK_FACTOR = 10


def parse_args(argument: str, body: str, hunks: tuple[Hunk, ...]) -> EditFile:
    path = single_path("EDIT", argument)
    if not hunks:
        raise ToolArgError(f"EDIT {path} needs at least one @@ SEARCH / @@ REPLACE section")
    return EditFile(path=path, hunks=tuple(hunks))


def newline_for(ctx: ToolContext) -> Eol:
    """The line ending of a created file: `[files] newline`, "auto" sampled."""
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
    usage="EDIT <path>",
    description=(
        "change a file: `@@ SEARCH`, the exact lines, `@@ REPLACE`, the new lines, further "
        "such pairs if needed, `@@ END`"
    ),
    parse_args=parse_args,
)

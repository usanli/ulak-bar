"""READ: send a whole file or a line range in the next request.

Grammar (docs/protocol.md section 1.2): `@@ READ <path>` or
`@@ READ <path> <start>-<end>`, lines 1-based and inclusive. Native tool
arguments are `path`, `start_line` and `end_line`.

The handler checks that the file can be sent; the context builder puts the
content of every `ok` READ into the next request (DESIGN.md 9.6). So the
result carries no content: its summary is the line count (`44 lines`,
`lines 10 to 40 of 44`), plus `; ignored for context by rule <rule>` for a
file the ignore rules exclude (DESIGN.md 9.2). Refusals give the reason as
the summary (a path policy rule, `missing`, `not_a_file`, `binary`,
`unsupported`, `out_of_range`) and the message, with the closest existing
paths for a policy rule or a missing file, as the detail (DESIGN.md 7.2).
"""

from __future__ import annotations

import os
import re
import stat
from collections.abc import Mapping
from typing import Any

from ulak.core.context.builder import MAX_OUTLINE_READ_BYTES
from ulak.core.textfile import TextFileError
from ulak.core.types import (
    Action,
    ActionResult,
    Hunk,
    PolicyRefusal,
    ReadFile,
    ToolArgError,
    ToolSpec,
)
from ulak.tools import (
    check_arguments,
    is_int,
    nonblank,
    take_token,
    text_int,
)
from ulak.tools.context import ToolContext, with_close_paths

_RANGE = re.compile(r"([0-9]+)[ \t]*-[ \t]*([0-9]+)")

JSON_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "properties": {
        "path": {"type": "string", "description": "File path relative to the repository root."},
        "start_line": {
            "type": "integer",
            "minimum": 1,
            "description": "First line to send (1-based). Give both lines or neither.",
        },
        "end_line": {
            "type": "integer",
            "minimum": 1,
            "description": "Last line to send (inclusive).",
        },
    },
    "required": ["path"],
    "additionalProperties": False,
}


def _line_range(start: int, end: int) -> tuple[int, int]:
    if start < 1:
        raise ToolArgError(f"READ line numbers start at 1, got {start}")
    if end < start:
        raise ToolArgError(f"READ range {start}-{end} ends before it starts")
    return (start, end)


def parse_args(argument: str, body: str, hunks: tuple[Hunk, ...]) -> ReadFile:
    path, rest, quoted = take_token(argument)
    if not path:
        raise ToolArgError("READ needs a path")
    if not rest:
        return ReadFile(path=path)
    match = _RANGE.fullmatch(rest)
    if match is None:
        hint = "" if quoted else "; a path containing spaces must be quoted"
        raise ToolArgError(
            f"READ expects <path> [<start>-<end>], got extra text {rest[:60]!r}{hint}"
        )
    start, end = text_int("READ", match[1]), text_int("READ", match[2])
    return ReadFile(path=path, line_range=_line_range(start, end))


def from_json(args: Mapping[str, Any]) -> ReadFile:
    check_arguments("READ", args, ("path", "start_line", "end_line"), ("path",))
    path = nonblank("READ", "path", args["path"])
    start = args.get("start_line")
    end = args.get("end_line")
    if start is None and end is None:
        return ReadFile(path=path)
    if not is_int(start) or not is_int(end):
        raise ToolArgError("READ: start_line and end_line must both be integers, or both absent")
    assert isinstance(start, int) and isinstance(end, int)
    return ReadFile(path=path, line_range=_line_range(start, end))


def to_json(action: Action) -> Mapping[str, Any]:
    assert isinstance(action, ReadFile)
    data: dict[str, Any] = {"path": action.path}
    if action.line_range is not None:
        data["start_line"], data["end_line"] = action.line_range
    return data


def _lines(count: int) -> str:
    return "1 line" if count == 1 else f"{count} lines"


def _kind_text(kind: str) -> str:
    if kind == "binary":
        return "a binary file"
    return "in an unsupported encoding (UTF-16 or UTF-32)"


def handle(action: Action, ctx: ToolContext) -> ActionResult:
    if not isinstance(action, ReadFile):
        raise TypeError(f"READ cannot handle {type(action).__name__}")
    shown = action.path.strip().replace("\\", "/")
    try:
        resolved = ctx.policies.path.resolve(action.path)
    except PolicyRefusal as refusal:
        detail = with_close_paths(str(refusal), shown, ctx.repository_files())
        return ctx.result(action, "refused", refusal.rule, detail)
    rel = resolved.rel
    try:
        status = os.stat(resolved.abs)
        if stat.S_ISDIR(status.st_mode):
            return ctx.result(
                action,
                "refused",
                "not_a_file",
                f"{rel} is a directory; use TREE to list it or FIND to search it",
            )
        if not stat.S_ISREG(status.st_mode):
            # A FIFO, socket or device: opening it can block or never end.
            return ctx.result(
                action,
                "refused",
                "not_a_file",
                f"{rel} is not a regular file; ulak reads files only",
            )
        if action.line_range is None and status.st_size > max(
            4 * ctx.files.max_chars + 4, MAX_OUTLINE_READ_BYTES
        ):
            # Classified in chunks, never read whole, as the builder does.
            kind = ctx.files.classify(rel)
            count = None
        else:
            text_file = ctx.files.read(rel)
            kind = text_file.kind
            count = len(text_file.lines)
    except FileNotFoundError:
        detail = with_close_paths(f"{rel} does not exist", rel, ctx.repository_files())
        return ctx.result(action, "refused", "missing", detail)
    except PolicyRefusal as refusal:
        return ctx.result(action, "refused", refusal.rule, str(refusal))
    except TextFileError as error:
        return ctx.result(action, "failed", error.reason, _message(error))
    except OSError as error:
        return ctx.result(action, "failed", "os_error", f"cannot read {rel}: {_os_text(error)}")
    if kind == "binary" or kind == "unsupported":
        return ctx.result(
            action, "refused", kind, f"{rel} is {_kind_text(kind)}; ulak reads text files only"
        )
    if action.line_range is not None:
        assert count is not None
        start, end = action.line_range
        if start > count:
            return ctx.result(
                action,
                "refused",
                "out_of_range",
                f"line range {start}-{end} does not start inside {rel}"
                f" ({_lines(count)}); ask for lines 1 to {count} at most",
            )
        if end > count:
            summary = f"lines {start} to {count} of {count} (the file ends at line {count})"
        else:
            summary = f"lines {start} to {end} of {count}"
    elif kind == "too_large":
        size_text = "" if count is None else f"{_lines(count)}, "
        summary = (
            f"{size_text}too large to send whole ([context] max_file_chars is"
            f" {ctx.files.max_chars}); its outline is sent, READ it in ranges"
        )
    elif count == 0:
        summary = "empty file"
    else:
        assert count is not None
        summary = _lines(count)
    decision = ctx.repo_map.rules.is_ignored(rel, False)
    if decision.ignored:
        summary += f"; ignored for context by rule {decision.rule}"
    return ctx.result(action, "ok", summary, resolved.warning or "")


def _message(error: TextFileError) -> str:
    return f"{error} {error.hint}" if error.hint else str(error)


def _os_text(error: OSError) -> str:
    return error.strerror or type(error).__name__


SPEC = ToolSpec(
    verb="READ",
    kind="single_line",
    action_type=ReadFile,
    modes=frozenset({"ask", "plan", "edit", "auto"}),
    description="Send a file, or lines start to end of it (1-based, inclusive), in the next request.",
    example="@@ READ src/app/util.py 10-40",
    json_schema=JSON_SCHEMA,
    parse_args=parse_args,
    handle=handle,
    from_json=from_json,
    to_json=to_json,
)

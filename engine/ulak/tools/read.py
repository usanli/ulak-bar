"""READ: send a file, a range of its lines or a named part of it in the next request.

Grammar: `@@ READ <path>`, `@@ READ <path> <start>-<end>` with lines 1-based
and inclusive, or `@@ READ <path> <name>` with the name of a definition
(`add`, `Shop.total`) or the title of a heading, page or sheet. A document
(core/documents.py) counts as the Markdown made from it.

The handler checks that the file can be sent; the text builder puts the
content of every `ok` READ into the next request. So the
result carries no content: its summary is the line count (`44 lines`,
`lines 10 to 40 of 44`), plus `; ignored for context by rule <rule>` for a
file the ignore rules exclude. Refusals give the reason as
the summary (a path policy rule, `missing`, `not_a_file`, `binary`,
`unsupported`, `out_of_range`) and the message, with the closest existing
paths for a policy rule or a missing file, as the detail.
"""

from __future__ import annotations

import dataclasses
import difflib
import os
import re
import stat
from collections.abc import Sequence

from ulak.core.context.parts import named, parts
from ulak.core.documents import DocumentError, is_document
from ulak.core.textfile import MAX_WHOLE_READ_BYTES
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
from ulak.tools import take_token, text_int
from ulak.tools.context import ToolContext, memory_hint, with_close_paths

_RANGE = re.compile(r"([0-9]+)[ \t]*-[ \t]*([0-9]+)")
# "Report 2024.docx" or "Report 2024.docx 1-20": the rest of a path that has spaces.
_FILE_END = re.compile(r"\.\w{1,8}(?:\s+[0-9]+-[0-9]+)?$")


def _line_range(start: int, end: int) -> tuple[int, int]:
    if start < 1:
        raise ToolArgError(f"READ line numbers start at 1, got {start}")
    if end < start:
        raise ToolArgError(f"READ range {start}-{end} ends before it starts")
    return (start, end)


def parse_args(argument: str, body: str, hunks: tuple[Hunk, ...]) -> ReadFile:
    path, rest, _ = take_token(argument)
    if not path:
        raise ToolArgError("READ needs a path")
    if not rest:
        return ReadFile(path=path)
    match = _RANGE.fullmatch(rest)
    if match is None:
        if rest[0].isdigit() and not _FILE_END.search(rest):
            raise ToolArgError(f"READ expects <path> [<from>-<to> | <name>], got {rest[:60]!r}")
        return ReadFile(path=path, part=rest)
    start, end = text_int("READ", match[1]), text_int("READ", match[2])
    return ReadFile(path=path, line_range=_line_range(start, end))


def _lines(count: int) -> str:
    return "1 line" if count == 1 else f"{count} lines"


def _kind_text(kind: str) -> str:
    if kind == "binary":
        return "a binary file"
    return "in an unsupported encoding (UTF-16 or UTF-32)"


def handle(action: Action, ctx: ToolContext) -> ActionResult:
    if not isinstance(action, ReadFile):
        raise TypeError(f"READ cannot handle {type(action).__name__}")
    if action.part:
        action = _unquoted(action, ctx)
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
        document = is_document(rel)
        whole = action.line_range is None and not action.part
        if whole and not document and status.st_size > max(
            4 * ctx.files.max_chars + 4, MAX_WHOLE_READ_BYTES
        ):
            # Classified in chunks, never read whole, as the builder does.
            kind = ctx.files.classify(rel)
            count = None
        else:
            text_file = ctx.files.read_shown(rel)
            kind = text_file.kind
            count = len(text_file.lines)
            if action.part and kind in ("text", "too_large"):
                return _named(action, ctx, rel, text_file.lines)
    except DocumentError as error:
        return ctx.result(action, "failed", "", f"{rel} cannot be read: {error}")
    except FileNotFoundError:
        missing = f"{rel} does not exist"
        if action.part:
            missing += "; put a path that has spaces in quotes"
        detail = with_close_paths(missing, rel, ctx.repository_files())
        detail += memory_hint(rel, "READ", ctx.memory.enabled)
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
            f" {ctx.files.max_chars}); what it holds is sent, READ it in parts"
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


def _unquoted(action: ReadFile, ctx: ToolContext) -> ReadFile:
    """`action` with the whole path when its spaces were written without quotes."""
    words = action.part.split()
    for count in range(len(words) + 1):
        path = " ".join([action.path, *words[:count]])
        try:
            if not ctx.policies.path.resolve(path).abs.is_file():
                continue
        except (PolicyRefusal, OSError):
            continue
        rest = " ".join(words[count:])
        match = _RANGE.fullmatch(rest)
        if match is None:
            return dataclasses.replace(action, path=path, part=rest)
        start, end = int(match[1][:18]), int(match[2][:18])
        if 1 <= start <= end:
            return dataclasses.replace(action, path=path, part="", line_range=(start, end))
    return action


def _named(action: ReadFile, ctx: ToolContext, rel: str, lines: Sequence[str]) -> ActionResult:
    """The lines of the part the command names; the rest goes on as a range."""
    found = named(rel, lines, action.part)
    if not found:
        names = [part.name for part in parts(rel, lines)]
        close = difflib.get_close_matches(action.part, names, n=5, cutoff=0.5)
        detail = f"{rel} defines no {action.part!r}"
        if close:
            detail += f"; close: {', '.join(dict.fromkeys(close))}"
        elif names:
            detail += "; FIND it, or READ the file"
        return ctx.result(action, "refused", "no_such_part", ctx.redact(detail))
    # Of several, the one that is furthest out: a function rather than a method.
    part = min(found, key=lambda p: (len(lines[p.end - 1]) - len(lines[p.end - 1].lstrip()), p.start))
    others = ", ".join(f"{p.start}-{p.end}" for p in found if p is not part)
    ranged = dataclasses.replace(action, line_range=(part.start, part.end))
    note = f"The name is also at lines {others}." if others else ""
    summary = f"lines {part.start} to {part.end} of {len(lines)}"
    return ctx.result(ranged, "ok", summary, note)


def _message(error: TextFileError) -> str:
    return f"{error} {error.hint}" if error.hint else str(error)


def _os_text(error: OSError) -> str:
    return error.strerror or type(error).__name__


SPEC = ToolSpec(
    verb="READ",
    kind="single_line",
    action_type=ReadFile,
    modes=frozenset({"ask", "plan", "edit", "auto"}),
    usage="READ <path> [<from>-<to> | <name>]",
    description=(
        "send a file, only those lines of it, or only the function, class or heading of that "
        "name. Word, Excel, PowerPoint, PDF, Outlook and EPUB files and ZIP archives come as "
        "Markdown; they cannot be edited. Of a long file you get what it holds, then ask for parts"
    ),
    parse_args=parse_args,
    handle=handle,
)

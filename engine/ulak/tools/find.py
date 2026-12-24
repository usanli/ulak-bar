"""FIND: search files with a regular expression.

Grammar (docs/protocol.md section 1.2): `@@ FIND <scope> <regex>`. The first
token is the scope, `.` or a glob such as `src/**/*.py`; the rest of the line
is a Python regular expression. The regex is compiled by the handler, which
reports a bad one as `refused`; parsing never touches the file system.

The scope (DESIGN.md 9.2 and 11.1). A scope without wildcards (`*`, `?`,
`[`) is a path: `PathPolicy.resolve` checks it, and it names one file or a
directory whose files are all searched. A glob is checked by the same
rules before any file is listed: the text rules (`no_nul`,
`relative_only`, `no_parent`, `no_streams`) on the whole glob, and
`PathPolicy.resolve` on the directory before the first wildcard, from
which the walk starts. A glob selects a file when the glob matches the
file's path or the path of a directory above it; `*`, `?` and `[...]` stay
within a segment and `**` crosses `/`. A glob without `/` (a trailing one
aside) is matched against names at any depth (`*.py` finds `src/a.py`), as
in `.gitignore`; a glob with one is anchored at the root, also when the
`/` only follows a leading `.` (`./*.py` finds `a.py`, not `src/a.py`); a
trailing `/` matches directories only. Case is ignored on Windows and
macOS, as the ignore rules do. A refused scope lists the closest existing
files and directories in the detail (DESIGN.md 7.2); a path scope that does
not exist is `ok` with no matches and lists them in the summary.

Braces are not glob syntax here: `{` and `}` match only themselves, so
`src/**/*.{ts,tsx}` selects nothing in an ordinary tree. A scope with a
`{a,b}` group outside a `[...]` class that selects no file gets
`BRACE_SCOPE_NOTE` as its summary, which tells the model to send one FIND
per extension (Windows trial, docs/protocol.md 1.2). When the start
directory is ignored or a directory link, that note is left out: the
reason given is the real one, and splitting the FIND would not help.

Which files: those `IgnoreRules.walk` lists below the start directory
(never ignored, secret or protected-directory files, no directory links),
at most `[context] max_files`, that the path policy also accepts (so
`ulak.toml` is not searched), that are text, and not over the size the
context builder reads whole. The policy check is the one
`TextFileStore.read` makes, so each file is resolved once (PLAN.md task
M4.4). A scope that names an ignored file or directory searches nothing
and says which rule ignores it.

Matching runs line by line on the redacted text of each file, so a
pattern can neither match nor reveal a secret value (a search that hits
only inside a secret finds nothing), and a pattern that matches the
redacted text (`REDACTED`) finds the lines READ would show with it.
Results are `path:line: text`, line numbers as READ counts them (only a
placeholder this redaction put in for a value of several lines advances
the count by that value's line breaks; placeholder text already in the
file does not), at most `[context] find_max_results`; a long line is cut
to a window around the first match. In `[redact] mode = "block"` a
matching line that holds a placeholder for a detected secret is left out
and counted in the summary, since block mode sends no placeholder (ADR
0011).

Limit: Python's `re` has no timeout, so a pathological pattern on a long
line can take a long time.
"""

from __future__ import annotations

import os
import re
import sys
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

from ulak.core.context.builder import MAX_OUTLINE_READ_BYTES
from ulak.core.context.ignore import _is_link
from ulak.core.policy import _glob_to_regex
from ulak.core.redact.redactor import PLACEHOLDER_RE
from ulak.core.types import (
    Action,
    ActionResult,
    FindInFiles,
    Hunk,
    PolicyRefusal,
    ToolArgError,
    ToolSpec,
    UlakError,
    default_from_json,
)
from ulak.platform.paths import long_path, strip_decoration
from ulak.tools import nonblank, take_token
from ulak.tools.context import ToolContext, with_close_paths
from ulak.tools.tree import _directories

# Characters of a matching line shown in a result (a window around the match).
MAX_HIT_CHARS = 300
# Characters shown before the match when a long line is cut.
HIT_LEAD_CHARS = 60

_CASE_INSENSITIVE = sys.platform in ("win32", "darwin")
_PRECOMPOSE = sys.platform == "darwin"
_WILDCARD = re.compile(r"[*?\[]")
_DRIVE = re.compile(r"[A-Za-z]:(?:/|$)")

_Kind = Literal["dir", "file", "link", "missing"]

# The summary of a FIND whose scope contains a brace and selects no file.
BRACE_SCOPE_NOTE = (
    "no file matches the scope; brace expansion such as {ts,tsx} is not supported, "
    "use one FIND per extension"
)

JSON_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "properties": {
        "scope": {
            "type": "string",
            "description": (
                "'.' for the whole repository or a glob such as src/**/*.py; "
                "braces such as {a,b} are not expanded."
            ),
        },
        "pattern": {"type": "string", "description": "Python regular expression."},
    },
    "required": ["pattern"],
    "additionalProperties": False,
}


def parse_args(argument: str, body: str, hunks: tuple[Hunk, ...]) -> FindInFiles:
    scope, pattern, _ = take_token(argument)
    if not scope:
        raise ToolArgError("FIND expects <scope> <regex>, for example: @@ FIND . def main")
    if not pattern:
        raise ToolArgError(
            "FIND expects <scope> <regex>; the scope comes first, use . for the whole repository"
        )
    return FindInFiles(scope=scope, pattern=pattern)


def from_json(args: Mapping[str, Any]) -> FindInFiles:
    # The default conversion would accept a missing pattern as "", a regex that
    # matches every line; the text grammar cannot produce one.
    action = default_from_json(args, action_type=FindInFiles)
    assert isinstance(action, FindInFiles)
    if "pattern" not in args:
        raise ToolArgError("FIND: missing argument pattern")
    return FindInFiles(
        scope=nonblank("FIND", "scope", action.scope),
        pattern=nonblank("FIND", "pattern", action.pattern),
    )


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text) if _PRECOMPOSE else text


def _key(name: str) -> str:
    return _nfc(name).casefold() if _CASE_INSENSITIVE else name


def _glob_matcher(glob: str, dir_only: bool, by_name: bool) -> Callable[[str], bool]:
    """Whether a file path (`/` separated) is selected by `glob` (see the module docstring).

    `by_name`: the glob as written had no `/` (a trailing one aside), so it
    matches a name at any depth; otherwise it matches paths from the root.
    """
    flags = re.IGNORECASE | re.DOTALL if _CASE_INSENSITIVE else re.DOTALL
    regex = re.compile(_glob_to_regex(_nfc(glob)), flags)

    def selected(rel: str) -> bool:
        segments = _nfc(rel).split("/")
        last = len(segments) - 1 if dir_only else len(segments)
        if by_name:
            return any(regex.fullmatch(name) for name in segments[:last])
        return any(regex.fullmatch("/".join(segments[:end])) for end in range(1, last + 1))

    return selected


class _Scope:
    """A checked scope: the start path, and the glob below it (None for a path)."""

    def __init__(self, rel: str, selected: Callable[[str], bool] | None) -> None:
        self.rel = rel  # "." or a normalised relative path, as the policy returned it
        self.selected = selected


def _scope(raw: str, ctx: ToolContext) -> _Scope:
    """Check `raw` through the path policy; raise PolicyRefusal like the policy does."""
    policy = ctx.policies.path
    text = strip_decoration(raw)
    if not _WILDCARD.search(text):
        return _Scope(policy.resolve(text).rel, None)
    shown = repr(text if len(text) <= 120 else text[:117] + "...")
    if "\x00" in text:
        raise PolicyRefusal(f"scope {shown} contains a NUL character", rule="no_nul")
    text = text.replace("\\", "/")
    if text.startswith(("/", "~")) or _DRIVE.match(text):
        raise PolicyRefusal(
            f"scope {shown} is not relative to the repository root", rule="relative_only"
        )
    raw_segments = text.split("/")
    if ".." in raw_segments:
        raise PolicyRefusal(f"scope {shown} contains a '..' segment", rule="no_parent")
    if any(":" in segment for segment in raw_segments):
        raise PolicyRefusal(
            f"scope {shown} contains ':' (an alternate data stream on Windows)",
            rule="no_streams",
        )
    segments = [s for s in raw_segments if s not in ("", ".")]
    first = next(i for i, s in enumerate(segments) if _WILDCARD.search(s))
    base = policy.resolve("/".join(segments[:first]) or ".")
    # Anchoring is decided on the glob as written, before `.` and empty
    # segments are dropped, so that `./*.py` stays at the root.
    by_name = "/" not in text.rstrip("/")
    return _Scope(base.rel, _glob_matcher("/".join(segments), text.endswith("/"), by_name))


def _locate(root: Path, rel: str) -> tuple[list[str], _Kind]:
    """The on-disk names of `rel` and what it is.

    A segment is matched exactly, else case-insensitively on Windows and
    macOS. A link or junction to a directory stops the search (`link`); a
    link to a file is a `file` (the policy has checked where it leads).
    """
    if rel == ".":
        return [], "dir"
    parts: list[str] = []
    segments = rel.split("/")
    for index, segment in enumerate(segments):
        try:
            with os.scandir(long_path(root.joinpath(*parts))) as it:
                entries = sorted(it, key=lambda entry: entry.name)
            match = next((e for e in entries if e.name == segment), None)
            if match is None:
                key = _key(segment)
                match = next((e for e in entries if _key(e.name) == key), None)
            if match is None:
                return parts, "missing"
            parts.append(match.name)
            last = index == len(segments) - 1
            if _is_link(match):
                if last and os.path.isfile(long_path(root.joinpath(*parts))):
                    return parts, "file"
                return parts, "link"
            if match.is_dir(follow_symlinks=False):
                continue
            if last and match.is_file(follow_symlinks=False):
                return parts, "file"
            return parts, "missing"
        except OSError:
            return parts, "missing"
    return parts, "dir"


def _shorten(line: str, match: re.Match[str]) -> str:
    if len(line) <= MAX_HIT_CHARS:
        return line
    start = max(0, match.start() - HIT_LEAD_CHARS)
    end = start + MAX_HIT_CHARS
    head = "..." if start else ""
    tail = "..." if end < len(line) else ""
    return head + line[start:end] + tail


def _count(number: int, singular: str, plural: str) -> str:
    return f"{number} {singular if number == 1 else plural}"


class _Search:
    """The matching lines of a list of files, at most `cap`."""

    def __init__(
        self,
        ctx: ToolContext,
        regex: re.Pattern[str],
        cap: int,
        *,
        sizes: Mapping[str, int] | None = None,
    ) -> None:
        self.ctx = ctx
        self.regex = regex
        self.cap = cap
        self.hits: list[str] = []
        self.files: set[str] = set()
        self.more = False
        self.too_large = 0
        self.unreadable = 0
        self.withheld = 0
        self.limit = max(4 * ctx.files.max_chars + 4, MAX_OUTLINE_READ_BYTES)
        # The walk's lstat sizes of plain regular files: no stat of its own.
        self.sizes = sizes if sizes is not None else {}

    def run(self, paths: Sequence[str]) -> None:
        for rel in paths:
            self._file(rel)
            if self.more:
                return

    def _file(self, rel: str) -> None:
        # The policy check that leaves out refused paths and names it would
        # read as another path is the one `read` makes; only a file that is
        # not read is checked separately, so each file is resolved once.
        ctx = self.ctx
        try:
            size = self.sizes.get(rel)
            if size is None:
                size = os.stat(long_path(ctx.root / rel)).st_size
            if size > self.limit:
                if self._searchable(rel):
                    self.too_large += 1
                return
            text_file = ctx.files.read(rel)
        except PolicyRefusal:
            return
        except (OSError, UlakError):
            if self._searchable(rel):
                self.unreadable += 1
            return
        if text_file.path != rel or text_file.kind not in ("text", "too_large"):
            return
        # Search the redacted text, so that a pattern cannot probe a secret.
        # Every file is redacted, also one whose clear text has no match: a
        # pattern may match only the placeholder text the model is shown.
        search = self.regex.search
        original = "\n".join(text_file.lines)
        redacted = ctx.redactor.redact(original, text_file.path).text
        for number, line in _numbered(original, redacted, ctx):
            match = search(line)
            if match is None:
                continue
            if ctx.withhold_blocked(line) != line:
                self.withheld += 1
                continue
            if len(self.hits) >= self.cap:
                self.more = True
                return
            self.hits.append(f"{text_file.path}:{number}: {_shorten(line, match)}")
            self.files.add(text_file.path)

    def _searchable(self, rel: str) -> bool:
        """True when the policy accepts `rel` as it is (no refusal, no other name)."""
        try:
            return self.ctx.policies.path.resolve(rel).rel == rel
        except PolicyRefusal:
            return False


def _numbered(original: str, redacted: str, ctx: ToolContext) -> list[tuple[int, str]]:
    """The lines of `redacted` with the numbers of the lines they start on in `original`.

    `redacted` is `original` with some spans replaced by placeholders and
    is otherwise identical, so walking both in step tells a placeholder
    this redaction put in (its value is at that place in `original`) from
    placeholder text the file already held (left whole by the redactor).
    Only the first kind advances the count, by its value's line breaks.
    """
    lines = redacted.split("\n")
    extra = [0] * len(lines)
    if "__REDACTED_" in redacted:
        source = previous = line_index = 0
        for match in PLACEHOLDER_RE.finditer(redacted):
            line_index += redacted.count("\n", previous, match.start())
            source += match.start() - previous
            previous = match.end()
            token = match.group()
            if original.startswith(token, source):
                source += len(token)
                continue
            value = ctx.redactor.restore(token).text
            source += len(value)
            extra[line_index] += value.count("\n")
    numbered: list[tuple[int, str]] = []
    number = 1
    for index, line in enumerate(lines):
        numbered.append((number, line))
        number += 1 + extra[index]
    return numbered


def _has_brace_group(scope: str) -> bool:
    """True when `scope` has a `{...,...}` group outside a `[...]` class.

    Classes are skipped as `_glob_to_regex` reads them (a `]` right after
    `[`, `[!` or `[^` is part of the class); an unclosed `[` is literal.
    """
    i = 0
    n = len(scope)
    while i < n:
        c = scope[i]
        if c == "[":
            j = i + 1
            if j < n and scope[j] in "!^":
                j += 1
            if j < n and scope[j] == "]":
                j += 1
            end = scope.find("]", j)
            if end != -1:
                i = end + 1
                continue
        elif c == "{":
            end = scope.find("}", i + 1)
            if end == -1:
                return False
            if "," in scope[i + 1 : end]:
                return True
        i += 1
    return False


def _listed(
    ctx: ToolContext,
    scope: _Scope,
    notes: list[str],
    *,
    stats: dict[str, os.stat_result] | None = None,
) -> tuple[list[str], bool]:
    """The files to search for `scope`, and whether a note already explains none.

    `notes` gets what the summary must say. The flag is True when the start
    directory is a link or ignored, so that no other reason is added.
    `stats` receives the walk's lstat of each plain regular file found.
    """
    rules = ctx.repo_map.rules
    parts, kind = _locate(ctx.root, scope.rel)
    shown = "/".join(parts) or "."
    if kind == "missing":
        message = f"{scope.rel} does not exist"
        notes.append(with_close_paths(message, scope.rel, _existing_paths(ctx)))
        return [], False
    if kind == "link":
        notes.append(f"{shown} is a link to a directory, which FIND does not follow")
        return [], True
    decision = rules.is_ignored(shown, kind == "dir")
    if decision.ignored:
        notes.append(f"{shown} is ignored for context by rule {decision.rule}")
        return [], True
    if kind == "file":
        if scope.selected is not None and not scope.selected(shown):
            return [], False
        return [shown], False
    max_files = ctx.config.context.max_files
    walked, truncated = rules.walk(ctx.root, max_files, start=parts, stats=stats)
    if truncated:
        notes.append(f"only the first {max_files} files were searched ([context] max_files)")
    # The path policy is applied when each file is searched (`_Search`).
    if scope.selected is None:
        return walked, False
    return [rel for rel in walked if scope.selected(rel)], False


def _existing_paths(ctx: ToolContext) -> list[str]:
    """The files the model may name and their directories, for close-path suggestions."""
    files = ctx.repository_files()
    return [*_directories(files), *files]


def handle(action: Action, ctx: ToolContext) -> ActionResult:
    if not isinstance(action, FindInFiles):
        raise TypeError(f"FIND cannot handle {type(action).__name__}")
    try:
        regex = re.compile(action.pattern)
    except (re.error, RecursionError, OverflowError, ValueError) as error:
        return ctx.result(
            action,
            "refused",
            "invalid_regex",
            f"{action.pattern!r} is not a valid Python regular expression: {error}",
        )
    try:
        scope = _scope(action.scope, ctx)
    except PolicyRefusal as refusal:
        wanted = strip_decoration(action.scope).replace("\\", "/")
        detail = with_close_paths(str(refusal), wanted, _existing_paths(ctx))
        return ctx.result(action, "refused", refusal.rule, detail)
    notes: list[str] = []
    stats: dict[str, os.stat_result] = {}
    try:
        paths, explained = _listed(ctx, scope, notes, stats=stats)
    except OSError as error:
        reason = error.strerror or type(error).__name__
        return ctx.result(action, "failed", "os_error", f"cannot list {scope.rel}: {reason}")
    cap = ctx.config.context.find_max_results
    search = _Search(ctx, regex, cap, sizes={rel: st.st_size for rel, st in stats.items()})
    search.run(paths)
    if search.more:
        summary = f"first {cap} matches; there are more, narrow the scope or the pattern"
    elif search.hits:
        matches = _count(len(search.hits), "match", "matches")
        summary = f"{matches} in {_count(len(search.files), 'file', 'files')}"
    elif not paths and not explained and _has_brace_group(action.scope):
        summary = BRACE_SCOPE_NOTE
    else:
        summary = "no matches"
    if search.too_large:
        files = _count(search.too_large, "file", "files")
        notes.append(f"{files} over {search.limit // (1024 * 1024)} MiB not searched")
    if search.unreadable:
        notes.append(f"{_count(search.unreadable, 'file', 'files')} could not be read")
    if search.withheld:
        lines = _count(search.withheld, "matching line", "matching lines")
        notes.append(f"{lines} withheld (a detected secret, [redact] mode is block)")
    summary = "; ".join([summary, *notes])
    return ctx.result(action, "ok", summary, "\n".join(search.hits))


SPEC = ToolSpec(
    verb="FIND",
    kind="single_line",
    action_type=FindInFiles,
    modes=frozenset({"ask", "plan", "edit", "auto"}),
    description=(
        "Search files: the scope is . or a glob (braces such as {a,b} are not expanded, "
        "so send one FIND per extension), the rest of the line a Python regex."
    ),
    example=r"@@ FIND src/**/*.py def \w+_helper",
    json_schema=JSON_SCHEMA,
    parse_args=parse_args,
    handle=handle,
    from_json=from_json,
)

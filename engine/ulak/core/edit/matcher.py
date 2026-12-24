"""Matching ladder (DESIGN.md section 7.3, ADR 0006).

`find` locates the SEARCH lines of one hunk in the current file lines. It
tries three levels in order (exact, trailing whitespace ignored, leading
whitespace relaxed with one common prefix); the first level that finds
anything decides, and more than one position at that level is a refusal
(`ambiguous`), never a choice. When no level finds anything the ladder
diagnoses why: the REPLACE is already there, the chat converted quotes or
escaped HTML, or the text is simply not there (with the closest region).
Only a `not_found` result runs the ladder a second time with the blank
lines at both ends of the SEARCH trimmed (the "blank pass").

Similarity ratios (`difflib`) are used only to describe a `not_found`
failure. They never select a position to edit.

Lines are compared as given: they carry no terminators, and normalising
the file lines the way docs/protocol.md 1.6 normalises the reply is the
caller's job.
"""

from __future__ import annotations

import difflib
import heapq
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal, TypeAlias, get_args

FailureReason: TypeAlias = Literal[
    "ambiguous",
    "not_found",
    "already_applied",
    "indentation_style_mismatch",
    "indentation_inconsistent",
    "indentation_lost",
    "quotes_converted",
    "html_escaped",
    "overlapping",
]

FAILURE_REASONS: tuple[str, ...] = get_args(FailureReason)

# DESIGN.md section 7.3, flattened blocks. The exact text is part of the
# design; tests compare it.
INDENTATION_LOST_MESSAGE = (
    "the block arrived without indentation; resend it inside a four-backtick fence"
)

# How many lines of the closest region a not_found failure carries.
CLOSEST_LINES_MAX = 12

# The closest-region search compares at most this many windows in full, so
# that describing a refusal cannot take long on a large or repetitive file.
_CLOSEST_CANDIDATES = 32
# Character ratios look at most at this many characters of a line.
_CHAR_LIMIT = 200
# Tokens for preselecting windows: words, and single punctuation characters.
_TOKEN = re.compile(r"\w+|[^\w\s]")

# Leading characters of a line that the `@@` escape treats as blanks: the
# blanks of a sentinel line plus what the reply normalisation of
# docs/protocol.md 1.6 removes or turns into a space. The codec's
# `escape_content_line` and `unescape_body_line` use the same class, so the
# escape and the unescape are inverses.
ESCAPE_LEAD = "[ \t\u00a0\u200b\u200c\u200d\ufeff]*"
_AT_LINE = re.compile(f"^{ESCAPE_LEAD}(?=@@)")
_NORMALISED = str.maketrans(
    {"\u200b": None, "\u200c": None, "\u200d": None, "\ufeff": None, "\u00a0": " "}
)

_CURLY_QUOTES = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"'})
_HTML_ENTITY = re.compile(r"&(lt|gt|amp);")
_HTML_CHARS = {"lt": "<", "gt": ">", "amp": "&"}


@dataclass(frozen=True)
class Match:
    start: int  # 0-based line index in the file
    end: int  # exclusive
    level: int  # 1, 2 or 3
    reindent: str  # prefix added ("" if none) to REPLACE lines
    dedent: int  # characters removed from the start of REPLACE lines
    blank_pass: bool  # matched only after the blank-line pass


@dataclass(frozen=True)
class MatchFailure:
    reason: FailureReason
    # 1-based start lines for ambiguous; the single start for already_applied.
    candidates: tuple[int, ...]
    # 1-based first line of the closest region, for not_found (None when the
    # file is empty).
    closest_start: int | None
    # Up to twelve lines of the closest region, escaped per the @@ rule.
    closest_lines: tuple[str, ...]
    first_diff: str  # "expected: `...` / actual: `...`" for not_found
    detail: str  # one sentence for the result line


def escape_at_line(line: str) -> str:
    """Escape one file line for the model (docs/protocol.md 1.4).

    A line whose first non-blank characters are `@@` gets one more `@` in
    front of them, so `@@ END` becomes `@@@ END` and `  @@@ x` becomes
    `  @@@@ x`. Other lines are returned unchanged.

    "Blank" is `ESCAPE_LEAD`, the class the parser's `unescape_body_line`
    uses, so that the parser removes exactly the `@` added here: a form
    feed or an ideographic space before `@@` is not blank, and such a line
    is not escaped (it is not a sentinel line either). A zero-width
    character before or between the two `@` signs disappears in the
    parser's normalisation (docs/protocol.md 1.6), so a line is also
    escaped when its normalised form needs it, with the extra `@` in front
    of the first `@`.
    """
    match = _AT_LINE.match(line)
    if match is not None:
        return line[: match.end()] + "@" + line[match.end() :]
    if "@" not in line or _AT_LINE.match(line.translate(_NORMALISED)) is None:
        return line
    at = line.index("@")
    return line[:at] + "@" + line[at:]


def trim_blank_lines(
    search_lines: Sequence[str], replace_lines: Sequence[str]
) -> tuple[list[str], list[str]]:
    """The SEARCH and REPLACE of the blank pass (DESIGN.md section 7.3).

    The SEARCH loses its `n` leading and `m` trailing blank lines; the
    REPLACE loses `min(n, r)` leading and `min(m, s)` trailing blank lines,
    where `r` and `s` are its own counts. A caller that applies a match with
    `blank_pass=True` must pass the REPLACE returned here to `apply_match`.
    """
    search = list(search_lines)
    replace = list(replace_lines)
    n = _leading_blank(search)
    if n == len(search):
        # No non-blank line: nothing to trim against (find refuses this).
        return search, replace
    m = _leading_blank(search[::-1])
    trimmed_search = search[n : len(search) - m]
    trimmed_replace = replace[min(n, _leading_blank(replace)) :]
    drop = min(m, _leading_blank(trimmed_replace[::-1]))
    trimmed_replace = trimmed_replace[: len(trimmed_replace) - drop]
    return trimmed_search, trimmed_replace


def find(
    file_lines: Sequence[str], search_lines: Sequence[str], replace_lines: Sequence[str]
) -> Match | MatchFailure:
    """Locate one hunk (DESIGN.md section 7.3).

    Raises ValueError when the SEARCH has no non-blank line; the parser
    refuses such a hunk as `malformed` before it reaches the matcher.
    """
    file = list(file_lines)
    search = list(search_lines)
    replace = list(replace_lines)
    if all(_is_blank(line) for line in search):
        raise ValueError("the SEARCH has no non-blank line")
    trimmed_search, trimmed_replace = trim_blank_lines(search, replace)
    blank_pass = len(trimmed_search) != len(search)
    # When the blank pass would replace a not_found result, the first run
    # does not describe it (the closest region is the costly part).
    result = _ladder(file, search, replace, blank_pass=False, describe=not blank_pass)
    if blank_pass and isinstance(result, MatchFailure) and result.reason == "not_found":
        result = _ladder(file, trimmed_search, trimmed_replace, blank_pass=True, describe=True)
    return result


def reindent(lines: Sequence[str], match: Match) -> list[str]:
    """Apply the match's indentation change to REPLACE lines.

    Non-blank lines get `match.reindent` in front, or lose their first
    `match.dedent` characters. Blank lines (empty or whitespace only) are
    returned unchanged, as they are exempt from the level 3 rules. Raises
    ValueError when a non-blank line does not start with `match.dedent`
    whitespace characters; `find` never returns such a match.
    """
    result: list[str] = []
    for line in lines:
        if _is_blank(line):
            result.append(line)
            continue
        if match.dedent:
            removed = line[: match.dedent]
            if len(removed) < match.dedent or removed.strip():
                raise ValueError(f"line does not start with {match.dedent} whitespace characters")
            line = line[match.dedent :]
        result.append(match.reindent + line)
    return result


def apply_match(
    file_lines: Sequence[str], match: Match, replace_lines: Sequence[str]
) -> tuple[list[str], list[int | None]]:
    """Replace the matched region with the re-indented REPLACE lines.

    Returns the new lines and the line map: for each new line the index of
    the original line whose terminator it keeps, or None for a replaced or
    inserted line (DESIGN.md section 7.4). For a match with
    `blank_pass=True`, `replace_lines` must be the trimmed REPLACE from
    `trim_blank_lines`.
    """
    if not 0 <= match.start <= match.end <= len(file_lines):
        raise ValueError(
            f"match region {match.start} to {match.end} is outside a file of "
            f"{len(file_lines)} lines"
        )
    new_part = reindent(replace_lines, match)
    new_lines = [*file_lines[: match.start], *new_part, *file_lines[match.end :]]
    line_map: list[int | None] = [
        *range(match.start),
        *([None] * len(new_part)),
        *range(match.end, len(file_lines)),
    ]
    return new_lines, line_map


def closest_region(
    file_lines: Sequence[str], search_lines: Sequence[str]
) -> tuple[int, tuple[str, ...], str]:
    """Describe where the SEARCH comes closest to the file.

    Returns the 1-based start of the closest window of `len(search_lines)`
    lines, up to twelve lines of it escaped per the `@@` rule, and the
    first differing pair as "expected: `...` / actual: `...`". For an empty
    file the start is 1 and there are no lines. Raises ValueError when the
    SEARCH has no non-blank line, as `find` does.
    """
    if all(_is_blank(line) for line in search_lines):
        raise ValueError("the SEARCH has no non-blank line")
    start, _, diff = _closest(list(file_lines), list(search_lines))
    region = file_lines[start : start + min(len(search_lines), CLOSEST_LINES_MAX)]
    return start + 1, tuple(escape_at_line(line) for line in region), diff


# The ladder.


def _ladder(
    file: list[str], search: list[str], replace: list[str], *, blank_pass: bool, describe: bool
) -> Match | MatchFailure:
    """One run of levels 1 to 3 and the diagnoses after them.

    With `describe` false a not_found result carries no closest region.
    """
    size = len(search)
    for level, key in ((1, _same), (2, str.rstrip)):
        starts = _positions(file, search, key)
        if len(starts) == 1:
            return Match(starts[0], starts[0] + size, level, "", 0, blank_pass)
        if starts:
            return _ambiguous(starts, level)
    starts = _positions(file, search, str.lstrip)
    if len(starts) > 1:
        return _ambiguous(starts, 3)
    if starts:
        return _level3(file, search, replace, starts[0], blank_pass)
    return _diagnose(file, search, replace, describe)


def _level3(
    file: list[str], search: list[str], replace: list[str], start: int, blank_pass: bool
) -> Match | MatchFailure:
    """Check the indentation rules for the single level 3 position."""
    region = file[start : start + len(search)]
    lines_text = _line_range(start, len(search))
    relation = _indentation(region, search)
    if isinstance(relation, str):
        if relation == "style":
            file_kind = _whitespace_kind(region, search, side=0)
            search_kind = _whitespace_kind(region, search, side=1)
            return _failure(
                "indentation_style_mismatch",
                f"the text matches {lines_text} only with different indentation: the "
                f"file uses {file_kind} and the SEARCH uses {search_kind}; copy the "
                "indentation exactly",
            )
        detail = (
            f"the text matches {lines_text} only with indentation that differs by no "
            "single common prefix; copy the indentation exactly"
        )
        if all(_lead(s) == "" for s in search if not _is_blank(s)):
            detail += (
                "; if the block lost its indentation in the chat, resend it inside "
                "a four-backtick fence"
            )
        return _failure("indentation_inconsistent", detail)
    more, prefix = relation
    if not more:
        for number, line in enumerate(replace, start=1):
            if not _is_blank(line) and not line.startswith(prefix):
                return _failure(
                    "indentation_inconsistent",
                    f"the file is indented {_describe(prefix)} less than the SEARCH at "
                    f"{lines_text}, but REPLACE line {number} does not start with that "
                    "indentation; copy the indentation of the file exactly",
                )
        return Match(start, start + len(search), 3, "", len(prefix), blank_pass)
    if prefix and all(_lead(s) == "" for s in search if not _is_blank(s)):
        replace_content = [line for line in replace if not _is_blank(line)]
        if len(replace_content) > 1 and all(_lead(line) == "" for line in replace_content):
            return _failure("indentation_lost", INDENTATION_LOST_MESSAGE)
    return Match(start, start + len(search), 3, prefix, 0, blank_pass)


def _indentation(region: list[str], search: list[str]) -> tuple[bool, str] | str:
    """The single prefix `d` relating file and SEARCH indentation.

    Returns (True, d) when the file is indented more, (False, d) when it is
    indented less, "style" when the two sides or `d` mix whitespace kinds,
    and "inconsistent" when no single `d` exists. Only non-blank lines
    count; a line is blank in the region exactly when it is blank in the
    SEARCH, because level 3 compared them after lstrip().
    """
    pairs = [(_lead(f), _lead(s)) for f, s in zip(region, search) if not _is_blank(s)]
    file_chars = set("".join(f for f, _ in pairs))
    search_chars = set("".join(s for _, s in pairs))
    if file_chars and search_chars and file_chars != search_chars:
        return "style"
    first_file, first_search = pairs[0]
    relation: tuple[bool, str] | None = None
    if first_file.endswith(first_search):
        prefix = first_file[: len(first_file) - len(first_search)]
        if all(f == prefix + s for f, s in pairs):
            relation = (True, prefix)
    if relation is None and first_search.endswith(first_file):
        prefix = first_search[: len(first_search) - len(first_file)]
        if all(s == prefix + f for f, s in pairs):
            relation = (False, prefix)
    if relation is None:
        return "inconsistent"
    prefix = relation[1]
    if prefix and set(prefix) not in ({" "}, {"\t"}):
        return "style"
    return relation


def _diagnose(
    file: list[str], search: list[str], replace: list[str], describe: bool
) -> MatchFailure:
    """Why levels 1 to 3 found nothing (DESIGN.md section 7.3)."""
    if sum(1 for line in replace if not _is_blank(line)) >= 2:
        occurrence = _occurrence(file, replace)
        if occurrence is not None:
            return MatchFailure(
                reason="already_applied",
                candidates=(occurrence + 1,),
                closest_start=None,
                closest_lines=(),
                first_diff="",
                detail=(
                    f"the REPLACE text is already present at line {occurrence + 1}; "
                    "nothing was changed"
                ),
            )
    # Only the SEARCH is mapped (DESIGN.md section 7.3): a file that holds
    # curly quotes the SEARCH typed straight is not_found, and first_diff
    # shows the real character.
    quoted = [line.translate(_CURLY_QUOTES) for line in search]
    if quoted != search:
        starts = _positions(file, quoted, _same)
        if starts:
            return _failure(
                "quotes_converted",
                f"the SEARCH matches {_line_list(starts)} only after replacing curly "
                "quotes with straight ones; the chat converted the quotes, so the "
                "REPLACE carries them too; resend the block inside a fenced code block",
            )
    unescaped = [_HTML_ENTITY.sub(lambda m: _HTML_CHARS[m.group(1)], line) for line in search]
    if unescaped != search:
        starts = _positions(file, unescaped, _same)
        if starts:
            return _failure(
                "html_escaped",
                f"the SEARCH matches {_line_list(starts)} only after replacing &lt;, "
                "&gt; and &amp; with the characters they stand for; the chat escaped "
                "the text; resend the block inside a fenced code block",
            )
    if not describe:
        return _failure("not_found", "search text not found")
    return _not_found(file, search)


def _occurrence(file: list[str], lines: list[str]) -> int | None:
    """The single position of `lines` under the level 1 to 3 rules, or None."""
    for key in (_same, str.rstrip):
        starts = _positions(file, lines, key)
        if starts:
            return starts[0] if len(starts) == 1 else None
    starts = _positions(file, lines, str.lstrip)
    if len(starts) != 1:
        return None
    region = file[starts[0] : starts[0] + len(lines)]
    if isinstance(_indentation(region, lines), str):
        return None
    return starts[0]


def _not_found(file: list[str], search: list[str]) -> MatchFailure:
    start, diff_index, first_diff = _closest(file, search)
    if not file:
        return MatchFailure(
            reason="not_found",
            candidates=(),
            closest_start=None,
            closest_lines=(),
            first_diff=first_diff,
            detail=(
                "search text not found; the file is empty; write its content with "
                "`@@ REWRITE <path>`"
            ),
        )
    window = file[start : start + len(search)]
    closest_lines = tuple(escape_at_line(line) for line in window[:CLOSEST_LINES_MAX])
    if diff_index < len(window):
        where = f"differs on line {start + diff_index + 1}"
    else:
        where = "ends before the search text does"
    if len(window) <= CLOSEST_LINES_MAX:
        step = "copy the SEARCH text exactly from the file lines below"
    else:
        # Only the first CLOSEST_LINES_MAX lines are attached; name the rest
        # so the model is not sent to lines it was not given.
        shown_end = start + CLOSEST_LINES_MAX
        step = (
            f"copy the SEARCH text exactly from the file: lines {start + 1} to {shown_end} "
            f"are shown below, `@@ READ <path> {shown_end + 1}-{start + len(window)}` "
            "shows the rest"
        )
    return MatchFailure(
        reason="not_found",
        candidates=(),
        closest_start=start + 1,
        closest_lines=closest_lines,
        first_diff=first_diff,
        detail=(
            f"search text not found. Closest region, {_line_range(start, len(window))}, "
            f"{where}; {step}"
        ),
    )


def _closest(file: list[str], search: list[str]) -> tuple[int, int, str]:
    """0-based start of the closest window, index of its first difference,
    and the first differing pair.

    Two stages keep the work bounded on large or repetitive files:

    1. Every window of `len(search)` lines gets a cheap key: how many of its
       non-blank lines occur in the SEARCH, then how many of its tokens
       (words and punctuation characters) occur in the SEARCH. Blank lines
       never count, so a stale SEARCH that shares only blank lines with the
       file does not make every window look alike. The best
       `_CLOSEST_CANDIDATES` windows by that key (earlier start first on a
       tie) go on.
    2. Those windows are ranked by
       `difflib.SequenceMatcher(None, window, search).ratio()` over whole
       lines (0 for a window without a shared non-blank line), then by the
       summed character ratios of the first twelve paired lines, the lines
       a failure shows. Remaining ties go to the earlier candidate.

    The ratios only describe a failure; they never select a match.
    """
    size = len(search)
    count = max(1, len(file) - size + 1)
    shared = {line for line in search if not _is_blank(line)}
    tokens = {token for line in search for token in _TOKEN.findall(line)}
    line_sums = [0]
    token_sums = [0]
    for line in file:
        line_sums.append(line_sums[-1] + (line in shared))
        token_sums.append(token_sums[-1] + sum(1 for t in _TOKEN.findall(line) if t in tokens))

    def cheap_key(start: int) -> tuple[int, int, int]:
        end = min(start + size, len(file))
        return (
            line_sums[start] - line_sums[end],
            token_sums[start] - token_sums[end],
            start,
        )

    candidates = heapq.nsmallest(_CLOSEST_CANDIDATES, range(count), key=cheap_key)
    # The default autojunk, as DESIGN.md section 7.3 calls it: in a SEARCH of
    # 200 or more lines, lines that occur in more than 1% of it (blank lines,
    # closing braces) cannot anchor a match, which keeps the ratio from
    # growing quadratically on repetitive text.
    by_lines = difflib.SequenceMatcher(None)
    by_lines.set_seq2(search)
    pairs: list[difflib.SequenceMatcher[str]] = []
    for expected in search[:CLOSEST_LINES_MAX]:
        # Lines are cut to _CHAR_LIMIT characters, so autojunk is not needed
        # to bound the work and would only make long lines score oddly.
        pair = difflib.SequenceMatcher(None, autojunk=False)
        pair.set_seq2(expected[:_CHAR_LIMIT])
        pairs.append(pair)
    best_start = candidates[0]
    best_score = (-1.0, -1.0)
    for start in candidates:
        window = file[start : start + size]
        line_ratio = 0.0
        if line_sums[min(start + size, len(file))] > line_sums[start]:
            by_lines.set_seq1(window)
            line_ratio = by_lines.ratio()
        score = (line_ratio, _char_score(window, pairs))
        if score > best_score:
            best_start, best_score = start, score
    window = file[best_start : best_start + size]
    for index, expected in enumerate(search):
        if index >= len(window):
            return (
                best_start,
                index,
                f"expected: `{escape_at_line(expected)}` / actual: end of file",
            )
        if window[index] != expected:
            actual = escape_at_line(window[index])
            return best_start, index, f"expected: `{escape_at_line(expected)}` / actual: `{actual}`"
    # Unreachable from find (an equal window would have matched at level 1).
    return best_start, len(window), ""


def _char_score(window: list[str], pairs: list[difflib.SequenceMatcher[str]]) -> float:
    """Sum of the character ratios of the paired lines; each matcher holds
    the first `_CHAR_LIMIT` characters of one SEARCH line."""
    total = 0.0
    for line, pair in zip(window, pairs):
        pair.set_seq1(line[:_CHAR_LIMIT])
        total += pair.ratio()
    return total


# Small helpers.


def _same(line: str) -> str:
    return line


def _is_blank(line: str) -> bool:
    return not line.strip()


def _lead(line: str) -> str:
    """The leading whitespace of a line."""
    return line[: len(line) - len(line.lstrip())]


def _leading_blank(lines: Sequence[str]) -> int:
    count = 0
    for line in lines:
        if not _is_blank(line):
            break
        count += 1
    return count


def _positions(file: list[str], search: list[str], key: Callable[[str], str]) -> list[int]:
    """Every 0-based start where `search` equals the file under `key`."""
    size = len(search)
    if size == 0 or size > len(file):
        return []
    wanted = [key(line) for line in search]
    keyed = [key(line) for line in file]
    first = wanted[0]
    return [
        start
        for start in range(len(file) - size + 1)
        if keyed[start] == first and keyed[start : start + size] == wanted
    ]


def _failure(reason: FailureReason, detail: str) -> MatchFailure:
    return MatchFailure(
        reason=reason,
        candidates=(),
        closest_start=None,
        closest_lines=(),
        first_diff="",
        detail=detail,
    )


def _ambiguous(starts: list[int], level: int) -> MatchFailure:
    numbers = tuple(start + 1 for start in starts)
    return MatchFailure(
        reason="ambiguous",
        candidates=numbers,
        closest_start=None,
        closest_lines=(),
        first_diff="",
        detail=(
            f"the search text matches {len(numbers)} places (level {level}), at lines "
            f"{', '.join(str(n) for n in numbers)}; include more lines to make it unique"
        ),
    )


def _line_range(start: int, size: int) -> str:
    """'line 4' or 'lines 4 to 9' for a 0-based start and a size."""
    if size <= 1:
        return f"line {start + 1}"
    return f"lines {start + 1} to {start + size}"


def _line_list(starts: list[int]) -> str:
    numbers = [str(start + 1) for start in starts]
    if len(numbers) == 1:
        return f"at line {numbers[0]}"
    return f"at lines {', '.join(numbers)}"


def _describe(prefix: str) -> str:
    """'by 4 spaces' or 'by 1 tab'."""
    if set(prefix) == {"\t"}:
        unit = "tab" if len(prefix) == 1 else "tabs"
    else:
        unit = "space" if len(prefix) == 1 else "spaces"
    return f"by {len(prefix)} {unit}"


def _whitespace_kind(region: list[str], search: list[str], *, side: int) -> str:
    """Name the indentation characters of the file (side 0) or SEARCH (side 1)."""
    source = region if side == 0 else search
    chars = set("".join(_lead(line) for line, s in zip(source, search) if not _is_blank(s)))
    if not chars:
        return "no indentation"
    if chars == {" "}:
        return "spaces"
    if chars == {"\t"}:
        return "tabs"
    if chars == {" ", "\t"}:
        return "tabs and spaces"
    return "whitespace other than spaces and tabs"

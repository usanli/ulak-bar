"""Reversible secret redaction (DESIGN.md section 11.5, ADR 0011).

`Redactor.redact(text, origin)` replaces every secret it finds with a
placeholder `__REDACTED_<rule>_<n>__`, where `n` counts per rule from 1
within a session and the same original value always gets the same
placeholder. It works in two passes over the same input text:

1. Known originals: every original value already in the session map is
   found wherever it occurs, longest first, as a literal match; an
   occurrence that overlaps one of a longer original is skipped. This pass
   runs for every origin, including `allow_paths` and lines with an allow
   comment, so a value that was redacted once never leaves in the clear
   later. Placeholders already in the text are left whole.
2. Rules: the rule table of `rules.py` (and the entropy rule when enabled)
   runs on the input text as it was, not on the output of pass 1, so a
   short known original (a one-character URL password) can neither cut a
   later token apart nor remove a rule keyword. Each candidate passes
   `rules.accept_match`; candidates on a line with an allow comment,
   candidates that overlap a placeholder already in the input, and every
   candidate when `origin` matches an `allow_paths` glob are dropped. Rules
   named in `disabled` do not run.

The spans of both passes are then merged: spans that overlap become one
value, named after the rule candidate in it, so a rule match that contains
or touches a known original is replaced whole. Placeholder-shaped strings
that are in the input but not in the map (`__REDACTED_github_token_1__`
quoted in a test or a document) are reserved: no new value gets that
placeholder, so restoring never turns such a literal into a secret.

Lines longer than 2000 characters are scanned in 2000-character windows
that overlap by 1000. Windows only bound where a match may start; a match
is always judged against the full text: the window is searched with
`pos`/`endpos` on the whole string (so `\\b` and `^` see the real
neighbouring characters), and a match that ends at the window edge is
matched again from its start against the full text; when that fails, the
cut match is kept. A region that ends at the line break between a short
and a long line is searched one window further, so a match that crosses
that line break is found. Rules whose match can need more than one
window before it is complete (private key blocks, JWTs, quoted generic
values) only look for their opening part in the windows and in those
line-break regions, and are matched from there against the full text.
Lines are split on "\\n" only (a "\\r" before it stays part of the line).

`restore(text)` replaces known placeholders, longest first, and counts the
placeholder-shaped strings the map does not know; those pass through.

The map (placeholder to original, plus the reserved placeholders) is
written and read only through `ulak.platform.secretstore` (DPAPI on
Windows, mode 0600 elsewhere). `save` and `load` are explicit: the caller
saves after a redaction that added values and before the placeholders
leave the process.
"""

from __future__ import annotations

import bisect
import json
import math
import os
import re
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from itertools import accumulate, islice, repeat
from operator import add, itemgetter, sub
from pathlib import Path
from typing import Literal

from ulak.core.policy import _glob_to_regex
from ulak.core.redact import rules as _rules
from ulak.core.redact.rules import RULES, Rule
from ulak.platform import secretstore

MAX_LINE = 2000
WINDOW = 2000
WINDOW_OVERLAP = 1000
KEYWORD_DISTANCE = 200

ALLOW_COMMENTS = ("ulak:allow-secret", "gitleaks:allow", "pragma: allowlist secret")

ENTROPY_RULE = "high_entropy"
ENTROPY_KEYWORD_DISTANCE = 100
ENTROPY_MIN_LENGTH = 32
ENTROPY_BASE64_LIMIT = 4.5
ENTROPY_HEX_LIMIT = 3.0
# With its quotes, a candidate fits whole in the overlap of two windows.
ENTROPY_MAX_LENGTH = WINDOW_OVERLAP - 2

MAP_FORMAT_VERSION = 1

# Known originals shorter than this are not replaced outside the rules: a
# value of one to three characters is guessed in a few hundred thousand
# tries, so hiding it elsewhere protects nothing, while a URL password "a"
# would replace the article "a" in every English sentence. The rules still
# give it its placeholder where they match, and `restore` knows it.
KNOWN_MIN_LENGTH = 4
# Known originals shorter than this are replaced only where they stand as
# a whole token: "abcd" replaced wherever it occurs would cut words and
# paths. Longer originals are replaced wherever they occur.
SHORT_ORIGINAL_LENGTH = 8
# A whole token: no word character, "/", "\" or "-" touches it, and a "."
# only as the end of a sentence. So `abcdef`, `src/abcd.py` and `abcd-ef`
# keep their "abcd", while `-p abcd`, `PASSWORD=abcd;` and "the password
# is abcd." lose it.
_SHORT_BEFORE = r"(?<![\w./\\-])"
_SHORT_AFTER = r"(?![\w/\\-]|\.[\w/\\-])"

# Placeholders the redactor makes; rule names are lower-case snake_case.
PLACEHOLDER_RE = re.compile(r"__REDACTED_([a-z0-9_]+)_(\d+)__")

_ENTROPY_CANDIDATE_RE = re.compile(
    rf"""(['"])([A-Za-z0-9+/=_-]{{{ENTROPY_MIN_LENGTH},{ENTROPY_MAX_LENGTH}}})\1"""
)
_HEX_RE = re.compile(r"[0-9a-fA-F]+")
_BASE64_RE = re.compile(r"[A-Za-z0-9+/=_-]+")
# The generic_assignment keywords of DESIGN.md section 11.5.
_ENTROPY_KEYWORD_RE = re.compile(_rules.GENERIC_ASSIGNMENT_KEYWORDS, re.IGNORECASE)
_ALLOW_COMMENT_RE = re.compile("|".join(re.escape(m) for m in ALLOW_COMMENTS))
_DRIVE_RE = re.compile(r"[A-Za-z]:")

# The opening part of the rules whose match can need more than one window
# on a long line: the END line of a key block, the payload of a long JWT,
# the closing quote of a long quoted value. Each opener matches exactly
# where the rule's own pattern starts; on a long line the rule is matched
# from every opener position against the full text. A closer, when given,
# is a literal the match must contain within CLOSER_DISTANCE characters of
# its start; without it the (bounded but long) match is not attempted.
CLOSER_DISTANCE = 20500
_OPENERS: dict[str, tuple[tuple[re.Pattern[str], str | None], ...]] = {
    "private_key_block": (
        (re.compile(r"-----BEGIN[ A-Z0-9_-]{0,100}PRIVATE KEY"), "-----END"),
        (re.compile(r"PuTTY-User-Key-File-\d"), "Private-MAC:"),
    ),
    "jwt": ((re.compile(r"(?a:\b)ey[A-Za-z0-9]{17,}\.ey"), None),),
    "generic_assignment": (
        (
            re.compile(
                _rules.GENERIC_ASSIGNMENT_NAME + r"\s*(?:[:=]|=>|:=)\s*['\"]",
                re.IGNORECASE,
            ),
            None,
        ),
    ),
    "generic_assignment_json": (
        (
            re.compile(
                r"['\"][\w-]{0,100}(?:key|secret|token|password)[\w-]{0,100}['\"]\s*:\s*['\"]",
                re.IGNORECASE,
            ),
            None,
        ),
    ),
}


@dataclass(frozen=True)
class RedactResult:
    text: str
    hits: tuple[tuple[str, int], ...]  # (rule name, values replaced), in order of first hit
    blocked: bool  # block mode and at least one hit: the caller must not send the text


@dataclass(frozen=True)
class RestoreResult:
    text: str
    unknown_placeholders: int  # placeholder-shaped strings the map does not know


@dataclass(frozen=True)
class _Candidate:
    start: int
    end: int
    rule: str
    priority: int  # position in the rule table; lower wins a tie


class Redactor:
    """Replaces secrets with reversible placeholders; see the module docstring."""

    def __init__(
        self,
        *,
        enabled: bool,
        mode: Literal["placeholder", "block"],
        disabled: Sequence[str],
        allow_paths: Sequence[str],
        entropy: bool,
        map_path: Path | None,
    ) -> None:
        if mode not in ("placeholder", "block"):
            raise ValueError(f"redact mode must be 'placeholder' or 'block', not {mode!r}")
        self.enabled = enabled
        self.mode: Literal["placeholder", "block"] = mode
        self.disabled = frozenset(disabled)
        self.allow_paths = tuple(allow_paths)
        self.entropy = entropy
        self.map_path = map_path
        self._allow_res = tuple(_glob_regex(p) for p in self.allow_paths if p.strip())
        self._rules: tuple[tuple[int, Rule, re.Pattern[str] | None], ...] = tuple(
            (index, rule, _keyword_regex(rule.keyword))
            for index, rule in enumerate(RULES)
            if rule.name not in self.disabled
        )
        self._by_placeholder: dict[str, str] = {}
        self._by_original: dict[str, str] = {}
        self._counters: dict[str, int] = {}
        # Placeholder-shaped strings seen in an input but not made here; no
        # new value gets one of them.
        self._reserved: set[str] = set()
        # Built lazily from the two maps; out of date while _stale is set.
        self._originals: tuple[str, ...] = ()
        self._short_res: dict[str, re.Pattern[str]] = {}
        self._placeholders_re: re.Pattern[str] | None = None
        self._stale = False

    # Redaction

    def redact(self, text: str, origin: str) -> RedactResult:
        """Redact `text`, which came from `origin` (a relative path or a label)."""
        if not self.enabled or not text:
            return RedactResult(text, (), False)
        self._refresh()
        existing = [m.span() for m in PLACEHOLDER_RE.finditer(text)]
        for start, end in existing:
            if text[start:end] not in self._by_placeholder:
                self._reserved.add(text[start:end])
        spans = self._known_spans(text, existing)
        known = len(spans)
        if not self._origin_allowed(origin):
            candidates = self._candidates(text, _Spans(existing))
            spans.extend((c.start, c.end, c.rule) for c in _select(candidates))
        hits: Counter[str] = Counter()
        text = self._replace(text, spans, hits, merge=len(spans) > known)
        hit_tuple = tuple(hits.items())
        return RedactResult(text, hit_tuple, self.mode == "block" and bool(hit_tuple))

    def _known_spans(
        self, text: str, existing: list[tuple[int, int]]
    ) -> list[tuple[int, int, str | None]]:
        """Spans of known originals, outside the placeholders already in the text.

        Longest first over the whole text: each original, in order of
        length, takes every occurrence that overlaps no span taken before.
        A shorter original that starts earlier and runs into a longer one
        therefore loses to it, and the longer one is hidden whole. Each
        span is `(start, end, None)`, as `_replace` takes it.

        Placeholders already in the text are left whole: a short original
        ("a" from a URL password) would otherwise cut them apart, and the
        text could no longer be restored. An original shorter than
        SHORT_ORIGINAL_LENGTH takes only the occurrences that stand as a
        whole token.

        Taken characters are marked in a byte mask, so the bookkeeping is
        linear in the number of occurrences: a sorted list with inserts
        would be quadratic when short originals occur often. An original
        that occurs at least `_BULK_MIN` times is first tried in bulk
        (`_bulk_spans`), which does the same per occurrence in C.
        """
        if not self._originals:
            return []
        taken = bytearray(len(text))
        for start, end in existing:
            taken[start:end] = b"\x01" * (end - start)
        spans: list[tuple[int, int, str | None]] = []
        for original in self._originals:
            if not original:
                # Only a hand-edited map holds one; it would match everywhere.
                continue
            length = len(original)
            mark = b"\x01" * length
            short = self._short_res.get(original)
            if short is not None:
                for found in short.finditer(text):
                    at = found.start()
                    if taken.find(1, at, at + length) < 0:
                        taken[at : at + length] = mark
                        spans.append((at, at + length, None))
                continue
            if text.count(original) >= _BULK_MIN and _bulk_spans(text, original, taken, spans):
                continue
            at = text.find(original)
            while at >= 0:
                if taken.find(1, at, at + length) >= 0:
                    at = text.find(original, at + 1)
                    continue
                taken[at : at + length] = mark
                spans.append((at, at + length, None))
                at = text.find(original, at + length)
        return spans

    def _replace(
        self,
        text: str,
        spans: list[tuple[int, int, str | None]],
        hits: Counter[str],
        *,
        merge: bool = True,
    ) -> str:
        """Replace the merged spans; `None` marks a known original.

        Overlapping spans become one value named after the first rule
        candidate among them. A known-original span overlaps no other known
        span (`_known_spans` takes only free occurrences) and rule candidates
        overlap no other candidate (`_select`), so a group without a rule is
        exactly one known original. With `merge` False the caller says the
        spans are known originals only, so none overlaps another and each is
        its own group.

        This pass runs once per span (C1: 1.6 million one-character
        originals took seconds on CI), so the sorts use C-level keys and
        the rule of a placeholder is read once per placeholder.
        """
        if not spans:
            return text
        if not merge:
            spans.sort(key=itemgetter(0))
            return self._join(text, spans, hits)
        # Ordered by start, the longer of two spans with one start first,
        # and otherwise as given (two stable sorts).
        spans.sort(key=itemgetter(1), reverse=True)
        spans.sort(key=itemgetter(0))
        groups: list[tuple[int, int, str | None]] = []
        g_start, g_end, g_rule = spans[0]
        for start, end, rule in islice(spans, 1, None):
            if start < g_end:
                g_end = max(g_end, end)
                if g_rule is None:
                    g_rule = rule
            else:
                groups.append((g_start, g_end, g_rule))
                g_start, g_end, g_rule = start, end, rule
        groups.append((g_start, g_end, g_rule))
        return self._join(text, groups, hits)

    def _join(
        self, text: str, groups: list[tuple[int, int, str | None]], hits: Counter[str]
    ) -> str:
        """`text` with each group, disjoint and in order, replaced by its placeholder."""
        by_original = self._by_original
        counts: Counter[str] = Counter()  # by placeholder, in order of first use
        parts: list[str] = []
        last = 0
        for start, end, rule in groups:
            parts.append(text[last:start])
            original = text[start:end]
            if rule is None:
                placeholder = by_original[original]
            else:
                # The same value may already carry another rule's placeholder.
                placeholder = self._placeholder_for(rule, original)
            parts.append(placeholder)
            counts[placeholder] += 1
            last = end
        parts.append(text[last:])
        for placeholder, count in counts.items():
            hits[_rule_of(placeholder)] += count
        return "".join(parts)

    def _candidates(self, text: str, existing: _Spans) -> list[_Candidate]:
        active = [
            (index, rule, kw)
            for index, rule, kw in self._rules
            if kw is None or kw.search(text) is not None
        ]
        use_entropy = (
            self.entropy
            and ENTROPY_RULE not in self.disabled
            and _ENTROPY_KEYWORD_RE.search(text) is not None
        )
        if not active and not use_entropy:
            return []
        lines = _LineIndex(text)
        n = len(text)
        result: list[_Candidate] = []
        # Per rule entry (and -1 for the entropy rule): where the next search
        # starts. Like one finditer over the whole text, a rule does not look
        # for a new match inside the previous one, and the overlap of two
        # windows is not searched twice.
        resume: dict[int, int] = {}

        def keep(start: int, end: int) -> bool:
            if start >= end or lines.allow_comment_between(start, end):
                return False
            return not existing.overlaps(start, end)

        def consider(index: int, rule: Rule, kw: re.Pattern[str] | None, m: re.Match[str]) -> None:
            start, end = m.span(rule.group)
            if start < 0:
                return
            if kw is not None and not _near(text, kw, start, end, KEYWORD_DISTANCE):
                return
            if not keep(start, end):
                return
            if not _rules.accept_match(rule, text[start:end], lines.line_at(start)):
                return
            result.append(_Candidate(start, end, rule.name, index))

        entropy_priority = len(RULES)
        for region_start, region_end, long_line in _regions(text):
            # A region that ends at a line break between a short and a long
            # line (a run of short lines before a long one, or the last
            # window of a long line) is searched a window further, so a
            # match that starts in it and crosses the line break is found.
            # Matches must still start inside the region.
            boundary = region_end < n and (not long_line or text[region_end] == "\n")
            search_end = min(n, region_end + WINDOW) if boundary else region_end
            for index, rule, kw in active:
                pos = max(region_start, resume.get(index, 0))
                if pos >= region_end:
                    continue
                openers = _OPENERS.get(rule.name) if long_line or boundary else None
                if openers is not None:
                    for start in _opener_starts(openers, text, pos, region_end, search_end):
                        if start < resume.get(index, 0):
                            continue
                        whole = rule.pattern.match(text, start)
                        if whole is None:
                            resume[index] = start + 1
                        else:
                            consider(index, rule, kw, whole)
                            resume[index] = whole.end()
                    continue
                while pos < region_end:
                    match = rule.pattern.search(text, pos, search_end)
                    if match is None or match.start() >= region_end:
                        break
                    if match.end() == search_end and search_end < n:
                        # The search edge may have cut the match short:
                        # match again from the same start on the full text.
                        # When that fails (a bound of the pattern, such as
                        # the length of a trailing comment, is exceeded on
                        # the full line), the cut match is kept: redacting
                        # it is the safe side.
                        whole = rule.pattern.match(text, match.start())
                        if whole is not None:
                            match = whole
                    consider(index, rule, kw, match)
                    pos = match.end()
                    resume[index] = pos
            if use_entropy:
                pos = max(region_start, resume.get(-1, 0))
                for match in _ENTROPY_CANDIDATE_RE.finditer(text, pos, region_end):
                    resume[-1] = match.end()
                    start, end = match.span(2)
                    if not _high_entropy(text[start:end]):
                        continue
                    if not _near(text, _ENTROPY_KEYWORD_RE, start, end, ENTROPY_KEYWORD_DISTANCE):
                        continue
                    if keep(start, end):
                        result.append(_Candidate(start, end, ENTROPY_RULE, entropy_priority))
        return result

    def _placeholder_for(self, rule: str, original: str) -> str:
        existing = self._by_original.get(original)
        if existing is not None:
            return existing
        n = self._counters.get(rule, 0)
        while True:
            n += 1
            placeholder = f"__REDACTED_{rule}_{n}__"
            if placeholder not in self._reserved and placeholder not in self._by_placeholder:
                break
        self._counters[rule] = n
        self._add(placeholder, original)
        return placeholder

    def _add(self, placeholder: str, original: str) -> None:
        self._by_placeholder[placeholder] = original
        self._by_original.setdefault(original, placeholder)
        self._stale = True

    def _refresh(self) -> None:
        if not self._stale:
            return
        self._stale = False
        # Left out of the known-original pass, but still restorable: values
        # under KNOWN_MIN_LENGTH, and entries of an older map that the rule
        # filters now reject (`_filtered_since`).
        self._originals = tuple(
            sorted(
                (
                    s
                    for s, placeholder in self._by_original.items()
                    if len(s) >= KNOWN_MIN_LENGTH and not _filtered_since(placeholder, s)
                ),
                key=lambda s: (-len(s), s),
            )
        )
        self._short_res = {
            s: re.compile(_SHORT_BEFORE + re.escape(s) + _SHORT_AFTER)
            for s in self._originals
            if 0 < len(s) < SHORT_ORIGINAL_LENGTH
        }
        if self._by_placeholder:
            known = sorted(self._by_placeholder, key=lambda s: (-len(s), s))
            self._placeholders_re = re.compile(
                "|".join(re.escape(p) for p in known) + "|" + PLACEHOLDER_RE.pattern
            )
        else:
            self._placeholders_re = None

    def _origin_allowed(self, origin: str) -> bool:
        if not self._allow_res:
            return False
        rel = _relative_origin(origin)
        if rel is None:
            return False
        return any(regex.fullmatch(rel) is not None for regex in self._allow_res)

    # Restoration

    def restore(self, text: str) -> RestoreResult:
        """Replace known placeholders with their originals; count unknown ones."""
        self._refresh()
        pattern = self._placeholders_re or PLACEHOLDER_RE
        unknown = 0

        def substitute(match: re.Match[str]) -> str:
            nonlocal unknown
            original = self._by_placeholder.get(match.group(0))
            if original is None:
                unknown += 1
                return match.group(0)
            return original

        restored = pattern.sub(substitute, text)
        return RestoreResult(restored, unknown)

    # Persistence

    def save(self) -> None:
        """Write the map through secretstore; nothing happens without `map_path`."""
        if self.map_path is None:
            return
        payload = {
            "version": MAP_FORMAT_VERSION,
            "rules_version": _rules.RULES_VERSION,
            "placeholders": self._by_placeholder,
            "reserved": sorted(self._reserved),
        }
        data = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        secretstore.write_protected(self.map_path, data)

    def load(self) -> None:
        """Replace the in-memory map with the saved one.

        A missing file gives an empty map; nothing happens without
        `map_path`. Raises ValueError for a file that is not a map and
        SecretStoreError when DPAPI cannot decrypt it.
        """
        if self.map_path is None:
            return
        try:
            raw = secretstore.read_protected(self.map_path)
        except FileNotFoundError:
            entries: dict[str, str] = {}
            reserved: list[str] = []
        else:
            entries, reserved = _parse_map(raw, os.fspath(self.map_path))
        self._by_placeholder = {}
        self._by_original = {}
        self._counters = {}
        self._reserved = set(reserved)
        for placeholder in sorted(entries, key=_placeholder_order):
            original = entries[placeholder]
            self._by_placeholder[placeholder] = original
            self._by_original.setdefault(original, placeholder)
            match = PLACEHOLDER_RE.fullmatch(placeholder)
            if match is not None:
                rule, n = match.group(1), int(match.group(2))
                self._counters[rule] = max(self._counters.get(rule, 0), n)
        self._stale = True


# Helpers


class _Spans:
    """Sorted, non-overlapping [start, end) spans with a bisect overlap test."""

    def __init__(self, spans: Iterable[tuple[int, int]]) -> None:
        pairs = sorted(spans)
        self._starts = [s for s, _ in pairs]
        self._ends = [e for _, e in pairs]

    def overlaps(self, start: int, end: int, *, closed: bool = False) -> bool:
        """True when a span overlaps [start, end); `closed` also counts touching."""
        index = bisect.bisect_right(self._starts, end if closed else end - 1) - 1
        if index < 0:
            return False
        last_end = self._ends[index]
        return last_end >= start if closed else last_end > start


class _LineIndex:
    """Line boundaries and allow-comment lines of one text, computed lazily."""

    def __init__(self, text: str) -> None:
        self._text = text
        self._allowed: _Spans | None = None

    def bounds(self, pos: int) -> tuple[int, int]:
        start = self._text.rfind("\n", 0, pos) + 1
        end = self._text.find("\n", pos)
        return start, len(self._text) if end < 0 else end

    def line_at(self, pos: int) -> str:
        start, end = self.bounds(pos)
        return self._text[start:end]

    def allow_comment_between(self, start: int, end: int) -> bool:
        """True when a line touched by [start, end) carries an allow comment."""
        if self._allowed is None:
            # Two markers on one line give the same span twice; that is harmless.
            self._allowed = _Spans(
                self.bounds(m.start()) for m in _ALLOW_COMMENT_RE.finditer(self._text)
            )
        # Closed: a line that starts exactly where the value ends also counts.
        return self._allowed.overlaps(start, end, closed=True)


def _regions(text: str) -> Iterator[tuple[int, int, bool]]:
    """(start, end, long_line) triples that cover `text`.

    Runs of lines up to MAX_LINE characters form one region, so multi-line
    rules (private key blocks) see them whole. A longer line is cut into
    WINDOW-character windows that overlap by WINDOW_OVERLAP; those have
    `long_line` set. Regions are offsets into `text`, which callers search
    with `pos`/`endpos`, never as slices.
    """
    n = len(text)
    region_start = 0
    pos = 0
    while pos < n:
        newline = text.find("\n", pos)
        line_end = n if newline < 0 else newline
        next_pos = n if newline < 0 else newline + 1
        if line_end - pos > MAX_LINE:
            if region_start < pos:
                yield region_start, pos, False
            start = pos
            while True:
                end = min(start + WINDOW, line_end)
                yield start, end, True
                if end >= line_end:
                    break
                start += WINDOW - WINDOW_OVERLAP
            region_start = line_end
        pos = next_pos
    if region_start < n:
        yield region_start, n, False


def _opener_starts(
    openers: tuple[tuple[re.Pattern[str], str | None], ...],
    text: str,
    start: int,
    end: int,
    search_end: int,
) -> list[int]:
    """Sorted positions in [start, end) where an opener matches and its closer follows.

    The opener itself may run on to `search_end` (`password =` at the end
    of one line and the opening quote on the next).
    """
    found: set[int] = set()
    for opener, closer in openers:
        pos = start
        while pos < end:
            match = opener.search(text, pos, search_end)
            if match is None or match.start() >= end:
                break
            at = match.start()
            if closer is None or text.find(closer, match.end(), at + CLOSER_DISTANCE) >= 0:
                found.add(at)
            pos = at + 1
    return sorted(found)


def _select(candidates: list[_Candidate]) -> list[_Candidate]:
    """Merge overlapping candidates of one rule, then keep non-overlapping ones.

    Merging joins the pieces of a value that a window edge cut. Between
    rules, the earlier start wins, then the longer span, then the rule that
    comes first in the table.
    """
    merged: list[_Candidate] = []
    by_rule: dict[str, list[_Candidate]] = {}
    for cand in candidates:
        by_rule.setdefault(cand.rule, []).append(cand)
    for group in by_rule.values():
        group.sort(key=lambda c: (c.start, -c.end))
        current = group[0]
        for cand in group[1:]:
            if cand.start < current.end:
                if cand.end > current.end:
                    priority = min(current.priority, cand.priority)
                    current = _Candidate(current.start, cand.end, current.rule, priority)
            else:
                merged.append(current)
                current = cand
        merged.append(current)
    merged.sort(key=lambda c: (c.start, -(c.end - c.start), c.priority))
    chosen: list[_Candidate] = []
    last_end = -1
    for cand in merged:
        if cand.start >= last_end:
            chosen.append(cand)
            last_end = cand.end
    return chosen


def _keyword_regex(keyword: str | None) -> re.Pattern[str] | None:
    if not keyword:
        return None
    return re.compile(re.escape(keyword), re.IGNORECASE)


def _near(text: str, keyword: re.Pattern[str], start: int, end: int, distance: int) -> bool:
    """True when `keyword` occurs within `distance` characters of [start, end)."""
    return (
        keyword.search(text, max(0, start - distance), min(len(text), end + distance)) is not None
    )


def _shannon(data: str) -> float:
    length = len(data)
    return -sum((count / length) * math.log2(count / length) for count in Counter(data).values())


def _high_entropy(value: str) -> bool:
    """The detect-secrets base64 and hex limits, with its digits-only penalty."""
    if len(value) < ENTROPY_MIN_LENGTH:
        return False
    if _HEX_RE.fullmatch(value):
        entropy = _shannon(value)
        if value.isdigit():
            entropy -= 1.2 / math.log2(len(value))
        return entropy > ENTROPY_HEX_LIMIT
    if _BASE64_RE.fullmatch(value):
        return _shannon(value) > ENTROPY_BASE64_LIMIT
    return False


def _glob_regex(pattern: str) -> re.Pattern[str]:
    """Translate an `allow_paths` glob into a regex over a relative path.

    The pattern is anchored at the repository root and compared with the
    `/`-separated origin, case-sensitively (a mismatch only means the text
    is redacted). The wildcards are translated by the path policy's glob
    translation: `*`, `?` and `[...]` do not cross `/`, `**` does, `**/`
    also matches no directory, and an invalid class is literal text. A
    pattern without `/` matches the final segment at any depth
    (`*.sample`). A trailing `/` matches everything below that directory.
    """
    pat = pattern.strip().replace("\\", "/")
    while pat.startswith("./"):
        pat = pat[2:]
    anchored = "/" in pat.rstrip("/")
    pat = pat.lstrip("/")
    if pat.endswith("/"):
        pat += "**"
    body = _glob_to_regex(pat)
    prefix = "" if anchored else "(?:.*/)?"
    return re.compile(prefix + body, re.DOTALL)


# How often an original must occur before `_known_spans` tries `_bulk_spans`.
_BULK_MIN = 256


def _bulk_spans(
    text: str, original: str, taken: bytearray, spans: list[tuple[int, int, str | None]]
) -> bool:
    """Take every occurrence of `original` at once when none overlaps `taken`.

    The occurrences are those of a left-to-right scan that skips past each
    one (`str.split` finds the same ones). When none of them overlaps a
    taken character, the per-occurrence loop of `_known_spans` would take
    exactly these, so they are marked in `taken`, added to `spans` and True
    is returned. Otherwise nothing changes and False is returned, and the
    loop decides occurrence by occurrence. Every step runs in C (C1: the
    loop took most of a second for 1.6 million one-character originals,
    several seconds on CI).
    """
    length = len(original)
    pieces = text.split(original)
    mask = (b"\x01" * length).join(map(bytes, map(len, pieces)))
    bits = int.from_bytes(mask, "little")
    held = int.from_bytes(taken, "little")
    if bits & held:
        return False
    taken[:] = (bits | held).to_bytes(len(taken), "little")
    ends = list(accumulate(map(add, map(len, pieces[:-1]), repeat(length))))
    spans.extend(zip(map(sub, ends, repeat(length)), ends, repeat(None)))
    return True


def _filtered_since(placeholder: str, original: str) -> bool:
    """True when the rule of placeholder would no longer take original.

    A map saved before the 2026-10-24 filters holds code from
    generic_assignment_unquoted (`terminal.read_key(0.0)`) and templates
    or default passwords from basic_auth_url and
    connection_string_password (`{secret}`, `password`). The JSON prose
    filter needs the key, which the map does not keep, so it is not
    applied here.
    """
    rule = _rule_of(placeholder)
    if rule == "generic_assignment_unquoted":
        return _rules.is_code_expression(original)
    if rule in ("basic_auth_url", "connection_string_password"):
        return _rules.is_public_password(original)
    return False


def _rule_of(placeholder: str) -> str:
    match = PLACEHOLDER_RE.fullmatch(placeholder)
    return match.group(1) if match is not None else "unknown"


def _placeholder_order(placeholder: str) -> tuple[str, int, str]:
    match = PLACEHOLDER_RE.fullmatch(placeholder)
    if match is None:
        return ("", 0, placeholder)
    return (match.group(1), int(match.group(2)), placeholder)


def _relative_origin(origin: str) -> str | None:
    """The `/`-separated relative form of `origin`, or None when it cannot be exempt.

    An origin that is absolute, has a drive prefix, holds a `..` segment
    or a control character is not a plain repository-relative path; it is
    never matched against `allow_paths`, so its content is redacted.
    """
    if any(ord(ch) < 32 for ch in origin):
        return None
    rel = origin.replace("\\", "/")
    if rel.startswith("/") or _DRIVE_RE.match(rel) is not None:
        return None
    segments = [seg for seg in rel.split("/") if seg not in ("", ".")]
    if not segments or ".." in segments:
        return None
    return "/".join(segments)


def _parse_map(raw: bytes, where: str) -> tuple[dict[str, str], list[str]]:
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{where}: not a redaction map ({exc})") from None
    entries = payload.get("placeholders") if isinstance(payload, dict) else None
    if not isinstance(entries, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in entries.items()
    ):
        raise ValueError(f"{where}: not a redaction map (no 'placeholders' object of strings)")
    reserved = payload.get("reserved", [])
    if not isinstance(reserved, list) or not all(isinstance(r, str) for r in reserved):
        raise ValueError(f"{where}: not a redaction map ('reserved' is not a list of strings)")
    return dict(entries), list(reserved)

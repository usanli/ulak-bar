"""Tests for the matching ladder."""

from __future__ import annotations

import time
import unittest
from collections.abc import Sequence
from unittest import mock

from ulak.core.edit import matcher
from ulak.core.edit.matcher import (
    INDENTATION_LOST_MESSAGE,
    Match,
    MatchFailure,
    escape_at_line,
    find,
    reindent,
    trim_blank_lines,
)

LOST = "the block arrived without indentation; resend it inside a four-backtick fence"


def apply_match(
    file_lines: Sequence[str], match: Match, replace_lines: Sequence[str]
) -> tuple[list[str], list[int | None]]:
    """Replace the matched region with the re-indented REPLACE lines.

    Returns the new lines and the line map: for each new line the index of
    the original line whose terminator it keeps, or None for a replaced or
    inserted line. For a match with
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
    if all(not line.strip() for line in search_lines):
        raise ValueError("the SEARCH has no non-blank line")
    start, _, diff = matcher._closest(list(file_lines), list(search_lines))
    region = file_lines[start : start + min(len(search_lines), matcher.CLOSEST_LINES_MAX)]
    return start + 1, tuple(escape_at_line(line) for line in region), diff


def lines(text: str) -> list[str]:
    """Split test text on "\\n" only; the matcher never sees terminators."""
    return text.split("\n")


class LadderTestCase(unittest.TestCase):
    def assert_match(
        self,
        result: Match | MatchFailure,
        *,
        start: int,
        end: int,
        level: int,
        reindent_prefix: str = "",
        dedent: int = 0,
        blank_pass: bool = False,
    ) -> Match:
        self.assertIsInstance(result, Match, msg=repr(result))
        assert isinstance(result, Match)
        self.assertEqual(
            result,
            Match(
                start=start,
                end=end,
                level=level,
                reindent=reindent_prefix,
                dedent=dedent,
                blank_pass=blank_pass,
            ),
        )
        return result

    def assert_failure(self, result: Match | MatchFailure, reason: str) -> MatchFailure:
        self.assertIsInstance(result, MatchFailure, msg=repr(result))
        assert isinstance(result, MatchFailure)
        self.assertEqual(result.reason, reason, msg=result.detail)
        return result

    def applied(
        self,
        file_lines: Sequence[str],
        search: Sequence[str],
        replace: Sequence[str],
    ) -> list[str]:
        result = find(file_lines, search, replace)
        self.assertIsInstance(result, Match, msg=repr(result))
        assert isinstance(result, Match)
        if result.blank_pass:
            _, replace = trim_blank_lines(search, replace)
        new_lines, _ = apply_match(file_lines, result, replace)
        return new_lines


class LevelTests(LadderTestCase):
    def test_level1_exact(self) -> None:
        file_lines = ["a", "b", "c", "d"]
        result = find(file_lines, ["b", "c"], ["B"])
        self.assert_match(result, start=1, end=3, level=1)
        self.assertEqual(self.applied(file_lines, ["b", "c"], ["B"]), ["a", "B", "d"])

    def test_level2_trailing_whitespace(self) -> None:
        file_lines = ["def f():  ", "    return 1", "x"]
        search = ["def f():", "    return 1  \t"]
        result = find(file_lines, search, ["def f():", "    return 2"])
        self.assert_match(result, start=0, end=2, level=2)

    def test_level3_file_indented_more_reindents_replace(self) -> None:
        file_lines = [
            "class A:",
            "    def f(self):",
            "        if x:",
            "            return 1",
            "        return 2",
        ]
        search = ["def f(self):", "    if x:", "        return 1"]
        replace = ["def f(self):", "    if y:", "", "        return 3"]
        result = find(file_lines, search, replace)
        self.assert_match(result, start=1, end=4, level=3, reindent_prefix="    ")
        self.assertEqual(
            self.applied(file_lines, search, replace),
            [
                "class A:",
                "    def f(self):",
                "        if y:",
                "",
                "            return 3",
                "        return 2",
            ],
        )

    def test_level3_file_indented_more_by_tab(self) -> None:
        file_lines = ["\tif x:", "\t\ty()"]
        search = ["if x:", "\ty()"]
        result = find(file_lines, search, ["if z:", "\ty()"])
        self.assert_match(result, start=0, end=2, level=3, reindent_prefix="\t")
        self.assertEqual(
            self.applied(file_lines, search, ["if z:", "\ty()"]), ["\tif z:", "\t\ty()"]
        )

    def test_level3_file_indented_less_dedents_replace(self) -> None:
        file_lines = ["if x:", "    y()", "z()"]
        search = ["        if x:", "            y()"]
        replace = ["        if x:", "            w()", "        v()"]
        result = find(file_lines, search, replace)
        self.assert_match(result, start=0, end=2, level=3, dedent=8)
        self.assertEqual(
            self.applied(file_lines, search, replace), ["if x:", "    w()", "v()", "z()"]
        )

    def test_level3_tabs_vs_spaces_refused(self) -> None:
        file_lines = ["\tif x:", "\t\ty()"]
        search = ["    if x:", "        y()"]
        failure = self.assert_failure(
            find(file_lines, search, ["pass"]), "indentation_style_mismatch"
        )
        self.assertIn("tabs", failure.detail)
        self.assertIn("spaces", failure.detail)
        # And the other way round.
        failure = self.assert_failure(
            find(["    if x:", "        y()"], ["\tif x:", "\t\ty()"], ["pass"]),
            "indentation_style_mismatch",
        )

    def test_level3_mixed_prefix_refused(self) -> None:
        # Both sides use tabs and spaces, but the common prefix mixes them.
        file_lines = [" \t\tif x:", " \t\t    y()"]
        search = ["\tif x:", "\t    y()"]
        self.assert_failure(find(file_lines, search, ["pass"]), "indentation_style_mismatch")

    def test_level3_mixed_direction_refused(self) -> None:
        file_lines = ["    a = 1", "  b = 2"]
        search = ["  a = 1", "    b = 2"]
        failure = self.assert_failure(find(file_lines, search, ["c"]), "indentation_inconsistent")
        self.assertEqual(failure.candidates, ())

    def test_level3_no_common_prefix_refused(self) -> None:
        file_lines = ["    a = 1", "        b = 2"]
        search = ["  a = 1", "  b = 2"]
        self.assert_failure(find(file_lines, search, ["c"]), "indentation_inconsistent")

    def test_level3_replace_missing_prefix_refused(self) -> None:
        file_lines = ["if x:", "    y()"]
        search = ["    if x:", "        y()"]
        replace = ["    if x:", "  y()"]
        failure = self.assert_failure(find(file_lines, search, replace), "indentation_inconsistent")
        self.assertIn("REPLACE line 2", failure.detail)
        # Blank REPLACE lines are exempt from the prefix rule.
        result = find(file_lines, search, ["    if x:", "", "        z()"])
        self.assert_match(result, start=0, end=2, level=3, dedent=4)

    def test_level3_flattened_uniform_region_refused(self) -> None:
        file_lines = ["def f():", "    a = 1", "    b = 2", "    return a"]
        search = ["a = 1", "b = 2"]
        replace = ["if a:", "b = 3"]
        failure = self.assert_failure(find(file_lines, search, replace), "indentation_lost")
        self.assertEqual(failure.detail, LOST)
        self.assertEqual(INDENTATION_LOST_MESSAGE, LOST)

    def test_level3_flattened_single_line_replace_accepted(self) -> None:
        file_lines = ["def f():", "    a = 1", "    b = 2"]
        search = ["a = 1", "b = 2"]
        for replace in (["a = 3"], ["", "a = 3", ""], []):
            with self.subTest(replace=replace):
                result = find(file_lines, search, replace)
                self.assert_match(result, start=1, end=3, level=3, reindent_prefix="    ")
        # A REPLACE that carries its own relative indentation is trusted.
        replace = ["if a:", "    b = 3"]
        result = find(file_lines, search, replace)
        self.assert_match(result, start=1, end=3, level=3, reindent_prefix="    ")
        self.assertEqual(
            self.applied(file_lines, search, replace), ["def f():", "    if a:", "        b = 3"]
        )

    def test_level3_flattened_mixed_indentation_in_file_is_inconsistent(self) -> None:
        file_lines = ["    if x:", "        y()"]
        failure = self.assert_failure(
            find(file_lines, ["if x:", "y()"], ["if x:", "z()"]), "indentation_inconsistent"
        )
        self.assertIn("four-backtick fence", failure.detail)

    def test_level3_blank_lines_exempt(self) -> None:
        file_lines = ["    a()", "", "    b()", "  ", "    c()"]
        search = ["a()", "    ", "b()", "", "c()"]
        replace = ["a()", "", "    b2()"]
        result = find(file_lines, search, replace)
        self.assert_match(result, start=0, end=5, level=3, reindent_prefix="    ")
        self.assertEqual(self.applied(file_lines, search, replace), ["    a()", "", "        b2()"])

    def test_level3_trailing_whitespace_must_still_match(self) -> None:
        # Level 3 compares after lstrip() only.
        file_lines = ["    a()  ", "    b()"]
        search = ["a()", "b()"]
        self.assert_failure(find(file_lines, search, ["x()"]), "not_found")

    def test_level_recorded_in_match(self) -> None:
        cases: list[tuple[list[str], list[str], int]] = [
            (["x", "y"], ["x", "y"], 1),
            (["x ", "y"], ["x", "y "], 2),
            (["  x", "  y"], ["x", "y"], 3),
        ]
        for file_lines, search, level in cases:
            with self.subTest(level=level):
                result = find(file_lines, search, ["z"])
                assert isinstance(result, Match), result
                self.assertEqual(result.level, level)

    def test_lower_level_wins_over_higher(self) -> None:
        # Exact at line 3, only whitespace-equal at line 1: level 1 decides.
        file_lines = ["  a", "", "a", ""]
        result = find(file_lines, ["a"], ["b"])
        self.assert_match(result, start=2, end=3, level=1)


class AmbiguityTests(LadderTestCase):
    def test_ambiguous_level1(self) -> None:
        file_lines = ["x = 1", "y = 2", "x = 1", "y = 2", "z"]
        failure = self.assert_failure(find(file_lines, ["x = 1", "y = 2"], ["q"]), "ambiguous")
        self.assertEqual(failure.candidates, (1, 3))
        self.assertIsNone(failure.closest_start)
        self.assertIn("1, 3", failure.detail)
        self.assertIn("level 1", failure.detail)

    def test_ambiguous_level2(self) -> None:
        file_lines = ["a", "x ", "b", "x\t"]
        failure = self.assert_failure(find(file_lines, ["x"], ["y"]), "ambiguous")
        self.assertEqual(failure.candidates, (2, 4))
        self.assertIn("level 2", failure.detail)

    def test_ambiguous_level3_lists_all_starts(self) -> None:
        file_lines = ["  f()", "x", "    f()", "\tf()", "y"]
        failure = self.assert_failure(find(file_lines, ["f()"], ["g()"]), "ambiguous")
        self.assertEqual(failure.candidates, (1, 3, 4))
        self.assertIn("level 3", failure.detail)

    def test_ambiguous_overlapping_positions(self) -> None:
        file_lines = ["a", "a", "a"]
        failure = self.assert_failure(find(file_lines, ["a", "a"], ["b"]), "ambiguous")
        self.assertEqual(failure.candidates, (1, 2))

    def test_ambiguous_in_blank_pass(self) -> None:
        file_lines = ["a", "b", "a"]
        failure = self.assert_failure(find(file_lines, ["", "a", ""], ["c"]), "ambiguous")
        self.assertEqual(failure.candidates, (1, 3))


class BlankPassTests(LadderTestCase):
    def test_blank_pass_only_after_not_found(self) -> None:
        # The first run finds the SEARCH as given; the blank pass never runs,
        # although the trimmed SEARCH would be ambiguous.
        file_lines = ["a", "", "a"]
        result = find(file_lines, ["", "a"], ["", "b"])
        self.assert_match(result, start=1, end=3, level=1)
        # The first run ends in another reason (already_applied here): no
        # blank pass either, although the trimmed SEARCH would match.
        file_lines = ["x", "a", "y", "p", "q"]
        failure = self.assert_failure(
            find(file_lines, ["", "a", ""], ["p", "q"]), "already_applied"
        )
        self.assertEqual(failure.candidates, (4,))
        # Only not_found triggers the second run.
        result = find(["x", "a", "y"], ["", "a", ""], ["", "b", ""])
        self.assert_match(result, start=1, end=2, level=1, blank_pass=True)

    def test_blank_pass_symmetric_trim(self) -> None:
        search = ["", "  ", "a", ""]
        replace = ["", "b", "", "", ""]
        trimmed_search, trimmed_replace = trim_blank_lines(search, replace)
        self.assertEqual(trimmed_search, ["a"])
        # n=2, m=1, r=1, s=3: one leading and one trailing REPLACE line go.
        self.assertEqual(trimmed_replace, ["b", "", ""])
        file_lines = ["x", "a", "y"]
        result = find(file_lines, search, replace)
        self.assert_match(result, start=1, end=2, level=1, blank_pass=True)
        self.assertEqual(self.applied(file_lines, search, replace), ["x", "b", "", "", "y"])

    def test_blank_pass_replace_keeps_its_own_lines(self) -> None:
        # The REPLACE has fewer blank lines than the SEARCH: only those go.
        self.assertEqual(trim_blank_lines(["", "", "a", "", ""], ["b"]), (["a"], ["b"]))
        self.assertEqual(trim_blank_lines(["", "a"], ["", "", "b", ""]), (["a"], ["", "b", ""]))
        # An all-blank REPLACE never goes below zero lines.
        self.assertEqual(trim_blank_lines(["", "a", ""], [""]), (["a"], []))
        self.assertEqual(trim_blank_lines(["", "a", ""], ["", " "]), (["a"], []))
        self.assertEqual(trim_blank_lines(["a"], ["", "b", ""]), (["a"], ["", "b", ""]))

    def test_blank_pass_already_applied_uses_trimmed_replace(self) -> None:
        # With the REPLACE as given the first run finds no occurrence; the
        # blank pass searches the trimmed REPLACE and finds it at line 2.
        failure = self.assert_failure(
            find(["x", "p", "q"], ["", "a", ""], ["", "p", "q"]), "already_applied"
        )
        self.assertEqual(failure.candidates, (2,))

    def test_blank_pass_failure_is_reported(self) -> None:
        failure = self.assert_failure(find(["x", "y"], ["", "a", ""], ["b"]), "not_found")
        self.assertEqual(failure.first_diff, "expected: `a` / actual: `x`")

    def test_blank_pass_with_level3(self) -> None:
        file_lines = ["def f():", "    a()", "    b()"]
        search = ["", "a()", "b()", ""]
        replace = ["", "a()", "if c:", "    b()", ""]
        result = find(file_lines, search, replace)
        self.assert_match(result, start=1, end=3, level=3, reindent_prefix="    ", blank_pass=True)
        self.assertEqual(
            self.applied(file_lines, search, replace),
            ["def f():", "    a()", "    if c:", "        b()"],
        )


class DiagnosisTests(LadderTestCase):
    def test_no_fuzzy_apply(self) -> None:
        file_lines = ["def total(xs):", "    return sum(xs)", ""]
        search = ["def total(xs):", "    return sum(x)"]
        failure = self.assert_failure(find(file_lines, search, ["pass"]), "not_found")
        self.assertEqual(failure.closest_start, 1)
        self.assertEqual(
            failure.first_diff, "expected: `    return sum(x)` / actual: `    return sum(xs)`"
        )
        # One character off in a single-line SEARCH.
        self.assert_failure(find(["value = 10"], ["value = 1O"], ["v"]), "not_found")

    def test_not_found_closest_region_twelve_lines(self) -> None:
        file_lines = [f"line {i}" for i in range(1, 41)]
        search = [f"line {i}" for i in range(20, 36)]
        search[5] = "line 25 changed"
        failure = self.assert_failure(find(file_lines, search, ["x"]), "not_found")
        self.assertEqual(failure.closest_start, 20)
        self.assertEqual(failure.closest_lines, tuple(f"line {i}" for i in range(20, 32)))
        self.assertEqual(failure.first_diff, "expected: `line 25 changed` / actual: `line 25`")
        self.assertIn("lines 20 to 35", failure.detail)
        self.assertIn("differs on line 25", failure.detail)
        self.assertEqual(failure.candidates, ())
        self.assertEqual(
            closest_region(file_lines, search), (20, failure.closest_lines, failure.first_diff)
        )

    def test_not_found_short_region_and_escape(self) -> None:
        file_lines = ["intro", "@@ END", "  @@@ x", "tail"]
        search = ["@@ END", "  @@@ y"]
        failure = self.assert_failure(find(file_lines, search, ["z"]), "not_found")
        self.assertEqual(failure.closest_start, 2)
        self.assertEqual(failure.closest_lines, ("@@@ END", "  @@@@ x"))
        self.assertEqual(failure.first_diff, "expected: `  @@@@ y` / actual: `  @@@@ x`")

    def test_not_found_character_tie_break(self) -> None:
        # No window shares a whole line; the closest characters decide.
        file_lines = ["alpha = 1", "beta = 2", "gamma = 3", "delta = 4"]
        failure = self.assert_failure(find(file_lines, ["gamma = 33"], ["x"]), "not_found")
        self.assertEqual(failure.closest_start, 3)
        self.assertEqual(failure.closest_lines, ("gamma = 3",))

    def test_not_found_names_next_step(self) -> None:
        # The refusal says what to do next.
        failure = self.assert_failure(find(["a = 1", "b = 2"], ["a = 2"], ["x"]), "not_found")
        self.assertIn("copy the SEARCH text exactly from the file lines below", failure.detail)
        empty = self.assert_failure(find([], ["a = 2"], ["x"]), "not_found")
        self.assertIn("the file is empty", empty.detail)
        self.assertIn("`@@ REWRITE <path>`", empty.detail)

    def test_not_found_long_search_names_lines_not_shown(self) -> None:
        # Only the first CLOSEST_LINES_MAX lines of the closest region are
        # attached; the next step must not send the model to lines it was
        # not given.
        file_lines = [f"line_{n} = {n}" for n in range(1, 41)]
        search = file_lines[4:24]
        search[17] = "line_22 = 220"
        failure = self.assert_failure(find(file_lines, search, ["x"]), "not_found")
        self.assertEqual(len(failure.closest_lines), matcher.CLOSEST_LINES_MAX)
        self.assertIn("lines 5 to 24, differs on line 22", failure.detail)
        self.assertNotIn("from the file lines below", failure.detail)
        self.assertIn("lines 5 to 16 are shown below", failure.detail)
        self.assertIn("`@@ READ <path> 17-24`", failure.detail)

    def test_replace_missing_prefix_names_next_step(self) -> None:
        file_lines = ["if x:", "    y()"]
        search = ["    if x:", "        y()"]
        replace = ["    if x:", "  y()"]
        failure = self.assert_failure(find(file_lines, search, replace), "indentation_inconsistent")
        self.assertIn("copy the indentation of the file exactly", failure.detail)

    def test_not_found_search_longer_than_file(self) -> None:
        failure = self.assert_failure(find(["a", "b"], ["a", "b", "c"], ["x"]), "not_found")
        self.assertEqual(failure.closest_start, 1)
        self.assertEqual(failure.closest_lines, ("a", "b"))
        self.assertEqual(failure.first_diff, "expected: `c` / actual: end of file")

    def test_not_found_empty_file(self) -> None:
        failure = self.assert_failure(find([], ["a"], ["b"]), "not_found")
        self.assertIsNone(failure.closest_start)
        self.assertEqual(failure.closest_lines, ())
        self.assertEqual(failure.first_diff, "expected: `a` / actual: end of file")

    def test_not_found_is_fast_enough(self) -> None:
        file_lines = [f"    value_{i} = compute({i}, {i * 7})" for i in range(5000)]
        search = [f"    value_{i} = compute({i}, {i * 7 + 1})" for i in range(2500, 2520)]
        started = time.monotonic()
        failure = self.assert_failure(find(file_lines, search, ["x"]), "not_found")
        self.assertLess(time.monotonic() - started, 20.0)
        self.assertEqual(failure.closest_start, 2501)

    def test_not_found_blank_heavy_file_is_fast(self) -> None:
        # A stale SEARCH that shares only its blank lines with the file.
        file_lines: list[str] = []
        for i in range(2000):
            file_lines += [f"    total_{i} = compute({i})", ""]
        search: list[str] = []
        for i in range(100):
            search += [f"    other_{i} = stale({i})", ""]
        started = time.monotonic()
        self.assert_failure(find(file_lines, search, ["x"]), "not_found")
        self.assertLess(time.monotonic() - started, 5.0)
        # Every line of the file occurs in the SEARCH.
        started = time.monotonic()
        failure = self.assert_failure(find(["}"] * 5000, ["}"] * 499 + ["{"], ["x"]), "not_found")
        self.assertLess(time.monotonic() - started, 5.0)
        self.assertEqual(failure.first_diff, "expected: `{` / actual: `}`")

    def test_not_found_computes_closest_region_once(self) -> None:
        # The first run ends in not_found and the blank pass runs: only the
        # blank pass describes the failure.
        calls: list[int] = []
        original = matcher._closest

        def spy(file: list[str], search: list[str]) -> tuple[int, int, str]:
            calls.append(len(search))
            return original(file, search)

        with mock.patch.object(matcher, "_closest", spy):
            failure = self.assert_failure(
                find(["x", "y", "z"], ["", "a", "b", ""], ["c"]), "not_found"
            )
            self.assertEqual(calls, [2])
            self.assertEqual(failure.first_diff, "expected: `a` / actual: `x`")
            calls.clear()
            self.assert_failure(find(["x", "y", "z"], ["a", "b"], ["c"]), "not_found")
            self.assertEqual(calls, [2])

    def test_closest_region_rejects_blank_search(self) -> None:
        for search in ([], ["", "  "]):
            with self.assertRaises(ValueError):
                closest_region(["a"], search)

    def test_quotes_converted_reason(self) -> None:
        file_lines = ["print('hello')", 'say("hi")']
        search = ["print(\u2018hello\u2019)", "say(\u201chi\u201d)"]
        failure = self.assert_failure(find(file_lines, search, ["x", "y"]), "quotes_converted")
        self.assertIn("fenced code block", failure.detail)
        # Only the SEARCH is mapped: a file with typographic quotes that the
        # SEARCH typed straight is not_found, and first_diff shows the real
        # character so that the model can copy it.
        file_lines = ["# Kurulum", "T\u00fcrkiye\u2019nin b\u00fcy\u00fck", "Son"]
        failure = self.assert_failure(
            find(file_lines, ["T\u00fcrkiye'nin b\u00fcy\u00fck"], ["a", "b"]), "not_found"
        )
        self.assertEqual(failure.closest_start, 2)
        self.assertEqual(
            failure.first_diff,
            "expected: `T\u00fcrkiye'nin b\u00fcy\u00fck` / actual: `T\u00fcrkiye\u2019nin b\u00fcy\u00fck`",
        )
        self.assert_failure(
            find(["s = \u2018x\u2019 + 'y'"], ["s = 'x' + \u2018y\u2019"], ["t"]), "not_found"
        )

    def test_html_escaped_reason(self) -> None:
        file_lines = ["if a < b && c > d:", "    pass"]
        search = ["if a &lt; b &amp;&amp; c &gt; d:", "    pass"]
        failure = self.assert_failure(find(file_lines, search, ["x"]), "html_escaped")
        self.assertIn("fenced code block", failure.detail)

    def test_html_unescape_is_single_pass(self) -> None:
        # "&amp;lt;" stands for the text "&lt;", not for "<".
        self.assert_failure(find(["x = '<'"], ["x = '&amp;lt;'"], ["y"]), "not_found")
        self.assert_failure(find(["x = '&lt;'"], ["x = '&amp;lt;'"], ["y"]), "html_escaped")

    def test_already_applied_needs_two_lines_and_unique(self) -> None:
        file_lines = ["def f():", "    a = 2", "    return a"]
        replace = ["def f():", "    a = 2"]
        failure = self.assert_failure(
            find(file_lines, ["def f():", "    a = 1"], replace), "already_applied"
        )
        self.assertEqual(failure.candidates, (1,))
        self.assertIsNone(failure.closest_start)
        # One non-blank REPLACE line is not enough.
        self.assert_failure(find(file_lines, ["    a = 1"], ["    a = 2"]), "not_found")
        self.assert_failure(find(file_lines, ["    a = 1"], ["", "    a = 2", "  "]), "not_found")
        # An empty REPLACE is never already applied.
        self.assert_failure(find(file_lines, ["    a = 1"], []), "not_found")

    def test_already_applied_with_level3(self) -> None:
        file_lines = ["class A:", "    def f(self):", "        return 2"]
        failure = self.assert_failure(
            find(file_lines, ["def f(self):", "    return 1"], ["def f(self):", "    return 2"]),
            "already_applied",
        )
        self.assertEqual(failure.candidates, (2,))
        # Inconsistent indentation is no occurrence.
        file_lines = ["class A:", "    def f(self):", "  return 2"]
        self.assert_failure(
            find(file_lines, ["def f(self):", "    return 1"], ["def f(self):", "    return 2"]),
            "not_found",
        )

    def test_already_applied_ambiguous_falls_to_not_found(self) -> None:
        file_lines = ["a = 2", "b = 2", "x", "a = 2", "b = 2"]
        failure = self.assert_failure(
            find(file_lines, ["a = 1", "b = 1"], ["a = 2", "b = 2"]), "not_found"
        )
        self.assertEqual(failure.candidates, ())
        # Several occurrences at level 1 (and so at every later level).
        file_lines = ["a = 2", "b = 2", "a = 2", "b = 2", "  a = 2", "  b = 2"]
        self.assert_failure(find(file_lines, ["a = 1", "b = 1"], ["a = 2", "b = 2"]), "not_found")

    def test_already_applied_before_quotes(self) -> None:
        file_lines = ["x = 'a'", "y = 'b'"]
        failure = self.assert_failure(
            find(file_lines, ["x = \u2018a\u2019"], ["x = 'a'", "y = 'b'"]), "already_applied"
        )
        self.assertEqual(failure.candidates, (1,))


class ApplyTests(LadderTestCase):
    def test_line_map_marks_new_lines(self) -> None:
        file_lines = ["a", "b", "c", "d", "e"]
        result = find(file_lines, ["b", "c"], ["B1", "B2", "B3"])
        assert isinstance(result, Match)
        new_lines, line_map = apply_match(file_lines, result, ["B1", "B2", "B3"])
        self.assertEqual(new_lines, ["a", "B1", "B2", "B3", "d", "e"])
        self.assertEqual(line_map, [0, None, None, None, 3, 4])

    def test_search_at_end_without_final_newline(self) -> None:
        # The last line has no terminator; lines never carry one here.
        file_lines = ["a", "b", "last"]
        result = find(file_lines, ["b", "last"], ["b", "final"])
        self.assert_match(result, start=1, end=3, level=1)
        assert isinstance(result, Match)
        new_lines, line_map = apply_match(file_lines, result, ["b", "final"])
        self.assertEqual(new_lines, ["a", "b", "final"])
        self.assertEqual(line_map, [0, None, None])

    def test_replace_empty_deletes(self) -> None:
        file_lines = ["a", "b", "c"]
        result = find(file_lines, ["b"], [])
        assert isinstance(result, Match)
        new_lines, line_map = apply_match(file_lines, result, [])
        self.assertEqual(new_lines, ["a", "c"])
        self.assertEqual(line_map, [0, 2])

    def test_match_after_lines_inserted_above(self) -> None:
        original = ["def f():", "    return 1"]
        file_lines = ["import os", "", "# added by the user", *original]
        result = find(file_lines, original, ["def f():", "    return 2"])
        self.assert_match(result, start=3, end=5, level=1)

    def test_apply_match_rejects_bad_region(self) -> None:
        bad = Match(start=2, end=5, level=1, reindent="", dedent=0, blank_pass=False)
        with self.assertRaises(ValueError):
            apply_match(["a", "b"], bad, ["x"])
        backwards = Match(start=1, end=0, level=1, reindent="", dedent=0, blank_pass=False)
        with self.assertRaises(ValueError):
            apply_match(["a", "b"], backwards, ["x"])

    def test_reindent(self) -> None:
        more = Match(start=0, end=1, level=3, reindent="\t", dedent=0, blank_pass=False)
        self.assertEqual(reindent(["a", "", "  ", " b"], more), ["\ta", "", "  ", "\t b"])
        less = Match(start=0, end=1, level=3, reindent="", dedent=4, blank_pass=False)
        self.assertEqual(reindent(["    a", "", "  ", "      b"], less), ["a", "", "  ", "  b"])
        plain = Match(start=0, end=1, level=1, reindent="", dedent=0, blank_pass=False)
        self.assertEqual(reindent([" a", "b"], plain), [" a", "b"])
        with self.assertRaises(ValueError):
            reindent(["  ab"], less)

    def test_search_without_content_raises(self) -> None:
        with self.assertRaises(ValueError):
            find(["a"], ["", "  "], ["b"])
        with self.assertRaises(ValueError):
            find(["a"], [], ["b"])


class EscapeTests(unittest.TestCase):
    def test_escape_at_line(self) -> None:
        self.assertEqual(escape_at_line("@@ END"), "@@@ END")
        self.assertEqual(escape_at_line("  @@@ x"), "  @@@@ x")
        self.assertEqual(escape_at_line("\t@@"), "\t@@@")
        self.assertEqual(escape_at_line("@ x"), "@ x")
        self.assertEqual(escape_at_line("x @@ y"), "x @@ y")
        self.assertEqual(escape_at_line(""), "")
        # The leading blanks are the parser's (ESCAPE_LEAD): a form feed or an
        # ideographic space is not one, and the line is not a sentinel line.
        self.assertEqual(escape_at_line("\x0c@@ END"), "\x0c@@ END")
        self.assertEqual(escape_at_line("\u3000@@ END"), "\u3000@@ END")
        self.assertEqual(escape_at_line("\u00a0@@ END"), "\u00a0@@@ END")
        # A zero-width character between the two signs vanishes in the reply
        # normalisation, so the line is escaped in front of its first `@`.
        self.assertEqual(escape_at_line("@\u200b@ END"), "@@\u200b@ END")
        self.assertEqual(escape_at_line("@\u200b x"), "@\u200b x")


if __name__ == "__main__":
    unittest.main()

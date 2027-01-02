"""The reply parser and the escape rule.

Replies are written with "\\n" joins so that the tests do not depend on how
the test file itself was checked out.
"""

from __future__ import annotations

import builtins
import dataclasses
import os
import unittest
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any
from unittest import mock

from tests.support.fixtures import comparable_action, load_mangled_fixtures
from ulak.core.edit.matcher import escape_at_line
from ulak.core.protocol import (
    FENCE,
    SENTINEL,
    Protocol,
    normalise,
    normalise_reply_id,
    unescape_body_line,
)
from ulak.core.types import (
    Action,
    CreateFile,
    DeleteFile,
    EditFile,
    FindInFiles,
    Finish,
    Hunk,
    ListTree,
    ModelReply,
    ReadFile,
    RewriteFile,
    RunCommand,
    ToolArgError,
    ToolSpec,
)
from ulak.tools import ToolRegistry
from ulak.tools.context import ToolContext

_SPECS: tuple[ToolSpec, ...] = ToolRegistry.discover().all()


def lines(*items: str) -> str:
    """A reply from lines, each ending with a newline."""
    return "".join(item + "\n" for item in items)


def parse(text: str, specs: Sequence[ToolSpec] = _SPECS) -> ModelReply:
    return Protocol(specs).parse(text)


def kinds(reply: ModelReply) -> list[str]:
    return [problem.kind for problem in reply.problems]


def block_kinds(reply: ModelReply) -> list[str]:
    """Problem kinds without missing_reply_id, for tests about blocks."""
    return [kind for kind in kinds(reply) if kind != "missing_reply_id"]


def plain(action: Action) -> Action:
    """The action with block_index reset, for comparisons of the content."""
    return dataclasses.replace(action, block_index=0)


# A verb that is not built in.


@dataclasses.dataclass(frozen=True)
class GitLog(ReadFile):
    """Stand-in plugin action (a ReadFile subclass keeps the Action union valid)."""

    count: int = 0


def _gitlog_parse(argument: str, body: str, hunks: tuple[Hunk, ...]) -> Action:
    if not (argument.isascii() and argument.isdigit()):
        raise ToolArgError("GITLOG needs a count")
    return GitLog(count=int(argument))


def _no_handle(action: Action, ctx: ToolContext) -> Any:
    raise NotImplementedError


GITLOG = ToolSpec(
    verb="GITLOG",
    kind="single_line",
    action_type=GitLog,
    modes=frozenset({"ask", "plan", "edit", "auto"}),
    usage="GITLOG <count>",
    description="Show the last n commit subjects.",
    parse_args=_gitlog_parse,
    handle=_no_handle,
)


class ReplyIdTests(unittest.TestCase):
    def test_reply_id_parsed(self) -> None:
        reply = parse(lines("@@ REPLY t7", "@@ READ a.py"))
        self.assertEqual(reply.reply_to, "t7")
        self.assertEqual(kinds(reply), [])

    def test_reply_id_normalised(self) -> None:
        for argument in ("T7.", "`t7`", "7", "t7 (edit)", '"t7"', "'T7'", "t07", "**t7**"):
            with self.subTest(argument=argument):
                self.assertEqual(normalise_reply_id(argument), "t7")
        for argument in ("tseven", "", "   ", "t", "``"):
            with self.subTest(argument=argument):
                self.assertIsNone(normalise_reply_id(argument))
        reply = parse(lines("@@ REPLY tseven", "@@ READ a.py"))
        self.assertIsNone(reply.reply_to)
        self.assertEqual(kinds(reply), ["missing_reply_id"])
        self.assertEqual(reply.problems[0].line, 1)
        self.assertEqual(len(reply.actions), 1)

    def test_reply_id_with_many_digits_does_not_raise(self) -> None:
        # int() refuses strings longer than 4300 digits on 3.11 and later.
        self.assertEqual(normalise_reply_id("t" + "0" * 5000 + "7"), "t7")
        self.assertEqual(normalise_reply_id("t" + "9" * 5000), "t" + "9" * 5000)
        self.assertEqual(normalise_reply_id("t000"), "t0")

    def test_reply_id_non_ascii_digits_are_not_digits(self) -> None:
        self.assertIsNone(normalise_reply_id("t\u0667"))  # ARABIC-INDIC DIGIT SEVEN

    def test_missing_reply_line_reported(self) -> None:
        reply = parse(lines("@@ READ a.py"))
        self.assertIsNone(reply.reply_to)
        self.assertEqual(kinds(reply), ["missing_reply_id"])
        self.assertEqual(len(reply.actions), 1)

    def test_second_reply_line_malformed(self) -> None:
        reply = parse(lines("@@ REPLY t1", "@@ READ a.py", "@@ REPLY t2"))
        self.assertEqual(reply.reply_to, "t1")
        self.assertEqual(kinds(reply), ["malformed"])
        self.assertEqual(reply.problems[0].line, 3)
        self.assertEqual(len(reply.actions), 1)

    def test_first_reply_wins_even_without_id(self) -> None:
        reply = parse(lines("@@ REPLY", "@@ REPLY t2"))
        self.assertIsNone(reply.reply_to)
        self.assertEqual(kinds(reply), ["malformed", "missing_reply_id"])

    def test_reply_line_late_in_reply_still_counts(self) -> None:
        reply = parse(lines("@@ READ a.py", "@@ REPLY t3"))
        self.assertEqual(reply.reply_to, "t3")
        self.assertEqual(kinds(reply), [])


class SingleLineVerbTests(unittest.TestCase):
    def test_single_line_verbs(self) -> None:
        cases: list[tuple[str, Action]] = [
            ("@@ READ src/a.py", ReadFile(path="src/a.py")),
            ("@@ READ src/a.py 3-5", ReadFile(path="src/a.py", line_range=(3, 5))),
            (
                "@@ FIND src/**/*.py def +main\\(",
                FindInFiles(scope="src/**/*.py", pattern="def +main\\("),
            ),
            ("@@ TREE", ListTree()),
            ("@@ TREE src 2", ListTree(path="src", depth=2)),
            ("@@ RUN python -m pytest -q", RunCommand(command="python -m pytest -q")),
            ("@@ DELETE `old file.txt`", DeleteFile(path="old file.txt")),
        ]
        for line, expected in cases:
            with self.subTest(line=line):
                reply = parse(lines("@@ REPLY t1", line))
                self.assertEqual(kinds(reply), [])
                self.assertEqual(reply.actions, (dataclasses.replace(expected, block_index=1),))

    def test_trailing_blanks_on_sentinel_ignored(self) -> None:
        reply = parse(lines("@@ REPLY t1 \t", "@@ RUN make test   "))
        self.assertEqual(reply.reply_to, "t1")
        self.assertEqual(reply.actions, (RunCommand(command="make test", block_index=1),))

    def test_tool_arg_error_is_malformed(self) -> None:
        reply = parse(lines("@@ REPLY t1", "@@ READ", "@@ FIND .", "@@ READ a.py"))
        self.assertEqual(kinds(reply), ["malformed", "malformed"])
        self.assertEqual([p.line for p in reply.problems], [2, 3])
        self.assertEqual([p.block_index for p in reply.problems], [1, 2])
        self.assertEqual(reply.actions, (ReadFile(path="a.py", block_index=3),))
        self.assertIn("needs a path", reply.problems[0].message)

    def test_huge_numbers_are_malformed_not_an_exception(self) -> None:
        # int() raises ValueError above 4300 digits on 3.11; parse must not.
        digits = "9" * 5000
        for line in (
            f"@@ READ a.py 1-{digits}",
            f"@@ READ a.py {digits}-1",
            f"@@ TREE src {digits}",
        ):
            with self.subTest(line=line[:20]):
                reply = parse(lines("@@ REPLY t1", line, "@@ READ b"))
                self.assertEqual(kinds(reply), ["malformed"])
                self.assertIn("too large", reply.problems[0].message)
                self.assertEqual(reply.actions, (ReadFile(path="b", block_index=2),))
        # Leading zeros do not count; 18 significant digits are accepted.
        reply = parse(lines("@@ REPLY t1", "@@ TREE src " + "0" * 5000 + "3"))
        self.assertEqual(reply.actions, (ListTree(path="src", depth=3, block_index=1),))
        big = "9" * 18
        reply = parse(lines("@@ REPLY t1", f"@@ READ a.py 1-{big}"))
        self.assertEqual(
            reply.actions, (ReadFile(path="a.py", line_range=(1, int(big)), block_index=1),)
        )

    def test_verbs_come_from_the_specs(self) -> None:
        reply = parse(lines("@@ REPLY t1", "@@ GITLOG 5"), (*_SPECS, GITLOG))
        self.assertEqual(kinds(reply), [])
        self.assertEqual(reply.actions, (GitLog(count=5, block_index=1),))
        # The same reply against the built-in specs: GITLOG is unknown.
        self.assertEqual(block_kinds(parse(lines("@@ GITLOG 5"))), ["unknown_verb"])
        # A parser without EDIT does not know EDIT; the body lines are prose.
        only_read = [spec for spec in _SPECS if spec.verb == "READ"]
        reply = parse(lines("@@ REPLY t1", "@@ READ a", "@@ EDIT b"), only_read)
        self.assertEqual(kinds(reply), ["unknown_verb"])
        self.assertEqual(reply.actions, (ReadFile(path="a", block_index=1),))


class BodyVerbTests(unittest.TestCase):
    def test_edit_single_hunk(self) -> None:
        reply = parse(
            lines(
                "@@ REPLY t3",
                "@@ EDIT src/app/util.py",
                "@@ SEARCH",
                "def helper(x):",
                "    return x + 1",
                "@@ REPLACE",
                "def add_one(x):",
                "    return x + 1",
                "@@ END",
            )
        )
        self.assertEqual(kinds(reply), [])
        self.assertEqual(
            reply.actions,
            (
                EditFile(
                    path="src/app/util.py",
                    hunks=(
                        Hunk(
                            search="def helper(x):\n    return x + 1",
                            replace="def add_one(x):\n    return x + 1",
                        ),
                    ),
                    block_index=1,
                ),
            ),
        )

    def test_edit_multiple_hunks(self) -> None:
        reply = parse(
            lines(
                "@@ REPLY t3",
                "@@ EDIT src/app/util.py",
                "",
                "@@ SEARCH",
                "import os",
                "@@ REPLACE",
                "import os",
                "import sys",
                "@@ SEARCH",
                "def helper(x):",
                "@@ REPLACE",
                "@@ END",
            )
        )
        self.assertEqual(kinds(reply), [])
        (action,) = reply.actions
        assert isinstance(action, EditFile)
        self.assertEqual(
            action.hunks,
            (
                Hunk(search="import os", replace="import os\nimport sys"),
                Hunk(search="def helper(x):", replace=""),
            ),
        )

    def test_create_body_trailing_newline_added(self) -> None:
        reply = parse(
            lines("@@ REPLY t4", "@@ CREATE tests/test_util.py", "a = 1", "b = 2", "@@ END")
        )
        self.assertEqual(kinds(reply), [])
        self.assertEqual(
            reply.actions,
            (CreateFile(path="tests/test_util.py", content="a = 1\nb = 2\n", block_index=1),),
        )
        # A trailing blank body line is content: the file ends with an empty line.
        reply = parse(lines("@@ REPLY t4", "@@ CREATE x.txt", "a", "", "@@ END"))
        self.assertEqual(reply.actions, (CreateFile(path="x.txt", content="a\n\n", block_index=1),))

    def test_create_empty_body(self) -> None:
        reply = parse(lines("@@ REPLY t4", "@@ CREATE pkg/__init__.py", "@@ END"))
        self.assertEqual(kinds(reply), [])
        self.assertEqual(
            reply.actions, (CreateFile(path="pkg/__init__.py", content="", block_index=1),)
        )
        reply = parse(lines("@@ REPLY t4", "@@ CREATE blank.txt", "", "@@ END"))
        self.assertEqual(
            reply.actions, (CreateFile(path="blank.txt", content="\n", block_index=1),)
        )

    def test_rewrite(self) -> None:
        reply = parse(
            lines("@@ REPLY t5", "@@ REWRITE README.md", "# Title", "", "Text.", "@@ END")
        )
        self.assertEqual(kinds(reply), [])
        self.assertEqual(
            reply.actions,
            (RewriteFile(path="README.md", content="# Title\n\nText.\n", block_index=1),),
        )

    def test_done_body(self) -> None:
        reply = parse(
            lines(
                "@@ REPLY t6",
                "@@ DONE",
                "Renamed helper.",
                "Ran the tests.",
                "@@ END",
            )
        )
        self.assertEqual(kinds(reply), [])
        self.assertEqual(
            reply.actions,
            (Finish(summary="Renamed helper.\nRan the tests.", block_index=1),),
        )

    def test_section_line_with_text_after_it_malformed(self) -> None:
        # Ignoring the text would search for less than the model meant.
        for opening in ("@@ SEARCH def helper(x):", "@@ REPLACE def add_one(x):"):
            with self.subTest(opening=opening):
                body = (
                    ["@@ SEARCH def helper(x):", "    pass", "@@ REPLACE", "x"]
                    if "SEARCH" in opening
                    else ["@@ SEARCH", "def helper(x):", opening, "x"]
                )
                reply = parse(lines("@@ REPLY t1", "@@ EDIT a.py", *body, "@@ END", "@@ READ b"))
                self.assertEqual(kinds(reply), ["malformed"])
                self.assertEqual(reply.actions, (ReadFile(path="b", block_index=2),))

    def test_end_with_text_after_it_still_closes(self) -> None:
        reply = parse(lines("@@ REPLY t1", "@@ CREATE a.txt", "x", "@@ END CREATE", "@@ READ b"))
        self.assertEqual(kinds(reply), [])
        self.assertEqual(
            reply.actions,
            (
                CreateFile(path="a.txt", content="x\n", block_index=1),
                ReadFile(path="b", block_index=2),
            ),
        )


class WaitingTests(unittest.TestCase):
    def test_waiting_only_sentinels(self) -> None:
        reply = parse(lines("@@ REPLY t2", "Got part 1 of 3.", "@@ WAITING"))
        self.assertTrue(reply.waiting)
        self.assertEqual(reply.actions, ())
        self.assertEqual(kinds(reply), [])
        self.assertTrue(parse(lines("@@ WAITING")).waiting)

    def test_waiting_with_actions_is_not_waiting(self) -> None:
        reply = parse(lines("@@ REPLY t2", "@@ WAITING", "@@ READ a.py"))
        self.assertFalse(reply.waiting)
        self.assertEqual(len(reply.actions), 1)
        self.assertFalse(parse(lines("@@ REPLY t2", "@@ WAITING", "@@ FOO")).waiting)
        self.assertFalse(parse(lines("@@ REPLY t2")).waiting)
        self.assertFalse(parse("").waiting)


class ProseAndFenceTests(unittest.TestCase):
    def test_prose_ignored_and_kept(self) -> None:
        reply = parse(
            lines(
                "@@ REPLY t1",
                "I will read the file first.",
                "",
                "@@ READ a.py",
                "Then I will **decide**.",
            )
        )
        self.assertEqual(kinds(reply), [])
        self.assertEqual(reply.actions, (ReadFile(path="a.py", block_index=1),))
        self.assertIn("I will read the file first.", reply.prose)
        self.assertIn("Then I will **decide**.", reply.prose)
        self.assertNotIn("@@", reply.prose)

    def test_body_lines_are_not_prose(self) -> None:
        reply = parse(lines("@@ REPLY t1", "before", "@@ CREATE a", "inside", "@@ END", "after"))
        self.assertIn("before", reply.prose)
        self.assertIn("after", reply.prose)
        self.assertNotIn("inside", reply.prose)

    def test_fence_outside_body_ignored(self) -> None:
        reply = parse(
            lines(
                "@@ REPLY t1",
                "````",
                "@@ CREATE a.py",
                "x = 1",
                "@@ END",
                "````",
                "~~~~text",
                "@@ RUN make",
                "~~~~",
            )
        )
        self.assertEqual(kinds(reply), [])
        self.assertEqual(
            reply.actions,
            (
                CreateFile(path="a.py", content="x = 1\n", block_index=1),
                RunCommand(command="make", block_index=2),
            ),
        )

    def test_fence_inside_body_is_content(self) -> None:
        reply = parse(
            lines(
                "@@ REPLY t1",
                "````",
                "@@ EDIT docs/example.md",
                "@@ SEARCH",
                "```python",
                'print("hi")',
                "```",
                "@@@ END",
                "@@ REPLACE",
                "```python",
                'print("hello")',
                "```",
                "@@@ END",
                "@@ END",
                "````",
            )
        )
        self.assertEqual(kinds(reply), [])
        self.assertEqual(
            reply.actions,
            (
                EditFile(
                    path="docs/example.md",
                    hunks=(
                        Hunk(
                            search='```python\nprint("hi")\n```\n@@ END',
                            replace='```python\nprint("hello")\n```\n@@ END',
                        ),
                    ),
                    block_index=1,
                ),
            ),
        )

    def test_closing_fence_before_end_refused(self) -> None:
        reply = parse(
            lines(
                "@@ REPLY t1",
                "````",
                "@@ EDIT a.py",
                "@@ SEARCH",
                "x = 1",
                "@@ REPLACE",
                "x = 2",
                "````",
                "",
                "@@ END",
                "@@ READ b.py",
            )
        )
        self.assertEqual(kinds(reply), ["fence_in_body"])
        self.assertEqual(reply.problems[0].block_index, 1)
        self.assertIn("put `@@ END` inside the fence", reply.problems[0].message)
        self.assertEqual(reply.actions, (ReadFile(path="b.py", block_index=2),))

    def test_closing_fence_rules(self) -> None:
        def create(opening_fence: str, last_line: str) -> list[str]:
            return block_kinds(
                parse(lines(opening_fence, "@@ CREATE a.md", "text", last_line, "@@ END"))
            )

        # A longer fence of the same character also closes the wrapper.
        self.assertEqual(create("```", "`````"), ["fence_in_body"])
        self.assertEqual(create("~~~~ md", "~~~~"), ["fence_in_body"])
        # A shorter fence or the other character is content.
        self.assertEqual(create("````", "```"), [])
        self.assertEqual(create("````", "~~~~"), [])
        # Without a fence before the opening sentinel there is nothing to compare.
        self.assertEqual(create("prose", "````"), [])
        # A fence in the middle of the body stays content.
        reply = parse(lines("````", "@@ CREATE a.md", "````", "text", "@@ END", "````"))
        self.assertEqual(block_kinds(reply), [])
        self.assertEqual(
            reply.actions[0], CreateFile(path="a.md", content="````\ntext\n", block_index=1)
        )

    def test_fence_before_restarted_block_is_remembered(self) -> None:
        # The first block lacks its END; the line right before the next
        # opening sentinel is a fence inside that refused body. The restarted
        # block remembers it and its own closing fence before END is refused.
        reply = parse(
            lines(
                "@@ REPLY t1",
                "````",
                "@@ CREATE a.txt",
                "x",
                "````",
                "",
                "````",
                "@@ CREATE b.txt",
                "y",
                "````",
                "@@ END",
            )
        )
        self.assertEqual(kinds(reply), ["missing_end", "fence_in_body"])
        self.assertEqual([p.block_index for p in reply.problems], [1, 2])
        self.assertEqual(reply.actions, ())
        # A section line between the fence and the restart breaks the link.
        reply = parse(
            lines(
                "@@ REPLY t1",
                "@@ EDIT a.py",
                "@@ SEARCH",
                "````",
                "@@ REPLACE",
                "@@ CREATE b.txt",
                "y",
                "````",
                "@@ END",
            )
        )
        self.assertEqual(kinds(reply), ["missing_end"])
        self.assertEqual(
            reply.actions, (CreateFile(path="b.txt", content="y\n````\n", block_index=2),)
        )

    def test_fence_memory_reset_by_end_and_other_sentinels(self) -> None:
        # P 1.5 "immediately before an opening sentinel": a block that opens
        # right after the END of a block whose last body line is a fence did
        # not follow that fence line.
        reply = parse(
            lines(
                "@@ REPLY t1",
                "@@ CREATE a.md",
                "x",
                "```",
                "@@ END",
                "@@ CREATE b.md",
                "y",
                "```",
                "@@ END",
            )
        )
        self.assertEqual(kinds(reply), [])
        self.assertEqual(len(reply.actions), 2)
        # A sentinel line between the fence and the opening sentinel breaks the link.
        for between in ("@@ REPLY t1", "@@ READ c", "@@ WAITING", "@@ FROB x"):
            with self.subTest(between=between):
                reply = parse(lines("```", between, "@@ CREATE b.md", "y", "```", "@@ END"))
                self.assertNotIn("fence_in_body", kinds(reply))
                self.assertIn(
                    CreateFile(
                        path="b.md", content="y\n```\n", block_index=reply.actions[-1].block_index
                    ),
                    reply.actions,
                )
        # Control: directly before the opening sentinel the fence is remembered.
        reply = parse(lines("@@ REPLY t1", "```", "@@ CREATE b.md", "y", "```", "@@ END"))
        self.assertEqual(kinds(reply), ["fence_in_body"])

    def test_control_characters_escaped_in_messages(self) -> None:
        reply = parse(lines("@@ REPLY t1", "@@ CREATE a\x1b[31mb.txt", "x"))
        (problem,) = reply.problems
        self.assertEqual(problem.kind, "truncated")
        self.assertNotIn("\x1b", problem.message)
        self.assertIn("CREATE a\\x1b[31mb.txt", problem.message)
        reply = parse(lines("@@ REPLY t1", "@@ EDIT \x07a\x7fb\x9bc", "@@ SEARCH", "x"))
        (problem,) = reply.problems
        self.assertIn("EDIT \\x07a\\x7fb\\x9bc", problem.message)
        for char in "\x07\x7f\x9b":
            self.assertNotIn(char, problem.message)

    def test_closing_fence_with_glued_markup_outside_body_is_prose(self) -> None:
        reply = parse(
            lines(
                "@@ REPLY t1",
                "````",
                "@@ EDIT a.py",
                "@@ SEARCH",
                "x = 1",
                "@@ REPLACE",
                "x = 2",
                "@@ END",
                "````</invoke>",
                "```</parameter>",
                "@@ READ b.py",
            )
        )
        self.assertEqual(kinds(reply), [])
        self.assertEqual(len(reply.actions), 2)
        self.assertIn("````</invoke>", reply.prose)

    def test_stray_markup_after_end_is_prose(self) -> None:
        reply = parse(
            lines(
                "@@ REPLY t1",
                "@@ CREATE a.txt",
                "x",
                "@@ END",
                "</invoke>",
                "</parameter>",
                "@@ DONE",
                "done",
                "@@ END",
                "</parameter>",
                "</invoke>",
            )
        )
        self.assertEqual(kinds(reply), [])
        self.assertEqual(
            reply.actions,
            (
                CreateFile(path="a.txt", content="x\n", block_index=1),
                Finish(summary="done", block_index=2),
            ),
        )
        self.assertIn("</invoke>", reply.prose)

    def test_block_repeated_twice_gives_two_actions(self) -> None:
        block = ["@@ EDIT a.py", "@@ SEARCH", "x = 1", "@@ REPLACE", "x = 2", "@@ END"]
        reply = parse(lines("@@ REPLY t1", *block, "Here it is again:", *block))
        self.assertEqual(kinds(reply), [])
        self.assertEqual(len(reply.actions), 2)
        first, second = reply.actions
        self.assertEqual(plain(first), plain(second))
        self.assertEqual((first.block_index, second.block_index), (1, 2))


class EscapeTests(unittest.TestCase):
    def test_escape_rule_unescapes(self) -> None:
        reply = parse(
            lines(
                "@@ REPLY t1",
                "@@ CREATE notes.md",
                "@@@ END",
                "  @@@ EDIT x",
                "\t@@@ SEARCH",
                "@@@",
                "@@",
                "@ x",
                "@@ END",
            )
        )
        self.assertEqual(kinds(reply), [])
        self.assertEqual(
            reply.actions,
            (
                CreateFile(
                    path="notes.md",
                    content="@@ END\n  @@ EDIT x\n\t@@ SEARCH\n@@\n@@\n@ x\n",
                    block_index=1,
                ),
            ),
        )

    def test_escape_rule_double_at(self) -> None:
        self.assertEqual(unescape_body_line("@@@@ x"), "@@@ x")
        self.assertEqual(unescape_body_line("  @@@@@ END"), "  @@@@ END")
        self.assertEqual(unescape_body_line("@@@ END"), "@@ END")
        self.assertEqual(unescape_body_line("@@ x"), "@@ x")
        self.assertEqual(unescape_body_line("x @@@ y"), "x @@@ y")
        reply = parse(lines("@@ REPLY t1", "@@ CREATE a", "@@@@ x", "@@ END"))
        self.assertEqual(reply.actions, (CreateFile(path="a", content="@@@ x\n", block_index=1),))

    def test_escape_at_line(self) -> None:
        self.assertEqual(escape_at_line("@@ END"), "@@@ END")
        self.assertEqual(escape_at_line("  @@ -1,3 +1,4 @@"), "  @@@ -1,3 +1,4 @@")
        self.assertEqual(escape_at_line("@@@ x"), "@@@@ x")
        self.assertEqual(escape_at_line("@ x"), "@ x")
        self.assertEqual(escape_at_line("x @@ END"), "x @@ END")
        self.assertEqual(escape_at_line(""), "")
        # Characters the normalisation turns into a blank or removes count as
        # leading blanks, so the escaped line never becomes a sentinel.
        self.assertEqual(escape_at_line("\u00a0@@ END"), "\u00a0@@@ END")
        self.assertEqual(escape_at_line("\u200b@@ END"), "\u200b@@@ END")

    def test_escape_roundtrip(self) -> None:
        samples = ["@@ END", "  @@ x", "@@@", "@", "", "plain", "\t@@@@ y", "\u00a0@@ END", "a@@ b"]
        for line in samples:
            with self.subTest(line=line):
                escaped = escape_at_line(line)
                self.assertEqual(unescape_body_line(escaped), line)
                # After normalisation an escaped line is never a sentinel line.
                normal = normalise(escaped)
                self.assertIsNone(SENTINEL.match(normal))

    def test_parse_leaves_html_entities_verbatim(self) -> None:
        reply = parse(lines("@@ REPLY t1", "@@ CREATE a.java", "List&lt;String&gt; x;", "@@ END"))
        self.assertEqual(
            reply.actions,
            (CreateFile(path="a.java", content="List&lt;String&gt; x;\n", block_index=1),),
        )


class DamageTests(unittest.TestCase):
    def test_truncated_in_body_refused_earlier_blocks_kept(self) -> None:
        reply = parse(
            "@@ REPLY t3\n"
            "@@ EDIT src/app/util.py\n@@ SEARCH\nimport os\n@@ REPLACE\nimport sys\n@@ END\n"
            "@@ EDIT src/app/main.py\n@@ SEARCH\nmain()\n@@ REPLACE\nmain(argv"
        )
        self.assertEqual(kinds(reply), ["truncated"])
        problem = reply.problems[0]
        self.assertEqual(problem.block_index, 2)
        self.assertIn("EDIT src/app/main.py", problem.message)
        self.assertIn("REPLACE", problem.message)
        self.assertEqual(len(reply.actions), 1)
        action = reply.actions[0]
        assert isinstance(action, EditFile)
        self.assertEqual(action.path, "src/app/util.py")

    def test_end_of_text_inside_body_is_truncated_and_not_returned(self) -> None:
        for text in (
            lines("@@ REPLY t1", "@@ CREATE a.txt", "x"),
            lines("@@ REPLY t1", "@@ DONE", "all done"),
            lines("@@ REPLY t1", "@@ EDIT a.py"),
            lines("@@ REPLY t1", "@@ EDIT a.py", "@@ SEARCH", "x"),
            "@@ REPLY t1\n@@ CREATE a.txt",
        ):
            with self.subTest(text=text):
                reply = parse(text)
                self.assertEqual(kinds(reply), ["truncated"])
                self.assertEqual(reply.actions, ())

    def test_missing_end_detected_by_any_sentinel(self) -> None:
        for intruder in (
            "@@ READ b.py",
            "@@ FROB x",
            "@@ REPLY t1",
            "@@ WAITING",
            "@@ CREATE c.txt",
        ):
            with self.subTest(intruder=intruder):
                text = lines("@@ REPLY t1", "@@ CREATE a.txt", "x", intruder, "y", "@@ END")
                reply = parse(text)
                self.assertEqual(kinds(reply)[0], "missing_end")
                self.assertEqual(reply.problems[0].block_index, 1)
                self.assertEqual(reply.problems[0].line, 4)
                self.assertFalse(
                    any(isinstance(a, CreateFile) and a.path == "a.txt" for a in reply.actions)
                )
        # Parsing restarts at the intruding line: the next block is parsed.
        reply = parse(
            lines("@@ REPLY t1", "@@ CREATE a.txt", "x", "@@ CREATE c.txt", "y", "@@ END")
        )
        self.assertEqual(kinds(reply), ["missing_end"])
        self.assertEqual(reply.actions, (CreateFile(path="c.txt", content="y\n", block_index=2),))
        # A REPLY inside a body is missing_end; after the restart it is the reply line.
        reply = parse(lines("@@ CREATE a.txt", "x", "@@ REPLY t4", "@@ READ b"))
        self.assertEqual(kinds(reply), ["missing_end"])
        self.assertEqual(reply.reply_to, "t4")
        # Inside an EDIT body as well, in every section.
        for where in (
            ["@@ EDIT a"],
            ["@@ EDIT a", "@@ SEARCH", "x"],
            ["@@ EDIT a", "@@ SEARCH", "x", "@@ REPLACE", "y"],
        ):
            with self.subTest(where=where):
                reply = parse(lines("@@ REPLY t1", *where, "@@ READ b"))
                self.assertEqual(kinds(reply), ["missing_end"])
                self.assertEqual(reply.actions, (ReadFile(path="b", block_index=2),))
        # SEARCH inside a CREATE body is not in a valid position.
        reply = parse(lines("@@ REPLY t1", "@@ CREATE a", "@@ SEARCH", "x"))
        self.assertEqual(kinds(reply), ["missing_end", "malformed"])

    def test_section_outside_edit_malformed(self) -> None:
        reply = parse(lines("@@ REPLY t1", "@@ SEARCH", "x", "@@ REPLACE", "y", "@@ READ a"))
        self.assertEqual(kinds(reply), ["malformed", "malformed"])
        self.assertEqual([p.line for p in reply.problems], [2, 4])
        self.assertEqual(reply.actions, (ReadFile(path="a", block_index=1),))

    def test_edit_without_sections_malformed(self) -> None:
        reply = parse(lines("@@ REPLY t1", "@@ EDIT a.py", "", "@@ END", "@@ READ b"))
        self.assertEqual(kinds(reply), ["malformed"])
        self.assertEqual(reply.problems[0].block_index, 1)
        self.assertEqual(reply.actions, (ReadFile(path="b", block_index=2),))

    def test_search_after_search_malformed(self) -> None:
        reply = parse(
            lines(
                "@@ REPLY t1",
                "@@ EDIT a.py",
                "@@ SEARCH",
                "x",
                "@@ SEARCH",
                "y",
                "@@ REPLACE",
                "z",
                "@@ END",
            )
        )
        self.assertEqual(kinds(reply), ["malformed"])
        self.assertEqual(reply.actions, ())

    def test_replace_before_search_and_after_replace_malformed(self) -> None:
        swapped = lines(
            "@@ REPLY t1", "@@ EDIT a.py", "@@ REPLACE", "y", "@@ SEARCH", "x", "@@ END"
        )
        twice = lines(
            "@@ REPLY t1",
            "@@ EDIT a.py",
            "@@ SEARCH",
            "x",
            "@@ REPLACE",
            "y",
            "@@ REPLACE",
            "z",
            "@@ END",
        )
        no_replace = lines("@@ REPLY t1", "@@ EDIT a.py", "@@ SEARCH", "x", "@@ END")
        ends_after_search = lines(
            "@@ REPLY t1",
            "@@ EDIT a.py",
            "@@ SEARCH",
            "x",
            "@@ REPLACE",
            "y",
            "@@ SEARCH",
            "z",
            "@@ END",
        )
        for text in (swapped, twice, no_replace, ends_after_search):
            with self.subTest(text=text):
                reply = parse(text)
                # One problem per block, even when more is wrong with it.
                self.assertEqual(kinds(reply), ["malformed"])
                self.assertEqual(reply.actions, ())

    def test_text_between_edit_and_search_malformed(self) -> None:
        for between in ("Here is the change:", "```python", "    x"):
            with self.subTest(between=between):
                reply = parse(
                    lines(
                        "@@ REPLY t1",
                        "@@ EDIT a.py",
                        "",
                        between,
                        "@@ SEARCH",
                        "x",
                        "@@ REPLACE",
                        "y",
                        "@@ END",
                    )
                )
                self.assertEqual(kinds(reply), ["malformed"])
                self.assertEqual(reply.problems[0].line, 4)
                self.assertEqual(reply.actions, ())
        # Blank lines (also whitespace-only ones) are allowed there.
        reply = parse(
            lines(
                "@@ REPLY t1",
                "@@ EDIT a.py",
                "",
                "  \t",
                "@@ SEARCH",
                "x",
                "@@ REPLACE",
                "y",
                "@@ END",
            )
        )
        self.assertEqual(kinds(reply), [])

    def test_empty_search_malformed(self) -> None:
        for search in ([], [""], ["  ", "\t"]):
            with self.subTest(search=search):
                reply = parse(
                    lines(
                        "@@ REPLY t1",
                        "@@ EDIT a.py",
                        "@@ SEARCH",
                        *search,
                        "@@ REPLACE",
                        "y",
                        "@@ END",
                    )
                )
                self.assertEqual(kinds(reply), ["malformed"])
                self.assertEqual(reply.actions, ())

    def test_refused_block_still_reports_missing_end_and_truncated(self) -> None:
        # P 1.7 rows 1 and 2 have no condition: a block refused already
        # still reports that its END is missing or that the reply was cut off.
        reply = parse(lines("@@ REPLY t1", "@@ EDIT a.py", "text", "@@ SEARCH", "x", "@@ READ b"))
        self.assertEqual(kinds(reply), ["malformed", "missing_end"])
        self.assertEqual([p.block_index for p in reply.problems], [1, 1])
        self.assertEqual([p.line for p in reply.problems], [3, 6])
        self.assertEqual(reply.actions, (ReadFile(path="b", block_index=2),))
        reply = parse(lines("@@ REPLY t1", "@@ EDIT a.py", "text", "@@ SEARCH", "x"))
        self.assertEqual(kinds(reply), ["malformed", "truncated"])
        self.assertEqual([p.block_index for p in reply.problems], [1, 1])
        self.assertIn("SEARCH section", reply.problems[1].message)
        reply = parse(
            lines(
                "@@ REPLY t1",
                "@@ EDIT a",
                "junk",
                "@@ SEARCH",
                "foo",
                "@@ REPLACE",
                "bar",
                "@@ CREATE b",
                "zz",
                "@@ END",
            )
        )
        self.assertEqual(kinds(reply), ["malformed", "missing_end"])
        self.assertEqual(reply.actions, (CreateFile(path="b", content="zz\n", block_index=2),))

    def test_repeated_malformed_findings_reported_once(self) -> None:
        reply = parse(
            lines(
                "@@ REPLY t1",
                "@@ EDIT a.py",
                "junk",
                "more junk",
                "@@ REPLACE",
                "x",
                "@@ REPLACE",
                "y",
                "@@ END",
            )
        )
        self.assertEqual(kinds(reply), ["malformed"])
        self.assertEqual(reply.problems[0].line, 3)
        self.assertEqual(reply.actions, ())

    def test_stray_end_after_prose_suspect_early_end(self) -> None:
        reply = parse(
            lines(
                "@@ REPLY t1",
                "@@ READ z",
                "@@ CREATE docs/protocol.md",
                "A body ends with",
                "@@ END",
                "and the rest of the file.",
                "",
                "@@ END",
                "@@ READ b",
            )
        )
        self.assertEqual(kinds(reply), ["suspect_early_end"])
        problem = reply.problems[0]
        self.assertEqual(problem.block_index, 2)
        self.assertEqual(problem.line, 8)
        self.assertIn("write it as `@@@ END`", problem.message)
        self.assertEqual(
            reply.actions, (ReadFile(path="z", block_index=1), ReadFile(path="b", block_index=3))
        )

    def test_stray_end_after_blank_ignored(self) -> None:
        for between in ([], [""], ["", "  "]):
            with self.subTest(between=between):
                reply = parse(
                    lines("@@ REPLY t1", "@@ CREATE a", "x", "@@ END", *between, "@@ END")
                )
                self.assertEqual(kinds(reply), ["malformed"])
                self.assertEqual(
                    reply.actions, (CreateFile(path="a", content="x\n", block_index=1),)
                )

    def test_stray_end_without_closed_block_malformed(self) -> None:
        # No block was closed before the stray END.
        self.assertEqual(kinds(parse(lines("@@ REPLY t1", "prose", "@@ END"))), ["malformed"])
        # Only a single-line verb came before it: it has no body to close early.
        reply = parse(lines("@@ REPLY t1", "@@ READ a", "prose", "@@ END"))
        self.assertEqual(kinds(reply), ["malformed"])
        self.assertEqual(reply.actions, (ReadFile(path="a", block_index=1),))
        # A second stray END after a suspect one is malformed.
        reply = parse(lines("@@ CREATE a", "x", "@@ END", "y", "@@ END", "z", "@@ END"))
        self.assertEqual(block_kinds(reply), ["suspect_early_end", "malformed"])

    def test_a_command_of_several_lines(self) -> None:
        here = "cat > a.md <<'EOF'\n# Title\n\n```\ncode's\n```\nEOF"
        python = "python3 -c '\nimport sys\nprint(1)\n'"
        commit = "git commit -m \"$(cat <<'EOF'\nIt's (done\nEOF\n)\""
        for command in (here, python, commit, "make \\\n  test", "ls |\nwc -l", "(cd a\nls)"):
            for before, after in (
                ("Ok.\n````\n@@ REPLY t1\n", "\n````\nBye."),
                ("@@ REPLY t1\n", ""),
                ("@@ REPLY t1\n", "\n\nBye."),
                ("@@ REPLY t1\n", "\n@@ END"),
                ("````\n@@ REPLY t1\n", "\n@@ END\n````"),
                ("````\n@@ REPLY t1\n", "\n@@ READ a\n````"),
            ):
                with self.subTest(command=command, after=after):
                    reply = parse(f"{before}@@ RUN {command}{after}")
                    self.assertEqual(kinds(reply), [])
                    self.assertEqual(plain(reply.actions[0]), RunCommand(command=command))
        reply = parse("````\n@@ REPLY t1\n@@ RUN cd a\nmake\n@@ END\n````")
        self.assertEqual(plain(reply.actions[0]), RunCommand(command="cd a\nmake"))
        reply = parse("````\n@@ REPLY t1\n@@ RUN\ncd a\nmake\n@@ END\n````")
        self.assertEqual(plain(reply.actions[0]), RunCommand(command="cd a\nmake"))

    def test_a_command_is_never_run_in_part(self) -> None:
        for block, kind in (
            ("@@ RUN cat <<'EOF'\none", "truncated"),
            ("@@ RUN python -c '\nprint(1)", "truncated"),
            ("@@ RUN cd a\nmake", "malformed"),
        ):
            with self.subTest(block=block):
                reply = parse(f"````\n@@ REPLY t1\n{block}\n````")
                self.assertEqual((kinds(reply), reply.actions), ([kind], ()))
        for command in ("echo $((1<<2))", "echo it\\'s # don't", "cat <<<'a b'", "echo ')'"):
            with self.subTest(command=command):
                reply = parse(f"Ok\n@@ REPLY t1\n@@ RUN {command}\nBye.")
                self.assertEqual(plain(reply.actions[0]), RunCommand(command=command))

    def test_stray_end_looks_past_sentinels_without_end(self) -> None:
        # P 1.7: "preceded by non-blank prose since the last closed block".
        # A single-line verb, REPLY, WAITING, a stray section line or an
        # unknown verb closes no block, so the block closed early is refused.
        rewrite = ("@@ REWRITE a.py", "import os", "X = '''", "@@ END", "'''")
        for intruder in ("@@ READ b.py", "@@ RUN make", "@@ SEARCH", "@@ WAITING", "@@ FROB x"):
            with self.subTest(intruder=intruder):
                reply = parse(lines("@@ REPLY t1", *rewrite, intruder, "print(X)", "@@ END"))
                self.assertIn("suspect_early_end", kinds(reply))
                (problem,) = [p for p in reply.problems if p.kind == "suspect_early_end"]
                self.assertEqual(problem.block_index, 1)
                self.assertEqual(problem.line, 9)
                self.assertFalse(any(isinstance(a, RewriteFile) for a in reply.actions))
        reply = parse(lines("@@ REPLY t1", *rewrite, "@@ READ b.py", "print(X)", "@@ END"))
        self.assertEqual(kinds(reply), ["suspect_early_end"])
        self.assertEqual(reply.actions, (ReadFile(path="b.py", block_index=2),))
        # Blank lines only between: the stray END is malformed, the block is kept.
        reply = parse(lines("@@ REPLY t1", "@@ CREATE a", "x", "@@ END", "@@ READ ls", "", "@@ END"))
        self.assertEqual(kinds(reply), ["malformed"])
        self.assertEqual(len(reply.actions), 2)
        # The prose before a malformed stray END still counts for a later one.
        reply = parse(
            lines("@@ REPLY t1", "@@ CREATE a", "x", "@@ END", "@@ END", "rest", "@@ END")
        )
        self.assertEqual(kinds(reply), ["malformed", "suspect_early_end"])
        self.assertEqual(reply.actions, ())
        # A block closed by END in between becomes the last closed block.
        reply = parse(
            lines(
                "@@ REPLY t1",
                "@@ CREATE a",
                "x",
                "@@ END",
                "prose",
                "@@ CREATE b",
                "y",
                "@@ END",
                "@@ END",
            )
        )
        self.assertEqual(kinds(reply), ["malformed"])
        self.assertEqual(len(reply.actions), 2)

    def test_stray_end_after_missing_end_names_the_restarted_block(self) -> None:
        # A block ended by `missing_end` is the last block that ended: its
        # real END, found later, is blamed on it and not on an earlier
        # correct block for another file (P 1.7 row 1).
        reply = parse(
            lines(
                "@@ REPLY t1",
                "@@ CREATE a.txt",
                "good",
                "@@ END",
                "@@ CREATE b.md",
                "doc",
                "@@ READ x",
                "more doc",
                "@@ END",
            )
        )
        self.assertEqual(kinds(reply), ["missing_end", "suspect_early_end"])
        self.assertEqual([p.block_index for p in reply.problems], [2, 2])
        self.assertEqual(reply.problems[1].line, 9)
        self.assertEqual(
            reply.actions,
            (
                CreateFile(path="a.txt", content="good\n", block_index=1),
                ReadFile(path="x", block_index=3),
            ),
        )
        # Blank lines only after the restart: the stray END is malformed.
        reply = parse(
            lines(
                "@@ REPLY t1",
                "@@ CREATE a",
                "x",
                "@@ END",
                "@@ CREATE b",
                "y",
                "@@ READ ls",
                "",
                "@@ END",
            )
        )
        self.assertEqual(kinds(reply), ["missing_end", "malformed"])
        self.assertEqual(len(reply.actions), 2)

    def test_unknown_verb_problem(self) -> None:
        reply = parse(lines("@@ REPLY t1", "@@ PATCH a.py", "@@ READ a.py"))
        self.assertEqual(kinds(reply), ["unknown_verb"])
        self.assertEqual(reply.problems[0].line, 2)
        self.assertIn("PATCH", reply.problems[0].message)
        self.assertEqual(reply.actions, (ReadFile(path="a.py", block_index=1),))

    def test_lowercase_or_glued_verbs_are_prose(self) -> None:
        reply = parse(
            lines("@@ REPLY t1", "@@ edit a.py", "@@EDIT a.py", "@@ EDIT: a.py", "@@ READ b")
        )
        self.assertEqual(kinds(reply), [])
        self.assertEqual(reply.actions, (ReadFile(path="b", block_index=1),))

    def test_problem_messages_name_block_verb_and_path(self) -> None:
        reply = parse(
            lines("@@ REPLY t1", "@@ READ a", "@@ EDIT src/app/main.py", "@@ SEARCH", "x")
        )
        (problem,) = reply.problems
        self.assertTrue(
            problem.message.startswith("block 2 (EDIT src/app/main.py): truncated"), problem.message
        )


# A fake markup component in the shape of a reply the chat damaged in the
# The opening tag and its attribute line are gone, and the
# `@@ REPLACE` line of the second change was lost with them.
_DAMAGED_MARKUP = (
    "@@ REPLY t1",
    "@@ EDIT components/Banner.tsx",
    "@@ SEARCH",
    '            {content.banner.primary.href}] rounded-[0.5rem]"',
    "          >",
    '            <svg aria-hidden="true" className="h-4 w-4">',
    "@@ REPLACE",
    '            {content.banner.primary.href}] rounded-[0.5rem]"',
    "          >",
    '            <svg aria-hidden="true" className="h-4 w-4">',
    "@@ SEARCH",
    "            {content.banner.secondary.href}</svg>",
    "          </Anchor>",
    "@@ END",
)


class NextStepTests(unittest.TestCase):
    """Every problem names the next step, for the model and the user."""

    def only(self, reply: ModelReply, kind: str) -> str:
        found = [p.message for p in reply.problems if p.kind == kind]
        self.assertEqual(len(found), 1, [p.message for p in reply.problems])
        return found[0]

    def test_search_without_replace_names_counts_and_next_step(self) -> None:
        reply = parse(lines(*_DAMAGED_MARKUP))
        self.assertEqual(reply.actions, ())
        message = self.only(reply, "malformed")
        self.assertTrue(
            message.startswith(
                "block 1 (EDIT components/Banner.tsx): malformed, `@@ SEARCH` without `@@ REPLACE`"
            ),
            message,
        )
        self.assertIn("2 `@@ SEARCH` lines and 1 `@@ REPLACE` line", message)
        self.assertIn("a SEARCH section without its REPLACE section", message)
        self.assertIn("resend the whole block", message)
        self.assertIn("four-backtick fence", message)

    def test_search_only_block_counts(self) -> None:
        reply = parse(
            lines("@@ REPLY t1", "@@ EDIT a.tsx", "@@ SEARCH", "<Box>", "</Box>", "@@ END")
        )
        message = self.only(reply, "malformed")
        self.assertIn("1 `@@ SEARCH` line and 0 `@@ REPLACE` lines", message)
        self.assertIn("resend the whole block", message)

    def test_every_problem_kind_has_next_step(self) -> None:
        cases: tuple[tuple[str, tuple[str, ...], str, str], ...] = (
            (
                "text before SEARCH",
                ("@@ EDIT a.py", "stray", "@@ SEARCH", "x", "@@ REPLACE", "y", "@@ END"),
                "malformed",
                "put `@@ SEARCH` on the line after `@@ EDIT`",
            ),
            (
                "text after SEARCH",
                ("@@ EDIT a.py", "@@ SEARCH x", "y", "@@ REPLACE", "z", "@@ END"),
                "malformed",
                "resend the whole block",
            ),
            (
                "SEARCH after SEARCH",
                ("@@ EDIT a.py", "@@ SEARCH", "x", "@@ SEARCH", "y", "@@ REPLACE", "z", "@@ END"),
                "malformed",
                "every `@@ SEARCH` section needs its `@@ REPLACE` section",
            ),
            (
                "REPLACE before SEARCH",
                ("@@ EDIT a.py", "@@ REPLACE", "y", "@@ END"),
                "malformed",
                "put the `@@ SEARCH` section",
            ),
            (
                "REPLACE after REPLACE",
                ("@@ EDIT a.py", "@@ SEARCH", "x", "@@ REPLACE", "y", "@@ REPLACE", "z", "@@ END"),
                "malformed",
                "each `@@ REPLACE` section follows its own `@@ SEARCH` section",
            ),
            (
                "blank SEARCH",
                ("@@ EDIT a.py", "@@ SEARCH", "", "@@ REPLACE", "y", "@@ END"),
                "malformed",
                "copy at least one non-blank line of the file",
            ),
            (
                "no sections",
                ("@@ EDIT a.py", "@@ END"),
                "malformed",
                "an EDIT block holds a `@@ SEARCH` section",
            ),
            (
                "bad argument",
                ("@@ CREATE", "x", "@@ END"),
                "malformed",
                "correct the block and resend it",
            ),
            (
                "SEARCH outside EDIT",
                ("@@ SEARCH", "x"),
                "malformed",
                "a SEARCH or REPLACE section belongs inside an `@@ EDIT <path>` block",
            ),
            (
                "second REPLY",
                ("@@ REPLY t1", "@@ READ a.py"),
                "malformed",
                "write one `@@ REPLY` line",
            ),
            (
                "stray END",
                ("@@ END",),
                "malformed",
                "end each block with one `@@ END`",
            ),
            (
                "missing END",
                ("@@ CREATE a.py", "x", "@@ READ b.py"),
                "missing_end",
                "end the block with `@@ END` before the next `@@` line and resend it",
            ),
            (
                "fence in body",
                ("```", "@@ CREATE a.py", "x", "```", "@@ END"),
                "fence_in_body",
                "put `@@ END` inside the fence and resend the block",
            ),
            (
                "early END",
                ("@@ CREATE a.py", "x", "@@ END", "rest of the body", "@@ END"),
                "suspect_early_end",
                "a body line looked like `@@ END`; write it as `@@@ END`; resend the whole block",
            ),
            (
                "unknown verb",
                ("@@ PATCH a.py",),
                "unknown_verb",
                "the commands are READ, FIND, TREE, RUN, "
                "EDIT, CREATE, REWRITE, DELETE, CHECK, UNDO, MEM, REPORT, DONE",
            ),
            (
                "truncated block",
                ("@@ CREATE a.py", "x"),
                "truncated",
                "resend the whole block; split a long change into smaller blocks",
            ),
        )
        for name, body, kind, step in cases:
            with self.subTest(name=name):
                reply = parse(lines("@@ REPLY t1", *body))
                message = self.only(reply, kind)
                self.assertIn(step, message)

    def test_missing_reply_id_next_step(self) -> None:
        for text in (lines("@@ READ a.py"), lines("@@ REPLY", "@@ READ a.py")):
            with self.subTest(text=text):
                message = self.only(parse(text), "missing_reply_id")
                self.assertIn("start the block with `@@ REPLY` and the number", message)

    def test_hints_are_single_line_and_plain(self) -> None:
        reply = parse(lines(*_DAMAGED_MARKUP))
        for problem in reply.problems:
            self.assertNotIn("\n", problem.message)
            self.assertLess(len(problem.message), 400, problem.message)


class ProblemPathTests(unittest.TestCase):
    """ParseProblem.path: the path of the block a problem refuses.

    The step machine skips the other write blocks of the same reply for that
    file, so every problem that refuses a block
    with a path carries the path as the block's verb parses it.
    """

    def paths(self, reply: ModelReply) -> list[tuple[str, str | None]]:
        return [(p.kind, p.path) for p in reply.problems if p.kind != "missing_reply_id"]

    def test_truncated_block_has_path(self) -> None:
        for text, path in (
            (lines("@@ EDIT src/a.py", "@@ SEARCH", "x"), "src/a.py"),
            (lines("@@ EDIT src/a.py"), "src/a.py"),
            (lines("@@ CREATE new.txt", "x"), "new.txt"),
            (lines("@@ REWRITE r.md", "x"), "r.md"),
            (lines('@@ EDIT "dir name/a b.py"', "@@ SEARCH", "x"), "dir name/a b.py"),
        ):
            with self.subTest(text=text):
                self.assertEqual(self.paths(parse(text)), [("truncated", path)])

    def test_missing_end_has_path(self) -> None:
        reply = parse(lines("@@ CREATE a.txt", "x", "@@ READ b.py"))
        self.assertEqual(self.paths(reply), [("missing_end", "a.txt")])

    def test_malformed_edit_has_path(self) -> None:
        for body in (
            ["@@ END"],
            ["@@ SEARCH", "x", "@@ END"],
            ["@@ REPLACE", "y", "@@ END"],
            ["stray", "@@ SEARCH", "x", "@@ REPLACE", "y", "@@ END"],
            ["@@ SEARCH", "", "@@ REPLACE", "y", "@@ END"],
        ):
            with self.subTest(body=body):
                reply = parse(lines("@@ EDIT pkg/m.py", *body))
                self.assertEqual(self.paths(reply), [("malformed", "pkg/m.py")])

    def test_fence_in_body_has_path(self) -> None:
        reply = parse(lines("```", "@@ REWRITE a.py", "x = 1", "```", "@@ END"))
        self.assertEqual(self.paths(reply), [("fence_in_body", "a.py")])

    def test_suspect_early_end_has_path(self) -> None:
        reply = parse(lines("@@ CREATE docs/p.md", "a", "@@ END", "rest", "@@ END"))
        self.assertEqual(self.paths(reply), [("suspect_early_end", "docs/p.md")])

    def test_blocks_without_path_have_none(self) -> None:
        for text in (
            lines("@@ DONE", "all done"),
            lines("```", "@@ DONE", "1. x", "```", "@@ END"),
        ):
            with self.subTest(text=text):
                problems = [p for p in parse(text).problems if p.kind != "missing_reply_id"]
                self.assertEqual(len(problems), 1)
                self.assertIsNone(problems[0].path)

    def test_problems_outside_blocks_have_none(self) -> None:
        reply = parse(lines("@@ FROB x", "@@ SEARCH", "@@ END", "@@ DELETE a b"))
        self.assertEqual(
            kinds(reply),
            ["unknown_verb", "malformed", "malformed", "malformed", "missing_reply_id"],
        )
        self.assertEqual([p.path for p in reply.problems], [None] * 5)

    def test_edit_without_valid_path_has_none(self) -> None:
        reply = parse(lines("@@ EDIT", "@@ SEARCH", "x", "@@ REPLACE", "y", "@@ END"))
        self.assertEqual(self.paths(reply), [("malformed", None)])
        reply = parse(lines("@@ EDIT a b", "@@ SEARCH", "x"))
        self.assertEqual(self.paths(reply), [("truncated", None)])

    def test_plugin_parse_errors_do_not_escape_the_probe(self) -> None:
        def fragile(argument: str, body: str, hunks: tuple[Hunk, ...]) -> Action:
            if not body:
                raise IndexError("plugin expects a body")
            return CreateFile(path=argument, content=body)

        spec = dataclasses.replace(
            GITLOG, verb="NOTE", kind="body", action_type=CreateFile, parse_args=fragile
        )
        reply = parse(lines("@@ NOTE n.txt", "x"), (*_SPECS, spec))
        self.assertEqual([(p.kind, p.path) for p in reply.problems][:1], [("truncated", None)])


class NormalisationTests(unittest.TestCase):
    def test_crlf_bom_nbsp_zero_width_normalised(self) -> None:
        text = (
            "\ufeff@@ REPLY t1\r\n@@\u00a0EDIT a.py\r\n@@ SEARCH\rx\u00a0=\u200b 1\r\n"
            "@@ REP\u200cLACE\r\nx = 2\u200d\ufeff\r\n@@ END\r\n"
        )
        reply = parse(text)
        self.assertEqual(kinds(reply), [])
        self.assertEqual(reply.reply_to, "t1")
        self.assertEqual(
            reply.actions,
            (EditFile(path="a.py", hunks=(Hunk(search="x = 1", replace="x = 2"),), block_index=1),),
        )
        self.assertEqual(
            reply.raw, "@@ REPLY t1\n@@ EDIT a.py\n@@ SEARCH\nx = 1\n@@ REPLACE\nx = 2\n@@ END\n"
        )

    def test_normalise_does_nothing_else(self) -> None:
        self.assertEqual(normalise("a\r\nb\rc\n"), "a\nb\nc\n")
        self.assertEqual(normalise("\ufeffx"), "x")
        kept = "\u201ccurly\u201d \u2018q\u2019 &lt; \t tab  trailing  \u2003em space"
        self.assertEqual(normalise(kept), kept)

    def test_leading_whitespace_before_sentinel_allowed(self) -> None:
        reply = parse(
            lines(
                "  @@ REPLY t1",
                "\t@@ CREATE a.txt",
                "    indented body",
                "   @@ END",
                " @@  READ   b",
            )
        )
        self.assertEqual(kinds(reply), [])
        self.assertEqual(
            reply.actions,
            (
                CreateFile(path="a.txt", content="    indented body\n", block_index=1),
                ReadFile(path="b", block_index=2),
            ),
        )

    def test_body_lines_never_trimmed(self) -> None:
        reply = parse(
            lines(
                "@@ REPLY t1",
                "@@ EDIT a.py",
                "@@ SEARCH",
                "        return x  ",
                "\tpass",
                "@@ REPLACE",
                "        return y\t",
                "",
                "@@ END",
            )
        )
        self.assertEqual(kinds(reply), [])
        (action,) = reply.actions
        assert isinstance(action, EditFile)
        self.assertEqual(
            action.hunks,
            (Hunk(search="        return x  \n\tpass", replace="        return y\t\n"),),
        )

    def test_empty_reply(self) -> None:
        reply = parse("")
        self.assertEqual(reply.raw, "")
        self.assertEqual(reply.actions, ())
        self.assertFalse(reply.has_sentinels)


class ReplyShapeTests(unittest.TestCase):
    def test_block_index_increments(self) -> None:
        reply = parse(
            lines(
                "@@ REPLY t1",
                "@@ READ a",
                "@@ FROB x",
                "@@ READ",
                "@@ CREATE b",
                "x",
                "@@ END",
                "@@ RUN ls",
                "@@ EDIT c",
                "@@ SEARCH",
                "y",
            )
        )
        self.assertEqual([a.block_index for a in reply.actions], [1, 3, 4])
        self.assertEqual(
            [(p.kind, p.block_index) for p in reply.problems],
            [("unknown_verb", None), ("malformed", 2), ("truncated", 5)],
        )

    def test_unified_diff_yields_no_actions(self) -> None:
        reply = parse(
            lines(
                "--- a/util.py",
                "+++ b/util.py",
                "@@ -1,3 +1,4 @@",
                " def helper(x):",
                "-    return x + 1",
                "+    return x + 2",
            )
        )
        self.assertEqual(reply.actions, ())
        self.assertFalse(reply.has_sentinels)
        self.assertEqual(kinds(reply), ["missing_reply_id"])
        self.assertIn("@@ -1,3 +1,4 @@", reply.prose)

    def test_has_sentinels_flag(self) -> None:
        self.assertTrue(parse(lines("@@ REPLY t1")).has_sentinels)
        self.assertTrue(parse(lines("@@ FROB")).has_sentinels)
        self.assertTrue(parse(lines("text", "@@ END")).has_sentinels)
        self.assertFalse(parse(lines("Just prose.", "```", "@@@ END", "```")).has_sentinels)
        self.assertFalse(parse("").has_sentinels)

    def test_parse_does_not_touch_the_file_system(self) -> None:
        text = lines(
            "@@ REPLY t1",
            "@@ EDIT a.py",
            "@@ SEARCH",
            "x",
            "@@ REPLACE",
            "y",
            "@@ END",
            "@@ CREATE b.py",
            "z",
            "@@ END",
            "@@ READ c.py",
            "@@ DELETE d.py",
            "@@ TREE .",
        )
        with _no_file_system():
            reply = parse(text)
        self.assertEqual(len(reply.actions), 5)


class RegexTests(unittest.TestCase):
    def test_sentinel_regex(self) -> None:
        match = SENTINEL.match("  @@ READ src/a.py 3-5  ")
        assert match is not None
        self.assertEqual(match.group(1), "READ")
        self.assertEqual(match.group(2), "src/a.py 3-5")
        match = SENTINEL.match("@@\tEND")
        assert match is not None
        self.assertEqual((match.group(1), match.group(2)), ("END", None))
        for line in ("@@@ END", "@@END", "@@ end", "@@ -1,3 +1,4 @@", "x @@ END", "@@ "):
            with self.subTest(line=line):
                self.assertIsNone(SENTINEL.match(line))

    def test_fence_regex(self) -> None:
        for line in ("```", "````python", "  ~~~~", "~~~ md title", "````</invoke>"):
            with self.subTest(line=line):
                self.assertIsNotNone(FENCE.match(line))
        for line in ("``", "``` x ` y", "text ```", "~~"):
            with self.subTest(line=line):
                self.assertIsNone(FENCE.match(line))


# The sixteen fixtures of mangled replies, and real replies of a chat.
PLANNED_FIXTURES = (
    "fences_stripped",
    "leading_whitespace_lost",
    "curly_quotes",
    "truncated_in_replace",
    "crlf_and_bom",
    "nbsp_and_zero_width",
    "prose_everywhere",
    "nested_fences_markdown_file",
    "block_repeated_twice",
    "unified_diff_instead",
    "line_numbers_prepended",
    "html_escaped",
    "html_escaped_memory",
    "missing_end_then_next_block",
    "search_replace_swapped",
    "reply_id_wrong_turn",
)
REAL_WINDOWS_FIXTURES = (
    "real_windows_cta_labels",
    "real_windows_test_repair",
    "real_windows_jsx_missing_replace",
    "real_windows_jsx_first_hunk",
)


class MangledFixtureTests(unittest.TestCase):
    def test_mangled_fixtures(self) -> None:
        fixtures = load_mangled_fixtures()
        self.assertTrue(fixtures)
        for fixture in fixtures:
            with self.subTest(fixture=fixture.name):
                reply = parse(fixture.text)
                actions = [comparable_action(action) for action in reply.actions]
                problems = [problem.kind for problem in reply.problems]
                self.assertEqual(
                    actions, fixture.actions, f"fixture {fixture.name}: actions differ"
                )
                self.assertEqual(
                    problems,
                    fixture.problems,
                    f"fixture {fixture.name}: problem kinds differ; messages: "
                    + "; ".join(problem.message for problem in reply.problems),
                )

    def test_mangled_fixture_count_and_reply_ids(self) -> None:
        # The expected files hold no reply id; check the echoed ids here.
        fixtures = {fixture.name: fixture for fixture in load_mangled_fixtures()}
        self.assertEqual(sorted(fixtures), sorted(PLANNED_FIXTURES + REAL_WINDOWS_FIXTURES))
        self.assertEqual(len(fixtures), 16 + 4)

        def reply_to(name: str) -> str | None:
            return parse(fixtures[name].text).reply_to

        self.assertEqual(reply_to("reply_id_wrong_turn"), "t6")
        self.assertEqual(reply_to("crlf_and_bom"), "t2")
        self.assertEqual(reply_to("nbsp_and_zero_width"), "t8")
        self.assertIsNone(reply_to("unified_diff_instead"))
        self.assertEqual(reply_to("real_windows_cta_labels"), "t4")
        self.assertEqual(reply_to("real_windows_test_repair"), "t4")
        self.assertEqual(reply_to("real_windows_jsx_missing_replace"), "t5")
        self.assertEqual(reply_to("real_windows_jsx_first_hunk"), "t1")

    def test_real_windows_fixtures_keep_logged_shape(self) -> None:
        # The logged replies are LF only, end
        # without a final newline and hold no fence.
        fixtures = {fixture.name: fixture for fixture in load_mangled_fixtures()}
        for name in REAL_WINDOWS_FIXTURES:
            with self.subTest(fixture=name):
                text = fixtures[name].text
                self.assertNotIn("\r", text)
                self.assertFalse(text.endswith("\n"))
                self.assertNotIn("```", text)
        labels = fixtures["real_windows_cta_labels"].text
        self.assertTrue(labels.endswith("@@ END\n\n@@ RUN npm run lint"))
        repair = fixtures["real_windows_test_repair"].text
        self.assertIn("2 → 999", repair.split("\n")[2])
        jsx = fixtures["real_windows_jsx_missing_replace"].text
        self.assertEqual(jsx.count("@@ SEARCH"), 1)
        self.assertNotIn("@@ REPLACE", jsx)
        self.assertTrue(jsx.endswith("\n@@ END"))


# Rendering.

# Parts.


@contextmanager
def _no_file_system() -> Iterator[None]:
    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("the parser touched the file system")

    names = ("stat", "lstat", "listdir", "scandir", "open", "walk")
    with mock.patch.object(builtins, "open", refuse):
        patches = [mock.patch.object(os, name, refuse) for name in names]
        for patch in patches:
            patch.start()
        try:
            yield
        finally:
            for patch in reversed(patches):
                patch.stop()


if __name__ == "__main__":
    unittest.main()

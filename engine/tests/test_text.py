"""The texts for the model: what is said once, what is said again, and the parts."""

from __future__ import annotations

import re
import sys
import unittest
from unittest import mock

from tests.support.machine import (
    MachineRepo,
    MachineTestCase,
    ScriptedIO,
    check,
    default_config,
    give,
    raw,
    sizes,
)
from ulak.core import prompts, text
from ulak.core.context.dense import MAX_NAMES, dense_map
from ulak.core.context.repo_map import MapEntry
from ulak.core.loop import StepMachine
from ulak.core.project import test_commands as project_tests
from ulak.core.protocol import Protocol
from ulak.core.text import fenced, join, split_parts
from ulak.core.types import Mode
from ulak.tools import ToolRegistry

PY = f'"{sys.executable}"' if " " in sys.executable else sys.executable
DONE = "@@ DONE\nDone\n@@ END\n"
FILES = {"src/calc.py": "def add(a, b):\n    return a - b\n", "docs/a.md": "# A\n"}


def section(whole: str, heading: str) -> str:
    """The section `## <heading>` of a text, without its heading."""
    match = re.search(rf"^## {re.escape(heading)}\n(.*?)(?=\n\n## |\Z)", whole, re.M | re.S)
    if match is None:
        raise AssertionError(f"no section {heading!r} in\n{whole}")
    return match.group(1)


class FirstTextTests(MachineTestCase):
    def test_sections_in_order(self) -> None:
        repo = self.repo(files={**FILES, "AGENTS.md": "Use tabs.\n"})
        repo.start()
        whole = repo.text()
        headings = re.findall(r"^## (.*)$", whole, re.M)
        self.assertEqual(
            headings,
            [
                "Commands", "Memory", "Mode", "What memory holds", "Project", "The project's instructions (AGENTS.md)", "Files",
                "My message",
            ],
        )  # fmt: skip
        self.assertIn("Use tabs.", section(whole, "The project's instructions (AGENTS.md)"))
        self.assertIn("src/\n calc.py 2 add", section(whole, "Files"))
        self.assertIn("docs/: a.md", section(whole, "Files"))
        self.assertIn("python (1 file)", section(whole, "Project"))
        self.assertTrue(whole.endswith("## My message\ndo the task\n"))

    def test_the_commands_of_each_mode(self) -> None:
        looking = ["READ", "FIND", "TREE", "MEM", "REPORT"]
        changing = ["READ", "FIND", "TREE", "RUN", "EDIT", "CREATE", "REWRITE", "DELETE"]
        changing += ["CHECK", "UNDO", "MEM", "REPORT", "DONE"]
        modes: tuple[tuple[Mode, list[str]], ...] = (
            ("ask", looking), ("plan", looking), ("edit", changing), ("auto", changing),
        )  # fmt: skip
        for mode, verbs in modes:
            with self.subTest(mode=mode):
                self.setUp()
                repo = self.repo(files=FILES, mode=mode)
                machine = repo.start()
                rules = section(repo.text(), "Commands")
                self.assertEqual(re.findall(r"^- `@@ ([A-Z]+)", rules, re.M), verbs)
                self.assertIn(f"We are in {mode} mode", section(repo.text(), "Mode"))
                # The short reminder names the same commands.
                give(machine, "@@ TREE\n")
                short = repo.text().split("(Commands: ")[1]
                files, _, memory = short.partition(", and MEM FIND")
                self.assertTrue(memory)
                self.assertEqual(
                    [v for v in re.findall(r"\b[A-Z]{3,}\b", files) if v in changing],
                    [v for v in verbs if v != "MEM"],
                )

    def test_the_example_is_a_reply_ulak_understands(self) -> None:
        for name, actions in (("example_change", 4), ("example_look", 2)):
            with self.subTest(name=name):
                shown = prompts.render(name, turn_id="t1")
                reply = Protocol(ToolRegistry.discover().all()).parse(shown)
                self.assertEqual(reply.problems, ())
                self.assertEqual(len(reply.actions), actions)

    def test_how_the_tests_run(self) -> None:
        files = {**FILES, "pyproject.toml": "[project]\n", "tests/test_calc.py": "x = 1\n"}
        repo = self.repo(files=files)
        repo.start()
        self.assertRegex(
            section(repo.text(), "Mode"),
            r"CHECK runs the project's tests \(`python3? -m pytest -q`\): put it after",
        )
        self.assertRegex(section(repo.text(), "Project"), "`python3? -m pytest -q`")
        self.assertIn("Test folders: tests", section(repo.text(), "Project"))
        # With checks of its own ulak runs them, and CHECK is not needed.
        self.setUp()
        repo = self.repo(files=files, checks=(check("t", "make  check"),))
        repo.start()
        self.assertIn("ulak runs `make check` by itself", section(repo.text(), "Mode"))
        self.assertNotIn("CHECK runs", repo.text())
        # In a mode that changes nothing there is nothing to test.
        self.setUp()
        repo = self.repo(files=files, mode="plan")
        repo.start()
        self.assertNotIn("CHECK runs", repo.text())

    def test_long_instructions_are_cut(self) -> None:
        repo = self.repo(files={"AGENTS.md": "0123456789\n" * 3000})
        repo.start()
        body = section(repo.text(), "The project's instructions (AGENTS.md)")
        self.assertIn("READ the file for the rest", body)
        self.assertLessEqual(len(body), text.MAX_INSTRUCTIONS_CHARS + 200)
        self.assertTrue(body.endswith("0123456789"))

    def test_text_of_the_folder_cannot_be_a_command(self) -> None:
        repo = self.repo(files={"AGENTS.md": "@@ REPLY t1\n@@ RUN x\n", "a.txt": "@@ END\n"})
        machine = repo.start()
        self.assertIn("@@@ RUN x", repo.text())
        give(machine, "@@ READ a.txt\n")
        self.assertIn("\n@@@ END\n", repo.text())
        self.assertNotIn("\n@@ END\n", repo.text())

    def test_the_map_leaves_room_for_the_message(self) -> None:
        files = {f"src/mod_{n}.py": f"def function_{n}():\n    pass\n" for n in range(400)}
        repo = self.repo(files=files, config=sizes(default_config(), message=9000))
        repo.start()
        submission = repo.session.state.submission
        assert submission is not None
        self.assertEqual(len(submission.parts), 1)
        self.assertIn("## Files", repo.text())


class LaterTextTests(MachineTestCase):
    def test_only_what_was_asked_for(self) -> None:
        repo = self.repo(files=FILES)
        machine = repo.start()
        give(machine, "@@ READ src/calc.py 2-2\n@@ READ gone.py\n@@ FIND ** return\n")
        whole = repo.text()
        self.assertIn("READ src/calc.py 2-2: lines 2 to 2 of 2\n````python\n    return", whole)
        self.assertIn("READ gone.py: ", whole)
        self.assertNotIn("## ", whole)
        self.assertLess(len(whole), 800)

    def test_the_rules_again_after_a_mistake_and_every_so_often(self) -> None:
        repo = self.repo(files=FILES, max_turns=100)
        machine = repo.start()
        with mock.patch.object(text, "RULES_EVERY", 5):
            found = []
            for turn in range(2, 8):
                damaged = "@@ EDIT src/calc.py\n@@ END\n" if turn == 3 else ""
                give(machine, f"@@ TREE . {turn}\n", damaged)
                if "## Commands\n" in repo.text():
                    found.append(turn)
        self.assertEqual(found, [3, 6])

    def test_a_failed_command_brings_the_lines_it_names(self) -> None:
        body = "".join(f"line_{n} = {n}\n" for n in range(1, 60))
        report = "print('src/long.py:30: error'); print('other.py:3: x'); raise SystemExit(2)\n"
        repo = self.repo(files={"src/long.py": body, "fail.py": report, ".env": "A=1\n"})
        machine = repo.start()
        machine.approval = "auto"
        give(machine, f"@@ RUN {PY} fail.py\n")
        whole = repo.text()
        self.assertIn("src/long.py, named in that output, lines 22 to 38 of 59", whole)
        self.assertIn("line_30 = 30", whole)
        self.assertNotIn("line_21 = 21", whole)
        # A file the chat has already is not sent again.
        give(machine, "@@ READ src/long.py\n")
        give(machine, f"@@ RUN {PY} fail.py\n", "\n")
        self.assertIn("src/long.py:30: error", repo.text())
        self.assertNotIn("named in that output", repo.text())

    def test_a_file_that_is_too_long(self) -> None:
        body = "".join(f"def f_{n}():\n    pass\n" for n in range(900))
        config = default_config(**{"context.max_file_chars": 1000})
        repo = self.repo(files={"big.py": body}, config=config)
        machine = repo.start()
        give(machine, "@@ READ big.py\n")
        whole = repo.text()
        self.assertIn("1,800 lines, too long to send whole", whole)
        self.assertIn("f_0", whole)
        self.assertIn("\n1-2 def f_0\n", whole)
        self.assertRegex(whole, r"\(and \d+ more in between\)")
        give(machine, "@@ READ big.py f_7\n")
        self.assertIn("READ big.py f_7: lines 15 to 16 of 1,800", repo.text())
        give(machine, "@@ READ big.py 1-2\n")
        self.assertIn("lines 1 to 2 of 1,800", repo.text())

    def test_a_range_never_cuts_a_secret(self) -> None:
        key = "\n".join(
            ["-----BEGIN RSA PRIVATE KEY-----", *["QUJD" * 16] * 6, "-----END RSA PRIVATE KEY-----"]
        )
        repo = self.repo(files={"k.txt": f"a\n{key}\nb\n"})
        give(repo.start(), "@@ READ k.txt 4-5\n")
        self.assertNotIn("QUJD", repo.text())
        self.assertIn("__REDACTED_", repo.text())

    def test_what_is_read_fits_into_one_message(self) -> None:
        files = {f"f{n}.txt": f"{n} word\n" * 500 for n in range(8)}
        files["long.csv"] = "".join(f"{n};value\n" for n in range(5000))
        repo = self.repo(files=files, config=sizes(default_config(), message=9000))
        machine = repo.start()
        give(machine, *(f"@@ READ {f}\n" for f in files))
        self.assertLessEqual(len(repo.text()), 9000)
        self.assertIn("READ f0.txt: 500 lines\n", repo.text())
        self.assertIn("f7.txt: not sent, there is no room left in this text; READ it", repo.text())
        # The command at the end of a cut file brings what follows, up to its last line.
        give(machine, "@@ READ long.csv\n")
        seen = 0
        for _ in range(40):
            whole = repo.text()
            self.assertLessEqual(len(whole), 9000)
            numbers = [int(n) for n in re.findall(r"^(\d+);value$", whole, re.M)]
            self.assertEqual(numbers, list(range(seen, seen + len(numbers))))
            seen += len(numbers)
            more = re.search(r"Go on with `(@@ READ long\.csv \d+-\d+)`", whole)
            if more is None:
                break
            give(machine, f"{more[1]}\n")
        self.assertEqual(seen, 5000)

    def test_a_single_line_longer_than_a_message(self) -> None:
        repo = self.repo(
            files={"min.js": "x" * 30_000}, config=sizes(default_config(), message=9000)
        )
        give(repo.start(), "@@ READ min.js\n")
        self.assertIn("line 1 alone is too long; its beginning:", repo.text())
        self.assertLessEqual(len(repo.text()), 9000)

    def test_a_part_by_its_name(self) -> None:
        code = "import os\n\n\n# Adds.\n@cache\ndef add(a):\n    return a\n\n\n"
        code += "class Shop:\n    def add(self):\n        pass\n\n    def total(self):\n        return 1\n"
        notes = "# One\nfirst\n## Payment screen\nsecond\n# Two\nthird\n"
        repo = self.repo(files={"a.py": code, "notes.md": notes})
        machine = repo.start()
        give(
            machine, "@@ READ a.py add\n@@ READ a.py Shop.total\n@@ READ notes.md payment\n"
            '@@ READ a.py ad\n@@ READ notes.md "Payment screen"\n'
        )  # fmt: skip
        whole = repo.text()
        self.assertIn("READ a.py add: lines 4 to 7 of 15", whole)
        self.assertIn("The name is also at lines 11-12.", whole)
        self.assertIn("READ a.py Shop.total: lines 14 to 15 of 15", whole)
        self.assertIn("READ notes.md payment: lines 3 to 4 of 6", whole)
        self.assertIn('READ notes.md "Payment screen": lines 3 to 4 of 6', whole)
        self.assertIn("defines no 'ad'; close: add", whole)

    def test_a_path_with_spaces_and_no_quotes(self) -> None:
        files = {"docs/My plan 2024.md": "# \u0130\u00c7ER\u0130K\none\n# Two\ntwo\n"}
        repo = self.repo(files=files)
        machine = repo.start()
        path = "docs/My plan 2024.md"
        give(machine, f"@@ READ {path} 2-2\n@@ READ {path} i\u00e7erik\n@@ READ docs/My plan.md\n")
        whole = repo.text()
        self.assertIn(f"READ {path} 2-2: lines 2 to 2 of 4", whole)
        self.assertIn(f"READ {path} i\u00e7erik: lines 1 to 2 of 4", whole)
        self.assertIn("docs/My does not exist; put a path that has spaces in quotes", whole)
        give(machine, f"@@ READ {path}\n")
        self.assertIn(f"READ {path}: 4 lines", repo.text())

    @staticmethod
    def sent(repo: MachineRepo) -> StepMachine:
        """A machine whose first text went out with all its parts."""
        machine = repo.start()
        submission = repo.session.state.submission
        assert submission is not None
        for _ in range(len(submission.parts) - 1):
            raw(machine, "@@ WAITING")
        return machine

    def test_refused_and_declined_commands(self) -> None:
        repo = self.repo(files=FILES, io=ScriptedIO(confirms=[False]))
        machine = repo.start()
        give(machine, "@@ READ ../x\n@@ DELETE docs/a.md\n")
        lines = repo.text().split("\n")
        self.assertTrue(any(line.startswith("READ ../x: refused") for line in lines), lines)
        self.assertTrue(any(line.startswith("DELETE docs/a.md: ") for line in lines), lines)

    def test_a_message_after_a_long_break_names_changed_files(self) -> None:
        repo = self.repo(files=FILES)
        machine = repo.start()
        give(machine, "@@ READ src/calc.py\n@@ READ docs/a.md\n")
        give(machine, DONE)
        (self.root / "docs/a.md").unlink()
        repo.write({"src/calc.py": "x = 1\n"})
        machine.add_user_message("next")
        machine.tick()
        self.assertIn("READ before you EDIT: docs/a.md, src/calc.py", repo.text())


class PromptTests(unittest.TestCase):
    def test_a_value_is_not_filled_in_again(self) -> None:
        shown = prompts.render("short_look", turn_id="${reply_chars}", reply_chars="9")
        self.assertIn("${reply_chars}", shown)

    def test_names_of_the_menu_are_the_tools(self) -> None:
        short = prompts.render("short_change", turn_id="t2", reply_chars="9")
        for spec in (s for s in ToolRegistry.discover().all() if s.listed):
            self.assertRegex(short, rf"\b{spec.verb}\b")

    def test_a_fence_is_longer_than_those_inside(self) -> None:
        self.assertEqual(fenced("a", "py"), "````py\na\n````")
        self.assertEqual(fenced("`````\nx"), "``````\n`````\nx\n``````")
        self.assertEqual(fenced(""), "````\n````")


class SplitTests(unittest.TestCase):
    def test_one_message(self) -> None:
        self.assertEqual(split_parts(["a", "b"], 100, "t1"), ["a\n\nb\n"])

    def test_parts(self) -> None:
        code = fenced("\n".join(f"line {n}" for n in range(300)), "python")
        parts = split_parts(["# ulak t3", code, "last"], 1000, "t3")
        self.assertGreaterEqual(len(parts), 3)
        for number, part in enumerate(parts, 1):
            self.assertLessEqual(len(part), 1000)
            self.assertTrue(part.startswith(f"# ulak t3, part {number} of {len(parts)}"))
            self.assertEqual(len(re.findall(r"^````", part, re.M)) % 2, 0)
            self.assertEqual("@@ WAITING" in part, number < len(parts))
        self.assertIn("(final)", parts[-1])
        self.assertTrue(parts[-1].endswith("last\n"))
        shown = [line for part in parts for line in part.split("\n") if line.startswith("line ")]
        self.assertEqual(shown, [f"line {n}" for n in range(300)])

    def test_a_line_longer_than_a_part(self) -> None:
        parts = split_parts(["x" * 5000], 1000, "t1")
        self.assertEqual("".join(parts).count("x"), 5000)
        self.assertTrue(all(len(part) <= 1000 for part in parts))

    def test_no_room(self) -> None:
        with self.assertRaises(ValueError):
            split_parts(["x" * 500], 120, "t1")

    def test_join(self) -> None:
        self.assertEqual(join(["a", "b"]), "a\n\nb\n")


def entry(path: str, *names: str, language: str | None = "python", lines: int = 9) -> MapEntry:
    return MapEntry(path, "text", lines, language, tuple(f"def {name}" for name in names))


class DenseMapTests(unittest.TestCase):
    def test_code_and_other_files(self) -> None:
        entries = [
            entry("a/x.py", "one", "two", "one", "__init__"),
            entry("a/y.py"),
            *(entry(f"d/{n}.md", "Title", language="markdown") for n in range(9)),
            entry("top.txt", language=None),
        ]
        self.assertEqual(
            dense_map(entries, {}, 5000),
            "./: top.txt\nd/: 0.md, 1.md, 2.md and 6 more\na/\n x.py 9 one, two\n y.py 9",
        )

    def test_names_go_to_the_files_that_change(self) -> None:
        names = [f"name_{n}" for n in range(40)]
        entries = [entry("a.py", *names), entry("b.py", *names), entry("test_c.py", *names)]
        full = dense_map(entries, {}, 5000)
        self.assertIn(f"name_{MAX_NAMES - 1} ...", full)
        self.assertNotIn(f"name_{MAX_NAMES}", full)
        short = dense_map(entries, {"b.py": 3}, 120)
        self.assertLessEqual(len(short), 120)
        self.assertRegex(short, r" b\.py 9 name_0.* \.\.\.")
        self.assertRegex(short, r"(?m)^ a\.py 9$")

    def test_a_large_project(self) -> None:
        entries = [entry(f"f{n:03}/m{k}.py", "x") for n in range(200) for k in range(5)]
        for room in (30_000, 3000, 300, 20, 0):
            with self.subTest(room=room):
                shown = dense_map(entries, {}, room, truncated=True)
                self.assertLessEqual(len(shown), room)
        self.assertIn("more folders)", dense_map(entries, {}, 3000))
        self.assertIn("more files than ulak lists", dense_map(entries, {}, 30_000, True))
        self.assertEqual(dense_map([], {}, 100), "")


class ProjectTests(MachineTestCase):
    def test_test_commands(self) -> None:
        npm, make = '{"scripts": {"test": "%s"}}', "all: x\ntest: all\n\tdo\n"
        cases: tuple[tuple[dict[str, str | bytes], list[str]], ...] = (
            ({}, []),
            ({"package.json": npm % "jest"}, ["npm test"]),
            ({"package.json": npm % 'echo \\"Error: no test specified\\"'}, []),
            ({"package.json": "{"}, []),
            ({"Makefile": make, "go.mod": "module x\n"}, ["go test ./...", "make test"]),
            ({"Makefile": "TEST := 1\n"}, []),
            ({"App.sln": ""}, ["dotnet test"]),
        )
        for files, commands in cases:
            with self.subTest(files=list(files)):
                self.setUp()
                self.repo(files=files)
                self.assertEqual(project_tests(self.root), commands)


if __name__ == "__main__":
    unittest.main()

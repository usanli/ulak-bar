"""Tool registry, discovery and the argument grammar of the built-in verbs."""

from __future__ import annotations

import dataclasses
import os
import subprocess
import sys
import unittest
import zipfile
from pathlib import Path
from typing import Any, ClassVar

from tests.support.tempdir import TemporaryDirectory
from ulak.core.types import (
    CheckProject,
    UndoChange,
    WRITE_ACTIONS,
    CreateFile,
    DeleteFile,
    EditFile,
    FindInFiles,
    Finish,
    Hunk,
    ListTree,
    MemoryCommand,
    ReadFile,
    ReportProgress,
    RewriteFile,
    RunCommand,
    SaveNote,
    ToolArgError,
    ToolSpec,
)
from ulak.tools import ToolRegistry
from ulak.tools.context import ToolContext

REPO_ROOT = Path(__file__).resolve().parents[1]

BUILTIN = {
    "READ": ReadFile,
    "FIND": FindInFiles,
    "TREE": ListTree,
    "RUN": RunCommand,
    "EDIT": EditFile,
    "CREATE": CreateFile,
    "REWRITE": RewriteFile,
    "DELETE": DeleteFile,
    "CHECK": CheckProject,
    "UNDO": UndoChange,
    "NOTE": SaveNote,
    "MEM": MemoryCommand,
    "REPORT": ReportProgress,
    "DONE": Finish,
}


def registry() -> ToolRegistry:
    return ToolRegistry.discover()


def spec(verb: str) -> ToolSpec:
    return next(found for found in registry().all() if found.verb == verb)


def parse(verb: str, argument: str, body: str = "", hunks: tuple[Hunk, ...] = ()) -> Any:
    return spec(verb).parse_args(argument, body, hunks)


class RegistryTests(unittest.TestCase):
    def test_tool_registry_contains_builtin_verbs(self) -> None:
        self.assertEqual({s.verb: s.action_type for s in registry().all()}, BUILTIN)

    def test_builtin_order_follows_protocol_table(self) -> None:
        self.assertEqual([s.verb for s in registry().all()], list(BUILTIN))

    def test_for_mode_ask_subset(self) -> None:
        verbs = {s.verb for s in registry().for_mode("ask")}
        self.assertEqual(verbs, {"READ", "FIND", "TREE", "NOTE", "MEM", "REPORT", "DONE"})
        self.assertNotIn("EDIT", verbs)

    def test_for_mode_plan_and_edit(self) -> None:
        reg = registry()
        self.assertEqual(
            {s.verb for s in reg.for_mode("plan")},
            {"READ", "FIND", "TREE", "NOTE", "MEM", "REPORT", "DONE"},
        )
        self.assertEqual({s.verb for s in reg.for_mode("edit")}, set(BUILTIN))
        self.assertEqual({s.verb for s in reg.for_mode("auto")}, set(BUILTIN))

    def test_kinds(self) -> None:
        kinds = {s.verb: s.kind for s in registry().all()}
        for verb in ("READ", "FIND", "TREE", "DELETE", "CHECK", "UNDO"):
            self.assertEqual(kinds[verb], "single_line", verb)
        for verb in ("RUN", "NOTE", "MEM", "REPORT"):
            self.assertEqual(kinds[verb], "open_line", verb)
        for verb in ("CREATE", "REWRITE", "DONE"):
            self.assertEqual(kinds[verb], "body", verb)
        self.assertEqual(kinds["EDIT"], "edit")

    def test_specs_are_complete(self) -> None:
        for s in registry().all():
            with self.subTest(verb=s.verb):
                self.assertTrue(s.description and "\n" not in s.description)
                self.assertEqual(s.usage.split()[0], s.verb)
                # Writes have no handler: the step machine gives them to the Applier.
                self.assertEqual(s.handle is None, s.action_type in WRITE_ACTIONS)

    def test_handle_rejects_other_action_types(self) -> None:
        # Every handler checks the action type before it uses the context
        # (the handlers themselves are tested in tests/test_tools_handlers.py).
        for s in registry().all():
            if s.handle is None:
                continue
            other = RunCommand(command="make") if s.verb == "READ" else ReadFile(path="a.txt")
            with self.subTest(verb=s.verb), self.assertRaises(TypeError):
                s.handle(other, None)  # type: ignore[arg-type]

    def test_registry_from_explicit_specs(self) -> None:
        reg = ToolRegistry([spec("DONE"), spec("READ")])
        self.assertEqual([s.verb for s in reg.all()], ["DONE", "READ"])
        self.assertEqual([s.verb for s in reg.for_mode("ask")], ["DONE", "READ"])

    def test_discover_works_inside_a_zip(self) -> None:
        # The zipapp imports ulak from an archive; pkgutil.iter_modules must
        # still find the verb modules there.
        with TemporaryDirectory() as tmp:
            archive = Path(tmp) / "ulak.zip"
            with zipfile.ZipFile(archive, "w") as zf:
                for path in sorted((REPO_ROOT / "ulak").rglob("*")):
                    if path.is_file() and "__pycache__" not in path.parts:
                        zf.write(path, path.relative_to(REPO_ROOT).as_posix())
            code = (
                "import sys\n"
                f"sys.path.insert(0, {str(archive)!r})\n"
                "import ulak.tools as t\n"
                "assert t.__file__.startswith(sys.path[0]), t.__file__\n"
                "print(' '.join(s.verb for s in t.ToolRegistry.discover().all()))\n"
            )
            env = dict(os.environ, PYTHONUTF8="1")
            env.pop("PYTHONPATH", None)
            proc = subprocess.run(
                [sys.executable, "-E", "-c", code],
                cwd=tmp,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout.split(), list(BUILTIN))


class ToolContextTests(unittest.TestCase):
    def test_fields_follow_design(self) -> None:
        names = [f.name for f in dataclasses.fields(ToolContext)]
        self.assertEqual(
            names,
            [
                "root",
                "config",
                "policies",
                "session",
                "redactor",
                "files",
                "runner",
                "repo_map",
                "ledger",
                "git",
                "confirm",
                "memory",
                "checks",
            ],
        )

    def test_frozen(self) -> None:
        values = {f.name: None for f in dataclasses.fields(ToolContext)}
        ctx = ToolContext(**values)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            ctx.root = None  # type: ignore[misc]


class ReadArgsTests(unittest.TestCase):
    def test_parse_args_read_range(self) -> None:
        self.assertEqual(
            parse("READ", "src/a.py 10-20"), ReadFile(path="src/a.py", line_range=(10, 20))
        )

    def test_read_whole_file(self) -> None:
        self.assertEqual(parse("READ", "src/a.py"), ReadFile(path="src/a.py"))

    def test_read_single_line_range(self) -> None:
        self.assertEqual(parse("READ", "a.py 7-7").line_range, (7, 7))

    def test_read_quoted_and_decorated_paths(self) -> None:
        self.assertEqual(parse("READ", "`src/a.py`").path, "src/a.py")
        self.assertEqual(parse("READ", "'src/a.py'").path, "src/a.py")
        self.assertEqual(
            parse("READ", '"my dir/a b.py" 3-4'), ReadFile(path="my dir/a b.py", line_range=(3, 4))
        )
        self.assertEqual(
            parse("READ", "``src/a.py`` 1-2"), ReadFile(path="src/a.py", line_range=(1, 2))
        )

    def test_parse_args_bad_range_raises(self) -> None:
        for argument in (
            "a.py 20-10",
            "a.py 0-5",
            "a.py 10",
            "a.py 10-",
            "a.py 10:20",
            "a.py 10-20 extra",
            "a.py \u0661-\u0662",  # Arabic-Indic digits
        ):
            with self.subTest(argument=argument), self.assertRaises(ToolArgError):
                parse("READ", argument)

    def test_read_needs_path(self) -> None:
        for argument in ("", "``", '""'):
            with self.subTest(argument=argument), self.assertRaises(ToolArgError):
                parse("READ", argument)

    def test_read_named_part(self) -> None:
        # The second word is taken for a name; the handler, which finds no "my", asks for quotes.
        self.assertEqual(parse("READ", "my file.py"), ReadFile(path="my", part="file.py"))
        self.assertEqual(
            parse("READ", '"my file.docx" "Payment screen"'),
            ReadFile(path="my file.docx", part='"Payment screen"'),
        )

    def test_read_unterminated_quote_raises(self) -> None:
        with self.assertRaises(ToolArgError):
            parse("READ", '"src/a.py 1-2')


class FindArgsTests(unittest.TestCase):
    def test_parse_args_find_scope_and_regex(self) -> None:
        self.assertEqual(parse("FIND", ". def main"), FindInFiles(scope=".", pattern="def main"))
        self.assertEqual(
            parse("FIND", r"src/**/*.py class \w+"),
            FindInFiles(scope="src/**/*.py", pattern=r"class \w+"),
        )

    def test_find_regex_kept_verbatim(self) -> None:
        self.assertEqual(parse("FIND", ". a  b\\s+'x'").pattern, "a  b\\s+'x'")
        self.assertEqual(parse("FIND", '`src/*.py` "quoted"').scope, "src/*.py")
        self.assertEqual(parse("FIND", '`src/*.py` "quoted"').pattern, '"quoted"')

    def test_find_bad_regex_is_left_to_the_handler(self) -> None:
        self.assertEqual(parse("FIND", ". (unclosed").pattern, "(unclosed")

    def test_find_needs_scope_and_regex(self) -> None:
        for argument in ("", ".", "src/**/*.py"):
            with self.subTest(argument=argument), self.assertRaises(ToolArgError):
                parse("FIND", argument)


class TreeArgsTests(unittest.TestCase):
    def test_parse_args_tree_defaults(self) -> None:
        self.assertEqual(parse("TREE", ""), ListTree(path=".", depth=None))

    def test_tree_path_and_depth(self) -> None:
        self.assertEqual(parse("TREE", "src"), ListTree(path="src"))
        self.assertEqual(parse("TREE", "src 2"), ListTree(path="src", depth=2))
        self.assertEqual(parse("TREE", "'my dir' 3"), ListTree(path="my dir", depth=3))
        self.assertEqual(parse("TREE", ". 1"), ListTree(path=".", depth=1))

    def test_tree_bad_arguments(self) -> None:
        for argument in ("src 0", "src x", "src 2 3", "src -1", "my dir 2"):
            with self.subTest(argument=argument), self.assertRaises(ToolArgError):
                parse("TREE", argument)

    def test_numbers_too_long_for_int_raise_tool_arg_error(self) -> None:
        # int() raises ValueError above 4300 digits on 3.11.
        digits = "9" * 5000
        for verb, argument in (
            ("READ", f"a.py 1-{digits}"),
            ("READ", f"a.py {digits}-1"),
            ("TREE", f"src {digits}"),
            ("TREE", "src " + "1" * 19),
        ):
            with (
                self.subTest(verb=verb, argument=argument[:20]),
                self.assertRaisesRegex(ToolArgError, "too large"),
            ):
                parse(verb, argument)
        self.assertEqual(parse("TREE", "src " + "0" * 5000 + "2").depth, 2)
        self.assertEqual(parse("READ", "a.py 1-" + "9" * 18).line_range, (1, int("9" * 18)))


class RunArgsTests(unittest.TestCase):
    def test_run_takes_rest_of_line(self) -> None:
        self.assertEqual(
            parse("RUN", "python -m pytest -q 'a b' && echo \"done\""),
            RunCommand(command="python -m pytest -q 'a b' && echo \"done\""),
        )

    def test_run_needs_command(self) -> None:
        for argument in ("", "   "):
            with self.subTest(argument=argument), self.assertRaises(ToolArgError):
                parse("RUN", argument)


class WriteArgsTests(unittest.TestCase):
    HUNKS = (
        Hunk(search="import os", replace="import os\nimport sys"),
        Hunk(search="a", replace=""),
    )

    def test_parse_args_edit_receives_hunks(self) -> None:
        self.assertEqual(
            parse("EDIT", "src/app/util.py", "", self.HUNKS),
            EditFile(path="src/app/util.py", hunks=self.HUNKS),
        )

    def test_edit_without_hunks_raises(self) -> None:
        with self.assertRaises(ToolArgError):
            parse("EDIT", "src/a.py", "", ())

    def test_create_and_rewrite_take_body(self) -> None:
        self.assertEqual(
            parse("CREATE", "tests/t.py", "x = 1"), CreateFile(path="tests/t.py", content="x = 1\n")
        )
        self.assertEqual(
            parse("CREATE", "t.py", "x = 1\n"), CreateFile(path="t.py", content="x = 1\n")
        )
        self.assertEqual(parse("CREATE", "t.py", ""), CreateFile(path="t.py", content=""))
        self.assertEqual(
            parse("REWRITE", "`t.py`", "a\nb"), RewriteFile(path="t.py", content="a\nb\n")
        )

    def test_delete(self) -> None:
        self.assertEqual(parse("DELETE", "old/file.py"), DeleteFile(path="old/file.py"))
        self.assertEqual(parse("DELETE", '"old dir/f.py"'), DeleteFile(path="old dir/f.py"))

    def test_path_verbs_reject_extra_text_and_empty_path(self) -> None:
        for verb in ("EDIT", "CREATE", "REWRITE", "DELETE"):
            for argument in ("", "a.py extra", "my file.py"):
                with self.subTest(verb=verb, argument=argument), self.assertRaises(ToolArgError):
                    parse(verb, argument, "x", self.HUNKS)


class NativeParityTests(unittest.TestCase):
    """from_json refuses what parse_args refuses (empty path, scope, regex, command)."""

    HUNK: ClassVar[dict[str, str]] = {"search": "a", "replace": "b"}

    def test_text_grammar_refuses_empty_values(self) -> None:
        hunks = (Hunk(search="a", replace="b"),)
        for verb, argument in (
            ("READ", ""),
            ("READ", '""'),
            ("TREE", '""'),
            ("FIND", "."),
            ("FIND", ""),
            ("RUN", ""),
            ("RUN", "   "),
            ("EDIT", ""),
            ("CREATE", ""),
            ("REWRITE", ""),
            ("DELETE", ""),
            ("DELETE", "``"),
        ):
            with self.subTest(verb=verb, argument=argument), self.assertRaises(ToolArgError):
                parse(verb, argument, "" if verb == "RUN" else "x", hunks)


class BodyArgsTests(unittest.TestCase):
    def test_argument_text_is_kept_as_first_line(self) -> None:
        self.assertEqual(parse("DONE", "finished", "details"), Finish(summary="finished\ndetails"))


if __name__ == "__main__":
    unittest.main()

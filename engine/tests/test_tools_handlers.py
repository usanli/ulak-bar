"""Tests for the verb handlers, ToolContext and the mode policy.

Every test
builds a small repository in a temporary directory and a ToolContext from
real objects (configuration, path, command and mode policies, session,
redactor, text file store, ignore rules, repository map, ledger, command
runner), the way the step machine will: one context from `make_runner`,
then `for_turn` for the turn being applied. No test needs git or the
network.

The write handlers delegate to the Applier for one action; the Applier's
own behaviour is covered by tests/test_applier.py, so these tests check the
wiring. RUN tests that must see exactly what reaches the runner use a
recording runner; the others run a small Python script file with the real
runner, so the command line holds no `python -c` (always-confirm) and no
shell quoting beyond the interpreter path.
"""

from __future__ import annotations

import dataclasses
import errno
import os
import sys
import unittest
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from tests.support import child_scripts as cs
from tests.support.links import symlink_or_skip
from tests.support.results import result_text
from tests.support.tempdir import TemporaryDirectory
from ulak.core.config import Config, NewlineMode, load_config
from ulak.core.edit.applier import Applier
from ulak.core.undo import UndoStore
from ulak.tools.edit import newline_for
from ulak.core.context.ignore import IgnoreRules
from ulak.core.context.ledger import Ledger
from ulak.core.context.repo_map import RepoMap
from ulak.core.exec.runner import CommandOutput, CommandRunner
from ulak.core.home import state_dir
from ulak.core.loop import open_memory
from ulak.core.policy import CommandPolicy, ModePolicy, PathPolicy, Policies
from ulak.core.redact.redactor import Redactor
from ulak.core.redact.rules import SECRET_FILE_PATTERNS
from ulak.core.session import Session
from ulak.core.textfile import TextFileStore
from ulak.core.types import (
    WRITE_ACTIONS,
    Action,
    ActionBase,
    ActionResult,
    CreateFile,
    DeleteFile,
    EditFile,
    FindInFiles,
    Finish,
    Hunk,
    ListTree,
    Mode,
    ReadFile,
    RewriteFile,
    RunCommand,
    ToolSpec,
    UlakError,
)
from ulak.tools import ToolRegistry, find, read, tree
from ulak.tools import run as run_tool
from ulak.tools.context import WITHHELD, ToolContext, make_runner
from ulak.tools.edit import repository_newline

PROTECTED = (".git", ".ulak", "ulak.toml", ".ulakignore")
TURN = "t1"

# Built at run time so that no complete key-shaped literal is in the repository.
AWS_KEY = cs.FAKE_AWS_KEY


def key_block_lines(rows: int = 20) -> list[str]:
    """A PEM-shaped private key block, built at run time (not a real key)."""
    body = [("QUJD" + f"{n:04d}") * 8 for n in range(rows)]
    kind = "RSA " + "PRIVATE KEY"
    return ["-----BEGIN " + kind + "-----", *body, "-----END " + kind + "-----"]


def block_mode(ctx: ToolContext) -> ToolContext:
    """`ctx` with a redactor in `[redact] mode = "block"`, its runner included."""
    redactor = Redactor(
        enabled=True, mode="block", disabled=(), allow_paths=(), entropy=False, map_path=None
    )
    runner = make_runner(ctx.root, ctx.config, redactor, ctx.runner.output_dir)
    return dataclasses.replace(ctx, redactor=redactor, runner=runner)


def default_config() -> Config:
    return load_config(None, global_dir=None, env={}, cli={}, confirm=None)


def spec_of(registry: ToolRegistry, verb: str) -> ToolSpec | None:
    return next((spec for spec in registry.all() if spec.verb == verb), None)


def build_context(
    root: Path,
    config: Config,
    *,
    confirm: Callable[[str], bool | None] = lambda prompt: None,
    allow: Sequence[str] = (),
    session_turn: int | None = None,
    wrap_runner: Callable[[CommandRunner], CommandRunner] | None = None,
) -> ToolContext:
    """A ToolContext from real objects, with the runner of turn TURN."""
    path_policy = PathPolicy(root, config.core.protected_paths, SECRET_FILE_PATTERNS)
    files = TextFileStore(root, path_policy, "", config.context.max_file_chars)
    rules = IgnoreRules.load(
        root,
        extra_excludes=config.context.exclude,
        ignore_file=config.core.ignore_file,
        secret_patterns=SECRET_FILE_PATTERNS,
    )
    repo_map = RepoMap(
        root,
        rules,
        files,
        state_dir(root) / "cache" / "outlines.json",
        config.context.max_files,
    )
    redactor = Redactor(
        enabled=True,
        mode="placeholder",
        disabled=(),
        allow_paths=(),
        entropy=False,
        map_path=None,
    )
    session = Session.create(
        root,
        mode="edit",
        backend="fake",
        task="test",
        max_iterations=5,
        max_turns=15,
    )
    if session_turn is not None:
        session.state.turn = session_turn
    policies = Policies(
        path=path_policy,
        command=CommandPolicy(allow, config.commands.always_confirm, set()),
        mode=ModePolicy(),
    )
    ctx = ToolContext(
        root=root,
        config=config,
        policies=policies,
        session=session,
        redactor=redactor,
        files=files,
        runner=make_runner(root, config, redactor, session.dir),
        repo_map=repo_map,
        ledger=Ledger(),
        git=None,
        confirm=confirm,
        memory=open_memory(root, config, redactor, project=None),
    ).for_turn(TURN)
    if wrap_runner is not None:
        ctx = dataclasses.replace(ctx, runner=wrap_runner(ctx.runner))
    return ctx


# READ, FIND, TREE and ToolContext


class ReaderTestCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def write(self, files: Mapping[str, str | bytes]) -> None:
        for rel, content in files.items():
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            data = content.encode("utf-8") if isinstance(content, str) else content
            path.write_bytes(data)

    def config(
        self,
        *,
        find_max_results: int = 200,
        max_file_chars: int = 60000,
        exclude: Sequence[str] = (),
    ) -> Config:
        base = default_config()
        return dataclasses.replace(
            base,
            context=dataclasses.replace(
                base.context,
                find_max_results=find_max_results,
                max_file_chars=max_file_chars,
                exclude=tuple(exclude),
            ),
        )

    def make(self, **config_args: Any) -> ToolContext:
        return build_context(self.root, self.config(**config_args))

    def read(self, path: str, line_range: tuple[int, int] | None = None, **kw: Any) -> ActionResult:
        action = ReadFile(path=path, line_range=line_range)
        result = read.handle(action, self.make(**kw))
        self.assertIs(result.action, action)
        return result

    def find(self, scope: str, pattern: str, **kw: Any) -> ActionResult:
        action = FindInFiles(scope=scope, pattern=pattern)
        result = find.handle(action, self.make(**kw))
        self.assertIs(result.action, action)
        return result

    def tree(self, path: str = ".", depth: int | None = None, **kw: Any) -> ActionResult:
        action = ListTree(path=path, depth=depth)
        result = tree.handle(action, self.make(**kw))
        self.assertIs(result.action, action)
        return result

    @staticmethod
    def hits(result: ActionResult) -> list[str]:
        return [line for line in result.detail.split("\n") if line]


class ReadTests(ReaderTestCase):
    def test_read_whole_file(self) -> None:
        self.write({"src/a.py": "one\ntwo\nthree\n"})
        result = self.read("src/a.py")
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.summary, "3 lines")
        self.assertEqual(result.changes, ())

    def test_read_whole_file_decorated_and_backslash_path(self) -> None:
        self.write({"src/a.py": "one\n"})
        self.assertEqual(self.read("`src\\a.py`").status, "ok")
        self.assertEqual(self.read("src/a.py").summary, "1 line")

    def test_read_empty_file(self) -> None:
        self.write({"empty.txt": ""})
        result = self.read("empty.txt")
        self.assertEqual((result.status, result.summary), ("ok", "empty file"))

    def test_read_crlf_file_counts_lines(self) -> None:
        self.write({"w.txt": b"a\r\nb\r\nc"})
        self.assertEqual(self.read("w.txt").summary, "3 lines")

    def test_read_range(self) -> None:
        self.write({"ten.txt": "".join(f"line {n}\n" for n in range(1, 11))})
        result = self.read("ten.txt", (2, 4))
        self.assertEqual((result.status, result.summary), ("ok", "lines 2 to 4 of 10"))

    def test_read_range_past_end_is_cut(self) -> None:
        self.write({"ten.txt": "".join(f"line {n}\n" for n in range(1, 11))})
        result = self.read("ten.txt", (8, 20))
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.summary, "lines 8 to 10 of 10 (the file ends at line 10)")

    def test_read_range_after_end_refused(self) -> None:
        self.write({"ten.txt": "".join(f"line {n}\n" for n in range(1, 11))})
        result = self.read("ten.txt", (11, 12))
        self.assertEqual((result.status, result.summary), ("refused", "out_of_range"))
        self.assertIn("10 lines", result.detail)

    def test_read_missing_refused_with_close_paths(self) -> None:
        self.write({"src/util.py": "x\n", "src/utils_test.py": "y\n", "docs/a.md": "z\n"})
        result = self.read("src/utl.py")
        self.assertEqual((result.status, result.summary), ("refused", "missing"))
        self.assertIn("src/utl.py does not exist", result.detail)
        self.assertIn("closest existing paths: src/util.py", result.detail)

    def test_read_missing_without_similar_path(self) -> None:
        self.write({"a.txt": "x\n"})
        result = self.read("zzzzzzzz/qqqqqqq.rs")
        self.assertEqual(result.summary, "missing")
        self.assertIn("no similar path exists", result.detail)

    def test_read_close_paths_leave_out_secret_and_protected_files(self) -> None:
        self.write({".env": "A=1\n", "ulak.toml": "", ".envx": "x\n"})
        result = self.read(".envv")
        self.assertEqual(result.summary, "missing")
        self.assertIn(".envx", result.detail)
        self.assertNotIn(".env,", result.detail + ",")
        self.assertNotIn("ulak.toml", result.detail)

    def test_read_secret_refused(self) -> None:
        self.write({".env": f"KEY={AWS_KEY}\n", "config/.env.local": "B=2\n", "k/id_rsa": "x\n"})
        for path in (".env", "config/.env.local", "k/id_rsa", "./.ENV"):
            with self.subTest(path=path):
                result = self.read(path)
                self.assertEqual((result.status, result.summary), ("refused", "secret_file"))
                self.assertIn("never-send", result.detail)
                self.assertNotIn(AWS_KEY, result.detail)

    def test_read_protected_and_outside_refused(self) -> None:
        self.write({"ulak.toml": "", ".git/config": "x\n"})
        cases = {
            "ulak.toml": "protected",
            ".git/config": "protected",
            "../x.txt": "no_parent",
            "/etc/hosts": "relative_only",
            "a:b": "no_streams",
            "": "strip_decoration",
        }
        for path, rule in cases.items():
            with self.subTest(path=path):
                result = self.read(path)
                self.assertEqual((result.status, result.summary), ("refused", rule))

    def test_read_ignored_ok_with_note(self) -> None:
        self.write(
            {
                ".gitignore": "build/\n*.log\n",
                "app.log": "started\n",
                "build/out.txt": "x\n",
                "package-lock.json": "{}\n",
            }
        )
        result = self.read("app.log")
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.summary, "1 line; ignored for context by rule .gitignore:2")
        self.assertIn("rule .gitignore:1", self.read("build/out.txt").summary)
        self.assertIn("rule builtin:package-lock.json", self.read("package-lock.json").summary)

    def test_read_not_ignored_has_no_note(self) -> None:
        self.write({".gitignore": "*.log\n!keep.log\n", "keep.log": "x\n"})
        self.assertEqual(self.read("keep.log").summary, "1 line")

    def test_read_directory_refused(self) -> None:
        self.write({"src/a.py": "x\n"})
        result = self.read("src")
        self.assertEqual((result.status, result.summary), ("refused", "not_a_file"))
        self.assertIn("TREE", result.detail)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "FIFOs need a POSIX system")
    def test_read_fifo_refused_without_opening(self) -> None:
        # Opening a FIFO with no writer blocks; the handler must not try.
        os.mkfifo(self.root / "pipe")
        result = self.read("pipe")
        self.assertEqual((result.status, result.summary), ("refused", "not_a_file"))
        self.assertIn("not a regular file", result.detail)

    def test_read_binary_refused(self) -> None:
        self.write({"img.dat": b"\x00\x01\x02abc"})
        result = self.read("img.dat")
        self.assertEqual((result.status, result.summary), ("refused", "binary"))

    def test_read_utf16_refused_as_unsupported(self) -> None:
        self.write({"u16.txt": "hi\n".encode("utf-16")})
        self.assertEqual(self.read("u16.txt").summary, "unsupported")

    def test_read_too_large_ok_with_outline_note(self) -> None:
        self.write({"big.py": "".join(f"def f{n}():\n    pass\n" for n in range(20))})
        result = self.read("big.py", max_file_chars=50)
        self.assertEqual(result.status, "ok")
        self.assertIn("40 lines", result.summary)
        self.assertIn("in parts", result.summary)
        ranged = self.read("big.py", (1, 5), max_file_chars=50)
        self.assertEqual(ranged.summary, "lines 1 to 5 of 40")


class FindTests(ReaderTestCase):
    def test_find_results_format_and_cap(self) -> None:
        self.write({"a.py": "def one():\n    return 1\ndef two():\n", "b.py": "def three():\n"})
        result = self.find(".", r"def \w+")
        self.assertEqual(result.status, "ok")
        self.assertEqual(
            self.hits(result), ["a.py:1: def one():", "a.py:3: def two():", "b.py:1: def three():"]
        )
        self.assertEqual(result.summary, "3 matches in 2 files")
        capped = self.find(".", r"def \w+", find_max_results=2)
        self.assertEqual(self.hits(capped), ["a.py:1: def one():", "a.py:3: def two():"])
        self.assertEqual(capped.status, "ok")
        self.assertIn("first 2 matches", capped.summary)
        self.assertIn("narrow", capped.summary)

    def test_find_exactly_cap_matches_is_not_truncated(self) -> None:
        self.write({"a.py": "x\nx\n"})
        result = self.find(".", "x", find_max_results=2)
        self.assertEqual(result.summary, "2 matches in 1 file")

    def test_find_no_matches(self) -> None:
        self.write({"a.py": "x\n"})
        result = self.find(".", "nothing here")
        self.assertEqual((result.status, result.summary, result.detail), ("ok", "no matches", ""))

    def test_find_brace_scope_says_brace_expansion_is_not_supported(self) -> None:
        # `components/**/*.{ts,tsx}` matched nothing and
        # FIND said only "no matches".
        self.write({"components/AcmeBanner.tsx": "export const label = 'x';\n"})
        result = self.find("components/**/*.{ts,tsx}", "label")
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.summary, find.BRACE_SCOPE_NOTE)
        self.assertEqual(
            find.BRACE_SCOPE_NOTE,
            "no file matches the scope; brace expansion such as {ts,tsx} is not supported, "
            "use one FIND per extension",
        )
        self.assertEqual(result.detail, "")
        # One FIND per extension finds the file.
        self.assertEqual(
            self.hits(self.find("components/**/*.tsx", "label")),
            ["components/AcmeBanner.tsx:1: export const label = 'x';"],
        )
        # A path scope with braces that names nothing gets the note too,
        # before what the path check says.
        result = self.find("components/{ui,lib}", "label")
        self.assertEqual(result.status, "ok")
        self.assertTrue(result.summary.startswith(find.BRACE_SCOPE_NOTE + "; "), result.summary)

    def test_find_brace_scope_that_selects_files_has_no_note(self) -> None:
        # A brace that is part of a real name is matched literally; when the
        # scope selects files, nothing is said about braces.
        self.write({"src/{a,b}.py": "hit\n"})
        result = self.find("src/*{a,b}.py", "nothing here")
        self.assertEqual((result.status, result.summary), ("ok", "no matches"))
        self.assertEqual(self.hits(self.find("src/*{a,b}.py", "hit")), ["src/{a,b}.py:1: hit"])
        # A scope without a brace that matches nothing keeps the plain summary.
        result = self.find("src/**/*.ts", "hit")
        self.assertEqual((result.status, result.summary), ("ok", "no matches"))

    def test_find_brace_note_only_for_a_brace_group_with_no_other_reason(self) -> None:
        # T5 review: the brace note is shown only when the scope has a
        # `{a,b}` group outside a character class and nothing else (an
        # ignored directory, a directory link) explains the empty result.
        self.write(
            {
                ".gitignore": "gen/\n",
                "gen/a.ts": "label\n",
                "src/a.ts": "label\n",
            }
        )
        result = self.find("gen/**/*.{ts,tsx}", "label")
        self.assertEqual(result.status, "ok")
        self.assertEqual(
            result.summary, "no matches; gen is ignored for context by rule .gitignore:1"
        )
        for scope in ("src/[{]*.ts", "src/**/*.{ts", "src/*.{ts}", "src/[{,}]*.ts"):
            with self.subTest(scope=scope):
                result = self.find(scope, "label")
                self.assertEqual((result.status, result.summary), ("ok", "no matches"))
        for scope in ("src/**/*.{ts,tsx}", "src/[a]*.{js,jsx}", "src/*.{ts,{js,jsx}}"):
            with self.subTest(scope=scope):
                self.assertEqual(self.find(scope, "label").summary, find.BRACE_SCOPE_NOTE)

    def test_find_long_line_shortened(self) -> None:
        self.write({"a.txt": "needle " + "y" * 2000 + "\n"})
        (line,) = self.hits(self.find(".", "needle"))
        self.assertTrue(line.startswith("a.txt:1: needle yyy"))
        self.assertLess(len(line), 600)
        self.assertTrue(line.endswith("..."))

    def test_find_bad_regex_refused(self) -> None:
        self.write({"a.py": "x\n"})
        result = self.find(".", "def (")
        self.assertEqual((result.status, result.summary), ("refused", "invalid_regex"))
        self.assertIn("missing )", result.detail)

    def test_find_scope_glob(self) -> None:
        self.write(
            {
                "src/app/main.py": "hit\n",
                "src/app/util.js": "hit\n",
                "src/top.py": "hit\n",
                "tests/test_main.py": "hit\n",
                "top.py": "hit\n",
            }
        )

        def files(scope: str) -> list[str]:
            result = self.find(scope, "hit")
            self.assertEqual(result.status, "ok", result.detail)
            return [line.split(":", 1)[0] for line in self.hits(result)]

        self.assertEqual(files("src/**/*.py"), ["src/app/main.py", "src/top.py"])
        self.assertEqual(files("src/*.py"), ["src/top.py"])
        self.assertEqual(
            files("*.py"), ["src/app/main.py", "src/top.py", "tests/test_main.py", "top.py"]
        )
        self.assertEqual(files("src"), ["src/app/main.py", "src/app/util.js", "src/top.py"])
        self.assertEqual(files("src/app/"), ["src/app/main.py", "src/app/util.js"])
        self.assertEqual(files("src/*"), ["src/app/main.py", "src/app/util.js", "src/top.py"])
        self.assertEqual(files("src/app/main.py"), ["src/app/main.py"])
        self.assertEqual(files("src\\**\\*.js"), ["src/app/util.js"])
        self.assertEqual(files("`src/app`"), ["src/app/main.py", "src/app/util.js"])
        self.assertEqual(files("**/test_*.py"), ["tests/test_main.py"])
        self.assertEqual(files("./tests"), ["tests/test_main.py"])
        self.assertEqual(files("src/?pp/[mu]*.py"), ["src/app/main.py"])
        self.assertEqual(files("nothing/**"), [])
        # A `/` written by the model anchors the glob, also after a leading `.`.
        self.assertEqual(files("./*.py"), ["top.py"])
        self.assertEqual(files("./src/*.py"), ["src/top.py"])
        self.assertEqual(files(".//*.py"), ["top.py"])
        # A trailing `/` alone does not anchor: a directory name at any depth.
        self.assertEqual(files("ap*/"), ["src/app/main.py", "src/app/util.js"])

    def test_find_missing_literal_scope_says_so(self) -> None:
        self.write({"a.py": "x\n"})
        self.write({"src/a.py": "x\n"})
        result = self.find("srcc", "x")
        self.assertEqual(result.status, "ok")
        self.assertEqual(
            result.summary, "no matches; srcc does not exist; closest existing paths: src"
        )
        self.assertEqual(result.detail, "")

    def test_find_refused_scope_lists_close_paths(self) -> None:
        self.write({"src/app/main.py": "x\n", ".env": "x\n"})
        for scope in ("../src/app", "../src/app/*.py", "./../src/app"):
            with self.subTest(scope=scope):
                result = self.find(scope, "x")
                self.assertEqual((result.status, result.summary), ("refused", "no_parent"))
                self.assertIn("closest existing paths: src/app", result.detail)
        secret = self.find(".env", "x")
        self.assertEqual(secret.summary, "secret_file")
        self.assertNotIn(".env;", secret.detail)
        self.assertNotIn(", .env", secret.detail)

    def test_find_scope_outside_root_refused(self) -> None:
        self.write({"a.py": "x\n", ".git/config": "x\n"})
        cases = {
            "../": "no_parent",
            "../**/*.py": "no_parent",
            "src/../../x": "no_parent",
            "**/../x": "no_parent",
            "/etc": "relative_only",
            "/**": "relative_only",
            "~/x": "relative_only",
            "~*": "relative_only",
            "C:/x": "relative_only",
            "*:x": "no_streams",
            ".git/**": "protected",
            ".git": "protected",
            ".env": "secret_file",
        }
        for scope, rule in cases.items():
            with self.subTest(scope=scope):
                result = self.find(scope, "x")
                self.assertEqual((result.status, result.summary), ("refused", rule))

    def test_find_scope_through_link_outside_root_refused(self) -> None:
        outside = TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        Path(outside.name, "secret.txt").write_text("x\n", encoding="utf-8")
        self.write({"a.py": "x\n"})
        symlink_or_skip(self, Path(outside.name), self.root / "out", is_dir=True)
        for scope in ("out", "out/**", "out/*.txt"):
            with self.subTest(scope=scope):
                result = self.find(scope, "x")
                self.assertEqual((result.status, result.summary), ("refused", "inside_root"))
        self.assertEqual(self.hits(self.find(".", "x")), ["a.py:1: x"])

    def test_find_skips_secret_ignored_and_binary_files(self) -> None:
        self.write(
            {
                ".env": "hit\n",
                "conf/.env.prod": "hit\n",
                "node_modules/m/x.js": "hit\n",
                ".gitignore": "gen/\n",
                "gen/a.py": "hit\n",
                "bin.dat": b"hit\x00\x01",
                "ok.py": "hit\n",
            }
        )
        self.assertEqual(self.hits(self.find(".", "hit")), ["ok.py:1: hit"])
        self.assertEqual(self.hits(self.find("**/*", "hit")), ["ok.py:1: hit"])

    def test_find_in_ignored_directory_says_so(self) -> None:
        self.write({".gitignore": "gen/\n", "gen/a.py": "hit\n"})
        result = self.find("gen", "hit")
        self.assertEqual(result.status, "ok")
        self.assertIn("ignored for context by rule .gitignore:1", result.summary)
        self.assertEqual(result.detail, "")

    def test_find_does_not_search_secret_values(self) -> None:
        self.write({"settings.py": f'aws_key = "{AWS_KEY}"\nother = 1\n'})
        self.assertEqual(self.find(".", "AKIA").summary, "no matches")
        self.assertEqual(self.find(".", "Q2Z3Q2Z3").summary, "no matches")
        (line,) = self.hits(self.find(".", "aws_key"))
        self.assertNotIn(AWS_KEY, line)
        self.assertIn("__REDACTED_aws_access_key_", line)
        self.assertTrue(line.startswith("settings.py:1: "))

    def test_find_line_numbers_after_multiline_redaction(self) -> None:
        block = key_block_lines()
        self.write({"notes.txt": "first\n" + "\n".join(block) + "\nmarker\n"})
        self.assertEqual(
            self.hits(self.find(".", "marker")), [f"notes.txt:{len(block) + 2}: marker"]
        )
        self.assertEqual(self.find(".", "QUJD").summary, "no matches")

    def test_find_matches_the_redacted_text(self) -> None:
        # Every file is searched in the form READ would show, also when its
        # clear text has no match.
        self.write({"settings.py": f'aws_key = "{AWS_KEY}"\nother = 1\n'})
        (line,) = self.hits(self.find(".", "REDACTED_aws"))
        self.assertTrue(line.startswith('settings.py:1: aws_key = "__REDACTED_aws_access_key_'))
        self.assertNotIn(AWS_KEY, line)

    def test_find_line_numbers_ignore_placeholder_text_in_a_file(self) -> None:
        block = key_block_lines()
        self.write({"notes.txt": "\n".join(block) + "\n"})
        ctx = self.make()
        first = find.handle(FindInFiles(scope="notes.txt", pattern="REDACTED"), ctx)
        (line,) = self.hits(first)
        placeholder = line.split(": ", 1)[1]
        self.assertRegex(placeholder, r"^__REDACTED_private_key_block_[0-9]+__$")
        # A file that quotes the placeholder holds no multi-line value.
        self.write({"doc.md": f"The model sees {placeholder} instead.\nmarker on line 2\n"})
        result = find.handle(FindInFiles(scope="doc.md", pattern="marker"), ctx)
        self.assertEqual(self.hits(result), ["doc.md:2: marker on line 2"])
        # A real value of several lines still advances the count.
        self.write({"both.txt": f"{placeholder}\n" + "\n".join(block) + "\nmarker\n"})
        result = find.handle(FindInFiles(scope="both.txt", pattern="marker"), ctx)
        self.assertEqual(self.hits(result), [f"both.txt:{len(block) + 2}: marker"])

    def test_find_case_and_anchors_per_line(self) -> None:
        self.write({"a.txt": "Alpha\nbeta alpha\n"})
        self.assertEqual(self.hits(self.find(".", "^alpha")), [])
        self.assertEqual(self.hits(self.find(".", "(?i)^alpha$")), ["a.txt:1: Alpha"])
        self.assertEqual(self.hits(self.find(".", "alpha$")), ["a.txt:2: beta alpha"])


class TreeTests(ReaderTestCase):
    def test_tree_subdir(self) -> None:
        self.write(
            {
                "src/app/main.py": "def main():\n    pass\n",
                "src/app/util.py": "x = 1\n",
                "docs/readme.md": "# T\n",
            }
        )
        result = self.tree("src")
        self.assertEqual(result.status, "ok")
        lines = result.detail.split("\n")
        self.assertTrue(lines[0].startswith("src/"), lines)
        self.assertIn("main.py", result.detail)
        self.assertNotIn("readme.md", result.detail)
        shallow = self.tree("src", 1)
        self.assertIn("app/", shallow.detail)
        self.assertNotIn("main.py", shallow.detail)

    def test_tree_root_default_depth(self) -> None:
        self.write({"a/b/c/d/e/f.txt": "x\n", "top.txt": "y\n"})
        result = self.tree()
        self.assertEqual(result.status, "ok")
        self.assertTrue(result.detail.startswith("./"))
        self.assertIn("top.txt", result.detail)
        # map_depth is 4: a/b/c/d is listed, its content is not.
        self.assertIn("d/", result.detail)
        self.assertNotIn("f.txt", result.detail)

    def test_tree_missing_file_and_outside_refused(self) -> None:
        self.write({"src/app/main.py": "x\n"})
        missing = self.tree("src/ap")
        self.assertEqual((missing.status, missing.summary), ("refused", "missing"))
        self.assertIn("src/app", missing.detail)
        a_file = self.tree("src/app/main.py")
        self.assertEqual((a_file.status, a_file.summary), ("refused", "not_a_directory"))
        self.assertIn("READ", a_file.detail)
        self.assertEqual(self.tree("../x").summary, "no_parent")
        self.assertEqual(self.tree(".git").summary, "protected")

    def test_tree_ignored_directory_ok_with_rule(self) -> None:
        self.write({".gitignore": "gen/\n", "gen/a.py": "x\n"})
        result = self.tree("gen")
        self.assertEqual(result.status, "ok")
        self.assertIn(".gitignore:1", result.detail)


class ReaderRedactionTests(ReaderTestCase):
    def test_results_are_redacted(self) -> None:
        self.write({f"keys/{AWS_KEY}.txt": "token\n", "settings.py": f'k = "{AWS_KEY}"\n'})
        listing = self.tree("keys")
        self.assertEqual(listing.status, "ok")
        self.assertNotIn(AWS_KEY, listing.detail)
        self.assertIn("__REDACTED_aws_access_key_", listing.detail)
        found = self.find(".", "token|k =")
        self.assertNotIn(AWS_KEY, found.detail)
        self.assertEqual(len(self.hits(found)), 2)
        missing = self.read(f"{AWS_KEY}.py")
        self.assertEqual(missing.summary, "missing")
        self.assertNotIn(AWS_KEY, missing.detail)
        whole = self.read(f"keys/{AWS_KEY}.txt")
        self.assertEqual(whole.status, "ok")
        for result in (listing, found, missing, whole):
            self.assertNotIn(AWS_KEY, result.summary)

    def test_summaries_are_redacted(self) -> None:
        # The scope reaches the summary ("... does not exist").
        self.write({"keys/a.txt": "x\n"})
        result = self.find(f"keys/{AWS_KEY}", "x")
        self.assertEqual(result.status, "ok")
        self.assertNotIn(AWS_KEY, result.summary)
        self.assertIn("keys/__REDACTED_aws_access_key_", result.summary)
        self.assertIn("does not exist", result.summary)


class BlockModeTests(ReaderTestCase):
    """`[redact] mode = "block"`: no secret and no placeholder for one is returned."""

    def test_result_helper_withholds_secrets(self) -> None:
        ctx = block_mode(self.make())
        action = Finish(summary="x")
        result = ctx.result(action, "ok", f"key {AWS_KEY}", f"the key is {AWS_KEY}")
        self.assertEqual((result.summary, result.detail), (WITHHELD, WITHHELD))
        clean = ctx.result(action, "ok", "1 line", "nothing secret")
        self.assertEqual((clean.summary, clean.detail), ("1 line", "nothing secret"))
        # A placeholder made earlier (by the runner or the Applier) is withheld too.
        placeholder = ctx.redactor.redact(AWS_KEY, "x.py").text
        self.assertEqual(ctx.withhold_blocked(f"output: {placeholder}"), WITHHELD)
        # Placeholder-shaped text the session map does not know is kept.
        unknown = "__REDACTED_aws_access_key_" + "99__"
        self.assertEqual(ctx.withhold_blocked(unknown), unknown)

    def test_placeholder_mode_keeps_placeholders(self) -> None:
        ctx = self.make()
        text = ctx.redact(f"key {AWS_KEY}")
        self.assertIn("__REDACTED_aws_access_key_", text)
        self.assertEqual(ctx.withhold_blocked(text), text)

    def test_find_withholds_lines_with_secrets(self) -> None:
        self.write({"cfg.py": f"KEY = '{AWS_KEY}'\nKEY_NAME = 'aws'\n"})
        ctx = block_mode(self.make())
        result = find.handle(FindInFiles(scope=".", pattern="KEY"), ctx)
        self.assertEqual(result.status, "ok")
        self.assertEqual(self.hits(result), ["cfg.py:2: KEY_NAME = 'aws'"])
        self.assertIn("1 matching line withheld", result.summary)
        self.assertNotIn("__REDACTED_", result.summary + result.detail)
        self.assertNotIn(AWS_KEY, result.summary + result.detail)

    def test_body_verbs_withhold_secrets(self) -> None:
        ctx = block_mode(self.make())
        registry = ToolRegistry.discover()
        actions: list[tuple[str, Action]] = [
            ("DONE", Finish(summary=f"the key is {AWS_KEY}")),
        ]
        for verb, action in actions:
            spec = spec_of(registry, verb)
            assert spec is not None
            with self.subTest(verb=verb):
                self.assertEqual(spec.handle(action, ctx).detail, WITHHELD)


class ToolContextTests(ReaderTestCase):
    def test_make_runner_from_config(self) -> None:
        ctx = self.make()
        config = dataclasses.replace(
            ctx.config,
            commands=dataclasses.replace(
                ctx.config.commands,
                timeout=7,
                output_max_chars=500,
                output_filter="FAIL",
                env={"ULAK_TEST_X": "1"},
                env_passthrough=("MY_TOKEN",),
            ),
        )
        out = self.root / "out"
        runner = make_runner(self.root, config, ctx.redactor, out)
        self.assertEqual(runner.root, self.root)
        self.assertEqual(runner.output_dir, out)
        self.assertEqual(runner.timeout_s, 7)
        self.assertEqual(runner.output_max_chars, 500)
        self.assertEqual(runner.output_filter, "FAIL")
        self.assertEqual(runner.env_overrides, {"ULAK_TEST_X": "1"})
        self.assertEqual(runner.env_passthrough, ("MY_TOKEN",))
        self.assertEqual(runner.shell, "auto")
        self.assertIs(runner.redactor, ctx.redactor)

    def test_for_turn_runner_writes_into_turn_dir(self) -> None:
        base = self.make()
        config = dataclasses.replace(
            base.config,
            commands=dataclasses.replace(
                base.config.commands,
                timeout=7,
                output_max_chars=500,
                output_filter="FAIL",
                env={"ULAK_TEST_X": "1"},
                env_passthrough=("MY_TOKEN",),
            ),
        )
        runner = make_runner(
            self.root,
            config,
            base.redactor,
            base.session.dir / "turns" / "t1",
        )
        ctx = dataclasses.replace(base, config=config, runner=runner)
        turn = ctx.for_turn("t3")
        self.assertEqual(turn.runner.output_dir, ctx.session.dir / "turns" / "t3")
        self.assertEqual(ctx.runner.output_dir, ctx.session.dir / "turns" / "t1")
        expected = {
            "shell": "auto",
            "timeout_s": 7,
            "env_overrides": {"ULAK_TEST_X": "1"},
            "env_passthrough": ("MY_TOKEN",),
            "output_max_chars": 500,
            "output_filter": "FAIL",
        }
        for name, value in expected.items():
            self.assertEqual(getattr(turn.runner, name), value, name)
        self.assertEqual(turn.runner.root, ctx.runner.root)
        self.assertIs(turn.runner.redactor, ctx.redactor)
        for field in dataclasses.fields(ToolContext):
            if field.name != "runner":
                self.assertIs(getattr(turn, field.name), getattr(ctx, field.name), field.name)
        output = turn.runner.run("echo hi")
        self.assertEqual(output.exit_code, 0)
        self.assertEqual(output.full_output_ref, "turns/t3/run-1.txt")
        self.assertTrue((ctx.session.dir / "turns" / "t3" / "run-1.txt").is_file())

    def test_for_turn_rejects_bad_turn_id(self) -> None:
        ctx = self.make()
        for bad in ("3", "t", "../t1", "t1/x"):
            with self.subTest(turn=bad), self.assertRaises(ValueError):
                ctx.for_turn(bad)

    def test_redact_helper_never_exempts(self) -> None:
        ctx = self.make()
        ctx = dataclasses.replace(
            ctx,
            redactor=Redactor(
                enabled=True,
                mode="placeholder",
                disabled=(),
                allow_paths=("**",),
                entropy=False,
                map_path=None,
            ),
        )
        self.assertNotIn(AWS_KEY, ctx.redact(f"value {AWS_KEY}"))

    def test_repository_files_leaves_out_protected_secret_and_ignored(self) -> None:
        self.write(
            {
                "a.py": "x\n",
                "ulak.toml": "",
                ".env": "x\n",
                ".gitignore": "gen/\n",
                "gen/b.py": "x\n",
                "src/c.py": "x\n",
            }
        )
        self.assertEqual(self.make().repository_files(), [".gitignore", "a.py", "src/c.py"])


# RUN

SCRIPT = "import sys\nprint('hello from the script')\nsys.exit(0)\n"


def script_command(name: str = "prog.py") -> str:
    """A command line that runs a script file in the repository root."""
    return f"{cs.quote_executable(sys.executable)} {name}"


class RecordingRunner(CommandRunner):
    """A CommandRunner that records the commands and returns a canned output."""

    def __init__(self, base: CommandRunner, output: CommandOutput) -> None:
        super().__init__(
            base.root,
            base.shell,
            base.timeout_s,
            base.env_overrides,
            base.env_passthrough,
            base.output_dir,
            base.redactor,
        )
        self.commands: list[str] = []
        self.output = output
        self.error: Exception | None = None

    def run(
        self,
        command: str,
        timeout_s: float | None = None,
        *,
        output_filter: str | None = None,
    ) -> CommandOutput:
        self.commands.append(command)
        if self.error is not None:
            raise self.error
        return dataclasses.replace(self.output, command=command)


class RunHandlerCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "repo"
        self.root.mkdir()
        (self.root / "prog.py").write_bytes(SCRIPT.encode("utf-8"))
        self.prompts: list[str] = []
        self.answer: bool | None = None

    def confirm(self, prompt: str) -> bool | None:
        self.prompts.append(prompt)
        return self.answer

    def context(
        self,
        *,
        allow: Sequence[str] = (),
            recording: CommandOutput | None = None,
        timeout_s: int = 60,
    ) -> ToolContext:
        base = default_config()
        config = dataclasses.replace(
            base, commands=dataclasses.replace(base.commands, timeout=timeout_s)
        )
        self.recorder: RecordingRunner | None = None

        def wrap(runner: CommandRunner) -> CommandRunner:
            assert recording is not None
            self.recorder = RecordingRunner(runner, recording)
            return self.recorder

        ctx = build_context(
            self.root,
            config,
                confirm=self.confirm,
            allow=allow,
            wrap_runner=wrap if recording is not None else None,
        )
        self.session = ctx.session
        return ctx

    def recorded(self) -> list[str]:
        assert self.recorder is not None
        return self.recorder.commands

    @staticmethod
    def output(**changes: Any) -> CommandOutput:
        base = CommandOutput(
            command="",
            exit_code=0,
            timed_out=False,
            duration_s=0.25,
            output="done\n",
            truncated_for_model="done\n",
            full_output_ref=f"turns/{TURN}/run-1.txt",
        )
        return dataclasses.replace(base, **changes)


class RunHandlerTests(RunHandlerCase):
    def test_run_allowed(self) -> None:
        command = script_command()
        ctx = self.context(allow=[command])
        action = RunCommand(command=command)
        result = run_tool.handle(action, ctx)
        self.assertIsInstance(result, ActionResult)
        self.assertEqual(result.status, "ok")
        self.assertIs(result.action, action)
        self.assertEqual(result.summary, "exit 0")
        self.assertEqual(result_text(result), "ok, exit 0")
        self.assertIn("hello from the script", result.detail)
        self.assertEqual(result.exit_code, 0)
        self.assertIsNotNone(result.duration_s)
        self.assertEqual(result.detail_ref, f"turns/{TURN}/run-1.txt")
        self.assertTrue((self.session.dir / "turns" / TURN / "run-1.txt").is_file())
        self.assertEqual(self.prompts, [], "an allowed command is not confirmed")

    def test_run_confirm_yes_runs(self) -> None:
        command = script_command()
        ctx = self.context()
        self.answer = True
        result = run_tool.handle(RunCommand(command=command), ctx)
        self.assertEqual(len(self.prompts), 1)
        self.assertIn(command, self.prompts[0], "the prompt shows the exact command")
        self.assertIn("not on the allowlist", self.prompts[0])
        self.assertEqual(result.status, "ok")
        self.assertIn("hello from the script", result.detail)
        self.assertEqual(result.exit_code, 0)

    def test_run_confirm_no_needs_confirmation(self) -> None:
        ctx = self.context(recording=self.output())
        self.answer = False
        result = run_tool.handle(RunCommand(command="make test"), ctx)
        self.assertEqual(len(self.prompts), 1)
        self.assertEqual(result.status, "needs_confirmation")
        self.assertEqual(result_text(result), "needs confirmation")
        self.assertEqual(result.detail, "I said no")
        self.assertEqual(self.recorded(), [], "a declined command does not run")
        self.assertIsNone(result.exit_code)

    def test_run_confirm_none_needs_confirmation(self) -> None:
        ctx = self.context(recording=self.output())
        self.answer = None
        result = run_tool.handle(RunCommand(command="make test"), ctx)
        self.assertEqual(len(self.prompts), 1)
        self.assertEqual(result.status, "needs_confirmation")
        self.assertIn("nobody could be asked", result.detail)
        self.assertEqual(self.recorded(), [])

    def test_run_always_confirm_asks_even_when_allowlisted(self) -> None:
        ctx = self.context(allow=["rm build.log"], recording=self.output())
        self.answer = None
        result = run_tool.handle(RunCommand(command="rm build.log"), ctx)
        self.assertEqual(result.status, "needs_confirmation")
        self.assertIn("rm (deletes files)", self.prompts[0])
        self.assertEqual(self.recorded(), [])

    def test_run_denied_refused_without_asking(self) -> None:
        ctx = self.context(recording=self.output())
        self.answer = True
        result = run_tool.handle(RunCommand(command="make test\rrm -rf x"), ctx)
        self.assertEqual(result.status, "refused")
        self.assertIn("line break", result.summary)
        self.assertEqual(self.prompts, [])
        self.assertEqual(self.recorded(), [])

    def test_run_result_uses_command_text_as_sent(self) -> None:
        # Doubled blanks and a placeholder-shaped token stay as sent: the
        # handler normalises nothing and restores no placeholder (11.5).
        command = "make  test  ARG=__REDACTED_github_token_1__"
        ctx = self.context(allow=["make test *"], recording=self.output())
        self.answer = True
        action = RunCommand(command=command)
        result = run_tool.handle(action, ctx)
        self.assertEqual(self.recorded(), [command])
        self.assertIs(result.action, action)
        self.assertEqual(result.action.command, command)  # type: ignore[union-attr]
        self.assertEqual(result.status, "ok")

    def test_run_nonzero_exit_is_ok_with_exit_code(self) -> None:
        # `ok` says that the command ran; the summary
        # says plainly that it failed.
        ctx = self.context(allow=["make test"], recording=self.output(exit_code=3))
        result = run_tool.handle(RunCommand(command="make test"), ctx)
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.summary, "exit 3")
        self.assertEqual(result_text(result), "ok, exit 3")
        self.assertEqual(result.exit_code, 3)
        self.assertEqual(result.duration_s, 0.25)
        self.assertEqual(result.detail_ref, f"turns/{TURN}/run-1.txt")

    def test_run_timeout_summary(self) -> None:
        output = self.output(exit_code=None, timed_out=True, duration_s=5.1)
        ctx = self.context(allow=["make test"], recording=output, timeout_s=5)
        result = run_tool.handle(RunCommand(command="make test"), ctx)
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.summary, "timed out after 5 s; see what it did before you run it again")
        self.assertIsNone(result.exit_code)

    def test_run_start_failure_is_failed(self) -> None:
        ctx = self.context(allow=["make test"], recording=self.output())
        assert self.recorder is not None
        self.recorder.error = UlakError("cannot start 'make': No such file or directory")
        result = run_tool.handle(RunCommand(command="make test"), ctx)
        self.assertEqual(result.status, "failed")
        self.assertIn("cannot start", result.summary)

    def test_run_output_file_error_is_failed(self) -> None:
        # The runner writes run-<k>.txt after the command ran; a disk error
        # there must give a result, not escape the handler.
        ctx = self.context(allow=["make test"], recording=self.output())
        assert self.recorder is not None
        self.recorder.error = OSError(errno.ENOSPC, "No space left on device")
        result = run_tool.handle(RunCommand(command="make test"), ctx)
        self.assertEqual((result.status, result.summary), ("failed", "os_error"))
        self.assertIn("No space left on device", result.detail)

    def test_run_output_dir_blocked_by_a_file_is_failed(self) -> None:
        # The real runner: a file where the turn directory should be.
        command = script_command()
        ctx = self.context(allow=[command])
        ctx.runner.output_dir.parent.mkdir(parents=True, exist_ok=True)
        ctx.runner.output_dir.write_bytes(b"")
        result = run_tool.handle(RunCommand(command=command), ctx)
        self.assertEqual((result.status, result.summary), ("failed", "os_error"))

    def test_run_output_withheld_in_block_mode(self) -> None:
        (self.root / "leak.py").write_bytes(b"print('AKIA' + 'Q2Z3' * 4)\nprint('done')\n")
        command = script_command("leak.py")
        ctx = block_mode(self.context(allow=[command]))
        result = run_tool.handle(RunCommand(command=command), ctx)
        self.assertEqual((result.status, result.summary), ("ok", "exit 0"))
        self.assertEqual(result.detail, WITHHELD)

    def test_run_results_are_redacted(self) -> None:
        # A runner that did not redact (this one is a fake): the handler
        # passes the detail through ctx.redactor all the same.
        secret = cs.FAKE_AWS_KEY
        output = self.output(output=f"key {secret}\n", truncated_for_model=f"key {secret}\n")
        ctx = self.context(allow=["make test"], recording=output)
        result = run_tool.handle(RunCommand(command="make test"), ctx)
        self.assertNotIn(secret, result.detail)
        self.assertIn("__REDACTED_", result.detail)

    def test_run_real_output_redacted_once(self) -> None:
        # The real runner redacts; the handler's second pass leaves the
        # placeholder whole.
        (self.root / "leak.py").write_bytes(
            b"print('AKIA' + 'Q2Z3' * 4)\n",
        )
        command = script_command("leak.py")
        ctx = self.context(allow=[command])
        result = run_tool.handle(RunCommand(command=command), ctx)
        self.assertNotIn(cs.FAKE_AWS_KEY, result.detail)
        self.assertEqual(result.detail.count("__REDACTED_"), 1)

    def test_run_rejects_other_actions(self) -> None:
        ctx = self.context()
        with self.assertRaises(TypeError):
            run_tool.handle(ReadFile(path="a.txt"), ctx)


@dataclasses.dataclass(frozen=True)
class Shout(ActionBase):
    text: str = ""


def _shout_parse(argument: str, body: str, hunks: tuple[Hunk, ...]) -> Shout:
    return Shout(text=argument)


def _shout_handle(action: object, ctx: ToolContext) -> ActionResult:
    raise AssertionError("not called")


SHOUT = ToolSpec(
    verb="SHOUT",
    kind="single_line",
    action_type=Shout,  # type: ignore[arg-type]
    modes=frozenset({"ask"}),
    description="Shout.",
    usage="SHOUT <text>",
    parse_args=_shout_parse,  # type: ignore[arg-type]
    handle=_shout_handle,
)

BUILTIN_ACTIONS: tuple[ActionBase, ...] = (
    ReadFile(path="a.txt"),
    FindInFiles(scope=".", pattern="x"),
    ListTree(path="."),
    RunCommand(command="make"),
    EditFile(path="a.txt", hunks=(Hunk("a", "b"),)),
    CreateFile(path="b.txt", content="x\n"),
    RewriteFile(path="a.txt", content="x\n"),
    DeleteFile(path="a.txt"),
    Finish(summary="done"),
)


class ModePolicyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.registry = ToolRegistry.discover()
        self.policy = ModePolicy()

    def allowed_in(self, mode: Mode, registry: ToolRegistry | None = None) -> set[str]:
        reg = registry or self.registry
        return {
            type(action).__name__
            for action in BUILTIN_ACTIONS
            if self.policy.allowed(action, mode, reg)
        }

    def test_mode_policy_ask_refuses_edit(self) -> None:
        self.assertFalse(
            self.policy.allowed(
                EditFile(path="a.txt", hunks=(Hunk("a", "b"),)), "ask", self.registry
            )
        )
        self.assertEqual(
            self.allowed_in("ask"),
            {"ReadFile", "FindInFiles", "ListTree", "Finish"},
        )

    def test_mode_policy_plan_only_looks(self) -> None:
        self.assertEqual(
            self.allowed_in("plan"),
            {"ReadFile", "FindInFiles", "ListTree", "Finish"},
        )

    def test_mode_policy_edit_and_auto_allow_every_builtin(self) -> None:
        every = {type(action).__name__ for action in BUILTIN_ACTIONS}
        self.assertEqual(self.allowed_in("edit"), every)
        self.assertEqual(self.allowed_in("auto"), every)

    def test_mode_policy_plugin_tool_modes(self) -> None:
        registry = ToolRegistry([*self.registry.all(), SHOUT])
        shout = Shout(text="hi")
        self.assertTrue(self.policy.allowed(shout, "ask", registry))
        for mode in ("plan", "edit", "auto"):
            with self.subTest(mode=mode):
                self.assertFalse(self.policy.allowed(shout, mode, registry))
        # The same action without the plugin in the registry is unknown.
        self.assertFalse(self.policy.allowed(shout, "ask", self.registry))

    def test_mode_policy_unknown_mode_refused(self) -> None:
        self.assertFalse(
            self.policy.allowed(ReadFile(path="a"), "yolo", self.registry)  # type: ignore[arg-type]
        )

    def test_mode_policy_subclass_is_not_its_parent(self) -> None:
        # The verb comes from the exact action type, as in the builder.
        @dataclasses.dataclass(frozen=True)
        class SpecialRead(ReadFile):
            pass

        self.assertFalse(self.policy.allowed(SpecialRead(path="a"), "ask", self.registry))


# EDIT, CREATE, REWRITE, DELETE, DONE, ASK, PLAN


class WriterTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.prompts: list[str] = []
        self.registry = ToolRegistry.discover()

    def write(self, rel: str, data: bytes | str) -> Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data.encode("utf-8") if isinstance(data, str) else data)
        return path

    def read(self, rel: str) -> bytes:
        return (self.root / rel).read_bytes()

    def config(
        self,
        *,
        confirm_delete: bool = True,
        confirm_rewrite_over: int = 200,
        newline: NewlineMode = "lf",
        exclude: Sequence[str] = (),
    ) -> Config:
        base = default_config()
        return dataclasses.replace(
            base,
            apply=dataclasses.replace(
                base.apply,
                confirm_delete=confirm_delete,
                confirm_rewrite_over=confirm_rewrite_over,
            ),
            files=dataclasses.replace(base.files, newline=newline),
            context=dataclasses.replace(base.context, exclude=tuple(exclude)),
        )

    def ctx(
        self,
        *,
        answer: bool | None = None,
            config: Config | None = None,
    ) -> ToolContext:
        def confirm(prompt: str) -> bool | None:
            self.prompts.append(prompt)
            return answer

        return build_context(
            self.root,
            config or self.config(),
                confirm=confirm,
            session_turn=2,
        )

    def handle(self, action: Action, ctx: ToolContext) -> ActionResult:
        """What the step machine does with `action`: writes go through an Applier."""
        if not isinstance(action, WRITE_ACTIONS):
            spec = spec_of(self.registry, _verb(action))
            assert spec is not None and spec.handle is not None
            return spec.handle(action, ctx)
        applier = Applier(
            ctx.root,
            ctx.policies,
            UndoStore(ctx.session, ctx.files),
            ctx.files,
            ctx.confirm,
            ctx.config.apply.confirm_delete,
            ctx.config.apply.confirm_rewrite_over,
            redactor=ctx.redactor,
            newline=newline_for(ctx),
            repo_files=ctx.repository_files,
        )
        [result] = applier.commit(applier.plan([action]))
        return result


def _verb(action: Action) -> str:
    return {
        EditFile: "EDIT",
        CreateFile: "CREATE",
        RewriteFile: "REWRITE",
        DeleteFile: "DELETE",
        Finish: "DONE",
        ReadFile: "READ",
    }[type(action)]


def _events(session: Session, kind: str) -> list[dict[str, Any]]:
    return [event for event in session.events() if event.get("type") == kind]


class EditHandlerTests(WriterTestCase):
    def test_edit_applied_and_recorded(self) -> None:
        self.write("a.py", "def helper(x):\n    return x\n")
        ctx = self.ctx()
        action = EditFile(
            path="a.py", hunks=(Hunk("def helper(x):", "def add_one(x):"),), block_index=1
        )
        result = self.handle(action, ctx)
        self.assertEqual(result.status, "applied")
        self.assertEqual(result.summary, "1 hunk")
        self.assertIs(result.action, action)
        self.assertEqual(self.read("a.py"), b"def add_one(x):\n    return x\n")
        self.assertEqual(len(result.changes), 1)
        self.assertEqual(result.changes[0].path, "a.py")
        self.assertIsNotNone(result.changes[0].after_sha)
        written = _events(ctx.session, "file_written")
        self.assertEqual(len(written), 1)
        self.assertEqual(written[0]["turn"], "t2")
        self.assertEqual(written[0]["path"], "a.py")
        self.assertEqual(result.detail_ref, written[0]["diff_ref"])
        self.assertIsNotNone(result.detail_ref)
        self.assertEqual(self.prompts, [])

    def test_edit_keeps_crlf(self) -> None:
        self.write("a.txt", b"one\r\ntwo\r\n")
        result = self.handle(EditFile(path="a.txt", hunks=(Hunk("two", "2"),)), self.ctx())
        self.assertEqual(result.status, "applied")
        self.assertEqual(self.read("a.txt"), b"one\r\n2\r\n")

    def test_edit_no_match_refused_unchanged(self) -> None:
        self.write("a.txt", "one\ntwo\n")
        result = self.handle(EditFile(path="a.txt", hunks=(Hunk("three", "3"),)), self.ctx())
        self.assertEqual(result.status, "refused")
        self.assertIn("hunk 1", result.detail)
        self.assertEqual(self.read("a.txt"), b"one\ntwo\n")

    def test_edit_already_applied(self) -> None:
        self.write("a.txt", "one\n2\nthree\n")
        result = self.handle(
            EditFile(path="a.txt", hunks=(Hunk("two\nthree", "2\nthree"),)), self.ctx()
        )
        self.assertEqual(result.status, "already_applied")
        self.assertEqual(result_text(result), "already applied")

    def test_edit_missing_file_refused_with_close_paths(self) -> None:
        self.write("src/util.py", "x = 1\n")
        result = self.handle(EditFile(path="src/utl.py", hunks=(Hunk("x", "y"),)), self.ctx())
        self.assertEqual(result.status, "refused")
        self.assertEqual(result.summary, "missing")
        self.assertIn("src/util.py", result.detail)

    def test_close_paths_follow_configured_excludes(self) -> None:
        # The default walk of the Applier does not know `[context] exclude`;
        # the handler passes the file list of the configured ignore rules.
        self.write("generated/utl.py", "x = 1\n")
        self.write("src/util.py", "x = 1\n")
        config = self.config(exclude=("generated/",))
        result = self.handle(
            EditFile(path="utl.py", hunks=(Hunk("x", "y"),)), self.ctx(config=config)
        )
        self.assertEqual(result.status, "refused")
        self.assertNotIn("generated/utl.py", result.detail)

    def test_close_paths_never_list_secret_files(self) -> None:
        self.write(".env", "TOKEN=1\n")
        result = self.handle(EditFile(path=".envv", hunks=(Hunk("x", "y"),)), self.ctx())
        self.assertEqual(result.status, "refused")
        self.assertNotIn(".env,", result.detail + ",")

    def test_edit_outside_root_refused(self) -> None:
        result = self.handle(EditFile(path="../x.py", hunks=(Hunk("a", "b"),)), self.ctx())
        self.assertEqual(result.status, "refused")
        self.assertEqual(result.changes, ())

    def test_edit_secret_file_refused(self) -> None:
        self.write(".env", "A=1\n")
        result = self.handle(EditFile(path=".env", hunks=(Hunk("A=1", "A=2"),)), self.ctx())
        self.assertEqual(result.status, "refused")
        self.assertEqual(self.read(".env"), b"A=1\n")

    def test_wrong_action_type_raises(self) -> None:
        spec = spec_of(self.registry, "EDIT")
        assert spec is not None
        with self.assertRaises(TypeError):
            spec.handle(ReadFile(path="a.txt"), self.ctx())


class CreateHandlerTests(WriterTestCase):
    def test_create_applied(self) -> None:
        ctx = self.ctx()
        result = self.handle(CreateFile(path="src/new.py", content="a = 1\nb = 2\n"), ctx)
        self.assertEqual(result.status, "applied")
        self.assertEqual(result.summary, "new file, 2 lines")
        self.assertEqual(self.read("src/new.py"), b"a = 1\nb = 2\n")
        self.assertEqual(result.changes[0].before_sha, None)
        self.assertEqual(len(_events(ctx.session, "file_written")), 1)

    def test_create_existing_refused(self) -> None:
        self.write("a.txt", "x\n")
        result = self.handle(CreateFile(path="a.txt", content="y\n"), self.ctx())
        self.assertEqual(result.status, "refused")
        self.assertEqual(result.summary, "exists")
        self.assertEqual(self.read("a.txt"), b"x\n")

    def test_create_newline_crlf_from_config(self) -> None:
        config = self.config(newline="crlf")
        self.handle(CreateFile(path="n.txt", content="a\nb\n"), self.ctx(config=config))
        self.assertEqual(self.read("n.txt"), b"a\r\nb\r\n")

    def test_create_newline_lf_from_config(self) -> None:
        self.write("w.txt", b"x\r\ny\r\n")
        config = self.config(newline="lf")
        self.handle(CreateFile(path="n.txt", content="a\nb\n"), self.ctx(config=config))
        self.assertEqual(self.read("n.txt"), b"a\nb\n")

    def test_create_newline_auto_follows_repository(self) -> None:
        self.write("one.txt", b"a\r\nb\r\n")
        self.write("two.txt", b"c\r\nd\r\n")
        self.write("three.txt", b"e\nf\n")
        config = self.config(newline="auto")
        self.handle(CreateFile(path="n.txt", content="a\nb\n"), self.ctx(config=config))
        self.assertEqual(self.read("n.txt"), b"a\r\nb\r\n")

    def test_create_newline_auto_defaults_to_lf(self) -> None:
        config = self.config(newline="auto")
        self.handle(CreateFile(path="n.txt", content="a\n"), self.ctx(config=config))
        self.assertEqual(self.read("n.txt"), b"a\n")


class RepositoryNewlineTests(WriterTestCase):
    def rules(self) -> IgnoreRules:
        return IgnoreRules.load(
            self.root,
            extra_excludes=(),
            ignore_file=".ulakignore",
            secret_patterns=SECRET_FILE_PATTERNS,
        )

    def store(self) -> TextFileStore:
        return TextFileStore(
            self.root, PathPolicy(self.root, PROTECTED, SECRET_FILE_PATTERNS), "", 100000
        )

    def test_majority_wins_and_ties_are_lf(self) -> None:
        self.write("a.txt", b"1\r\n")
        self.write("b.txt", b"1\n")
        self.assertEqual(repository_newline(self.root, self.rules(), self.store()), "\n")
        self.write("c.txt", b"1\r\n")
        self.assertEqual(repository_newline(self.root, self.rules(), self.store()), "\r\n")

    def test_files_without_terminators_binary_and_ignored_do_not_count(self) -> None:
        self.write("a.txt", b"1\n")
        self.write("one_line.txt", b"no newline")
        self.write("bin.dat", b"\x00\x01\r\n\r\n\r\n")
        self.write(".gitignore", b"build/\n")
        self.write("build/x.txt", b"1\r\n")
        self.write("build/y.txt", b"1\r\n")
        self.assertEqual(repository_newline(self.root, self.rules(), self.store()), "\n")

    def test_secret_files_are_not_read(self) -> None:
        self.write("a.txt", b"1\n")
        self.write(".env", b"A=1\r\n")
        self.write("id_rsa", b"k\r\n")
        self.assertEqual(repository_newline(self.root, self.rules(), self.store()), "\n")

    def test_files_over_the_size_limit_are_never_read(self) -> None:
        self.write("a.txt", b"1\n")
        self.write("big.txt", b"1\r\n" * 30)  # 90 bytes, over 4 * 10 + 4
        store = TextFileStore(
            self.root, PathPolicy(self.root, PROTECTED, SECRET_FILE_PATTERNS), "", 10
        )
        reads: list[str] = []
        original = store.read

        def recording_read(rel: str) -> Any:
            reads.append(rel)
            return original(rel)

        store.read = recording_read  # type: ignore[method-assign]
        self.assertEqual(repository_newline(self.root, self.rules(), store), "\n")
        self.assertEqual(reads, ["a.txt"])

    def test_sample_is_capped(self) -> None:
        for n in range(5):
            self.write(f"a{n}.txt", b"1\n")
        for n in range(8):
            self.write(f"b{n}.txt", b"1\r\n")
        rules, store = self.rules(), self.store()
        self.assertEqual(repository_newline(self.root, rules, store, limit=5), "\n")
        self.assertEqual(repository_newline(self.root, rules, store), "\r\n")


class RewriteHandlerTests(WriterTestCase):
    def test_rewrite_applied_keeps_bom_and_crlf(self) -> None:
        self.write("a.txt", b"\xef\xbb\xbfold\r\n")
        result = self.handle(RewriteFile(path="a.txt", content="new\nlines\n"), self.ctx())
        self.assertEqual(result.status, "applied")
        self.assertEqual(result.summary, "rewritten, 2 lines")
        self.assertEqual(self.read("a.txt"), b"\xef\xbb\xbfnew\r\nlines\r\n")

    def test_rewrite_missing_refused(self) -> None:
        result = self.handle(RewriteFile(path="nope.txt", content="x\n"), self.ctx())
        self.assertEqual(result.status, "refused")
        self.assertEqual(result.summary, "missing")

    def test_rewrite_over_limit_needs_confirmation(self) -> None:
        self.write("a.txt", "1\n2\n3\n")
        config = self.config(confirm_rewrite_over=2)
        for answer in (None, False):
            with self.subTest(answer=answer):
                self.prompts.clear()
                result = self.handle(
                    RewriteFile(path="a.txt", content="x\n"),
                    self.ctx(answer=answer, config=config),
                )
                self.assertEqual(result.status, "needs_confirmation")
                self.assertEqual(len(self.prompts), 1)
                self.assertIn("a.txt", self.prompts[0])
                self.assertEqual(self.read("a.txt"), b"1\n2\n3\n")

    def test_rewrite_over_limit_confirmed(self) -> None:
        self.write("a.txt", "1\n2\n3\n")
        config = self.config(confirm_rewrite_over=2)
        result = self.handle(
            RewriteFile(path="a.txt", content="x\n"), self.ctx(answer=True, config=config)
        )
        self.assertEqual(result.status, "applied")
        self.assertEqual(self.read("a.txt"), b"x\n")


class DeleteHandlerTests(WriterTestCase):
    def test_delete_needs_confirmation_without_answer(self) -> None:
        self.write("a.txt", "x\n")
        for answer in (None, False):
            with self.subTest(answer=answer):
                self.prompts.clear()
                result = self.handle(DeleteFile(path="a.txt"), self.ctx(answer=answer))
                self.assertEqual(result.status, "needs_confirmation")
                self.assertEqual(result_text(result), "needs confirmation")
                self.assertEqual(len(self.prompts), 1)
                self.assertTrue((self.root / "a.txt").exists())

    def test_delete_confirmed(self) -> None:
        self.write("a.txt", "x\n")
        ctx = self.ctx(answer=True)
        result = self.handle(DeleteFile(path="a.txt"), ctx)
        self.assertEqual(result_text(result), "applied, deleted")
        self.assertFalse((self.root / "a.txt").exists())
        self.assertEqual(result.changes[0].after_sha, None)
        self.assertEqual(len(_events(ctx.session, "file_deleted")), 1)

    def test_delete_without_confirm_delete_asks_nothing(self) -> None:
        self.write("a.txt", "x\n")
        config = self.config(confirm_delete=False)
        result = self.handle(DeleteFile(path="a.txt"), self.ctx(config=config))
        self.assertEqual(result.status, "applied")
        self.assertEqual(self.prompts, [])

    def test_delete_missing_refused(self) -> None:
        result = self.handle(DeleteFile(path="gone.txt"), self.ctx(answer=True))
        self.assertEqual(result.status, "refused")
        self.assertEqual(result.summary, "missing")


class BodyVerbTests(WriterTestCase):
    def test_done_result(self) -> None:
        ctx = self.ctx()
        cases: list[tuple[Action, str]] = [
            (Finish(summary="Renamed helper.\nTests pass."), "Renamed helper.\nTests pass."),
        ]
        for action, body in cases:
            with self.subTest(verb=_verb(action)):
                result = self.handle(action, ctx)
                self.assertEqual(result.status, "ok")
                self.assertIs(result.action, action)
                self.assertEqual(result.detail, body)
                self.assertEqual(result.summary, "")
                self.assertEqual(result_text(result), "ok")
                self.assertEqual(result.changes, ())
        self.assertEqual(self.prompts, [])
        self.assertEqual(list(self.root.iterdir()), [])

    def test_wrong_action_type_raises(self) -> None:
        for verb in ("DONE", "READ", "FIND", "TREE", "RUN"):
            spec = spec_of(self.registry, verb)
            assert spec is not None
            with self.subTest(verb=verb), self.assertRaises(TypeError):
                spec.handle(DeleteFile(path="a.txt"), self.ctx())


class WriterRedactionTests(WriterTestCase):
    def test_refusal_detail_redacted(self) -> None:
        self.write("a.txt", f"key = {AWS_KEY}\nother\n")
        result = self.handle(
            EditFile(path="a.txt", hunks=(Hunk(f"key = {AWS_KEY}\nothr", "x"),)), self.ctx()
        )
        self.assertEqual(result.status, "refused")
        self.assertNotIn(AWS_KEY, result.summary + result.detail)


if __name__ == "__main__":
    unittest.main()

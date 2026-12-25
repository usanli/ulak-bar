"""Tests for the regular-expression outlines."""

from __future__ import annotations

import unittest
from pathlib import Path

from ulak.core.context.outlines import MAX_ENTRIES, language_of, outline

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "outlines"


def fixture_lines(name: str) -> list[str]:
    text = (FIXTURES / name).read_text(encoding="utf-8")
    return text.splitlines()


def outline_of(name: str) -> tuple[str, ...]:
    return outline(name, fixture_lines(name))


class OutlineLanguageTests(unittest.TestCase):
    def test_outline_python(self) -> None:
        self.assertEqual(
            outline_of("sample.py"),
            ("def main", "def fetch", "class App", "def run", "def stop"),
        )

    def test_outline_javascript(self) -> None:
        self.assertEqual(
            outline_of("sample.js"),
            (
                "function load",
                "class Store",
                "function stream",
                "const parse",
                "const twice",
                "let inc",
            ),
        )

    def test_outline_typescript(self) -> None:
        self.assertEqual(
            outline_of("sample.ts"),
            (
                "interface Options",
                "type Id",
                "enum Color",
                "class Base",
                "function build",
                "const make",
            ),
        )

    def test_outline_go(self) -> None:
        self.assertEqual(
            outline_of("sample.go"),
            ("type Server", "func main", "func Start", "func Name", "func Map"),
        )

    def test_outline_java(self) -> None:
        self.assertEqual(
            outline_of("Sample.java"),
            (
                "class Sample",
                "method main",
                "method counts",
                "interface Shape",
                "enum Mode",
                "record Point",
            ),
        )

    def test_outline_kotlin(self) -> None:
        self.assertEqual(
            outline_of("sample.kt"),
            (
                "class User",
                "class Result",
                "object Registry",
                "interface Repo",
                "fun load",
                "fun fetch",
            ),
        )

    def test_outline_csharp(self) -> None:
        self.assertEqual(
            outline_of("Sample.cs"),
            (
                "namespace Demo",
                "class Service",
                "method RunAsync",
                "method Helper",
                "interface IThing",
                "struct Vec",
            ),
        )

    def test_outline_scala(self) -> None:
        self.assertEqual(
            outline_of("sample.scala"),
            (
                "trait Greeter",
                "class Person",
                "object Main",
                "def main",
                "def helper",
                "class Shape",
            ),
        )

    def test_outline_rust(self) -> None:
        self.assertEqual(
            outline_of("sample.rs"),
            (
                "struct Config",
                "fn load",
                "fn fetch",
                "enum Mode",
                "trait Run",
                "fn run",
                "impl Run for Config",
                "fn run",
                "impl Wrapper<T>",
                "fn new",
                "mod util",
                "type Id",
            ),
        )

    def test_outline_ruby(self) -> None:
        self.assertEqual(
            outline_of("sample.rb"),
            (
                "module Billing",
                "class Invoice",
                "def total",
                "def self.build",
                "def valid?",
                "class Billing::Receipt",
            ),
        )

    def test_outline_php(self) -> None:
        self.assertEqual(
            outline_of("sample.php"),
            (
                "class Model",
                "class User",
                "function name",
                "function make",
                "interface Jsonable",
                "trait Loggable",
                "function helper",
            ),
        )

    def test_outline_c(self) -> None:
        self.assertEqual(
            outline_of("sample.c"),
            (
                "struct point",
                "function add",
                "function dup",
                "function main",
                "enum color",
            ),
        )

    def test_outline_cpp(self) -> None:
        self.assertEqual(
            outline_of("sample.cpp"),
            (
                "namespace util",
                "class Widget",
                "struct Pair",
                "function Widget::draw",
                "function Widget::Widget",
                "function Name::get",
            ),
        )

    def test_outline_swift(self) -> None:
        self.assertEqual(
            outline_of("sample.swift"),
            (
                "struct Point",
                "class Engine",
                "func start",
                "func make",
                "enum Mode",
                "protocol Runner",
                "extension Engine",
                "func main",
            ),
        )

    def test_outline_lua(self) -> None:
        self.assertEqual(
            outline_of("sample.lua"),
            ("function M.load", "function helper", "function M:method", "function run"),
        )

    def test_outline_shell(self) -> None:
        self.assertEqual(
            outline_of("sample.sh"),
            ("function build", "function deploy", "function clean", "function lint"),
        )

    def test_outline_powershell(self) -> None:
        self.assertEqual(
            outline_of("sample.ps1"),
            ("function Get-Thing", "function Invoke-Run"),
        )

    def test_outline_sql(self) -> None:
        self.assertEqual(
            outline_of("sample.sql"),
            (
                "table users",
                "view active_users",
                "index idx_users",
                "table public.audit",
                "function add_one",
                "procedure cleanup",
            ),
        )

    def test_outline_markdown(self) -> None:
        self.assertEqual(
            outline_of("sample.md"),
            ("# Title", "## Install", "### Usage", "## Trailing hashes"),
        )

    def test_outline_yaml(self) -> None:
        self.assertEqual(
            outline_of("sample.yaml"),
            ("name", "version", "items", "services", "key-with.dash", "url"),
        )

    def test_outline_toml(self) -> None:
        self.assertEqual(
            outline_of("sample.toml"),
            ("title", "version", "[project]", "[tool.ruff.lint]", "[[bin]]"),
        )


class OutlineBehaviourTests(unittest.TestCase):
    def test_unknown_extension_no_outline(self) -> None:
        lines = ["def f():", "    pass", "class A:", "    pass"]
        self.assertEqual(outline("notes.txt", lines), ())
        self.assertEqual(outline("data.json", lines), ())
        self.assertIsNone(language_of("notes.txt", "def f():"))
        self.assertIsNone(language_of("Makefile.unknown", ""))

    def test_shebang_sniffed(self) -> None:
        self.assertEqual(outline_of("pyscript"), ("def run", "class Job"))
        self.assertEqual(outline_of("shscript"), ("function go",))
        self.assertEqual(language_of("pyscript", "#!/usr/bin/env python3"), "python")
        self.assertEqual(language_of("run", "#!/usr/bin/python"), "python")
        self.assertEqual(language_of("run", "#!/usr/bin/env -S python3.11 -u"), "python")
        self.assertEqual(language_of("run", "#!/usr/bin/env node"), "javascript")
        self.assertEqual(language_of("run", "#!/usr/bin/env ruby"), "ruby")
        self.assertEqual(language_of("run", "#!/bin/bash"), "shell")
        self.assertEqual(language_of("run", "#! /bin/sh -e"), "shell")
        self.assertEqual(language_of("run", "#!/usr/bin/env FOO=1 bash"), "shell")
        self.assertEqual(language_of("run", "#!/usr/bin/env pwsh"), "powershell")

    def test_shebang_tolerates_bom_and_crlf(self) -> None:
        self.assertEqual(language_of("run", "\ufeff#!/bin/bash\r\n"), "shell")
        self.assertEqual(language_of("run", "#!/usr/bin/env python3\r"), "python")

    def test_shebang_without_known_interpreter(self) -> None:
        self.assertIsNone(language_of("run", "#!/usr/bin/env perl"))
        self.assertIsNone(language_of("run", "#!"))
        self.assertIsNone(language_of("run", "#!/usr/bin/env"))
        self.assertIsNone(language_of("run", "print('x')"))
        self.assertIsNone(language_of("run", ""))

    def test_no_shebang_no_outline(self) -> None:
        self.assertEqual(outline_of("plainscript"), ())

    def test_shebang_only_without_extension(self) -> None:
        self.assertIsNone(language_of("notes.txt", "#!/bin/bash"))
        self.assertEqual(language_of("a.py", "#!/bin/bash"), "python")

    def test_shebang_uses_basename_only(self) -> None:
        self.assertEqual(language_of("pkg.d/tool", "#!/bin/bash"), "shell")
        self.assertEqual(language_of("pkg\\bin.d\\tool", "#!/bin/bash"), "shell")
        self.assertEqual(language_of(".bashrc", "#!/bin/bash"), "shell")

    def test_extension_is_case_insensitive_and_path_separators(self) -> None:
        self.assertEqual(language_of("SRC/APP.PY", ""), "python")
        self.assertEqual(language_of("src\\app\\main.py", ""), "python")
        self.assertEqual(language_of("a.test.ts", ""), "typescript")
        self.assertEqual(language_of("a.d.ts", ""), "typescript")

    def test_language_names(self) -> None:
        expected = {
            "a.py": "python",
            "a.js": "javascript",
            "a.jsx": "javascript",
            "a.mjs": "javascript",
            "a.cjs": "javascript",
            "a.ts": "typescript",
            "a.tsx": "typescript",
            "a.go": "go",
            "a.java": "java",
            "a.kt": "kotlin",
            "a.cs": "csharp",
            "a.scala": "scala",
            "a.rs": "rust",
            "a.rb": "ruby",
            "a.php": "php",
            "a.c": "c",
            "a.h": "c",
            "a.cpp": "cpp",
            "a.hpp": "cpp",
            "a.cc": "cpp",
            "a.swift": "swift",
            "a.lua": "lua",
            "a.sh": "shell",
            "a.bash": "shell",
            "a.ps1": "powershell",
            "a.sql": "sql",
            "a.md": "markdown",
            "a.yaml": "yaml",
            "a.yml": "yaml",
            "a.toml": "toml",
        }
        for rel, language in expected.items():
            with self.subTest(rel=rel):
                self.assertEqual(language_of(rel, ""), language)

    def test_known_language_without_definitions_is_empty(self) -> None:
        self.assertEqual(outline("a.py", ["x = 1", "", "# comment"]), ())
        self.assertEqual(outline("a.py", []), ())
        self.assertIsNotNone(language_of("a.py", ""))

    def test_line_endings_do_not_matter(self) -> None:
        lines = ["def a():\r\n", "class B:\r\n", "# Title\r\n"]
        self.assertEqual(outline("x.py", lines), ("def a", "class B"))
        self.assertEqual(outline("x.md", ["## Head \r\n"]), ("## Head",))
        self.assertEqual(outline("x.yaml", ["key: v\r\n"]), ("key",))
        self.assertEqual(outline("x.toml", ["[tool]\r\n"]), ("[tool]",))

    def test_overlong_lines_are_skipped(self) -> None:
        long_line = "def " + "a" * 5000 + "():"
        self.assertEqual(outline("x.py", [long_line, "def ok():"]), ("def ok",))

    def test_long_names_are_shortened(self) -> None:
        entries = outline("x.md", ["# " + "word " * 60])
        self.assertEqual(len(entries), 1)
        self.assertLessEqual(len(entries[0]), 80)
        self.assertTrue(entries[0].endswith("..."))

    def test_entry_count_is_capped(self) -> None:
        lines = [f"def f{i}():" for i in range(MAX_ENTRIES + 50)]
        entries = outline("x.py", lines)
        self.assertEqual(len(entries), MAX_ENTRIES)
        self.assertEqual(entries[0], "def f0")

    def test_markdown_fences_are_skipped(self) -> None:
        lines = ["# A", "~~~", "# B", "~~~", "## C", "```python", "# D", "```", "# E"]
        self.assertEqual(outline("x.md", lines), ("# A", "## C", "# E"))

    def test_toml_keys_stop_at_first_table(self) -> None:
        lines = ["a = 1", "[t]", "b = 2", "[u.v]", "c = 3"]
        self.assertEqual(outline("x.toml", lines), ("a", "[t]", "[u.v]"))

    def test_yaml_requires_space_after_colon(self) -> None:
        self.assertEqual(outline("x.yml", ["a:b", "c:", "d: e"]), ("c", "d"))

    def test_c_keywords_are_not_functions(self) -> None:
        lines = ["else if (x) {", "static int f(void)", "return foo(x);"]
        self.assertEqual(outline("x.c", lines), ("function f",))

    def test_c_indented_and_declarations_are_skipped(self) -> None:
        lines = ["int declared(int a);", "    int inner(int a) {", "int top(int a) {"]
        self.assertEqual(outline("x.c", lines), ("function top",))

    def test_java_fields_and_calls_are_not_methods(self) -> None:
        lines = [
            "    private final Foo foo = new Foo(1);",
            "    private int n = compute(2);",
            "    public Foo() {",
            "    public int size() {",
        ]
        self.assertEqual(outline("A.java", lines), ("method size",))

    def test_pathological_whitespace_is_fast(self) -> None:
        lines = ["public " * 50 + " " * 600 + "x", " " * 990 + "class"]
        for rel in ("A.java", "a.kt", "a.cs", "a.swift", "a.rs", "a.c", "a.php"):
            with self.subTest(rel=rel):
                self.assertEqual(outline(rel, lines), ())


if __name__ == "__main__":
    unittest.main()

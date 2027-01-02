"""Tests for the repository map."""

from __future__ import annotations

import json
import os
import sys
import time
import unittest
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from unittest import mock

from tests.support.links import symlink_or_skip
from tests.support.tempdir import TemporaryDirectory
from ulak.core import textfile as textfile_module
from ulak.core.context import repo_map as repo_map_module
from ulak.core.context.ignore import IgnoreRules
from ulak.core.context.repo_map import (
    RepoMap,
)
from ulak.core.home import state_dir
from ulak.core.policy import PathPolicy
from ulak.core.redact.rules import SECRET_FILE_PATTERNS
from ulak.core.textfile import TextFileError, TextFileStore
from ulak.core.types import PolicyRefusal
from ulak.platform import fileops
from ulak.platform.fileops import FileOpError

PROTECTED = (".git", ".ulak", "ulak.toml", ".ulakignore")
PYTHON_MAIN = "def main():\n    pass\n\n\nclass App:\n    pass\n"


@dataclass(frozen=True)
class Listing:
    """What `RepoMap.entries` found, one line per file."""

    text: str
    file_count: int
    truncated: bool


def listing(repo_map: RepoMap) -> Listing:
    entries, truncated = repo_map.entries()
    lines = [
        f"{repo_map_module.clean(e.path)} {e.status} {e.lines} lines "
        + ", ".join(repo_map_module.clean(name) for name in e.outline)
        for e in entries
    ]
    return Listing("\n".join(lines), len(entries), truncated)


class RepoMapTestCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cache_path = state_dir(self.root) / "cache" / "outlines.json"

    def write(self, files: Mapping[str, str | bytes], *, age: float = 100.0) -> None:
        """Create files; their mtime is set `age` seconds in the past."""
        when = time.time() - age
        for rel, content in files.items():
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            data = content.encode("utf-8") if isinstance(content, str) else content
            path.write_bytes(data)
            os.utime(path, (when, when))

    def make(
        self,
        *,
        max_files: int = 20000,
        max_chars: int = 60000,
        extra_excludes: Sequence[str] = (),
        fallback: str = "",
    ) -> RepoMap:
        rules = IgnoreRules.load(
            self.root,
            extra_excludes=extra_excludes,
            ignore_file=".ulakignore",
            secret_patterns=SECRET_FILE_PATTERNS,
        )
        policy = PathPolicy(self.root, PROTECTED, SECRET_FILE_PATTERNS)
        self.files = TextFileStore(self.root, policy, fallback, max_chars)
        return RepoMap(self.root, rules, self.files, self.cache_path, max_files)

    def line_of(self, text: str, name: str) -> str:
        for line in text.splitlines():
            if line.strip().startswith(name):
                return line
        self.fail(f"no line for {name!r} in:\n{text}")


class BuildTests(RepoMapTestCase):

    def test_crlf_file_counts_lines(self) -> None:
        self.write({"a.py": b"def f():\r\n    pass\r\ndef g():\r\n    pass\r\n"})
        line = self.line_of(listing(self.make()).text, "a.py")
        self.assertIn("4 lines", line)

    def test_map_respects_ignores(self) -> None:
        self.write(
            {
                ".gitignore": "logs/\n*.tmp\n",
                ".ulakignore": "secret_dir/\n",
                "logs/app.log": "x\n",
                "keep.py": "def keep():\n    pass\n",
                "scratch.tmp": "x\n",
                "secret_dir/a.py": "x = 1\n",
                "node_modules/lib/index.js": "function f() {}\n",
                "config/excluded.py": "x = 1\n",
                ".env": "TOKEN=" + "x" * 8 + "\n",
                "ulak.toml": "[core]\n",
                ".git/HEAD": "ref: refs/heads/main\n",
            }
        )
        result = listing(self.make(extra_excludes=["config/"]))
        text = result.text
        self.assertIn("keep.py", text)
        self.assertIn(".gitignore", text)
        for hidden in (
            "logs",
            "scratch.tmp",
            "secret_dir",
            "node_modules",
            "excluded.py",
            ".env",
            "ulak.toml",
            ".ulakignore",
            ".git/",
            "HEAD",
        ):
            self.assertNotIn(hidden, text)
        self.assertEqual(result.file_count, 2)

    def test_map_hides_protected_paths_from_config(self) -> None:
        self.write({"private/notes.md": "# Notes\n", "public.md": "# Public\n"})
        rules = IgnoreRules.load(
            self.root, extra_excludes=(), ignore_file="", secret_patterns=SECRET_FILE_PATTERNS
        )
        policy = PathPolicy(self.root, (*PROTECTED, "private"), SECRET_FILE_PATTERNS)
        files = TextFileStore(self.root, policy, "", 60000)
        result = listing(RepoMap(self.root, rules, files, self.cache_path, 100))
        self.assertNotIn("private", result.text)
        self.assertIn("public.md", result.text)
        self.assertEqual(result.file_count, 1)

    def test_map_marks_binary_generated_large(self) -> None:
        self.write(
            {
                "data.dat": b"\x00\x01\x02binary",
                "utf16.txt": b"\xff\xfeh\x00i\x00",
                "big.py": "x = 1\n" * 2000,
                "bundle.js": "var a=1;" * 800 + "\n",
                "wide.js": ("y" * 600 + "\n") * 3,
                "ok.py": "def fine():\n    pass\n",
            }
        )
        text = listing(self.make(max_chars=10000)).text
        self.assertIn("binary", self.line_of(text, "data.dat"))
        self.assertIn("unsupported", self.line_of(text, "utf16.txt"))
        big = self.line_of(text, "big.py")
        self.assertIn("too_large", big)
        self.assertIn("2000 lines", big)
        self.assertIn("generated", self.line_of(text, "bundle.js"))
        self.assertIn("generated", self.line_of(text, "wide.js"))
        ok = self.line_of(text, "ok.py")
        self.assertIn("fine", ok)
        for word in ("binary", "unsupported", "too_large", "generated"):
            self.assertNotIn(word, ok)

    def test_huge_file_is_not_read_whole(self) -> None:
        self.write({"huge.txt": "abc\n" * 2000})
        repo_map = self.make(max_chars=100)
        with mock.patch.object(self.files, "read", side_effect=AssertionError("read")):
            text = listing(repo_map).text
        self.assertIn("too_large", self.line_of(text, "huge.txt"))

    def test_huge_fallback_file_is_not_read_whole(self) -> None:
        # A large legacy file that is not UTF-8, with a fallback encoding set.
        self.write({"log.txt": ("satir şğü\r\n").encode("cp1254") * 2000})
        repo_map = self.make(max_chars=100, fallback="cp1254")
        real_open = textfile_module._open_binary

        def chunked_open(path: Path) -> object:
            handle = real_open(path)
            real_read = handle.read

            def read(size: int = -1) -> bytes:
                if size is None or size < 0:
                    raise AssertionError("whole-file read")
                return real_read(size)

            handle.read = read  # type: ignore[method-assign]
            return handle

        with (
            mock.patch.object(self.files, "read", side_effect=AssertionError("read")),
            mock.patch.object(textfile_module, "_open_binary", chunked_open),
        ):
            text = listing(repo_map).text
        self.assertIn("too_large", self.line_of(text, "log.txt"))

    def test_unreadable_file_is_listed_and_not_cached(self) -> None:
        self.write({"locked.py": PYTHON_MAIN, "ok.py": "def fine():\n    pass\n"})
        repo_map = self.make()
        real_read = self.files.read

        def read(rel: str) -> object:
            if rel == "locked.py":
                raise TextFileError("in use", reason="file_in_use")
            return real_read(rel)

        with mock.patch.object(self.files, "read", side_effect=read):
            result = listing(repo_map)
        self.assertEqual(result.file_count, 2)
        locked = self.line_of(result.text, "locked.py")
        self.assertIn("unreadable", locked)
        self.assertNotIn("main", locked)
        self.assertIn("fine", self.line_of(result.text, "ok.py"))
        files = json.loads(self.cache_path.read_text(encoding="utf-8"))["files"]
        self.assertEqual(sorted(files), ["ok.py"])
        # Once the file can be read again, it is described and cached.
        self.assertIn("main", self.line_of(listing(self.make()).text, "locked.py"))

    def test_file_removed_after_walk_is_unreadable(self) -> None:
        self.write({"gone.py": PYTHON_MAIN, "ok.py": "x = 1\n"})
        repo_map = self.make()
        real_walk = repo_map.rules.walk

        def walk(root: Path, max_files: int, **kwargs: object) -> tuple[list[str], bool]:
            walked = real_walk(root, max_files)
            (self.root / "gone.py").unlink()
            return walked

        with mock.patch.object(repo_map.rules, "walk", side_effect=walk):
            result = listing(repo_map)
        self.assertIn("unreadable", self.line_of(result.text, "gone.py"))
        self.assertIn("1 line", self.line_of(result.text, "ok.py"))

    def test_read_error_after_stat_is_unreadable(self) -> None:
        self.write({"a.py": PYTHON_MAIN})
        repo_map = self.make()
        with mock.patch.object(self.files, "read", side_effect=PermissionError("denied")):
            text = listing(repo_map).text
        self.assertIn("unreadable", self.line_of(text, "a.py"))
        self.assertFalse(self.cache_path.exists())

    def test_name_that_is_not_unicode_does_not_break_the_map(self) -> None:
        # os.scandir gives a non-UTF-8 name on Linux as a lone surrogate.
        self.write({"cafe.py": PYTHON_MAIN, "ok.py": "x = 1\n"})
        odd = "caf\udce9.py"
        repo_map = self.make()
        real_read = self.files.read
        real_allowed = repo_map._allowed

        def read(rel: str) -> object:
            return real_read("cafe.py" if rel == odd else rel)

        def allowed(rel: str) -> Path | None:
            return real_allowed("cafe.py" if rel == odd else rel)

        with (
            mock.patch.object(repo_map.rules, "walk", return_value=([odd, "ok.py"], False)),
            mock.patch.object(self.files, "read", side_effect=read),
            mock.patch.object(repo_map, "_allowed", side_effect=allowed),
        ):
            result = listing(repo_map)
        result.text.encode("utf-8")
        self.assertIn("caf\\udce9.py", result.text)
        self.assertIn("main", self.line_of(result.text, "caf\\udce9.py"))
        cached = json.loads(self.cache_path.read_bytes().decode("ascii"))["files"]
        self.assertIn(odd, cached)
        self.assertIn("ok.py", cached)

    @unittest.skipUnless(sys.platform == "linux", "Linux keeps names that are not UTF-8")
    def test_non_utf8_file_name_on_linux(self) -> None:
        self.write({"ok.py": "x = 1\n"})
        name = os.fsdecode(b"caf\xe9.py")
        try:
            (self.root / name).write_bytes(PYTHON_MAIN.encode("utf-8"))
        except OSError as exc:
            self.skipTest(f"the file system refuses the name: {exc}")
        old = time.time() - 100
        os.utime(self.root / name, (old, old))
        result = listing(self.make())
        result.text.encode("utf-8")
        self.assertIn("caf\\udce9.py", result.text)
        self.assertTrue(self.cache_path.is_file())
        self.assertEqual(listing(self.make()).text, result.text)

    def test_truncated_flag_when_over_max_files(self) -> None:
        self.write({f"f{i}.txt": "x\n" for i in range(5)})
        result = listing(self.make(max_files=3))
        self.assertTrue(result.truncated)
        self.assertEqual(result.file_count, 3)
        self.assertIn("f0.txt", result.text)
        self.assertNotIn("f4.txt", result.text)
        self.assertFalse(listing(self.make(max_files=5)).truncated)

    def test_map_leaves_out_names_the_policy_rewrites(self) -> None:
        # The policy strips surrounding backticks from model input, so READ
        # of the first name would open the second file.
        self.write({"`b.py`": "def wrong():\n    pass\n", "b.py": "def right():\n    pass\n"})
        result = listing(self.make())
        self.assertEqual(result.file_count, 1, result.text)
        self.assertNotIn("`", result.text)
        self.assertIn("right", result.text)
        self.assertNotIn("wrong", result.text)

    def test_control_characters_in_outline_are_escaped(self) -> None:
        self.write({"doc.md": "# Head\x0bing\n"})
        text = listing(self.make()).text
        self.assertNotIn("\x0b", text)
        self.assertEqual(len(text.splitlines()), 1, text)


class CacheTests(RepoMapTestCase):
    def test_map_cache_hit_on_unchanged_file(self) -> None:
        self.write({"src/main.py": PYTHON_MAIN, "data.dat": b"\x00\x01"})
        first = listing(self.make())
        self.assertTrue(self.cache_path.is_file())
        repo_map = self.make()
        with (
            mock.patch.object(self.files, "read", side_effect=AssertionError("read")),
            mock.patch.object(self.files, "classify", side_effect=AssertionError("classify")),
        ):
            second = listing(repo_map)
        self.assertEqual(first.text, second.text)

    def test_cache_miss_on_changed_file(self) -> None:
        self.write({"main.py": PYTHON_MAIN})
        listing(self.make())
        self.write({"main.py": PYTHON_MAIN + "\ndef extra():\n    pass\n"}, age=50.0)
        repo_map = self.make()
        with mock.patch.object(self.files, "read", wraps=self.files.read) as read:
            text = listing(repo_map).text
        read.assert_called_once()
        self.assertIn("extra", text)

    def test_recent_file_is_not_cached(self) -> None:
        self.write({"old.py": PYTHON_MAIN})
        self.write({"new.py": PYTHON_MAIN}, age=0.0)
        listing(self.make())
        data = json.loads(self.cache_path.read_text(encoding="utf-8"))
        self.assertIn("old.py", json.dumps(data))
        self.assertNotIn("new.py", json.dumps(data))

    def test_cache_written_through_fileops(self) -> None:
        self.write({"main.py": PYTHON_MAIN})
        with mock.patch.object(
            fileops, "atomic_write_bytes", wraps=fileops.atomic_write_bytes
        ) as write:
            listing(self.make())
        targets = [Path(call.args[0]) for call in write.call_args_list]
        self.assertIn(self.cache_path, targets)
        self.assertFalse((self.root / ".ulak").exists())
        self.assertEqual(
            sorted(p.name for p in self.cache_path.parent.iterdir()), ["outlines.json"]
        )
        json.loads(self.cache_path.read_text(encoding="utf-8"))

    def test_unchanged_cache_is_not_rewritten(self) -> None:
        self.write({"main.py": PYTHON_MAIN})
        repo_map = self.make()
        listing(repo_map)
        with mock.patch.object(fileops, "atomic_write_bytes") as write:
            listing(repo_map)
            listing(self.make())
        write.assert_not_called()

    def test_corrupt_cache_is_ignored(self) -> None:
        self.write({"main.py": PYTHON_MAIN})
        expected = listing(self.make()).text
        for junk in (b"not json", b"[]", b'{"version": 1, "files": {"main.py": 5}}', b"\xff\xfe"):
            self.cache_path.write_bytes(junk)
            self.assertEqual(listing(self.make()).text, expected)

    def test_invalid_cache_entries_are_dropped(self) -> None:
        self.write({"main.py": PYTHON_MAIN})
        repo_map = self.make()
        expected = listing(repo_map).text
        data = json.loads(self.cache_path.read_text(encoding="utf-8"))
        entry = data["files"]["main.py"]
        bad_entries = (
            {**entry, "status": "unreadable"},
            {**entry, "status": "text", "lines": None},
            {**entry, "status": "binary", "lines": 3},
            {**entry, "outline": "def main"},
        )
        for bad in bad_entries:
            with self.subTest(bad=bad):
                data["files"]["main.py"] = bad
                self.cache_path.write_text(json.dumps(data), encoding="utf-8")
                self.assertEqual(listing(self.make()).text, expected)
        self.cache_path.write_bytes(b"[" * 100000 + b"]" * 100000)
        self.assertEqual(listing(self.make()).text, expected)

    def test_cache_write_failure_does_not_break_the_map(self) -> None:
        self.write({"main.py": PYTHON_MAIN})
        error = FileOpError("simulated", reason="access_denied")
        with mock.patch.object(fileops, "atomic_write_bytes", side_effect=error):
            text = listing(self.make()).text
        self.assertIn("main.py", text)

    def test_cache_depends_on_max_chars(self) -> None:
        self.write({"main.py": "x = 1\n" * 50})
        self.assertNotIn("too_large", listing(self.make(max_chars=60000)).text)
        self.assertIn("too_large", listing(self.make(max_chars=100)).text)


class TreeTests(RepoMapTestCase):
    def test_tree_subdir(self) -> None:
        self.write(
            {
                "src/app/main.py": PYTHON_MAIN,
                "src/app/deep/x.py": "x = 1\n",
                "src/top.py": "x = 1\n",
                "other/o.py": "x = 1\n",
            }
        )
        repo_map = self.make()
        text = repo_map.tree("src", 1)
        lines = text.splitlines()
        self.assertTrue(lines[0].startswith("src/"), text)
        self.assertIn("(3 files)", lines[0])
        self.assertIn("(2 files)", self.line_of(text, "app/"))
        self.assertIn("top.py", text)
        self.assertNotIn("main.py", text)
        self.assertNotIn("o.py", text)
        self.assertNotIn("App", text)
        deeper = repo_map.tree("src", 2)
        self.assertIn("main.py", deeper)
        self.assertEqual(self.line_of(deeper, "main.py").split(), ["main.py", "6"])
        self.assertNotIn("x.py", deeper)
        self.assertIn("x.py", repo_map.tree("src\\app", 5))

    def test_tree_root(self) -> None:
        self.write({"a/b.py": "x = 1\n", "c.py": "x = 1\n"})
        text = self.make().tree(".", 1)
        self.assertIn("(2 files)", text.splitlines()[0])
        self.assertIn("a/", text)
        self.assertIn("c.py", text)
        self.assertNotIn("b.py", text)

    def test_tree_depth_and_size_of_a_folder(self) -> None:
        self.write({"a/b/c/deep.py": "x = 1\n", "a/b/near.py": "x = 1\n"})
        self.write({f"pkg/m{i:02}.py": "x = 1\n" for i in range(10)})
        text = self.make().tree(".", 2)
        self.assertIn("(2 files)", self.line_of(text, "b/"))
        self.assertNotIn("near.py", text)
        self.assertIn("near.py", self.make().tree(".", 3))
        with mock.patch.object(repo_map_module, "MAX_PER_DIR", 4):
            text = self.make().tree("pkg", 1)
        self.assertEqual(text.count(".py"), 4, text)
        self.assertIn("(... and 6 more)", text)

    def test_tree_refusals(self) -> None:
        self.write({"a.py": "x = 1\n", "ulak.toml": "[core]\n"})
        repo_map = self.make()
        with self.assertRaises(PolicyRefusal):
            repo_map.tree("../", 1)
        with self.assertRaises(PolicyRefusal):
            repo_map.tree(".git", 1)
        with self.assertRaises(NotADirectoryError):
            repo_map.tree("a.py", 1)
        with self.assertRaises(FileNotFoundError):
            repo_map.tree("missing", 1)
        with self.assertRaises(ValueError):
            repo_map.tree(".", 0)

    def test_tree_of_directory_beyond_max_files(self) -> None:
        files: dict[str, str | bytes] = {f"a/f{i}.py": "x = 1\n" for i in range(5)}
        files["z/only.py"] = "def f():\n    pass\n"
        self.write(files)
        repo_map = self.make(max_files=3)
        self.assertTrue(listing(repo_map).truncated)
        text = repo_map.tree("z", 2)
        lines = text.splitlines()
        self.assertTrue(lines[0].startswith("z/"), text)
        self.assertIn("(1 file)", lines[0])
        self.assertEqual(self.line_of(text, "only.py").split(), ["only.py", "2"])
        self.assertNotIn("limited", text)

    def test_tree_cap_counts_only_the_subtree(self) -> None:
        self.write({f"z/f{i}.py": "x = 1\n" for i in range(5)})
        text = self.make(max_files=3).tree("z", 2)
        self.assertIn("(3 files)", text.splitlines()[0])
        self.assertIn("limited to 3 files", text.splitlines()[-1])

    def test_tree_in_other_case_lists_the_directory(self) -> None:
        self.write({"Src/main.py": PYTHON_MAIN})
        if not (self.root / "src").exists():
            self.skipTest("case-sensitive file system")
        text = self.make().tree("src", 2)
        self.assertTrue(text.startswith("Src/"), text)
        self.assertIn("(1 file)", text.splitlines()[0])
        self.assertIn("main.py", text)

    def test_tree_of_directory_link_is_not_followed(self) -> None:
        self.write({"real/a.py": "x = 1\n"})
        symlink_or_skip(self, self.root / "real", self.root / "link", is_dir=True)
        text = self.make().tree("link", 2)
        self.assertNotIn("a.py", text)
        self.assertNotIn("0 files", text)
        self.assertIn("link", text)

    def test_tree_of_ignored_directory_says_so(self) -> None:
        self.write({"node_modules/pkg/index.js": "x\n", "a.py": "x = 1\n"})
        text = self.make().tree("node_modules", 2)
        self.assertIn("ignored", text)
        self.assertNotIn("index.js", text)


class HelperTests(unittest.TestCase):

    def test_clean_escapes_line_breaks_and_bidi(self) -> None:
        clean = repo_map_module.clean
        self.assertEqual(clean("plain name.py"), "plain name.py")
        self.assertEqual(clean("a\nb"), "a\\x0ab")
        self.assertEqual(clean("a\x1bb\x85c"), "a\\x1bb\\x85c")
        self.assertEqual(clean("a\u2028b\u202ec"), "a\\u2028b\\u202ec")
        self.assertEqual(clean("çalışma.py"), "çalışma.py")
        self.assertEqual(clean("caf\udce9.py"), "caf\\udce9.py")


if __name__ == "__main__":
    unittest.main()

"""Tests for the ignore rules and the repository walk."""

from __future__ import annotations

import os
import re
import sys
import time
import unicodedata
import unittest
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from unittest import mock

from tests.support.links import junction_or_skip, symlink_or_skip
from tests.support.tempdir import TemporaryDirectory
from ulak.core.context import ignore
from ulak.core.context.ignore import BUILTIN_EXCLUDES, IgnoreDecision, IgnoreRules
from ulak.core.redact.rules import SECRET_FILE_PATTERNS
from ulak.core.types import ConfigError

POSIX_ONLY = unittest.skipIf(sys.platform == "win32", "POSIX file names and mode bits")
WINDOWS_ONLY = unittest.skipUnless(sys.platform == "win32", "Windows only")


class IgnoreTestCase(unittest.TestCase):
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

    def rules(
        self,
        files: Mapping[str, str | bytes] | None = None,
        *,
        extra_excludes: Sequence[str] = (),
        ignore_file: str = ".ulakignore",
        secret_patterns: Sequence[str] = SECRET_FILE_PATTERNS,
    ) -> IgnoreRules:
        if files:
            self.write(files)
        return IgnoreRules.load(
            self.root,
            extra_excludes=extra_excludes,
            ignore_file=ignore_file,
            secret_patterns=secret_patterns,
        )

    def assertIgnored(
        self, rules: IgnoreRules, rel: str, rule: str | None = None, *, is_dir: bool = False
    ) -> None:
        decision = rules.is_ignored(rel, is_dir)
        self.assertTrue(decision.ignored, f"{rel!r} is not ignored ({decision})")
        if rule is not None:
            self.assertEqual(decision.rule, rule, rel)

    def assertKept(self, rules: IgnoreRules, rel: str, *, is_dir: bool = False) -> None:
        decision = rules.is_ignored(rel, is_dir)
        self.assertFalse(decision.ignored, f"{rel!r} is ignored by {decision.rule}")

    def outside_dir(self) -> Path:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)


class BuiltinTests(IgnoreTestCase):
    def test_builtin_dirs_ignored(self) -> None:
        rules = self.rules()
        self.assertIgnored(rules, "node_modules", "builtin:node_modules/", is_dir=True)
        self.assertIgnored(rules, "node_modules/pkg/index.js", "builtin:node_modules/")
        self.assertIgnored(rules, "web/node_modules/a.js", "builtin:node_modules/")
        self.assertIgnored(rules, ".git/config", "builtin:.git/")
        self.assertIgnored(rules, ".ulak/sessions/x/state.json", "builtin:.ulak/")
        self.assertIgnored(rules, "src/__pycache__/m.cpython-311.pyc", "builtin:__pycache__/")
        self.assertIgnored(rules, "static/app.min.js", "builtin:*.min.js")
        self.assertIgnored(rules, "package-lock.json", "builtin:package-lock.json")
        self.assertIgnored(rules, "fonts/a.woff2", "builtin:*.woff*")
        # Directory patterns do not match a file of that name.
        self.assertKept(rules, "node_modules")
        self.assertKept(rules, "src/app.js")
        self.assertKept(rules, "src/dist.py")
        self.assertEqual(rules.is_ignored("src/app.js", False), IgnoreDecision(False, ""))

    def test_builtin_list_matches_design(self) -> None:
        self.assertIn("node_modules/", BUILTIN_EXCLUDES)
        self.assertIn("*.ttf", BUILTIN_EXCLUDES)
        self.assertEqual(len(BUILTIN_EXCLUDES), len(set(BUILTIN_EXCLUDES)))
        self.assertEqual(len(BUILTIN_EXCLUDES), 47)

    def test_vcs_and_state_dirs_cannot_be_reincluded(self) -> None:
        files = {
            ".gitignore": "*\n!*/\n!*.py\n!.git/\n!.ulak/\n",
            ".ulakignore": "!.git/\n!.hg/\n!.svn/\n!.ulak/\n",
            ".git/hooks/x.py": "",
            ".ulak/sessions/s/x.py": "",
            ".hg/x.py": "",
            ".svn/x.py": "",
            "sub/.git/x.py": "",
            "src/a.py": "",
        }
        rules = self.rules(files, extra_excludes=["!.git/"])
        for name in (".git", ".ulak", ".hg", ".svn"):
            with self.subTest(name=name):
                self.assertEqual(
                    rules.is_ignored(name, True), IgnoreDecision(True, f"builtin:{name}/")
                )
                self.assertIgnored(rules, f"{name}/x.py", f"builtin:{name}/")
        self.assertIgnored(rules, "sub/.git/x.py", "builtin:.git/")
        self.assertEqual(rules.walk(self.root, 100), (["src/a.py"], False))


class GitignoreTests(IgnoreTestCase):
    def test_gitignore_negation(self) -> None:
        rules = self.rules({".gitignore": "*.log\n!keep.log\n"})
        self.assertIgnored(rules, "a.log", ".gitignore:1")
        self.assertIgnored(rules, "sub/b.log", ".gitignore:1")
        decision = rules.is_ignored("keep.log", False)
        self.assertEqual(decision, IgnoreDecision(False, ".gitignore:2"))
        self.assertKept(rules, "sub/keep.log")

    def test_gitignore_dir_only_pattern(self) -> None:
        rules = self.rules({".gitignore": "out/\n"})
        self.assertIgnored(rules, "out", ".gitignore:1", is_dir=True)
        self.assertIgnored(rules, "out/x.txt", ".gitignore:1")
        self.assertIgnored(rules, "a/out/x.txt", ".gitignore:1")
        self.assertKept(rules, "out")
        self.assertKept(rules, "a/out")
        self.assertKept(rules, "out.txt")

    def test_gitignore_anchored(self) -> None:
        rules = self.rules({".gitignore": "/root.txt\nsub/only.txt\n/top/\n"})
        self.assertIgnored(rules, "root.txt", ".gitignore:1")
        self.assertKept(rules, "a/root.txt")
        self.assertIgnored(rules, "sub/only.txt", ".gitignore:2")
        # A slash in the middle anchors the pattern as well.
        self.assertKept(rules, "a/sub/only.txt")
        self.assertIgnored(rules, "top/x.txt", ".gitignore:3")
        self.assertKept(rules, "a/top/x.txt")

    def test_gitignore_star_does_not_cross_slash(self) -> None:
        rules = self.rules({".gitignore": "docs/*.md\nsrc/a?c.txt\n"})
        self.assertIgnored(rules, "docs/a.md", ".gitignore:1")
        self.assertKept(rules, "docs/x/a.md")
        self.assertIgnored(rules, "src/abc.txt", ".gitignore:2")
        self.assertKept(rules, "src/a/c.txt")

    def test_gitignore_double_star(self) -> None:
        rules = self.rules(
            {".gitignore": "**/logs\ngen/**\na/**/b.txt\nsrc/foo**bar\n**/deep/*.tmp\n"}
        )
        self.assertIgnored(rules, "logs", ".gitignore:1", is_dir=True)
        self.assertIgnored(rules, "x/y/logs/z.txt", ".gitignore:1")
        self.assertIgnored(rules, "gen/x/y.txt", ".gitignore:2")
        self.assertKept(rules, "gen", is_dir=True)
        self.assertIgnored(rules, "a/b.txt", ".gitignore:3")
        self.assertIgnored(rules, "a/x/b.txt", ".gitignore:3")
        self.assertIgnored(rules, "a/x/y/b.txt", ".gitignore:3")
        self.assertKept(rules, "a/xb.txt")
        self.assertKept(rules, "z/a/b.txt")
        # "**" not next to a slash is a plain "*": it stays within a segment.
        self.assertIgnored(rules, "src/fooXYbar", ".gitignore:4")
        self.assertKept(rules, "src/foo/x/bar")
        self.assertIgnored(rules, "deep/a.tmp", ".gitignore:5")
        self.assertIgnored(rules, "p/q/deep/a.tmp", ".gitignore:5")
        self.assertKept(rules, "p/q/deep/r/a.tmp")

    def test_nested_gitignore_relative_to_its_dir(self) -> None:
        rules = self.rules({"sub/.gitignore": "/local.txt\n*.tmp\ndeep/x.txt\n"})
        self.assertIgnored(rules, "sub/local.txt", "sub/.gitignore:1")
        self.assertKept(rules, "local.txt")
        self.assertKept(rules, "sub/a/local.txt")
        self.assertIgnored(rules, "sub/a/b.tmp", "sub/.gitignore:2")
        self.assertKept(rules, "c.tmp")
        self.assertKept(rules, "other/c.tmp")
        self.assertIgnored(rules, "sub/deep/x.txt", "sub/.gitignore:3")
        self.assertKept(rules, "deep/x.txt")
        self.assertKept(rules, "sub/a/deep/x.txt")

    def test_last_matching_pattern_wins(self) -> None:
        rules = self.rules(
            {
                ".gitignore": "*.txt\n!important.txt\n!b.md\n*.md\n",
                "sub/.gitignore": "important.txt\n",
            }
        )
        self.assertKept(rules, "important.txt")
        self.assertIgnored(rules, "sub/important.txt", "sub/.gitignore:1")
        self.assertIgnored(rules, "b.md", ".gitignore:4")

    def test_cannot_reinclude_inside_excluded_dir(self) -> None:
        rules = self.rules({".gitignore": "logs/\n!logs/keep.txt\ncache/*\n!cache/keep.txt\n"})
        self.assertIgnored(rules, "logs/keep.txt", ".gitignore:1")
        self.assertIgnored(rules, "node_modules/x/keep.txt", "builtin:node_modules/")
        # Excluding the contents, not the directory, leaves room for "!".
        self.assertIgnored(rules, "cache/a.txt", ".gitignore:3")
        self.assertKept(rules, "cache/keep.txt")

    def test_comments_blank_lines_and_escapes(self) -> None:
        text = "# comment\n\n\\#hash.txt\n\\!bang.txt\ntrail.txt   \nspace\\ \n   \n"
        rules = self.rules({".gitignore": text})
        self.assertKept(rules, "# comment")
        self.assertIgnored(rules, "#hash.txt", ".gitignore:3")
        self.assertIgnored(rules, "!bang.txt", ".gitignore:4")
        self.assertIgnored(rules, "trail.txt", ".gitignore:5")
        self.assertKept(rules, "trail.txt   ")
        self.assertIgnored(rules, "space ", ".gitignore:6")
        self.assertKept(rules, "space")

    def test_crlf_and_bom(self) -> None:
        rules = self.rules(
            {
                ".gitignore": b"\xef\xbb\xbfbom.txt\r\ncrlf.txt\r\n!crlf.txt\r\n*.dat\r\n",
                "sub/.gitignore": b"x.txt\r\n",
            }
        )
        self.assertIgnored(rules, "bom.txt", ".gitignore:1")
        self.assertKept(rules, "crlf.txt")
        self.assertIgnored(rules, "a.dat", ".gitignore:4")
        self.assertIgnored(rules, "sub/x.txt", "sub/.gitignore:1")

    def test_character_classes(self) -> None:
        rules = self.rules(
            {".gitignore": "file[0-9].txt\n[!a]x.txt\n[]]y\nd[/]e\n[abc\nz[[:digit:]]\n"}
        )
        self.assertIgnored(rules, "file1.txt", ".gitignore:1")
        self.assertKept(rules, "filea.txt")
        self.assertIgnored(rules, "bx.txt", ".gitignore:2")
        self.assertKept(rules, "ax.txt")
        self.assertIgnored(rules, "]y", ".gitignore:3")
        self.assertKept(rules, "d/e")
        # An unclosed class never matches (as in git) and does not raise.
        self.assertKept(rules, "[abc")
        self.assertKept(rules, "a")
        self.assertIgnored(rules, "z5", ".gitignore:6")
        self.assertKept(rules, "zz")

    def test_backslash_paths_accepted(self) -> None:
        rules = self.rules({".gitignore": "*.log\n"})
        self.assertIgnored(rules, "sub\\a.log", ".gitignore:1")
        self.assertIgnored(rules, "./sub/a.log", ".gitignore:1")
        self.assertKept(rules, "")

    def test_case_follows_platform(self) -> None:
        rules = self.rules({".gitignore": "Build-Out/\n*.LOG\n"})
        if sys.platform in ("win32", "darwin"):
            self.assertIgnored(rules, "build-out/a.txt", ".gitignore:1")
            self.assertIgnored(rules, "a.log", ".gitignore:2")
        else:
            self.assertKept(rules, "build-out/a.txt")
            self.assertKept(rules, "a.log")
        self.assertIgnored(rules, "Build-Out/a.txt", ".gitignore:1")

    def test_symlinked_gitignore_not_read(self) -> None:
        outside = self.outside_dir()
        (outside / "patterns").write_text("*.txt\n", encoding="utf-8")
        symlink_or_skip(self, outside / "patterns", self.root / ".gitignore", is_dir=False)
        rules = self.rules()
        self.assertKept(rules, "a.txt")

    def test_gitignore_behind_link_outside_root_not_read(self) -> None:
        outside = self.outside_dir()
        (outside / ".gitignore").write_text("*.txt\n", encoding="utf-8")
        symlink_or_skip(self, outside, self.root / "ext", is_dir=True)
        rules = self.rules()
        self.assertKept(rules, "ext/a.txt")

    def test_symlinked_gitignore_inside_root_not_read(self) -> None:
        rules = self.rules({"patterns.txt": "*.txt\n", "sub/patterns.txt": "*.txt\n"})
        symlink_or_skip(self, "patterns.txt", self.root / ".gitignore", is_dir=False)
        symlink_or_skip(self, "patterns.txt", self.root / "sub" / ".gitignore", is_dir=False)
        self.assertKept(rules, "a.txt")
        self.assertKept(rules, "sub/a.txt")

    @POSIX_ONLY
    def test_nested_gitignore_in_any_directory_name(self) -> None:
        # Names the model-input normaliser would refuse or rewrite are
        # still valid POSIX directory names; their .gitignore applies.
        names = ["aux", "con", "nul", "com1", "a:b", "'q'", "`q`", " lead", "v1.", "tail "]
        files: dict[str, str] = {}
        for name in names:
            files[f"{name}/.gitignore"] = "*.txt\n"
            files[f"{name}/a.txt"] = ""
            files[f"{name}/b.py"] = ""
        files["sub/x/.gitignore"] = "*.txt\n"
        files["sub\\x/keep.txt"] = ""
        rules = self.rules(files)
        for name in names:
            with self.subTest(name=name):
                self.assertEqual(
                    rules.is_ignored(f"{name}/a.txt", False),
                    IgnoreDecision(True, f"{name}/.gitignore:1"),
                )
        walked, _ = rules.walk(self.root, 1000)
        expected = sorted(
            [f"{name}/.gitignore" for name in names]
            + [f"{name}/b.py" for name in names]
            + ["sub/x/.gitignore", "sub\\x/keep.txt"]
        )
        self.assertEqual(walked, expected)

    def test_deep_path_is_judged(self) -> None:
        rules = self.rules({".gitignore": "x\n"})
        deep = "a/" * 2000
        self.assertIgnored(rules, deep + "x", ".gitignore:1")
        self.assertKept(rules, deep + "y")
        self.assertIgnored(rules, "a/" * 1990 + "node_modules/" + "b/" * 20 + "c.js")

    def test_many_stars_match_in_bounded_time(self) -> None:
        rules = self.rules({".gitignore": "*a" * 10 + "*b\n" + "/**/x/**/x/**/x/**/x/**/y\n"})
        start = time.monotonic()
        self.assertKept(rules, "a" * 200)
        self.assertIgnored(rules, "a" * 200 + "b", ".gitignore:1")
        self.assertKept(rules, "/".join(["x"] * 200))
        self.assertIgnored(rules, "/".join(["x"] * 200) + "/y", ".gitignore:2")
        self.assertLess(time.monotonic() - start, 1.0)

    def test_wildcard_runs_agree_with_regex(self) -> None:
        # Patterns with two or more wildcard runs use the state machine;
        # it must accept exactly what the regex translation accepts.
        patterns = [
            "a*b*c",
            "*.woff*",
            "*[0-9]*x",
            "**/x/**/y",
            "a/**/b/*.py",
            "*/*",
            "**/*?",
            "a*/**",
            "[!a]*b*",
        ]
        subjects = [
            "abc",
            "aXbYc",
            "a/b/c",
            "f.woff2",
            "f.woff",
            "1x",
            "z9zx",
            "x/y",
            "p/x/q/r/y",
            "x/q/y/z",
            "a/b/c.py",
            "a/q/b/c.py",
            "a/b/q/c.py",
            "a/b",
            "ab",
            "abc/d/e",
            "bb",
            "",
            "/",
        ]
        for pattern in patterns:
            tokens = ignore._tokens(pattern)
            self.assertIsNotNone(tokens)
            assert tokens is not None
            automaton = ignore._Automaton(tokens, re.DOTALL)
            text = "".join(
                rx if kind == ignore._ONE else ignore._RUN_REGEX[kind] for kind, rx in tokens
            )
            regex = re.compile(text, re.DOTALL)
            for subject in subjects:
                with self.subTest(pattern=pattern, subject=subject):
                    self.assertEqual(automaton(subject), bool(regex.fullmatch(subject)))

    @unittest.skipUnless(sys.platform == "darwin", "macOS precomposes names")
    def test_nfc_pattern_matches_nfd_name(self) -> None:
        nfc = unicodedata.normalize("NFC", "\u00e7al\u0131\u015fma.txt")
        nfd = unicodedata.normalize("NFD", nfc)
        self.assertNotEqual(nfc, nfd)
        rules = self.rules({".gitignore": nfc + "\n", nfd: "", "keep.txt": ""})
        self.assertIgnored(rules, nfd, ".gitignore:1")
        self.assertIgnored(rules, nfc, ".gitignore:1")
        self.assertEqual(rules.walk(self.root, 10), ([".gitignore", "keep.txt"], False))


class UlakignoreAndConfigTests(IgnoreTestCase):
    def test_ulakignore_can_reinclude(self) -> None:
        rules = self.rules(
            {
                ".gitignore": "*.gen.py\n",
                ".ulakignore": "!schema.gen.py\nextra.txt\n!bin/\n",
            }
        )
        self.assertEqual(
            rules.is_ignored("schema.gen.py", False), IgnoreDecision(False, ".ulakignore:1")
        )
        self.assertIgnored(rules, "x.gen.py", ".gitignore:1")
        self.assertIgnored(rules, "extra.txt", ".ulakignore:2")
        self.assertKept(rules, "bin/tool.sh")
        self.assertIgnored(rules, "obj/a.o", "builtin:obj/")

    def test_ignore_file_name_from_config(self) -> None:
        rules = self.rules({"tools/ulak.ignore": "*.csv\n"}, ignore_file="tools/ulak.ignore")
        self.assertIgnored(rules, "data/a.csv", "tools/ulak.ignore:1")
        rules = self.rules(ignore_file="")
        self.assertKept(rules, "data/a.csv")

    def test_ignore_file_outside_root_refused(self) -> None:
        for name in ("../x.ignore", "/etc/ulak.ignore", "a/../../x"):
            with self.subTest(name=name), self.assertRaises(ConfigError):
                self.rules(ignore_file=name)

    def test_config_exclude(self) -> None:
        rules = self.rules(
            {".ulakignore": "!*.csv\n"},
            extra_excludes=("*.csv", "fixtures/big/", "docs/**/*.svg"),
        )
        self.assertIgnored(rules, "data.csv", "config:exclude")
        self.assertIgnored(rules, "fixtures/big/x.json", "config:exclude")
        self.assertKept(rules, "tests/fixtures/big/x.json")
        self.assertIgnored(rules, "docs/a/b/c.svg", "config:exclude")
        self.assertKept(rules, "img/c.svg")

    def test_secret_files_cannot_be_reincluded(self) -> None:
        rules = self.rules(
            {
                ".gitignore": "!*.pem\n",
                ".ulakignore": "!.env\n!*.pem\n!.kube/\n",
            },
            extra_excludes=("!id_rsa",),
        )
        self.assertIgnored(rules, "certs/server.pem", "secret:*.pem")
        self.assertIgnored(rules, "CERTS/SERVER.PEM", "secret:*.pem")
        self.assertIgnored(rules, ".env", "secret:.env")
        self.assertIgnored(rules, "home/.ssh/id_rsa", "secret:id_rsa")
        self.assertIgnored(rules, "home/.kube/config", "secret:.kube/config")
        self.assertTrue(rules.is_secret_file("certs/server.pem"))
        self.assertTrue(rules.is_secret_file("app\\.env.local"))
        self.assertFalse(rules.is_secret_file("certs/README.md"))
        # The secret rule beats a directory exclusion too.
        self.assertIgnored(rules, "node_modules/x/key.pem", "secret:*.pem")

    def test_extra_secret_patterns(self) -> None:
        rules = self.rules(secret_patterns=(*SECRET_FILE_PATTERNS, "*.vault", "private/"))
        self.assertIgnored(rules, "a/b.vault", "secret:*.vault")
        self.assertIgnored(rules, "private/notes.txt", "secret:private/")
        self.assertTrue(rules.is_secret_file("x/b.vault"))

    def test_decision_names_rule(self) -> None:
        rules = self.rules(
            {
                ".gitignore": "# header\n\n*.log\n",
                "pkg/.gitignore": "\n\n*.tmp\n",
                ".ulakignore": "# ulak\n\n*.bak\n",
            },
            extra_excludes=("*.csv",),
        )
        cases = {
            "node_modules/a.js": "builtin:node_modules/",
            "a.min.css": "builtin:*.min.css",
            "x.log": ".gitignore:3",
            "pkg/sub/a.tmp": "pkg/.gitignore:3",
            "a.bak": ".ulakignore:3",
            "a.csv": "config:exclude",
            "certs/x.pem": "secret:*.pem",
        }
        for rel, rule in cases.items():
            with self.subTest(rel=rel):
                decision = rules.is_ignored(rel, False)
                self.assertEqual(decision, IgnoreDecision(True, rule))
        self.assertEqual(rules.is_ignored("src/a.py", False), IgnoreDecision(False, ""))


class WalkTests(IgnoreTestCase):
    def test_walk_sorted_and_capped(self) -> None:
        rules = self.rules(
            {
                ".gitignore": "*.log\n",
                "a.txt": "",
                "a/b.txt": "",
                "a-b.txt": "",
                "b/c/d.txt": "",
                "z.txt": "",
                "x.log": "",
                "node_modules/m/index.js": "",
                "keys/server.pem": "",
                "pkg/.gitignore": "gen/\n",
                "pkg/gen/out.py": "",
                "pkg/src.py": "",
            }
        )
        expected = [
            ".gitignore",
            "a-b.txt",
            "a.txt",
            "a/b.txt",
            "b/c/d.txt",
            "pkg/.gitignore",
            "pkg/src.py",
            "z.txt",
        ]
        files, truncated = rules.walk(self.root, 100)
        self.assertEqual(files, expected)
        self.assertEqual(files, sorted(files))
        self.assertFalse(truncated)
        self.assertEqual(rules.walk(self.root, len(expected)), (expected, False))
        self.assertEqual(rules.walk(self.root, 3), (expected[:3], True))
        self.assertEqual(rules.walk(self.root, 0), ([], True))

    def test_walk_from_start_directory(self) -> None:
        rules = self.rules(
            {
                "a/f0.txt": "",
                "a/f1.txt": "",
                "a/f2.txt": "",
                "z/.gitignore": "*.log\n",
                "z/only.txt": "",
                "z/x.log": "",
                "z/deep/d.txt": "",
                "z/node_modules/m.js": "",
            }
        )
        # The cap counts only files below the start; paths stay root-relative.
        self.assertEqual(
            rules.walk(self.root, 2, start=("z",)), (["z/.gitignore", "z/deep/d.txt"], True)
        )
        self.assertEqual(
            rules.walk(self.root, 10, start=("z",)),
            (["z/.gitignore", "z/deep/d.txt", "z/only.txt"], False),
        )
        self.assertEqual(rules.walk(self.root, 10, start=("z", "deep")), (["z/deep/d.txt"], False))
        self.assertEqual(rules.walk(self.root, 2, start=()), rules.walk(self.root, 2))

    def test_walk_empty_root(self) -> None:
        rules = self.rules()
        self.assertEqual(rules.walk(self.root, 10), ([], False))

    @POSIX_ONLY
    def test_walk_skips_unreadable_directory(self) -> None:
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            self.skipTest("root can list any directory")
        rules = self.rules({"a.txt": "", "locked/b.txt": ""})
        locked = self.root / "locked"
        locked.chmod(0)
        self.addCleanup(locked.chmod, 0o700)
        self.assertEqual(rules.walk(self.root, 10), (["a.txt"], False))

    def test_walk_skips_symlink_outside_root(self) -> None:
        outside = self.outside_dir()
        (outside / "f.txt").write_text("outside\n", encoding="utf-8")
        (outside / "sub").mkdir()
        (outside / "sub" / "g.txt").write_text("outside\n", encoding="utf-8")
        rules = self.rules({"in.txt": ""})
        symlink_or_skip(self, outside, self.root / "link_dir", is_dir=True)
        symlink_or_skip(self, outside / "f.txt", self.root / "link_file.txt", is_dir=False)
        symlink_or_skip(self, outside / "missing.txt", self.root / "dangling.txt", is_dir=False)
        symlink_or_skip(self, "loop_b", self.root / "loop_a", is_dir=False)
        symlink_or_skip(self, "loop_a", self.root / "loop_b", is_dir=False)
        files, truncated = rules.walk(self.root, 100)
        self.assertEqual(files, ["in.txt"])
        self.assertFalse(truncated)

    def test_walk_keeps_symlink_inside_root(self) -> None:
        rules = self.rules({"real/a.txt": "", "keys/server.pem": ""})
        symlink_or_skip(self, "real/a.txt", self.root / "alias.txt", is_dir=False)
        symlink_or_skip(self, "real", self.root / "alias_dir", is_dir=True)
        symlink_or_skip(self, "keys/server.pem", self.root / "notes.txt", is_dir=False)
        symlink_or_skip(self, "real/a.txt", self.root / "x.log", is_dir=False)
        (self.root / ".gitignore").write_text("*.log\n", encoding="utf-8")
        files, _ = rules.walk(self.root, 100)
        # A file link inside the root is kept; a directory link is not
        # descended (no cycles, no duplicates); a link to a secret file and
        # an ignored link are left out.
        self.assertEqual(files, [".gitignore", "alias.txt", "real/a.txt"])

    @WINDOWS_ONLY
    def test_walk_skips_junction_outside_root(self) -> None:
        outside = self.outside_dir()
        (outside / "f.txt").write_text("outside\n", encoding="utf-8")
        rules = self.rules({"in.txt": "", "real/b.txt": ""})
        junction_or_skip(self, outside.resolve(), self.root / "junction")
        junction_or_skip(self, (self.root / "real").resolve(), self.root / "inner_junction")
        files, _ = rules.walk(self.root, 100)
        self.assertEqual(files, ["in.txt", "real/b.txt"])

    def test_walk_does_not_enter_ignored_dirs(self) -> None:
        rules = self.rules(
            {
                ".gitignore": "out/\n",
                "a.txt": "",
                "out/b.txt": "",
                "node_modules/m/c.js": "",
                ".git/objects/d": "",
                "src/e.py": "",
            }
        )
        listed: list[str] = []
        real_scandir = os.scandir

        def recording_scandir(path: Any) -> Any:
            listed.append(os.path.basename(os.fspath(path)))
            return real_scandir(path)

        with mock.patch("os.scandir", recording_scandir):
            files, _ = rules.walk(self.root, 100)
        self.assertEqual(files, [".gitignore", "a.txt", "src/e.py"])
        self.assertEqual(sorted(listed[1:]), ["src"])

    def test_walk_judges_link_by_its_own_target(self) -> None:
        # Each link name is one PathPolicy.resolve would rewrite to an
        # existing regular file inside the root; the link still points out.
        outside = self.outside_dir()
        (outside / "secret.txt").write_text("outside\n", encoding="utf-8")
        rules = self.rules({"a": "", "x/y": ""})
        names = ["'a'", "`a`", " a"]
        if sys.platform != "win32":
            names += ['"a"', "a ", "x\\y"]  # names Windows cannot create
        for name in names:
            symlink_or_skip(self, outside / "secret.txt", self.root / name, is_dir=False)
        symlink_or_skip(self, "a", self.root / "'b'", is_dir=False)
        files, _ = rules.walk(self.root, 100)
        self.assertEqual(files, ["'b'", "a", "x/y"])

    def test_walk_skips_link_into_vcs_dir(self) -> None:
        rules = self.rules({".git/config": "", "a.txt": ""})
        symlink_or_skip(self, ".git/config", self.root / "gitcfg.txt", is_dir=False)
        self.assertEqual(rules.walk(self.root, 10), (["a.txt"], False))


if __name__ == "__main__":
    unittest.main()

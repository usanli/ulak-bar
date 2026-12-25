from __future__ import annotations

import dataclasses
import os
import sys
import unittest
from pathlib import Path

from tests.support.links import dir_link_or_skip, junction_or_skip, symlink_or_skip
from tests.support.tempdir import TemporaryDirectory
from ulak.core import policy as policy_module
from ulak.core.policy import (
    MAX_PATH_CHARS,
    PathPolicy,
    Policies,
    ResolvedPath,
    match_secret_pattern,
)
from ulak.core.types import PolicyRefusal
from ulak.platform import paths
from ulak.platform.paths import (
    case_insensitive_sibling,
    filesystem_is_case_insensitive,
    is_reserved_segment,
    long_path,
    strip_decoration,
)

PROTECTED = (".git", ".ulak", "ulak.toml", ".ulakignore")

# The never-send list. The runtime copy lives in
# ulak/core/redact/rules.py; the policy takes it as an argument.
SECRET_PATTERNS = (
    ".env",
    ".env.*",
    "*.env",
    ".envrc",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.jks",
    "*.keystore",
    "*.kdbx",
    "*.ppk",
    "id_rsa",
    "id_rsa.*",
    "id_dsa*",
    "id_ecdsa*",
    "id_ed25519*",
    "*.tfvars",
    "*.tfstate",
    "*.tfstate.backup",
    ".npmrc",
    ".pypirc",
    ".netrc",
    "_netrc",
    ".git-credentials",
    "credentials",
    "credentials.json",
    "credentials.xml",
    "client_secret*.json",
    "service-account*.json",
    "service_account*.json",
    "kubeconfig",
    ".kube/config",
    ".aws/credentials",
    ".azure/accessTokens.json",
    ".docker/config.json",
    "secrets.yml",
    "secrets.yaml",
    "secrets.json",
    "*.secret",
    "*.secrets",
)

WINDOWS_ONLY = unittest.skipUnless(sys.platform == "win32", "Windows only")


class PolicyTestCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.root_resolved = self.root.resolve()
        self.policy = PathPolicy(self.root, PROTECTED, SECRET_PATTERNS)

    def assertRefused(self, raw: str, rule: str, *, for_write: bool = False) -> PolicyRefusal:
        with self.assertRaises(PolicyRefusal, msg=f"{raw!r} was not refused") as cm:
            self.policy.resolve(raw, for_write=for_write)
        self.assertEqual(cm.exception.rule, rule, f"{raw!r}: {cm.exception}")
        self.assertTrue(str(cm.exception))
        return cm.exception

    def outside_dir(self) -> Path:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name).resolve()


class StripDecorationTests(PolicyTestCase):
    def test_strips_backticks_and_quotes(self) -> None:
        for raw in ("`src/a.py`", '"src/a.py"', "'src/a.py'", "  `src/a.py`  ", "src/a.py \t"):
            with self.subTest(raw=raw):
                self.assertEqual(self.policy.resolve(raw).rel, "src/a.py")
        self.assertEqual(strip_decoration("``'x.txt'``"), "x.txt")
        self.assertEqual(strip_decoration("\u201cx.txt\u201d"), "x.txt")
        self.assertEqual(strip_decoration("a b.txt"), "a b.txt")

    def test_empty_refused(self) -> None:
        for raw in ("", "   ", "``", "' '", '""', "\t\n"):
            with self.subTest(raw=raw):
                self.assertRefused(raw, "strip_decoration")


class LexicalRuleTests(PolicyTestCase):
    def test_nul_refused(self) -> None:
        self.assertRefused("a\x00b.txt", "no_nul")
        self.assertRefused("src/\x00", "no_nul")

    def test_backslashes_converted(self) -> None:
        resolved = self.policy.resolve("src\\pkg\\a.py")
        self.assertEqual(resolved.rel, "src/pkg/a.py")
        self.assertEqual(resolved.abs, self.root_resolved / "src" / "pkg" / "a.py")
        self.assertEqual(self.policy.resolve("src/pkg\\b.py").rel, "src/pkg/b.py")

    def test_absolute_posix_refused(self) -> None:
        for raw in ("/etc/passwd", "/", "/tmp/x"):
            with self.subTest(raw=raw):
                self.assertRefused(raw, "relative_only")

    def test_drive_letter_refused(self) -> None:
        for raw in ("C:\\Windows\\win.ini", "c:/x", "C:", "D:\\"):
            with self.subTest(raw=raw):
                self.assertRefused(raw, "relative_only")

    def test_unc_refused(self) -> None:
        for raw in ("\\\\server\\share\\x", "//server/share/x", "\\\\?\\C:\\x", "\\\\.\\pipe\\x"):
            with self.subTest(raw=raw):
                self.assertRefused(raw, "relative_only")

    def test_tilde_refused(self) -> None:
        for raw in ("~", "~/x", "~user/.bashrc"):
            with self.subTest(raw=raw):
                self.assertRefused(raw, "relative_only")
        self.assertEqual(self.policy.resolve("a/~b").rel, "a/~b")

    def test_parent_segment_refused(self) -> None:
        for raw in ("a/../b", "../x", "..", "a\\..\\b", "a/b/..", "./../x"):
            with self.subTest(raw=raw):
                self.assertRefused(raw, "no_parent")
        self.assertEqual(self.policy.resolve("a/..b/c").rel, "a/..b/c")

    def test_dot_segments_normalised(self) -> None:
        self.assertEqual(self.policy.resolve("./a//b").rel, "a/b")
        self.assertEqual(self.policy.resolve("a/./b/").rel, "a/b")
        self.assertEqual(self.policy.resolve(".//a/.//b//").rel, "a/b")
        root = self.policy.resolve(".")
        self.assertEqual(root.rel, ".")
        self.assertEqual(root.abs, self.root_resolved)
        self.assertEqual(self.policy.resolve("./").rel, ".")

    def test_reserved_names_refused(self) -> None:
        for raw in (
            "CON",
            "con",
            "src/com1.txt",
            "com0.txt",
            "lpt\u00b9",
            "COM\u00b2.log",
            "LPT9",
            "nul.tar.gz",
            "aux/x.py",
            "PRN.md",
            "x.",
            "x./a.txt",
            # A bare "x " cannot reach this rule: strip_decoration (rule 1)
            # removes trailing whitespace first, so it resolves to "x". A
            # segment with a trailing space is tested inside a path.
            "x /a.txt",
            "a/x.",
            "a/.../b",
        ):
            with self.subTest(raw=raw):
                self.assertRefused(raw, "reserved_names")
        for ok in ("CONSOLE.txt", "icon.png", "com10.txt", "lpt.txt", ".con", "a.b.c"):
            with self.subTest(ok=ok):
                self.assertEqual(self.policy.resolve(ok).rel, ok)

    def test_is_reserved_segment(self) -> None:
        for seg in ("CON", "Aux.txt", "com3", "COM\u00b3", "LPT0", "x ", "x.", "con .txt"):
            with self.subTest(seg=seg):
                self.assertTrue(is_reserved_segment(seg))
        for seg in ("CONFIG", "README.md", ".git", "lpt10", "comx"):
            with self.subTest(seg=seg):
                self.assertFalse(is_reserved_segment(seg))

    def test_stream_refused(self) -> None:
        for raw in ("a:b", "src/a.py:Zone.Identifier", "x.txt::$DATA", ".git::$INDEX_ALLOCATION/x"):
            with self.subTest(raw=raw):
                self.assertRefused(raw, "no_streams")

    def test_line_range_written_with_colon_names_the_range_syntax(self) -> None:
        # `READ big.txt:10-20` is the usual model mistake.
        refusal = self.assertRefused("big.txt:10-20", "no_streams")
        self.assertIn("big.txt 10-20", str(refusal))
        refusal = self.assertRefused("src/a.py:12", "no_streams")
        self.assertIn("src/a.py 12-12", str(refusal))

    def test_length_refused(self) -> None:
        raw = "/".join(["abcdefgh"] * (MAX_PATH_CHARS // 9 + 10))
        self.assertRefused(raw, "length")


class RootAndLinkTests(PolicyTestCase):
    def test_inside_root_ok(self) -> None:
        (self.root / "src").mkdir()
        (self.root / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
        resolved = self.policy.resolve("src/a.py")
        self.assertIsInstance(resolved, ResolvedPath)
        self.assertEqual(resolved.rel, "src/a.py")
        self.assertEqual(resolved.abs, self.root_resolved / "src" / "a.py")
        self.assertIsNone(resolved.warning)
        new = self.policy.resolve("src/new/b.py", for_write=True)
        self.assertEqual(new.rel, "src/new/b.py")
        self.assertEqual(new.abs, self.root_resolved / "src" / "new" / "b.py")
        self.assertIsNone(new.warning)

    def test_symlink_escape_refused(self) -> None:
        outside = self.outside_dir()
        (outside / "f.txt").write_text("outside\n", encoding="utf-8")
        symlink_or_skip(self, outside, self.root / "link", is_dir=True)
        symlink_or_skip(self, outside / "f.txt", self.root / "file_link", is_dir=False)
        symlink_or_skip(self, outside / "missing.txt", self.root / "dangling", is_dir=False)
        self.assertRefused("link/f.txt", "inside_root")
        self.assertRefused("link", "inside_root")
        self.assertRefused("link/new.txt", "inside_root", for_write=True)
        self.assertRefused("file_link", "inside_root")
        self.assertRefused("dangling", "inside_root", for_write=True)

    def test_write_checks_ancestors_that_leave_and_return(self) -> None:
        # root/out -> <outside>, <outside>/back -> root/inner. The full path
        # resolves inside the root, so only the ancestor check refuses it.
        outside = self.outside_dir()
        (self.root / "inner").mkdir()
        symlink_or_skip(self, outside, self.root / "out", is_dir=True)
        symlink_or_skip(self, self.root_resolved / "inner", outside / "back", is_dir=True)
        resolved = self.policy.resolve("out/back/x.txt")
        self.assertEqual(resolved.abs, self.root_resolved / "inner" / "x.txt")
        self.assertRefused("out/back/x.txt", "inside_root", for_write=True)

    def test_link_to_sibling_with_root_name_prefix_refused(self) -> None:
        base = self.outside_dir()
        root = base / "repo"
        (root).mkdir()
        (base / "repo2").mkdir()
        (base / "repo2" / "f.txt").write_text("outside\n", encoding="utf-8")
        dir_link_or_skip(self, base / "repo2", root / "sib")
        policy = PathPolicy(root, PROTECTED, SECRET_PATTERNS)
        for for_write in (False, True):
            with self.subTest(for_write=for_write):
                with self.assertRaises(PolicyRefusal) as cm:
                    policy.resolve("sib/f.txt", for_write=for_write)
                self.assertEqual(cm.exception.rule, "inside_root")

    def test_link_to_sibling_with_kelvin_sign_refused(self) -> None:
        # NTFS keeps "wor" + U+212A apart from "work", but Unicode lowercasing
        # (os.path.normcase on Windows) maps U+212A to "k".
        base = self.outside_dir()
        root = base / "work"
        root.mkdir()
        sibling = base / "wor\u212a" / "evil"
        sibling.mkdir(parents=True, exist_ok=True)
        dir_link_or_skip(self, sibling, root / "x")
        policy = PathPolicy(root, PROTECTED, SECRET_PATTERNS)
        for for_write in (False, True):
            with self.subTest(for_write=for_write):
                with self.assertRaises(PolicyRefusal) as cm:
                    policy.resolve("x/f.txt", for_write=for_write)
                self.assertEqual(cm.exception.rule, "inside_root")

    def test_within_compares_whole_segments(self) -> None:
        base = Path(os.path.abspath(os.sep)) / "src"
        within = policy_module._within
        self.assertTrue(within(base / "work", base / "work"))
        self.assertTrue(within(base / "work" / "a" / "b", base / "work"))
        self.assertFalse(within(base / "work2" / "a", base / "work"))
        self.assertFalse(within(base / "wor\u212a" / "a", base / "work"))
        self.assertFalse(within(base / "w\u00f6rk" / "a", base / "W\u00d6RK"))
        self.assertFalse(within(base, base / "work"))

    @WINDOWS_ONLY
    def test_within_folds_ascii_case_on_windows(self) -> None:
        within = policy_module._within
        self.assertTrue(within(Path("C:\\SRC\\Work\\a"), Path("c:\\src\\work")))
        self.assertFalse(within(Path("C:\\src\\wor\u212a\\a"), Path("C:\\src\\work")))

    def test_path_through_file_refused_with_reason(self) -> None:
        (self.root / "src").mkdir()
        (self.root / "f.txt").write_text("x\n", encoding="utf-8")
        (self.root / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
        cases = {"f.txt/x": "f.txt", "src/a.py/new.txt": "a.py", "src/a.py/sub/n.txt": "a.py"}
        for raw, name in cases.items():
            for for_write in (False, True):
                with self.subTest(raw=raw, for_write=for_write):
                    exc = self.assertRefused(raw, "inside_root", for_write=for_write)
                    self.assertIn(f"{name!r} is a file, not a directory", str(exc))
                    self.assertNotIn("outside", str(exc))

    def test_unresolvable_name_not_reported_as_escape(self) -> None:
        # Too long for one directory entry on every common file system. Some
        # interpreters accept it (the later I/O fails); a refusal must not
        # claim that the path leaves the root.
        raw = "n" * 300
        try:
            self.policy.resolve(raw, for_write=True)
        except PolicyRefusal as exc:
            self.assertEqual(exc.rule, "inside_root")
            self.assertNotIn("outside", str(exc))
            self.assertIn("cannot be resolved", str(exc))

    def test_symlink_inside_root_ok(self) -> None:
        (self.root / "real").mkdir()
        (self.root / "real" / "a.txt").write_text("a\n", encoding="utf-8")
        symlink_or_skip(self, "real", self.root / "alias", is_dir=True)
        resolved = self.policy.resolve("alias/a.txt")
        self.assertEqual(resolved.rel, "alias/a.txt")
        self.assertEqual(resolved.abs, self.root_resolved / "real" / "a.txt")

    def test_symlink_loop_refused(self) -> None:
        if sys.version_info >= (3, 13) and not hasattr(os.path, "ALLOW_MISSING"):
            self.skipTest("this interpreter resolves a symlink loop without an error")
        symlink_or_skip(self, "loop_b", self.root / "loop_a", is_dir=False)
        symlink_or_skip(self, "loop_a", self.root / "loop_b", is_dir=False)
        with self.assertRaises(PolicyRefusal) as cm:
            self.policy.resolve("loop_a/x.txt")
        self.assertEqual(cm.exception.rule, "inside_root")
        self.assertIn("symlink loop", str(cm.exception))
        self.assertNotIn("outside", str(cm.exception))

    def test_symlink_into_protected_refused(self) -> None:
        (self.root / ".git" / "hooks").mkdir(parents=True)
        (self.root / ".git" / "config").write_text("[core]\n", encoding="utf-8")
        symlink_or_skip(self, self.root / ".git" / "hooks", self.root / "hooks", is_dir=True)
        symlink_or_skip(self, ".git/config", self.root / "cfg", is_dir=False)
        self.assertRefused("hooks/pre-commit", "protected", for_write=True)
        self.assertRefused("cfg", "protected")

    def test_symlink_to_secret_refused(self) -> None:
        (self.root / ".env").write_text("A=1\n", encoding="utf-8")
        symlink_or_skip(self, ".env", self.root / "notes.txt", is_dir=False)
        self.assertRefused("notes.txt", "secret_file")

    @WINDOWS_ONLY
    def test_junction_escape_refused(self) -> None:
        outside = self.outside_dir()
        (outside / "f.txt").write_text("outside\n", encoding="utf-8")
        junction_or_skip(self, outside, self.root / "junction")
        self.assertRefused("junction/f.txt", "inside_root")
        self.assertRefused("junction/new.txt", "inside_root", for_write=True)

    @WINDOWS_ONLY
    def test_deep_junction_escape_refused(self) -> None:
        # A junction deeper than MAX_PATH (260) must be followed even when
        # long paths are disabled, as the \\?\-prefixed I/O would follow it.
        outside = self.outside_dir()
        (outside / "f.txt").write_text("outside\n", encoding="utf-8")
        parts = ["d" * 40] * 7
        deep = self.root.joinpath(*parts)
        os.makedirs(paths._add_long_prefix(os.path.abspath(deep)))
        self.assertGreater(len(str(self.root_resolved.joinpath(*parts, "junction"))), 270)
        dir_link_or_skip(self, outside, deep / "junction")
        rel = "/".join([*parts, "junction"])
        self.assertRefused(rel + "/f.txt", "inside_root")
        self.assertRefused(rel + "/new.txt", "inside_root", for_write=True)


class ProtectedTests(PolicyTestCase):
    def test_protected_refused(self) -> None:
        for raw in (".git/config", ".git", ".ulak/x", "ulak.toml", ".ulakignore"):
            with self.subTest(raw=raw):
                self.assertRefused(raw, "protected")
                self.assertRefused(raw, "protected", for_write=True)

    def test_dot_segment_protected(self) -> None:
        self.assertRefused("./.git/hooks/x", "protected", for_write=True)
        self.assertRefused(".//.ulak/state.json", "protected")

    def test_nested_git_protected(self) -> None:
        self.assertRefused("vendor/lib/.git/config", "protected")
        self.assertRefused("a\\b\\.git\\HEAD", "protected", for_write=True)

    def test_protected_case_insensitive(self) -> None:
        for raw in (".GIT/config", ".Git/HEAD", "ULAK.TOML", ".UlakIgnore", ".ULAK/x"):
            with self.subTest(raw=raw):
                self.assertRefused(raw, "protected")

    def test_protected_ignores_unicode_ignorables(self) -> None:
        # HFS+ ignores some zero-width characters in names (git CVE-2014-9390).
        self.assertRefused(".g\u200cit/config", "protected")

    def test_protected_entry_with_slash(self) -> None:
        policy = PathPolicy(self.root, ("build/out",), ())
        with self.assertRaises(PolicyRefusal) as cm:
            policy.resolve("pkg/Build/Out/x.bin")
        self.assertEqual(cm.exception.rule, "protected")
        self.assertEqual(policy.resolve("build/x.bin").rel, "build/x.bin")

    def test_write_to_project_config_refused(self) -> None:
        (self.root / "ulak.toml").write_text("[core]\n", encoding="utf-8")
        self.assertRefused("ulak.toml", "protected", for_write=True)
        self.assertRefused("`ulak.toml`", "protected", for_write=True)
        self.assertRefused(".ulakignore", "protected", for_write=True)
        self.assertRefused("sub/ulak.toml", "protected", for_write=True)

    def test_similar_names_not_protected(self) -> None:
        for ok in (".github/workflows/ci.yml", ".gitignore", "git/config", "ulak/core/x.py"):
            with self.subTest(ok=ok):
                self.assertEqual(self.policy.resolve(ok, for_write=True).rel, ok)


class SecretTests(PolicyTestCase):
    def test_secret_file_refused_for_read_and_write(self) -> None:
        for raw in (
            ".env",
            "keys/id_rsa",
            "config/.env.local",
            "deploy/prod.env",
            "certs/server.PEM",
            "home/.kube/config",
            ".aws/credentials",
            "terraform/main.tfvars",
            "client_secret_123.json",
            ".ENV",
        ):
            for for_write in (False, True):
                with self.subTest(raw=raw, for_write=for_write):
                    self.assertRefused(raw, "secret_file", for_write=for_write)

    def test_is_secret(self) -> None:
        self.assertTrue(self.policy.is_secret(".env"))
        self.assertTrue(self.policy.is_secret("keys/id_rsa"))
        self.assertTrue(self.policy.is_secret("a/b/.kube/config"))
        self.assertFalse(self.policy.is_secret("src/environment.ts"))
        self.assertFalse(self.policy.is_secret("README.md"))
        self.assertFalse(PathPolicy(self.root, PROTECTED, ()).is_secret(".env"))

    def test_match_secret_pattern(self) -> None:
        cases = {
            ".env": ".env",
            "sub/.Env": ".env",
            "config/.env.production": ".env.*",
            "x.env": "*.env",
            ".envrc": ".envrc",
            "keys/id_ed25519.pub": "id_ed25519*",
            "a/b/credentials": "credentials",
            ".kube/config": ".kube/config",
            "home/user/.KUBE/Config": ".kube/config",
            "service-account-prod.json": "service-account*.json",
            "state/terraform.tfstate.backup": "*.tfstate.backup",
            "app\\secrets.yaml": "secrets.yaml",
        }
        for rel, pattern in cases.items():
            with self.subTest(rel=rel):
                self.assertEqual(match_secret_pattern(rel, SECRET_PATTERNS), pattern)
        for rel in (
            "README.md",
            "src/credentials.py",
            "x.kube/config",
            ".kube/config.bak",
            ".kube/configs/a",
            "environment.ts",
            "id_rsa_notes/readme.txt",
            "envs/a.txt",
        ):
            with self.subTest(rel=rel):
                self.assertIsNone(match_secret_pattern(rel, SECRET_PATTERNS))

    def test_match_secret_pattern_star_does_not_cross_slash(self) -> None:
        self.assertEqual(match_secret_pattern("conf/a.yml", ["conf/*.yml"]), "conf/*.yml")
        self.assertEqual(match_secret_pattern("x/conf/a.yml", ["conf/*.yml"]), "conf/*.yml")
        self.assertIsNone(match_secret_pattern("conf/sub/a.yml", ["conf/*.yml"]))
        self.assertIsNone(match_secret_pattern("id_dsa_dir/x", ["id_dsa*"]))
        self.assertEqual(match_secret_pattern("conf/sub/a.yml", ["conf/**/*.yml"]), "conf/**/*.yml")
        self.assertEqual(match_secret_pattern("conf/a.yml", ["conf/**/*.yml"]), "conf/**/*.yml")

    def test_match_secret_pattern_anchor_dir_and_class(self) -> None:
        self.assertEqual(match_secret_pattern("vault/a.txt", ["/vault/"]), "/vault/")
        self.assertIsNone(match_secret_pattern("x/vault/a.txt", ["/vault/"]))
        self.assertEqual(match_secret_pattern("x/vault/a.txt", ["vault/"]), "vault/")
        self.assertEqual(match_secret_pattern("key1.txt", ["key[0-9].txt"]), "key[0-9].txt")
        self.assertIsNone(match_secret_pattern("keyx.txt", ["key[0-9].txt"]))
        self.assertEqual(match_secret_pattern("keyx.txt", ["key[!0-9].txt"]), "key[!0-9].txt")
        self.assertIsNone(match_secret_pattern("a.txt", ["", "/", "["]))
        self.assertEqual(match_secret_pattern("a[b", ["a[b"]), "a[b")
        self.assertEqual(match_secret_pattern("a.txt", ["*.md", "*.txt"]), "*.txt")

    def test_match_secret_pattern_invalid_class_is_literal(self) -> None:
        # An invalid class is never dropped: it matches the name as written.
        self.assertEqual(match_secret_pattern("[z-a].env2", ["[z-a].env2"]), "[z-a].env2")
        self.assertEqual(match_secret_pattern("x/[Z-A].ENV2", ["[z-a].env2"]), "[z-a].env2")
        self.assertIsNone(match_secret_pattern("z.env2", ["[z-a].env2"]))
        self.assertEqual(match_secret_pattern("[z-a].key2", ["[z-a].key2", "*.key2"]), "[z-a].key2")
        self.assertEqual(match_secret_pattern("b.key2", ["[z-a].key2", "*.key2"]), "*.key2")


class PlatformPathTests(PolicyTestCase):
    def test_long_path_unchanged_when_short_or_not_windows(self) -> None:
        short = self.root_resolved / "a.txt"
        self.assertEqual(long_path(short), short)
        if sys.platform != "win32":
            very_long = self.root_resolved.joinpath(*(["d" * 50] * 10))
            self.assertEqual(long_path(very_long), very_long)

    def test_long_prefix_forms(self) -> None:
        self.assertEqual(paths._add_long_prefix("C:\\a\\b"), "\\\\?\\C:\\a\\b")
        self.assertEqual(
            paths._add_long_prefix("\\\\server\\share\\a"), "\\\\?\\UNC\\server\\share\\a"
        )
        self.assertEqual(paths._add_long_prefix("\\\\?\\C:\\a"), "\\\\?\\C:\\a")

    @WINDOWS_ONLY
    def test_long_path_prefixed_on_windows(self) -> None:
        rel = "/".join(["d" * 50] * 5) + "/f.txt"
        resolved = self.policy.resolve(rel, for_write=True)
        self.assertTrue(str(resolved.abs).startswith("\\\\?\\"), str(resolved.abs))
        self.assertIsNotNone(resolved.warning)
        self.assertEqual(resolved.rel, rel)
        direct = long_path(Path("C:\\" + "\\".join(["e" * 50] * 6)))
        self.assertTrue(str(direct).startswith("\\\\?\\C:\\"))

    def test_case_insensitive_sibling_found(self) -> None:
        (self.root / "Foo.txt").write_text("x\n", encoding="utf-8")
        self.assertEqual(case_insensitive_sibling(self.root, "foo.txt"), "Foo.txt")
        if filesystem_is_case_insensitive(self.root):
            self.assertTrue((self.root / "foo.txt").exists())
        self.assertIsNone(case_insensitive_sibling(self.root, "Foo.txt"))
        self.assertIsNone(case_insensitive_sibling(self.root, "bar.txt"))
        self.assertIsNone(case_insensitive_sibling(self.root / "missing", "foo.txt"))

    def test_filesystem_probe_leaves_nothing(self) -> None:
        before = sorted(os.listdir(self.root))
        result = filesystem_is_case_insensitive(self.root)
        self.assertIsInstance(result, bool)
        self.assertEqual(sorted(os.listdir(self.root)), before)
        probe = self.root / "probe.txt"
        probe.write_text("x\n", encoding="utf-8")
        self.assertEqual(result, (self.root / "PROBE.TXT").exists())


class PoliciesTests(unittest.TestCase):
    def test_policies_fields(self) -> None:
        names = [f.name for f in dataclasses.fields(Policies)]
        self.assertEqual(names, ["path", "command", "mode"])
        self.assertTrue(Policies.__dataclass_params__.frozen)  # type: ignore[attr-defined]


if __name__ == "__main__":
    unittest.main()

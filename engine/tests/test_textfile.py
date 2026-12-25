from __future__ import annotations

import errno
import hashlib
import os
import pickle
import shutil
import stat
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests.support.links import symlink_or_skip
from tests.support.tempdir import TemporaryDirectory
from ulak.core import textfile as textfile_module
from ulak.core.policy import PathPolicy
from ulak.core.textfile import TextFile, TextFileError, TextFileStore
from ulak.core.types import ConfigError, PolicyRefusal, UlakError
from ulak.platform import fileops
from ulak.platform.fileops import FileOpError

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "textfiles"
FIXTURE_NAMES = (
    "lf.txt",
    "crlf.txt",
    "mixed.txt",
    "bom_utf8.txt",
    "no_final_newline.txt",
    "turkish_cp1254.txt",
    "turkish_utf8.txt",
    "binary.bin",
    "utf16.txt",
    "long_lines.txt",
)
PROTECTED = (".git", ".ulak", "ulak.toml", ".ulakignore")
SECRET_PATTERNS = (".env", ".env.*", "*.pem", "*.key")
TURKISH = "şğüİöç"  # the six letters of turkish_*.txt


def _open_denied(*args: Any, **kwargs: Any) -> Any:
    """What open() raises on Windows for a file held open without read sharing.

    The C runtime turns ERROR_SHARING_VIOLATION into errno EACCES and the
    error carries no winerror, on Windows as here.
    """
    raise PermissionError(errno.EACCES, "Permission denied", "lf.txt")


def _posix_permissions_apply() -> bool:
    """False on Windows and for root, where mode bits do not deny access."""
    return sys.platform != "win32" and os.geteuid() != 0


def _permission_error(winerror: int, *, two_paths: bool) -> PermissionError:
    """A PermissionError carrying `winerror` on every platform, like os.replace raises."""
    filename2 = "dst" if two_paths else None
    if sys.platform == "win32":
        return PermissionError(None, "simulated", "src", winerror, filename2)
    error = PermissionError(errno.EACCES, "simulated", "src", None, filename2)
    error.winerror = winerror
    return error


class TextFileTestCase(unittest.TestCase):
    fallback = ""
    max_chars = 60000

    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "repo"
        self.root.mkdir()
        for name in FIXTURE_NAMES:
            shutil.copyfile(FIXTURES / name, self.root / name)
        sleeper = mock.patch.object(fileops, "_sleep")
        self.sleep = sleeper.start()
        self.addCleanup(sleeper.stop)
        self.store = self.make_store(self.fallback, self.max_chars)

    def make_store(self, fallback: str = "", max_chars: int = 60000) -> TextFileStore:
        policy = PathPolicy(self.root, PROTECTED, SECRET_PATTERNS)
        return TextFileStore(self.root, policy, fallback, max_chars)

    def raw(self, rel: str) -> bytes:
        return (self.root / rel).read_bytes()

    def put(self, rel: str, data: bytes) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def leftovers(self) -> list[str]:
        return sorted(p.name for p in self.root.rglob("*") if "tmp" in p.name)


class FixtureTests(unittest.TestCase):
    def test_fixture_bytes_exact(self) -> None:
        lf = (FIXTURES / "lf.txt").read_bytes()
        self.assertNotIn(b"\r", lf)
        self.assertIn(b"\n", lf)
        crlf = (FIXTURES / "crlf.txt").read_bytes()
        self.assertIn(b"\r\n", crlf)
        self.assertEqual(crlf.count(b"\n"), crlf.count(b"\r\n"))
        self.assertEqual(crlf.count(b"\r"), crlf.count(b"\r\n"))
        mixed = (FIXTURES / "mixed.txt").read_bytes()
        crlf_count = mixed.count(b"\r\n")
        self.assertGreater(crlf_count, mixed.count(b"\n") - crlf_count)
        self.assertGreater(mixed.count(b"\n") - crlf_count, 0)
        self.assertTrue((FIXTURES / "bom_utf8.txt").read_bytes().startswith(b"\xef\xbb\xbf"))
        self.assertFalse((FIXTURES / "no_final_newline.txt").read_bytes().endswith(b"\n"))
        cp1254 = (FIXTURES / "turkish_cp1254.txt").read_bytes()
        self.assertIn(TURKISH.encode("cp1254"), cp1254)
        with self.assertRaises(UnicodeDecodeError):
            cp1254.decode("utf-8")
        self.assertIn(TURKISH.encode("utf-8"), (FIXTURES / "turkish_utf8.txt").read_bytes())
        self.assertIn(b"\x00", (FIXTURES / "binary.bin").read_bytes())
        self.assertTrue((FIXTURES / "utf16.txt").read_bytes().startswith(b"\xff\xfe"))
        long_text = (FIXTURES / "long_lines.txt").read_bytes()
        self.assertEqual(long_text.splitlines(), [b"a" * 6000])
        for name in FIXTURE_NAMES:
            data = (FIXTURES / name).read_bytes()
            self.assertNotIn(chr(0x2014).encode(), data, name)
            self.assertNotIn(chr(0x2013).encode(), data, name)


class ReadTests(TextFileTestCase):
    def test_lf_detected(self) -> None:
        tf = self.store.read("lf.txt")
        self.assertIsInstance(tf, TextFile)
        self.assertEqual(tf.kind, "text")
        self.assertEqual(tf.path, "lf.txt")
        self.assertEqual(tf.eol, "\n")
        self.assertEqual(tf.encoding, "utf-8")
        self.assertFalse(tf.bom)
        self.assertEqual(tf.lines, ("alpha", "beta", "gamma"))
        self.assertEqual(tf.terminators, ("\n", "\n", "\n"))
        self.assertEqual(tf.raw, self.raw("lf.txt"))
        self.assertEqual(tf.sha256, hashlib.sha256(self.raw("lf.txt")).hexdigest())

    def test_crlf_detected(self) -> None:
        tf = self.store.read("crlf.txt")
        self.assertEqual(tf.eol, "\r\n")
        self.assertEqual(tf.lines, ("alpha", "beta", "gamma"))
        self.assertEqual(tf.terminators, ("\r\n", "\r\n", "\r\n"))

    def test_mixed_dominant_crlf(self) -> None:
        tf = self.store.read("mixed.txt")
        self.assertEqual(tf.eol, "\r\n")
        self.assertEqual(tf.lines, ("one", "two", "three", "four", "five"))
        self.assertEqual(tf.terminators, ("\r\n", "\r\n", "\n", "\r\n", "\n"))

    def test_lone_cr_is_a_terminator_counted_as_lf(self) -> None:
        self.put("cr.txt", b"a\rb\rc\r\nd\r\n")
        tf = self.store.read("cr.txt")
        self.assertEqual(tf.lines, ("a", "b", "c", "d"))
        self.assertEqual(tf.terminators, ("\r", "\r", "\r\n", "\r\n"))
        # Two lone CRs count as two LFs against two CRLFs: no majority, LF.
        self.assertEqual(tf.eol, "\n")

    def test_tie_and_no_terminator_give_lf(self) -> None:
        self.put("tie.txt", b"a\r\nb\n")
        self.assertEqual(self.store.read("tie.txt").eol, "\n")
        self.put("one.txt", b"single")
        tf = self.store.read("one.txt")
        self.assertEqual((tf.lines, tf.terminators, tf.eol), (("single",), ("",), "\n"))

    def test_only_cr_lf_and_crlf_split_lines(self) -> None:
        text = "a\x0bb\x0cc\x1cd\x85e\u2028f\n"
        self.put("odd.txt", text.encode("utf-8"))
        tf = self.store.read("odd.txt")
        self.assertEqual(tf.lines, ("a\x0bb\x0cc\x1cd\x85e\u2028f",))

    def test_empty_file(self) -> None:
        self.put("empty.txt", b"")
        tf = self.store.read("empty.txt")
        self.assertEqual((tf.kind, tf.lines, tf.terminators, tf.eol), ("text", (), (), "\n"))

    def test_bom_detected_and_restored(self) -> None:
        tf = self.store.read("bom_utf8.txt")
        self.assertTrue(tf.bom)
        self.assertEqual(tf.encoding, "utf-8-sig")
        self.assertEqual(tf.lines, ("café", "second line"))
        self.assertEqual(tf.eol, "\r\n")
        new = self.store.write("bom_utf8.txt", ["café au lait", "second line"], tf, [None, 1])
        self.assertEqual(
            self.raw("bom_utf8.txt"), b"\xef\xbb\xbfcaf\xc3\xa9 au lait\r\nsecond line\r\n"
        )
        self.assertTrue(new.bom)
        self.assertEqual(new.encoding, "utf-8-sig")
        self.assertEqual(new.lines, ("café au lait", "second line"))

    def test_turkish_utf8_read(self) -> None:
        tf = self.store.read("turkish_utf8.txt")
        self.assertEqual((tf.kind, tf.encoding), ("text", "utf-8"))
        self.assertEqual(tf.lines, ("satir 1", TURKISH))

    def test_cp1254_without_fallback_is_unsupported(self) -> None:
        tf = self.store.read("turkish_cp1254.txt")
        self.assertEqual(tf.kind, "unsupported")
        self.assertEqual(tf.lines, ())
        self.assertEqual(tf.raw, self.raw("turkish_cp1254.txt"))
        self.assertEqual(self.store.classify("turkish_cp1254.txt"), "unsupported")

    def test_cp1254_undefined_byte_is_unsupported_with_fallback(self) -> None:
        # 0x81 has no character in cp1254, so a strict decode fails.
        self.put("bad.txt", b"a\x81b\n")
        store = self.make_store("cp1254")
        self.assertEqual(store.read("bad.txt").kind, "unsupported")

    def test_binary_classified(self) -> None:
        tf = self.store.read("binary.bin")
        self.assertEqual(tf.kind, "binary")
        self.assertEqual(tf.lines, ())
        self.assertEqual(tf.raw, self.raw("binary.bin"))
        self.assertEqual(self.store.classify("binary.bin"), "binary")

    def test_nul_after_first_8_kib_is_not_binary(self) -> None:
        self.put("late.txt", b"a" * 8192 + b"\x00\n")
        self.assertEqual(self.store.classify("late.txt"), "text")
        self.put("early.txt", b"a" * 8191 + b"\x00\n")
        self.assertEqual(self.store.classify("early.txt"), "binary")

    def test_utf16_unsupported(self) -> None:
        self.assertEqual(self.store.read("utf16.txt").kind, "unsupported")
        self.put("be.txt", b"\xfe\xff\x00h\x00i")
        self.assertEqual(self.store.classify("be.txt"), "unsupported")
        self.put("utf32le.txt", b"\xff\xfe\x00\x00h\x00\x00\x00")
        self.assertEqual(self.store.classify("utf32le.txt"), "unsupported")
        self.put("utf32be.txt", b"\x00\x00\xfe\xff\x00\x00\x00h")
        self.assertEqual(self.store.classify("utf32be.txt"), "unsupported")
        # A fallback encoding does not turn a UTF-16 file into text.
        self.assertEqual(self.make_store("cp1254").classify("utf16.txt"), "unsupported")

    def test_bom_with_invalid_utf8_is_unsupported(self) -> None:
        self.put("badbom.txt", b"\xef\xbb\xbfa\xfeb\n")
        self.assertEqual(self.make_store("cp1254").classify("badbom.txt"), "unsupported")

    def test_too_large_classified(self) -> None:
        store = self.make_store(max_chars=10)
        tf = store.read("lf.txt")
        self.assertEqual(tf.kind, "too_large")
        # Lines stay available for outlines and ranged reads.
        self.assertEqual(tf.lines, ("alpha", "beta", "gamma"))
        self.assertEqual(store.classify("long_lines.txt"), "too_large")
        self.assertEqual(self.make_store(max_chars=6001).classify("long_lines.txt"), "text")
        self.assertEqual(self.make_store(max_chars=6000).classify("long_lines.txt"), "too_large")

    def test_long_line_kept_whole(self) -> None:
        tf = self.store.read("long_lines.txt")
        self.assertEqual(tf.lines, ("a" * 6000,))

    def test_read_resolves_through_policy(self) -> None:
        self.put(".env", b"TOKEN=x\n")
        with self.assertRaises(PolicyRefusal) as caught:
            self.store.read(".env")
        self.assertEqual(caught.exception.rule, "secret_file")
        with self.assertRaises(PolicyRefusal) as caught:
            self.store.sha256_of(".env")
        self.assertEqual(caught.exception.rule, "secret_file")
        with self.assertRaises(PolicyRefusal) as caught:
            self.store.read("../outside.txt")
        self.assertEqual(caught.exception.rule, "no_parent")
        self.put(".git/config", b"[core]\n")
        with self.assertRaises(PolicyRefusal) as caught:
            self.store.read(".git/config")
        self.assertEqual(caught.exception.rule, "protected")
        # Decoration and backslashes are handled by the policy; path is normalised.
        self.put("src/a.txt", b"x\n")
        self.assertEqual(self.store.read("`src\\a.txt`").path, "src/a.txt")

    def test_missing_file(self) -> None:
        with self.assertRaises(FileNotFoundError):
            self.store.read("missing.txt")
        self.assertIsNone(self.store.sha256_of("missing.txt"))
        self.assertIsNone(self.store.sha256_of("nodir/missing.txt"))

    def test_sha256_of(self) -> None:
        self.assertEqual(
            self.store.sha256_of("crlf.txt"), hashlib.sha256(self.raw("crlf.txt")).hexdigest()
        )

    def test_unknown_fallback_encoding_is_config_error(self) -> None:
        with self.assertRaises(ConfigError):
            self.make_store("no-such-encoding")
        with self.assertRaises(ConfigError):
            self.make_store("rot13")

    def test_read_file_in_use_reported(self) -> None:
        # The real Windows shape: errno 13, no winerror; Windows itself says 32.
        for code in (32, 33):
            with (
                mock.patch.object(textfile_module, "_open_binary", _open_denied),
                mock.patch.object(fileops, "read_open_error", return_value=code) as asked,
            ):
                for call in (self.store.read, self.store.sha256_of, self.store.classify):
                    with self.assertRaises(TextFileError) as caught:
                        call("lf.txt")
                    self.assertEqual(caught.exception.reason, "file_in_use", (code, call))
                    self.assertIsInstance(caught.exception.__cause__, PermissionError)
                    self.assertEqual(caught.exception.hint, fileops.LOCKED_HINT)
            self.assertTrue(os.path.samefile(asked.call_args.args[0], self.root / "lf.txt"))

    def test_read_denied_is_access_denied(self) -> None:
        # 5 is what Windows answers for an ACL denial; None is every other platform.
        for code in (5, 0, None):
            with (
                mock.patch.object(textfile_module, "_open_binary", _open_denied),
                mock.patch.object(fileops, "read_open_error", return_value=code),
            ):
                for call in (self.store.read, self.store.sha256_of, self.store.classify):
                    with self.assertRaises(TextFileError) as caught:
                        call("lf.txt")
                    self.assertEqual(caught.exception.reason, "access_denied", (code, call))
                    self.assertNotIn("Controlled Folder Access", caught.exception.hint or "")

    def test_read_open_error_by_platform(self) -> None:
        if sys.platform == "win32":
            self.assertEqual(fileops.read_open_error(self.root / "lf.txt"), 0)
            self.assertEqual(fileops.read_open_error(self.root / "missing.txt"), 2)
        else:
            self.assertIsNone(fileops.read_open_error(self.root / "lf.txt"))

    @unittest.skipUnless(_posix_permissions_apply(), "POSIX mode bits, not root")
    def test_unreadable_file_is_access_denied_posix(self) -> None:
        path = self.root / "lf.txt"
        path.chmod(0)
        self.addCleanup(path.chmod, 0o644)
        for call in (self.store.read, self.store.sha256_of, self.store.classify):
            with self.assertRaises(TextFileError) as caught:
                call("lf.txt")
            self.assertEqual(caught.exception.reason, "access_denied")

    def test_directory_is_not_reported_as_file_error(self) -> None:
        (self.root / "sub").mkdir()
        for call in (self.store.read, self.store.sha256_of, self.store.classify):
            with self.assertRaises(OSError) as caught:
                call("sub")
            self.assertNotIsInstance(caught.exception, TextFileError)
        # Windows open() gives EACCES for a directory too; it must not be "in use".
        with (
            mock.patch.object(textfile_module, "_open_binary", _open_denied),
            mock.patch.object(fileops, "read_open_error", return_value=32) as asked,
            self.assertRaises(PermissionError) as caught,
        ):
            self.store.read("sub")
        self.assertNotIsInstance(caught.exception, TextFileError)
        asked.assert_not_called()


class ClassifyTests(TextFileTestCase):
    def test_classify_agrees_with_read(self) -> None:
        self.put("bad_utf8.txt", b"ok\n\xff\n")
        # The two bytes of the last character straddle the end of the sniffed head.
        head = textfile_module.BINARY_SNIFF_BYTES
        self.put("split.txt", ("x" * (head - 1) + "\u015f\n").encode())
        self.put("empty.txt", b"")
        self.put("bom_only.txt", b"\xef\xbb\xbf")
        self.put("half_bom.txt", b"\xef\xbb")
        names = (*FIXTURE_NAMES, "bad_utf8.txt", "split.txt", "empty.txt")
        names = (*names, "bom_only.txt", "half_bom.txt")
        for fallback in ("", "cp1254"):
            for max_chars in (1, 3, 6000, 6001, 60000):
                store = self.make_store(fallback, max_chars)
                for name in names:
                    # A 1-byte chunk splits every multi-byte character.
                    for chunk in (1, 1 << 20):
                        with mock.patch.object(textfile_module, "_CLASSIFY_CHUNK", chunk):
                            self.assertEqual(
                                store.classify(name),
                                store.read(name).kind,
                                (fallback, max_chars, name, chunk),
                            )

    def test_classify_large_text_counts_characters(self) -> None:
        # Two bytes per character: the decoded length decides, not the size.
        self.put("big.txt", "\u015f".encode() * 70000)
        with mock.patch.object(textfile_module, "_CLASSIFY_CHUNK", 4096):
            self.assertEqual(self.make_store(max_chars=70000).classify("big.txt"), "text")
            self.assertEqual(self.make_store(max_chars=69999).classify("big.txt"), "too_large")

    def test_classify_binary_reads_only_the_head(self) -> None:
        self.put("model.bin", b"\x00" * (4 * 1024 * 1024))
        self.put("wide.txt", b"\xff\xfe" + b"a\x00" * (2 * 1024 * 1024))
        read_sizes: list[int] = []
        real_open = textfile_module._open_binary

        def counting_open(path: Path) -> Any:
            handle = real_open(path)
            real_read = handle.read

            def read(size: int = -1) -> bytes:
                data = real_read(size)
                read_sizes.append(len(data))
                return data

            handle.read = read  # type: ignore[method-assign]
            return handle

        with (
            mock.patch.object(textfile_module, "_open_binary", counting_open),
            mock.patch.object(textfile_module.hashlib, "sha256") as hashing,
        ):
            self.assertEqual(self.store.classify("model.bin"), "binary")
            self.assertEqual(self.store.classify("wide.txt"), "unsupported")
            self.assertEqual(self.store.classify("lf.txt"), "text")
        self.assertLessEqual(sum(read_sizes), 2 * textfile_module.BINARY_SNIFF_BYTES + 100)
        hashing.assert_not_called()

    def test_classify_fallback_decodes_in_chunks(self) -> None:
        # A large file in the fallback encoding is never read whole.
        body = ("satir " + TURKISH + "\r\n").encode("cp1254") * 4000
        self.put("legacy.txt", body)
        self.put("legacy_bad.txt", body + b"a\x81b\r\n")
        real_open = textfile_module._open_binary

        def chunked_open(path: Path) -> Any:
            handle = real_open(path)
            real_read = handle.read

            def read(size: int = -1) -> bytes:
                if size is None or size < 0:
                    raise AssertionError("whole-file read")
                return real_read(size)

            handle.read = read  # type: ignore[method-assign]
            return handle

        with (
            mock.patch.object(textfile_module, "_open_binary", chunked_open),
            mock.patch.object(textfile_module, "_CLASSIFY_CHUNK", 4096),
        ):
            chars = len(body.decode("cp1254"))
            self.assertEqual(self.make_store("cp1254", chars).classify("legacy.txt"), "text")
            self.assertEqual(
                self.make_store("cp1254", chars - 1).classify("legacy.txt"), "too_large"
            )
            self.assertEqual(
                self.make_store("cp1254", 100).classify("legacy_bad.txt"), "unsupported"
            )

    def test_classify_multibyte_fallback_agrees_with_read(self) -> None:
        # Shift JIS characters are two bytes; chunk sizes 1 and 3 split them.
        text = "日本語のテキスト abc\n" * 50
        self.put("sjis.txt", text.encode("shift_jis"))
        self.put("sjis_cut.txt", text.encode("shift_jis") + b"\x82")
        self.put("cp1254.txt", (TURKISH + "\n").encode("cp1254") * 50)
        for fallback in ("shift_jis", "cp1254"):
            for max_chars in (10, len(text), len(text) - 1):
                store = self.make_store(fallback, max_chars)
                for name in ("sjis.txt", "sjis_cut.txt", "cp1254.txt"):
                    for chunk in (1, 3, 1 << 20):
                        with mock.patch.object(textfile_module, "_CLASSIFY_CHUNK", chunk):
                            self.assertEqual(
                                store.classify(name),
                                store.read(name).kind,
                                (fallback, max_chars, name, chunk),
                            )


class Cp1254FallbackTests(TextFileTestCase):
    fallback = "cp1254"

    def test_cp1254_with_fallback_roundtrip(self) -> None:
        before = self.raw("turkish_cp1254.txt")
        tf = self.store.read("turkish_cp1254.txt")
        self.assertEqual(tf.kind, "text")
        self.assertEqual(tf.encoding, "cp1254")
        self.assertFalse(tf.bom)
        self.assertEqual(tf.lines, ("satir 1", TURKISH))
        new = self.store.write("turkish_cp1254.txt", list(tf.lines), tf, list(range(len(tf.lines))))
        self.assertEqual(self.raw("turkish_cp1254.txt"), before)
        self.assertEqual(new.raw, before)
        self.assertEqual(new.sha256, tf.sha256)

    def test_cp1254_edit_keeps_encoding(self) -> None:
        tf = self.store.read("turkish_cp1254.txt")
        self.store.write("turkish_cp1254.txt", ["çalış", TURKISH], tf, [None, 1])
        self.assertEqual(
            self.raw("turkish_cp1254.txt"),
            "çalış\r\n".encode("cp1254") + TURKISH.encode("cp1254") + b"\r\n",
        )

    def test_utf8_preferred_over_fallback(self) -> None:
        tf = self.store.read("turkish_utf8.txt")
        self.assertEqual(tf.encoding, "utf-8")

    def test_encoding_error_on_write_refused(self) -> None:
        before = self.raw("turkish_cp1254.txt")
        tf = self.store.read("turkish_cp1254.txt")
        with self.assertRaises(TextFileError) as caught:
            self.store.write(
                "turkish_cp1254.txt", ["satir 1", TURKISH + " \U0001f600"], tf, [0, None]
            )
        error = caught.exception
        self.assertIsInstance(error, UlakError)
        self.assertEqual(error.reason, "encoding_error")
        self.assertIn("cp1254", str(error))
        self.assertIn("line 2", str(error))
        self.assertEqual(self.raw("turkish_cp1254.txt"), before)
        self.assertEqual(self.leftovers(), [])


class WriteTests(TextFileTestCase):
    def test_noop_write_is_byte_identical_for_every_text_fixture(self) -> None:
        for name in (
            "lf.txt",
            "crlf.txt",
            "mixed.txt",
            "bom_utf8.txt",
            "no_final_newline.txt",
            "turkish_utf8.txt",
            "long_lines.txt",
        ):
            with self.subTest(name=name):
                before = self.raw(name)
                tf = self.store.read(name)
                self.store.write(name, tf.lines, tf, range(len(tf.lines)))
                self.assertEqual(self.raw(name), before)

    def test_no_final_newline_preserved_when_last_line_kept(self) -> None:
        tf = self.store.read("no_final_newline.txt")
        self.assertEqual(tf.terminators, ("\n", "\n", ""))
        self.store.write("no_final_newline.txt", ["FIRST", "second", "last"], tf, [None, 1, 2])
        self.assertEqual(self.raw("no_final_newline.txt"), b"FIRST\nsecond\nlast")

    def test_no_final_newline_preserved_when_last_line_replaced(self) -> None:
        tf = self.store.read("no_final_newline.txt")
        self.store.write("no_final_newline.txt", ["first", "second", "LAST"], tf, [0, 1, None])
        self.assertEqual(self.raw("no_final_newline.txt"), b"first\nsecond\nLAST")

    def test_no_final_newline_lines_appended_after_last(self) -> None:
        tf = self.store.read("no_final_newline.txt")
        self.store.write(
            "no_final_newline.txt", ["first", "second", "last", "more"], tf, [0, 1, 2, None]
        )
        # The old last line now needs a terminator; the new last line has none.
        self.assertEqual(self.raw("no_final_newline.txt"), b"first\nsecond\nlast\nmore")

    def test_no_final_newline_trailing_lines_removed(self) -> None:
        tf = self.store.read("no_final_newline.txt")
        self.store.write("no_final_newline.txt", ["first"], tf, [0])
        self.assertEqual(self.raw("no_final_newline.txt"), b"first")

    def test_final_newline_kept_when_last_line_replaced(self) -> None:
        tf = self.store.read("crlf.txt")
        self.store.write("crlf.txt", ["alpha", "beta", "GAMMA"], tf, [0, 1, None])
        self.assertEqual(self.raw("crlf.txt"), b"alpha\r\nbeta\r\nGAMMA\r\n")

    def test_untouched_lines_keep_terminators(self) -> None:
        before = self.raw("mixed.txt")
        tf = self.store.read("mixed.txt")
        self.store.write(
            "mixed.txt", ["one", "two", "THREE", "four", "five"], tf, [0, 1, None, 3, 4]
        )
        after = self.raw("mixed.txt")
        self.assertEqual(after, b"one\r\ntwo\r\nTHREE\r\nfour\r\nfive\n")
        # Byte-compare everything except the replaced line.
        self.assertEqual(after[:10], before[:10])
        self.assertEqual(after[-12:], before[-12:])

    def test_kept_line_keeps_terminator_when_moved(self) -> None:
        tf = self.store.read("mixed.txt")
        self.store.write("mixed.txt", ["three", "one"], tf, [2, 0])
        self.assertEqual(self.raw("mixed.txt"), b"three\none\r\n")

    def test_new_lines_get_dominant_eol(self) -> None:
        tf = self.store.read("mixed.txt")
        self.store.write(
            "mixed.txt",
            ["one", "new a", "new b", "two", "three", "four", "five"],
            tf,
            [0, None, None, 1, 2, 3, 4],
        )
        self.assertEqual(
            self.raw("mixed.txt"), b"one\r\nnew a\r\nnew b\r\ntwo\r\nthree\nfour\r\nfive\n"
        )
        lf = self.store.read("lf.txt")
        self.store.write("lf.txt", ["alpha", "x", "beta", "gamma"], lf, [0, None, 1, 2])
        self.assertEqual(self.raw("lf.txt"), b"alpha\nx\nbeta\ngamma\n")

    def test_all_none_line_map_keeps_encoding_bom_eol(self) -> None:
        tf = self.store.read("bom_utf8.txt")
        lines = ["réécrit", "two", "three"]
        new = self.store.write("bom_utf8.txt", lines, tf, [None] * len(lines))
        self.assertEqual(
            self.raw("bom_utf8.txt"), b"\xef\xbb\xbfr\xc3\xa9\xc3\xa9crit\r\ntwo\r\nthree\r\n"
        )
        self.assertEqual((new.encoding, new.bom, new.eol), ("utf-8-sig", True, "\r\n"))
        cp = self.make_store("cp1254")
        tf = cp.read("turkish_cp1254.txt")
        cp.write("turkish_cp1254.txt", [TURKISH], tf, [None])
        self.assertEqual(self.raw("turkish_cp1254.txt"), TURKISH.encode("cp1254") + b"\r\n")

    def test_rewrite_of_file_without_final_newline(self) -> None:
        tf = self.store.read("no_final_newline.txt")
        self.store.write("no_final_newline.txt", ["x", "y"], tf, [None, None])
        self.assertEqual(self.raw("no_final_newline.txt"), b"x\ny")

    def test_write_empty_original_gets_final_newline(self) -> None:
        self.put("empty.txt", b"")
        tf = self.store.read("empty.txt")
        self.store.write("empty.txt", ["a", "b"], tf, [None, None])
        self.assertEqual(self.raw("empty.txt"), b"a\nb\n")

    def test_write_no_lines_gives_empty_file_with_bom(self) -> None:
        tf = self.store.read("bom_utf8.txt")
        self.store.write("bom_utf8.txt", [], tf, [])
        self.assertEqual(self.raw("bom_utf8.txt"), b"\xef\xbb\xbf")

    def test_write_returns_textfile_of_new_bytes(self) -> None:
        tf = self.store.read("crlf.txt")
        new = self.store.write("crlf.txt", ["alpha", "BETA"], tf, [0, None])
        self.assertEqual(new.raw, self.raw("crlf.txt"))
        self.assertEqual(new.sha256, self.store.sha256_of("crlf.txt"))
        self.assertEqual(new.lines, ("alpha", "BETA"))
        self.assertEqual(new.path, "crlf.txt")
        self.assertEqual(new, self.store.read("crlf.txt"))

    def test_write_rejects_bad_arguments(self) -> None:
        tf = self.store.read("lf.txt")
        with self.assertRaises(ValueError):
            self.store.write("lf.txt", ["a", "b"], tf, [0])
        with self.assertRaises(ValueError):
            self.store.write("lf.txt", ["a"], tf, [3])
        with self.assertRaises(ValueError):
            self.store.write("lf.txt", ["a"], tf, [-1])
        with self.assertRaises(ValueError):
            self.store.write("lf.txt", ["a\nb"], tf, [None])
        with self.assertRaises(ValueError):
            self.store.write("lf.txt", ["a\rb"], tf, [None])
        binary = self.store.read("binary.bin")
        with self.assertRaises(ValueError):
            self.store.write("binary.bin", ["a"], binary, [None])
        unsupported = self.store.read("utf16.txt")
        self.assertEqual(unsupported.kind, "unsupported")
        utf16_before = self.raw("utf16.txt")
        with self.assertRaises(ValueError):
            self.store.write("utf16.txt", ["a"], unsupported, [None])
        self.assertEqual(self.raw("utf16.txt"), utf16_before)
        self.assertEqual(self.raw("binary.bin"), (FIXTURES / "binary.bin").read_bytes())
        self.assertEqual(self.raw("lf.txt"), b"alpha\nbeta\ngamma\n")

    def test_write_resolves_through_policy(self) -> None:
        tf = self.store.read("lf.txt")
        for rel, rule in (
            (".git/config", "protected"),
            (".env", "secret_file"),
            ("/abs", "relative_only"),
        ):
            with self.subTest(rel=rel):
                with self.assertRaises(PolicyRefusal) as caught:
                    self.store.write(rel, ["x"], tf, [None])
                self.assertEqual(caught.exception.rule, rule)
                with self.assertRaises(PolicyRefusal):
                    self.store.write_new(rel, "x", "\n")
                with self.assertRaises(PolicyRefusal):
                    self.store.delete(rel)
        self.assertFalse((self.root / ".git").exists())
        self.assertFalse((self.root / ".env").exists())

    def test_write_is_atomic_no_tmp_left(self) -> None:
        tf = self.store.read("lf.txt")
        calls: list[tuple[Path, Path]] = []
        real = os.replace

        def spy(src: Any, dst: Any) -> None:
            calls.append((Path(src), Path(dst)))
            # The temporary file holds the complete new content before the move.
            self.assertEqual(Path(src).read_bytes(), b"alpha\nBETA\ngamma\n")
            self.assertEqual(self.raw("lf.txt"), b"alpha\nbeta\ngamma\n")
            real(src, dst)

        with mock.patch.object(fileops.os, "replace", spy):
            self.store.write("lf.txt", ["alpha", "BETA", "gamma"], tf, [0, None, 2])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0].name, "lf.txt.ulak-tmp")
        self.assertEqual(calls[0][0].parent, calls[0][1].parent)
        self.assertEqual(self.raw("lf.txt"), b"alpha\nBETA\ngamma\n")
        self.assertEqual(self.leftovers(), [])

    def test_failed_move_leaves_original_and_no_tmp(self) -> None:
        tf = self.store.read("lf.txt")

        def fail(src: Any, dst: Any) -> None:
            raise OSError(errno.EIO, "simulated")

        with mock.patch.object(fileops.os, "replace", fail), self.assertRaises(OSError):
            self.store.write("lf.txt", ["x"], tf, [None])
        self.assertEqual(self.raw("lf.txt"), b"alpha\nbeta\ngamma\n")
        self.assertEqual(self.leftovers(), [])

    @unittest.skipIf(sys.platform == "win32", "POSIX mode bits")
    def test_mode_bits_copied(self) -> None:
        os.chmod(self.root / "lf.txt", 0o750)
        tf = self.store.read("lf.txt")
        self.store.write("lf.txt", ["x"], tf, [None])
        self.assertEqual(stat.S_IMODE(os.stat(self.root / "lf.txt").st_mode), 0o750)

    def test_write_through_symlink_keeps_link(self) -> None:
        symlink_or_skip(self, "lf.txt", self.root / "link.txt")
        tf = self.store.read("link.txt")
        self.store.write("link.txt", ["x"], tf, [None])
        self.assertTrue((self.root / "link.txt").is_symlink())
        self.assertEqual(self.raw("lf.txt"), b"x\n")

    def test_write_new_uses_requested_newline(self) -> None:
        new = self.store.write_new("new/dir/a.txt", "one\ntwo\r\nthree", "\r\n")
        self.assertEqual(self.raw("new/dir/a.txt"), b"one\r\ntwo\r\nthree\r\n")
        self.assertEqual(
            (new.path, new.encoding, new.bom, new.eol), ("new/dir/a.txt", "utf-8", False, "\r\n")
        )
        self.store.write_new("b.txt", "one\r\ntwo\n", "\n")
        self.assertEqual(self.raw("b.txt"), b"one\ntwo\n")
        self.store.write_new("c.txt", "çok güzel", "\n")
        self.assertEqual(self.raw("c.txt"), "çok güzel\n".encode())
        self.store.write_new("d.txt", "", "\n")
        self.assertEqual(self.raw("d.txt"), b"")
        with self.assertRaises(ValueError):
            self.store.write_new("e.txt", "x", "\r")  # type: ignore[arg-type]
        self.assertFalse((self.root / "e.txt").exists())
        self.assertEqual(self.leftovers(), [])

    def test_write_new_unencodable_text_refused(self) -> None:
        with self.assertRaises(TextFileError) as caught:
            self.store.write_new("s.txt", "a\ud800b", "\n")
        self.assertEqual(caught.exception.reason, "encoding_error")
        self.assertFalse((self.root / "s.txt").exists())

    def test_delete(self) -> None:
        self.store.delete("lf.txt")
        self.assertFalse((self.root / "lf.txt").exists())
        self.assertIsNone(self.store.sha256_of("lf.txt"))
        with self.assertRaises(FileNotFoundError):
            self.store.delete("lf.txt")


class RefusalTests(TextFileTestCase):
    def _replace_raising(self, reason: str, cause: BaseException) -> Any:
        def fake(src: Any, dst: Any) -> None:
            raise FileOpError("simulated", reason=reason, hint="hint text") from cause  # type: ignore[arg-type]

        return mock.patch.object(fileops, "replace", fake)

    def test_locked_is_reported_as_file_in_use(self) -> None:
        tf = self.store.read("lf.txt")
        with (
            self._replace_raising("locked", _permission_error(32, two_paths=True)),
            self.assertRaises(TextFileError) as caught,
        ):
            self.store.write("lf.txt", ["x"], tf, [None])
        self.assertEqual(caught.exception.reason, "file_in_use")
        self.assertIsInstance(caught.exception.__cause__, FileOpError)
        self.assertTrue(caught.exception.hint)
        self.assertEqual(self.raw("lf.txt"), b"alpha\nbeta\ngamma\n")
        self.assertEqual(self.leftovers(), [])

    def test_access_denied_on_move_is_file_in_use(self) -> None:
        tf = self.store.read("lf.txt")
        with (
            self._replace_raising("access_denied", _permission_error(5, two_paths=True)),
            self.assertRaises(TextFileError) as caught,
        ):
            self.store.write("lf.txt", ["x"], tf, [None])
        self.assertEqual(caught.exception.reason, "file_in_use")

    def test_read_only_reported(self) -> None:
        tf = self.store.read("lf.txt")
        with (
            self._replace_raising("read_only", _permission_error(5, two_paths=True)),
            self.assertRaises(TextFileError) as caught,
        ):
            self.store.write("lf.txt", ["x"], tf, [None])
        self.assertEqual(caught.exception.reason, "read_only")
        self.assertEqual(caught.exception.hint, "hint text")

    def test_tmp_creation_denied_is_access_denied(self) -> None:
        tf = self.store.read("lf.txt")
        error = FileOpError("simulated", reason="access_denied", hint=fileops.ACCESS_DENIED_HINT)

        def fake(path: Any, data: bytes, *, mode: int | None = None) -> None:
            raise error from _permission_error(5, two_paths=False)

        with (
            mock.patch.object(textfile_module, "atomic_write_bytes", fake),
            self.assertRaises(TextFileError) as caught,
        ):
            self.store.write("lf.txt", ["x"], tf, [None])
        self.assertEqual(caught.exception.reason, "access_denied")
        self.assertIn("Controlled Folder Access", caught.exception.hint or "")

    def test_delete_in_use_is_retried_then_reported(self) -> None:
        calls = []

        def busy(path: Any) -> None:
            calls.append(path)
            raise _permission_error(32, two_paths=False)

        with (
            mock.patch.object(textfile_module.os, "unlink", busy),
            self.assertRaises(TextFileError) as caught,
        ):
            self.store.delete("lf.txt")
        self.assertEqual(caught.exception.reason, "file_in_use")
        self.assertEqual(len(calls), fileops.RETRY_ATTEMPTS)
        self.assertEqual(self.sleep.call_count, fileops.RETRY_ATTEMPTS - 1)
        self.assertTrue((self.root / "lf.txt").exists())

    def test_delete_winerror_5_read_only_reported_at_once(self) -> None:
        calls = []

        def denied(path: Any) -> None:
            calls.append(path)
            raise _permission_error(5, two_paths=False)

        with (
            mock.patch.object(textfile_module.os, "unlink", denied),
            mock.patch.object(fileops, "_is_read_only", return_value=True),
            self.assertRaises(TextFileError) as caught,
        ):
            self.store.delete("lf.txt")
        self.assertEqual(caught.exception.reason, "read_only")
        self.assertEqual(caught.exception.hint, fileops.READ_ONLY_HINT)
        self.assertEqual(len(calls), 1)
        self.sleep.assert_not_called()

    def test_delete_winerror_5_retried_then_access_denied(self) -> None:
        calls = []

        def denied(path: Any) -> None:
            calls.append(path)
            raise _permission_error(5, two_paths=False)

        with (
            mock.patch.object(textfile_module.os, "unlink", denied),
            self.assertRaises(TextFileError) as caught,
        ):
            self.store.delete("lf.txt")
        self.assertEqual(caught.exception.reason, "access_denied")
        self.assertIn("Controlled Folder Access", caught.exception.hint or "")
        self.assertEqual(len(calls), fileops.RETRY_ATTEMPTS)
        self.assertEqual(self.sleep.call_count, fileops.RETRY_ATTEMPTS - 1)
        self.assertTrue((self.root / "lf.txt").exists())

    def test_delete_permission_error_without_winerror_is_access_denied(self) -> None:
        def denied(path: Any) -> None:
            raise PermissionError(errno.EACCES, "Permission denied", str(path))

        with (
            mock.patch.object(textfile_module.os, "unlink", denied),
            self.assertRaises(TextFileError) as caught,
        ):
            self.store.delete("lf.txt")
        self.assertEqual(caught.exception.reason, "access_denied")
        self.assertIsInstance(caught.exception.__cause__, PermissionError)
        self.sleep.assert_not_called()

    @unittest.skipUnless(_posix_permissions_apply(), "POSIX mode bits, not root")
    def test_delete_in_read_only_directory_is_access_denied_posix(self) -> None:
        self.put("ro/f.txt", b"x\n")
        directory = self.root / "ro"
        directory.chmod(0o555)
        self.addCleanup(directory.chmod, 0o755)
        with self.assertRaises(TextFileError) as caught:
            self.store.delete("ro/f.txt")
        self.assertEqual(caught.exception.reason, "access_denied")
        self.assertTrue((directory / "f.txt").exists())
        tf = self.store.read("ro/f.txt")
        with self.assertRaises(TextFileError) as caught:
            self.store.write("ro/f.txt", ["y"], tf, [None])
        self.assertEqual(caught.exception.reason, "access_denied")

    def test_delete_directory_is_not_retried(self) -> None:
        (self.root / "sub").mkdir()
        with self.assertRaises(OSError) as caught:
            self.store.delete("sub")
        self.assertNotIsInstance(caught.exception, TextFileError)
        calls = []

        def windows_unlink(path: Any) -> None:
            # DeleteFileW on a directory: ERROR_ACCESS_DENIED.
            calls.append(path)
            raise _permission_error(5, two_paths=False)

        with (
            mock.patch.object(textfile_module.os, "unlink", windows_unlink),
            self.assertRaises(PermissionError) as caught,
        ):
            self.store.delete("sub")
        self.assertNotIsInstance(caught.exception, TextFileError)
        self.assertEqual(len(calls), 1)
        self.sleep.assert_not_called()
        self.assertTrue((self.root / "sub").is_dir())

    def test_access_denied_on_move_of_new_file_is_access_denied(self) -> None:
        with (
            self._replace_raising("access_denied", _permission_error(5, two_paths=True)),
            self.assertRaises(TextFileError) as caught,
        ):
            self.store.write_new("new/created.txt", "x", "\n")
        self.assertEqual(caught.exception.reason, "access_denied")
        self.assertFalse((self.root / "new" / "created.txt").exists())

    def test_delete_retry_succeeds(self) -> None:
        real = os.unlink
        errors = [_permission_error(32, two_paths=False)]

        def flaky(path: Any) -> None:
            if errors:
                raise errors.pop()
            real(path)

        with mock.patch.object(textfile_module.os, "unlink", flaky):
            self.store.delete("lf.txt")
        self.assertFalse((self.root / "lf.txt").exists())

    def test_error_pickles(self) -> None:
        error = TextFileError("message", reason="file_in_use", hint="close it")
        copy = pickle.loads(pickle.dumps(error))
        self.assertIsInstance(copy, TextFileError)
        self.assertEqual(
            (str(copy), copy.reason, copy.hint), ("message", "file_in_use", "close it")
        )

    @unittest.skipUnless(sys.platform == "win32", "Windows share modes")
    def test_file_in_use_retry_windows(self) -> None:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        create_file = kernel32.CreateFileW
        create_file.argtypes = (
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        )
        create_file.restype = wintypes.HANDLE
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = (wintypes.HANDLE,)
        close_handle.restype = wintypes.BOOL
        generic_read = 0x80000000
        open_existing = 3
        file_attribute_normal = 0x80
        invalid_handle = wintypes.HANDLE(-1).value

        tf = self.store.read("lf.txt")
        path = str(self.root / "lf.txt")
        handle = create_file(
            path, generic_read, 0, None, open_existing, file_attribute_normal, None
        )
        if handle in (None, invalid_handle):
            self.fail(f"CreateFileW failed: {ctypes.get_last_error()}")
        try:
            with self.assertRaises(TextFileError) as caught:
                self.store.write("lf.txt", ["changed"], tf, [None])
            self.assertEqual(caught.exception.reason, "file_in_use")
            # fileops.replace retried before giving up.
            self.assertEqual(self.sleep.call_count, fileops.RETRY_ATTEMPTS - 1)
            with self.assertRaises(TextFileError) as caught:
                self.store.read("lf.txt")
            self.assertEqual(caught.exception.reason, "file_in_use")
        finally:
            close_handle(handle)
        self.assertEqual(self.raw("lf.txt"), b"alpha\nbeta\ngamma\n")
        self.assertEqual(self.leftovers(), [])
        self.store.write("lf.txt", ["changed"], tf, [None])
        self.assertEqual(self.raw("lf.txt"), b"changed\n")


if __name__ == "__main__":
    unittest.main()

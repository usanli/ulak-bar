from __future__ import annotations

import errno
import os
import pickle
import stat
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests.support.tempdir import TemporaryDirectory
from ulak.core.types import UlakError
from ulak.platform import fileops
from ulak.platform.fileops import FileOpError, atomic_write_bytes, replace


def _permission_error(winerror: int) -> PermissionError:
    """A PermissionError that carries `winerror` on every platform."""
    if sys.platform == "win32":
        return PermissionError(None, "simulated", None, winerror)
    error = PermissionError(errno.EACCES, "simulated")
    error.winerror = winerror
    return error


class _FlakyReplace:
    """Stands in for os.replace: raises the given errors first, then replaces."""

    def __init__(self, errors: list[BaseException]) -> None:
        self.errors = list(errors)
        self.calls = 0
        self.real = os.replace

    def __call__(self, src: Any, dst: Any) -> None:
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        self.real(src, dst)


class FileOpsTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        sleeper = mock.patch.object(fileops, "_sleep")
        self.sleep = sleeper.start()
        self.addCleanup(sleeper.stop)

    def make(self, name: str, data: bytes) -> Path:
        path = self.dir / name
        path.write_bytes(data)
        return path


class ReplaceTests(FileOpsTestCase):
    def test_replace_overwrites(self) -> None:
        src = self.make("a.txt", b"new\r\n")
        dst = self.make("b.txt", b"old\n")
        replace(src, dst)
        self.assertEqual(dst.read_bytes(), b"new\r\n")
        self.assertFalse(src.exists())

    def test_replace_creates_missing_target(self) -> None:
        src = self.make("a.txt", b"x")
        dst = self.dir / "new.txt"
        replace(src, dst)
        self.assertEqual(dst.read_bytes(), b"x")

    def test_replace_retries_on_permission_error(self) -> None:
        src = self.make("a.txt", b"new")
        dst = self.make("b.txt", b"old")
        flaky = _FlakyReplace([_permission_error(32), _permission_error(32)])
        with mock.patch("os.replace", flaky):
            replace(src, dst)
        self.assertEqual(flaky.calls, 3)
        self.assertEqual(self.sleep.call_count, 2)
        self.assertEqual(dst.read_bytes(), b"new")

    def test_replace_retries_on_winerror_5(self) -> None:
        src = self.make("a.txt", b"new")
        dst = self.make("b.txt", b"old")
        flaky = _FlakyReplace([_permission_error(5)])
        with mock.patch("os.replace", flaky):
            replace(src, dst)
        self.assertEqual(flaky.calls, 2)
        self.assertEqual(dst.read_bytes(), b"new")

    def test_retry_schedule_is_ten_attempts_over_about_two_seconds(self) -> None:
        src = self.make("a.txt", b"new")
        dst = self.make("b.txt", b"old")
        flaky = _FlakyReplace([_permission_error(32) for _ in range(50)])
        with mock.patch("os.replace", flaky), self.assertRaises(FileOpError) as caught:
            replace(src, dst)
        self.assertEqual(flaky.calls, fileops.RETRY_ATTEMPTS)
        self.assertEqual(fileops.RETRY_ATTEMPTS, 10)
        waited = sum(call.args[0] for call in self.sleep.call_args_list)
        self.assertGreaterEqual(waited, 1.5)
        self.assertLessEqual(waited, 2.5)
        self.assertEqual(caught.exception.reason, "locked")
        self.assertIsInstance(caught.exception, UlakError)
        self.assertIn("b.txt", str(caught.exception))
        # Nothing moved: the source is still there for the caller to clean up.
        self.assertEqual(dst.read_bytes(), b"old")
        self.assertTrue(src.exists())

    def test_exhausted_winerror_5_reports_access_denied(self) -> None:
        src = self.make("a.txt", b"new")
        dst = self.make("b.txt", b"old")
        flaky = _FlakyReplace([_permission_error(5) for _ in range(50)])
        with mock.patch("os.replace", flaky), self.assertRaises(FileOpError) as caught:
            replace(src, dst)
        self.assertEqual(caught.exception.reason, "access_denied")
        self.assertIn("Controlled Folder Access", caught.exception.hint or "")

    def test_permission_error_without_winerror_is_not_retried(self) -> None:
        src = self.make("a.txt", b"new")
        dst = self.make("b.txt", b"old")
        flaky = _FlakyReplace([PermissionError(errno.EACCES, "denied")])
        with mock.patch("os.replace", flaky), self.assertRaises(PermissionError):
            replace(src, dst)
        self.assertEqual(flaky.calls, 1)
        self.sleep.assert_not_called()

    def test_other_os_error_is_not_retried(self) -> None:
        src = self.make("a.txt", b"new")
        dst = self.make("b.txt", b"old")
        flaky = _FlakyReplace([OSError(errno.EXDEV, "cross-device")])
        with mock.patch("os.replace", flaky), self.assertRaises(OSError):
            replace(src, dst)
        self.assertEqual(flaky.calls, 1)

    def test_read_only_attribute_checked_before_retry(self) -> None:
        src = self.make("a.txt", b"new")
        dst = self.make("b.txt", b"old")
        flaky = _FlakyReplace([_permission_error(5) for _ in range(50)])
        with (
            mock.patch("os.replace", flaky),
            mock.patch.object(fileops, "_is_read_only", return_value=True),
            self.assertRaises(FileOpError) as caught,
        ):
            replace(src, dst)
        self.assertEqual(caught.exception.reason, "read_only")
        self.assertEqual(flaky.calls, 1)
        self.sleep.assert_not_called()

    @unittest.skipUnless(sys.platform == "win32", "FILE_ATTRIBUTE_READONLY is a Windows attribute")
    def test_replace_reports_read_only(self) -> None:
        src = self.make("a.txt", b"new")
        dst = self.make("b.txt", b"old")
        os.chmod(dst, stat.S_IREAD)
        self.addCleanup(os.chmod, dst, stat.S_IREAD | stat.S_IWRITE)
        with self.assertRaises(FileOpError) as caught:
            replace(src, dst)
        self.assertEqual(caught.exception.reason, "read_only")
        self.assertIn("b.txt", str(caught.exception))
        self.assertEqual(dst.read_bytes(), b"old")

    def test_error_pickles_with_reason_and_hint(self) -> None:
        error = FileOpError("cannot write x", reason="access_denied", hint="a hint")
        copy = pickle.loads(pickle.dumps(error))
        self.assertIsInstance(copy, FileOpError)
        self.assertEqual(str(copy), "cannot write x")
        self.assertEqual(copy.reason, "access_denied")
        self.assertEqual(copy.hint, "a hint")


class AtomicWriteTests(FileOpsTestCase):
    def leftovers(self) -> list[str]:
        return sorted(p.name for p in self.dir.iterdir() if p.name.endswith(".ulak-tmp"))

    def test_atomic_write_no_tmp_left(self) -> None:
        target = self.dir / "state.json"
        atomic_write_bytes(target, b"{}\r\n")
        atomic_write_bytes(target, b'{"a": 1}\n')
        self.assertEqual(target.read_bytes(), b'{"a": 1}\n')
        self.assertEqual(self.leftovers(), [])
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["state.json"])

    def test_atomic_write_bytes_exact(self) -> None:
        data = "şğü\r\nx\n".encode() + bytes(range(256))
        target = self.dir / "b.bin"
        atomic_write_bytes(target, data)
        self.assertEqual(target.read_bytes(), data)

    def test_atomic_write_empty(self) -> None:
        target = self.make("e.txt", b"old")
        atomic_write_bytes(target, b"")
        self.assertEqual(target.read_bytes(), b"")

    def test_atomic_write_uses_replace_helper(self) -> None:
        target = self.dir / "t.txt"
        with mock.patch.object(fileops, "replace", wraps=fileops.replace) as spy:
            atomic_write_bytes(target, b"x")
        spy.assert_called_once_with(self.dir / "t.txt.ulak-tmp", target)

    def test_failed_replace_removes_tmp_and_keeps_old_content(self) -> None:
        target = self.make("state.json", b'{"old": true}')
        flaky = _FlakyReplace([OSError(errno.EIO, "simulated")])
        with mock.patch("os.replace", flaky), self.assertRaises(OSError):
            atomic_write_bytes(target, b'{"new": true}')
        self.assertEqual(target.read_bytes(), b'{"old": true}')
        self.assertEqual(self.leftovers(), [])

    def test_failed_write_removes_tmp(self) -> None:
        target = self.make("t.txt", b"old")
        failing_fsync = mock.patch("os.fsync", side_effect=OSError(errno.EIO, "disk"))
        with failing_fsync, self.assertRaises(OSError):
            atomic_write_bytes(target, b"new")
        self.assertEqual(target.read_bytes(), b"old")
        self.assertEqual(self.leftovers(), [])

    def test_file_with_the_tmp_name_is_left_alone(self) -> None:
        # The name may belong to a file of the user's (no snapshot covers
        # it), so another temporary name is used instead of deleting it.
        existing = self.make("t.txt.ulak-tmp", b"not ours")
        if sys.platform != "win32":
            os.chmod(existing, 0o444)
        target = self.dir / "t.txt"
        atomic_write_bytes(target, b"fresh")
        self.assertEqual(target.read_bytes(), b"fresh")
        self.assertEqual(existing.read_bytes(), b"not ours")
        self.assertEqual(self.leftovers(), ["t.txt.ulak-tmp"])

    def test_directory_with_the_tmp_name_is_left_alone(self) -> None:
        (self.dir / "t.txt.ulak-tmp").mkdir()
        target = self.dir / "t.txt"
        atomic_write_bytes(target, b"fresh")
        self.assertEqual(target.read_bytes(), b"fresh")
        self.assertTrue((self.dir / "t.txt.ulak-tmp").is_dir())

    def test_tmp_creation_denied_reports_access_denied(self) -> None:
        target = self.dir / "t.txt"
        real_open = os.open

        def deny(path: Any, flags: int, mode: int = 0o777, **kwargs: Any) -> int:
            if str(path).endswith(".ulak-tmp"):
                raise PermissionError(errno.EACCES, "denied", str(path))
            return real_open(path, flags, mode, **kwargs)

        with mock.patch("os.open", deny), self.assertRaises(FileOpError) as caught:
            atomic_write_bytes(target, b"x")
        self.assertEqual(caught.exception.reason, "access_denied")
        self.assertIn("Controlled Folder Access", caught.exception.hint or "")
        self.assertIn("t.txt", str(caught.exception))
        self.assertIsInstance(caught.exception.__cause__, PermissionError)
        self.assertFalse(target.exists())

    @unittest.skipIf(sys.platform == "win32", "POSIX mode bits")
    def test_mode_bits_copied_from_existing_target(self) -> None:
        target = self.make("run.sh", b"#!/bin/sh\n")
        os.chmod(target, 0o750)
        atomic_write_bytes(target, b"#!/bin/sh\necho hi\n")
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o750)

    @unittest.skipIf(sys.platform == "win32", "POSIX mode bits")
    def test_read_only_target_mode_kept(self) -> None:
        target = self.make("ro.txt", b"old")
        os.chmod(target, 0o444)
        atomic_write_bytes(target, b"new")
        self.assertEqual(target.read_bytes(), b"new")
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o444)

    @unittest.skipIf(sys.platform == "win32", "POSIX mode bits")
    def test_new_file_gets_umask_default_mode(self) -> None:
        old = os.umask(0o022)
        try:
            target = self.dir / "new.txt"
            atomic_write_bytes(target, b"x")
        finally:
            os.umask(old)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)

    def test_accepts_str_path(self) -> None:
        target = self.dir / "s.txt"
        atomic_write_bytes(str(target), b"x")
        self.assertEqual(target.read_bytes(), b"x")


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

import os
import stat
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests.support.tempdir import TemporaryDirectory
from ulak.core.types import UlakError
from ulak.platform import secretstore
from ulak.platform.secretstore import (
    SecretStoreError,
    protect,
    read_protected,
    unprotect,
    write_protected,
)

# Built at run time so that no complete token-like literal sits in the repository.
_FAKE_SECRET = ("ghp_" + "a1" * 18).encode("ascii")
_PAYLOAD = '{"access_token": "' + _FAKE_SECRET.decode("ascii") + '", "note": "şğıüöç"}\r\n'


class SecretStoreTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)


class RoundTripTests(SecretStoreTestCase):
    def test_roundtrip(self) -> None:
        data = _PAYLOAD.encode("utf-8") + bytes(range(256))
        self.assertEqual(unprotect(protect(data)), data)
        path = self.dir / "redaction-map.json"
        write_protected(path, data)
        self.assertEqual(read_protected(path), data)

    def test_roundtrip_empty(self) -> None:
        self.assertEqual(unprotect(protect(b"")), b"")
        path = self.dir / "empty.bin"
        write_protected(path, b"")
        self.assertEqual(read_protected(path), b"")

    def test_overwrite_replaces_content(self) -> None:
        path = self.dir / "token-cache.json"
        write_protected(path, b"first")
        write_protected(path, b"second")
        self.assertEqual(read_protected(path), b"second")

    def test_no_tmp_left(self) -> None:
        path = self.dir / "token-cache.json"
        write_protected(path, b"x")
        write_protected(path, b"y")
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["token-cache.json"])

    def test_creates_missing_parent_directory(self) -> None:
        path = self.dir / "m365copilot" / "token-cache.json"
        write_protected(path, b"x")
        self.assertEqual(read_protected(path), b"x")

    def test_missing_file_raises_file_not_found(self) -> None:
        with self.assertRaises(FileNotFoundError):
            read_protected(self.dir / "absent.json")

    def test_error_class(self) -> None:
        self.assertTrue(issubclass(SecretStoreError, UlakError))

    @unittest.skipIf(sys.platform == "win32", "identity only off Windows")
    def test_identity_off_windows(self) -> None:
        data = _PAYLOAD.encode("utf-8")
        self.assertEqual(protect(data), data)
        self.assertEqual(unprotect(data), data)
        path = self.dir / "map.json"
        write_protected(path, data)
        self.assertEqual(path.read_bytes(), data)


@unittest.skipIf(sys.platform == "win32", "POSIX file modes")
class PosixModeTests(SecretStoreTestCase):
    def setUp(self) -> None:
        super().setUp()
        old = os.umask(0o022)
        self.addCleanup(os.umask, old)

    def mode(self, path: Path) -> int:
        return stat.S_IMODE(path.stat().st_mode)

    def test_file_mode_0600(self) -> None:
        path = self.dir / "token-cache.json"
        write_protected(path, _PAYLOAD.encode("utf-8"))
        self.assertEqual(self.mode(path), 0o600)

    def test_overwriting_wider_file_narrows_mode(self) -> None:
        path = self.dir / "token-cache.json"
        path.write_bytes(b"old")
        os.chmod(path, 0o644)
        write_protected(path, b"new")
        self.assertEqual(self.mode(path), 0o600)
        self.assertEqual(read_protected(path), b"new")

    def test_mode_0600_even_with_permissive_umask(self) -> None:
        os.umask(0)
        path = self.dir / "map.json"
        write_protected(path, b"x")
        self.assertEqual(self.mode(path), 0o600)

    def test_created_0600_before_any_byte_is_written(self) -> None:
        real_open = os.open
        opened: list[tuple[str, int]] = []

        def spy_open(path: Any, flags: int, mode: int = 0o777, **kwargs: Any) -> int:
            opened.append((str(path), mode))
            return real_open(path, flags, mode, **kwargs)

        def no_chmod(*args: Any, **kwargs: Any) -> None:
            raise AssertionError("chmod after creation is not allowed")

        path = self.dir / "map.json"
        with mock.patch("os.open", spy_open), mock.patch("os.chmod", no_chmod):
            write_protected(path, b"secret bytes")
        created = [mode for name, mode in opened if name.startswith(str(path))]
        self.assertTrue(created, opened)
        self.assertEqual(created, [0o600] * len(created))
        self.assertEqual(self.mode(path), 0o600)

    def test_new_parent_directory_is_private(self) -> None:
        path = self.dir / "m365copilot" / "token-cache.json"
        write_protected(path, b"x")
        self.assertEqual(self.mode(path.parent), 0o700)

    def test_existing_parent_directory_mode_untouched(self) -> None:
        parent = self.dir / "session"
        parent.mkdir(mode=0o755)
        write_protected(parent / "redaction-map.json", b"x")
        self.assertEqual(self.mode(parent), 0o755)


@unittest.skipUnless(sys.platform == "win32", "DPAPI is Windows only")
class DpapiTests(SecretStoreTestCase):
    def test_dpapi_roundtrip(self) -> None:
        data = _PAYLOAD.encode("utf-8")
        blob = protect(data)
        self.assertNotEqual(blob, data)
        self.assertNotIn(_FAKE_SECRET, blob)
        self.assertEqual(unprotect(blob), data)
        path = self.dir / "token-cache.json"
        write_protected(path, data)
        self.assertNotIn(_FAKE_SECRET, path.read_bytes())
        self.assertEqual(read_protected(path), data)

    def test_dpapi_large_payload(self) -> None:
        data = os.urandom(1 << 20)
        self.assertEqual(unprotect(protect(data)), data)

    def test_dpapi_rejects_garbage(self) -> None:
        with self.assertRaises(SecretStoreError) as caught:
            unprotect(b"this is not a DPAPI blob")
        self.assertIn("CryptUnprotectData", str(caught.exception))

    def test_dpapi_rejects_tampered_blob(self) -> None:
        blob = bytearray(protect(b"value"))
        blob[-1] ^= 0xFF
        with self.assertRaises(SecretStoreError):
            unprotect(bytes(blob))


class ModuleShapeTests(unittest.TestCase):
    def test_public_names(self) -> None:
        for name in ("protect", "unprotect", "write_protected", "read_protected"):
            self.assertTrue(callable(getattr(secretstore, name)), name)


if __name__ == "__main__":
    unittest.main()

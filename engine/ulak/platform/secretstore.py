"""Protection at rest for the redaction map and the Chat API token cache.

On Windows the bytes are encrypted with DPAPI in user scope
(CryptProtectData through ctypes). Assumption (not verified here): only the
same Windows user can decrypt them, normally only on the same machine;
roaming profiles or domain credential roaming may let the same user decrypt
them on another machine. Elsewhere `protect` and `unprotect` return the
bytes unchanged and the protection is the file mode 0600, which
`write_protected` sets when it creates the file, before any byte is
written. The file is written atomically through `fileops`, so it is never
seen half written and never exists with a wider mode.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from ulak.core.types import UlakError
from ulak.platform.fileops import atomic_write_bytes

FILE_MODE = 0o600
DIR_MODE = 0o700


class SecretStoreError(UlakError):
    """DPAPI refused to protect or unprotect; the message names the call and the error code."""


if sys.platform == "win32":
    import ctypes
    import functools
    from ctypes import wintypes
    from typing import Any

    _CRYPTPROTECT_UI_FORBIDDEN = 0x1
    _DESCRIPTION = "ulak"

    class _DataBlob(ctypes.Structure):
        _fields_ = [
            ("cbData", wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_char)),
        ]

    _PBLOB = ctypes.POINTER(_DataBlob)

    class _Dpapi:
        """The three Win32 functions with argtypes and restype declared.

        Private WinDLL instances keep these declarations away from
        ctypes.windll, which other code may use with its own argtypes.
        """

        def __init__(self) -> None:
            crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

            self.protect: Any = crypt32.CryptProtectData
            self.protect.argtypes = [
                _PBLOB,  # pDataIn
                wintypes.LPCWSTR,  # szDataDescr
                _PBLOB,  # pOptionalEntropy
                ctypes.c_void_p,  # pvReserved
                ctypes.c_void_p,  # pPromptStruct
                wintypes.DWORD,  # dwFlags
                _PBLOB,  # pDataOut
            ]
            self.protect.restype = wintypes.BOOL

            self.unprotect: Any = crypt32.CryptUnprotectData
            self.unprotect.argtypes = [
                _PBLOB,  # pDataIn
                ctypes.POINTER(wintypes.LPWSTR),  # ppszDataDescr
                _PBLOB,  # pOptionalEntropy
                ctypes.c_void_p,  # pvReserved
                ctypes.c_void_p,  # pPromptStruct
                wintypes.DWORD,  # dwFlags
                _PBLOB,  # pDataOut
            ]
            self.unprotect.restype = wintypes.BOOL

            self.local_free: Any = kernel32.LocalFree
            self.local_free.argtypes = [wintypes.HLOCAL]
            self.local_free.restype = wintypes.HLOCAL

    @functools.lru_cache(maxsize=1)
    def _dpapi() -> _Dpapi:
        return _Dpapi()

    def _run(name: str, data: bytes) -> bytes:
        api = _dpapi()
        size = len(data)
        # A zero-length ctypes array has no address; DPAPI reads cbData bytes only.
        buffer = (ctypes.c_char * max(size, 1))()
        ctypes.memmove(buffer, data, size)
        blob_in = _DataBlob(size, ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
        blob_out = _DataBlob()
        try:
            if name == "CryptProtectData":
                ok = api.protect(
                    ctypes.byref(blob_in),
                    _DESCRIPTION,
                    None,
                    None,
                    None,
                    _CRYPTPROTECT_UI_FORBIDDEN,
                    ctypes.byref(blob_out),
                )
            else:
                ok = api.unprotect(
                    ctypes.byref(blob_in),
                    None,
                    None,
                    None,
                    None,
                    _CRYPTPROTECT_UI_FORBIDDEN,
                    ctypes.byref(blob_out),
                )
            if not ok:
                code = ctypes.get_last_error()
                raise SecretStoreError(
                    f"{name} failed (Windows error {code}); a file protected by another "
                    "Windows user or on another machine cannot be read"
                )
            if not blob_out.cbData:
                return b""
            return ctypes.string_at(blob_out.pbData, blob_out.cbData)
        finally:
            ctypes.memset(buffer, 0, max(size, 1))
            if blob_out.pbData:
                api.local_free(ctypes.cast(blob_out.pbData, ctypes.c_void_p))


def protect(data: bytes) -> bytes:
    """DPAPI user-scope encryption on Windows; the bytes unchanged elsewhere."""
    if sys.platform == "win32":
        return _run("CryptProtectData", data)
    return data


def unprotect(data: bytes) -> bytes:
    """Reverse of `protect`. Raises SecretStoreError when DPAPI refuses the blob."""
    if sys.platform == "win32":
        return _run("CryptUnprotectData", data)
    return data


def write_protected(path: str | os.PathLike[str], data: bytes) -> None:
    """Protect `data` and write it atomically to `path` with mode 0600.

    A missing parent directory is created with mode 0700 (POSIX). The
    temporary file is created with mode 0600 before any byte is written,
    so the secret never exists in a file that others can read.
    """
    target = Path(path)
    target.parent.mkdir(mode=DIR_MODE, parents=True, exist_ok=True)
    atomic_write_bytes(target, protect(data), mode=FILE_MODE)


def read_protected(path: str | os.PathLike[str]) -> bytes:
    """Read and unprotect a file written by `write_protected`.

    Raises FileNotFoundError when the file does not exist and
    SecretStoreError when DPAPI cannot decrypt it.
    """
    return unprotect(Path(path).read_bytes())

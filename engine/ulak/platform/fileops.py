"""Atomic file replacement with the retry and diagnosis rules of DESIGN 7.5.

`replace` moves a finished temporary file over its target. On Windows a
target that another program (an editor, an indexer, a sync client, an
antivirus scan) holds open makes `os.replace` fail with a sharing
violation (winerror 32) or access denied (winerror 5) for a short time, so
the move is retried. A target with FILE_ATTRIBUTE_READONLY fails the same
way but never recovers, so it is reported at once as `read_only`.

`retry_while_busy` is that retry loop for any operation on one path;
`TextFileStore.delete` uses it for `os.unlink`. `read_open_error` asks
Windows why a file could not be opened for reading, which `open()` does
not tell.

`atomic_write_bytes` writes `<name>.ulak-tmp` next to the target, flushes
and fsyncs it, and moves it with `replace`. Readers therefore see either
the old bytes or the new bytes, never a partial file. It is used for edited
project files, `state.json`, the outline cache and the secret store. When
something already has that name it is left alone (it may be the user's,
and no snapshot holds it) and `<name>.<8 hex digits>.ulak-tmp` is used.
"""

from __future__ import annotations

import functools
import os
import secrets
import stat
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal, TypeAlias

from ulak.core.types import UlakError

FileOpReason: TypeAlias = Literal["read_only", "access_denied", "locked"]

TMP_SUFFIX = ".ulak-tmp"
_TMP_ATTEMPTS = 8  # temporary names tried before giving up

# Ten attempts with nine pauses of 0.22 s: about two seconds in total.
RETRY_ATTEMPTS = 10
RETRY_DELAY_S = 0.22

# Windows error codes that are retried: ERROR_SHARING_VIOLATION and
# ERROR_ACCESS_DENIED. Both are transient while another process has the
# target open without FILE_SHARE_DELETE.
_RETRY_WINERRORS = (32, 5)

ACCESS_DENIED_HINT = (
    "On Windows, Controlled Folder Access (Windows Security, Ransomware protection) "
    "blocks programs that are not on its allow list from writing to protected "
    "folders such as Documents and Desktop; ask for python.exe to be allowed or "
    "move the project to a folder outside the protected ones. Elsewhere, check "
    "that the directory is writable by your user."
)
LOCKED_HINT = (
    "Another program has the file open. Close it in the editor or other program, "
    "or wait for a sync client or antivirus scan to finish, then try again."
)
READ_ONLY_HINT = "Clear the read-only attribute of the file (Properties, or attrib -r) and retry."


class FileOpError(UlakError):
    """A file could not be written; `.reason` names why and `.hint` says what to do.

    Reasons: `read_only` (the target has FILE_ATTRIBUTE_READONLY),
    `access_denied` (the temporary file could not be created, or access
    stayed denied after every retry), `locked` (the target stayed in use by
    another program after every retry).
    """

    def __init__(self, message: str, *, reason: FileOpReason, hint: str | None = None) -> None:
        super().__init__(message)
        self.reason: FileOpReason = reason
        self.hint = hint

    def __reduce__(self) -> tuple[Any, ...]:
        # Keyword-only arguments are not in self.args; rebuild like PolicyRefusal.
        return (
            functools.partial(type(self), reason=self.reason, hint=self.hint),
            self.args,
            self.__dict__,
        )


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


def _is_read_only(path: str | os.PathLike[str]) -> bool:
    """True when the Windows FILE_ATTRIBUTE_READONLY bit is set on `path`."""
    try:
        attributes = getattr(os.stat(path), "st_file_attributes", 0)
    except OSError:
        return False
    return bool(attributes & stat.FILE_ATTRIBUTE_READONLY)


def retry_while_busy(operation: Callable[[], None], target: Path, action: str) -> None:
    """Run `operation` on `target`, retrying while Windows reports `target` busy.

    Only PermissionError with winerror 32 or 5 is retried, and not when
    `target` is a directory; any other error is raised unchanged. Raises
    FileOpError with reason `read_only` when the target carries
    FILE_ATTRIBUTE_READONLY, or `locked` / `access_denied` when every
    attempt failed. Messages read "cannot <action> <target>: ...".
    `replace` and `TextFileStore.delete` share this loop.
    """
    for attempt in range(1, RETRY_ATTEMPTS + 1):
        try:
            operation()
            return
        except PermissionError as error:
            winerror = getattr(error, "winerror", None)
            if winerror not in _RETRY_WINERRORS or os.path.isdir(target):
                raise
            if _is_read_only(target):
                raise FileOpError(
                    f"cannot {action} {os.fspath(target)}: the file is read-only",
                    reason="read_only",
                    hint=READ_ONLY_HINT,
                ) from error
            if attempt == RETRY_ATTEMPTS:
                if winerror == 32:
                    raise FileOpError(
                        f"cannot {action} {os.fspath(target)}: the file is in use by another "
                        f"program (still locked after {RETRY_ATTEMPTS} attempts)",
                        reason="locked",
                        hint=LOCKED_HINT,
                    ) from error
                raise FileOpError(
                    f"cannot {action} {os.fspath(target)}: access denied "
                    f"(still denied after {RETRY_ATTEMPTS} attempts)",
                    reason="access_denied",
                    hint=ACCESS_DENIED_HINT,
                ) from error
            _sleep(RETRY_DELAY_S)


def replace(src: Path, dst: Path) -> None:
    """Move `src` over `dst` atomically, retrying while Windows reports the target busy.

    The retry and diagnosis rules are those of `retry_while_busy`. `src` is
    left in place on failure.
    """
    retry_while_busy(lambda: os.replace(src, dst), dst, "write")


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _GENERIC_READ = 0x80000000
    # FILE_SHARE_READ | FILE_SHARE_WRITE, so this open fails when open() did.
    # Assumption (from the CPython and C runtime sources, not run on Windows
    # here): open() calls _wopen, whose default share mode _SH_DENYNO is this.
    _SHARE_LIKE_OPEN = 0x1 | 0x2
    _OPEN_EXISTING = 3
    _FILE_ATTRIBUTE_NORMAL = 0x80
    _INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value

    @functools.lru_cache(maxsize=1)
    def _kernel32() -> tuple[Any, Any]:
        """CreateFileW and CloseHandle from a private WinDLL with declared types."""
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        create_file: Any = kernel32.CreateFileW
        create_file.argtypes = [
            wintypes.LPCWSTR,  # lpFileName
            wintypes.DWORD,  # dwDesiredAccess
            wintypes.DWORD,  # dwShareMode
            ctypes.c_void_p,  # lpSecurityAttributes
            wintypes.DWORD,  # dwCreationDisposition
            wintypes.DWORD,  # dwFlagsAndAttributes
            wintypes.HANDLE,  # hTemplateFile
        ]
        create_file.restype = wintypes.HANDLE
        close_handle: Any = kernel32.CloseHandle
        close_handle.argtypes = [wintypes.HANDLE]
        close_handle.restype = wintypes.BOOL
        return create_file, close_handle

    def read_open_error(path: Path) -> int | None:
        """The Windows error code for opening `path` to read, or 0 when it opens now.

        `open()` on Windows goes through the C runtime, which turns a
        sharing violation (another program holds the file open without read
        sharing) into errno EACCES and drops the Windows error code. This
        asks CreateFileW directly, with the same share mode, so that 32
        (ERROR_SHARING_VIOLATION) tells a file in use from 5
        (ERROR_ACCESS_DENIED).
        """
        create_file, close_handle = _kernel32()
        handle = create_file(
            os.fspath(path),
            _GENERIC_READ,
            _SHARE_LIKE_OPEN,
            None,
            _OPEN_EXISTING,
            _FILE_ATTRIBUTE_NORMAL,
            None,
        )
        if handle is None or handle == _INVALID_HANDLE_VALUE:
            return int(ctypes.get_last_error())
        close_handle(handle)
        return 0

else:

    def read_open_error(path: Path) -> int | None:
        """None: only Windows hides why a file could not be opened (see the Windows variant)."""
        return None


def _create_tmp(target: Path, mode: int) -> tuple[Path, int]:
    """Create a new temporary file next to `target`; its path and descriptor.

    Nothing that exists is removed or overwritten: the name is taken with
    O_EXCL, and a name in use gives way to one with a random part.
    """
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    tmp = target.with_name(target.name + TMP_SUFFIX)
    for _ in range(_TMP_ATTEMPTS):
        try:
            return tmp, os.open(tmp, flags, mode)
        except FileExistsError:
            pass
        except PermissionError as error:
            if not tmp.exists():
                raise FileOpError(
                    f"cannot create the temporary file {os.fspath(tmp)}: access denied",
                    reason="access_denied",
                    hint=ACCESS_DENIED_HINT,
                ) from error
            # Windows: a directory or a file being deleted holds the name.
        tmp = target.with_name(f"{target.name}.{secrets.token_hex(4)}{TMP_SUFFIX}")
    raise FileOpError(
        f"cannot create a temporary file next to {os.fspath(target)}: every name tried exists",
        reason="access_denied",
        hint=ACCESS_DENIED_HINT,
    )


def _fsync_dir(directory: Path) -> None:
    """Persist the rename on POSIX; best effort, Windows has no directory fsync."""
    if sys.platform == "win32":
        return
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def atomic_write_bytes(
    path: str | os.PathLike[str], data: bytes, *, mode: int | None = None
) -> None:
    """Write `data` to `path` through `<name>.ulak-tmp` and `replace`.

    On POSIX the new file gets the mode bits of the existing target, or the
    umask default (0o666 minus umask) for a new one. With `mode`, the
    temporary file is created with exactly that mode before any byte is
    written, whatever the target had (the secret store passes 0o600); on
    Windows `mode` only decides the read-only attribute, as in os.open.
    The temporary file is removed when anything fails.
    """
    target = Path(path)

    wanted: int | None = mode
    if wanted is None and sys.platform != "win32":
        try:
            wanted = stat.S_IMODE(os.stat(target).st_mode)
        except FileNotFoundError:
            wanted = None

    tmp, fd = _create_tmp(target, 0o666 if mode is None else mode)
    try:
        try:
            if sys.platform != "win32" and wanted is not None:
                os.fchmod(fd, wanted)
            handle = os.fdopen(fd, "wb")
        except BaseException:
            os.close(fd)
            raise
        with handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    _fsync_dir(target.parent)

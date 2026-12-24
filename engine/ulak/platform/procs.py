"""Process tree termination and the Windows console code page (DESIGN.md 10.3).

`kill_tree(pid)` ends a command started by `CommandRunner` together with
every process it started:

- POSIX: the runner starts the command with `start_new_session=True`, so
  the command's pid is also its process group id. `kill_tree` sends
  SIGTERM to the group, waits up to `grace_s` seconds for the group to
  empty, then sends SIGKILL to whatever is left. Only a pid started that
  way may be passed: the group id is taken to be the pid.
- Windows: `taskkill /T /F /PID <pid>` ends the process and its
  descendants at once. Assumption (not verified on Windows): /T follows
  parent process ids, so it has to run while the command's process still
  exists, and descendants of a process that already exited are not found. When taskkill fails and the caller can
  tell that the process is still running, TerminateProcess (os.kill) ends
  at least the process itself.

`ProcessJob.attach(pid)` (Windows) puts a process into a new job object;
every process it starts afterwards joins the job, and `terminate()` ends
them all, also after the first process exited, which taskkill /T cannot.
Assumption (documented Win32 behaviour, not run here): AssignProcessToJobObject
works for a process that is already in a job on Windows 8 and later (nested
jobs); when it fails, `attach` returns None and only `kill_tree` is used. A
process the command starts in the moment between its start and `attach`
is not in the job.

`console_codepage()` answers which code page a Windows console program
most likely used for its output: `GetConsoleOutputCP()`, or `GetOEMCP()`
when that returns 0 because no console is attached. It is None on every
other platform.

`app_control_code(error)` tells whether a failed program start is
application control refusing it (Windows errors 1260 and 4551, DESIGN.md
3.2), and `app_control_note(error)` is the text the clipboard tools and the
command runner add to their error message in that case. The CLI prints the
request for IT (`ulak.cli.commands_setup.app_control_lines`).
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable

# Seconds between SIGTERM and SIGKILL (DESIGN.md 10.3).
KILL_GRACE_S = 3.0
_POLL_S = 0.05
# Upper bound for taskkill itself; it normally returns within a second.
_TASKKILL_TIMEOUT_S = 30.0

# Windows error codes of a CreateProcess that application control refused.
# 1260 is ERROR_ACCESS_DISABLED_BY_POLICY, "This program is blocked by group
# policy. For more information, contact your system administrator."
# (docs/verified-facts.md). Assumption: AppLocker and Software Restriction
# Policies refuse a program with 1260; not observed on a managed laptop.
# Assumption: 4551, ERROR_SYSTEM_INTEGRITY_POLICY_VIOLATION, is what App
# Control for Business (WDAC) gives; not observed on a managed laptop.
APP_CONTROL_WINERRORS = frozenset({1260, 4551})


def app_control_code(error: BaseException) -> int | None:
    """The Windows error code when `error` says application control blocked a program.

    Read from the `winerror` attribute only, never from the message, which
    is in the language of Windows. ulak's own errors for a failed start
    (`ClipboardError`, `CommandStartError`) carry the attribute as well.
    """
    code = getattr(error, "winerror", None)
    if isinstance(code, int) and not isinstance(code, bool) and code in APP_CONTROL_WINERRORS:
        return code
    return None


def app_control_note(error: BaseException) -> str:
    """The suffix naming application control for an error `app_control_code` knows, else ""."""
    code = app_control_code(error)
    if code is None:
        return ""
    return (
        f" (Windows error {code}: application control blocks this program; the request "
        'for IT is in docs/install-windows.md, "Application control blocks a program")'
    )


def start_error_code(error: OSError) -> int | None:
    """The `winerror` of a failed program start, None when there is none (POSIX)."""
    code = getattr(error, "winerror", None)
    return code if isinstance(code, int) and not isinstance(code, bool) else None


def kill_tree(
    pid: int,
    *,
    grace_s: float = KILL_GRACE_S,
    poll: Callable[[], int | None] | None = None,
) -> None:
    """End process `pid` and its descendants; never raises for a missing process.

    `poll` is the leader's `Popen.poll`, when the caller has one. On POSIX
    it reaps the leader as soon as it exits, so that a zombie leader does not
    keep the group alive for the whole grace period; on Windows it tells
    whether the fallback TerminateProcess is needed.
    """
    if pid <= 0:
        return
    if sys.platform == "win32":
        _kill_tree_windows(pid, poll)
    else:
        _kill_tree_posix(pid, grace_s, poll)


if sys.platform != "win32":
    # Defined only off Windows: os.killpg, os.getpgrp and SIGKILL do not exist there.

    def _kill_tree_posix(pid: int, grace_s: float, poll: Callable[[], int | None] | None) -> None:
        if pid == os.getpgrp():
            # Never signal our own group; the pid was not started in a new session.
            return
        if not _signal_group(pid, signal.SIGTERM):
            return
        deadline = time.monotonic() + max(grace_s, 0.0)
        while True:
            if poll is not None:
                poll()
            if not _group_exists(pid):
                return
            if time.monotonic() >= deadline:
                break
            time.sleep(_POLL_S)
        _signal_group(pid, signal.SIGKILL)
        if poll is not None:
            poll()

    def _signal_group(pgid: int, sig: int) -> bool:
        """Send `sig` to group `pgid`; False when the group no longer exists."""
        try:
            os.killpg(pgid, sig)
        except ProcessLookupError:
            return False
        except PermissionError:
            # A pid that was reused by another user's process; leave it alone.
            return False
        return True

    def _group_exists(pgid: int) -> bool:
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True


class ProcessJob:
    """A Windows job object holding a command's process tree; see the module docstring."""

    def __init__(self, handle: int) -> None:
        self._handle: int | None = handle

    @classmethod
    def attach(cls, pid: int) -> ProcessJob | None:
        """A new job holding process `pid`; None off Windows or when Windows refuses."""
        handle = _job_for(pid)
        return None if handle is None else cls(handle)

    def terminate(self) -> None:
        """End every process in the job; never raises."""
        if self._handle is not None:
            _terminate_job(self._handle)

    def close(self) -> None:
        """Release the job's handle (the processes in it keep running)."""
        handle, self._handle = self._handle, None
        if handle is not None:
            _close_handle(handle)


def _taskkill_path() -> str:
    system_root = os.environ.get("SystemRoot") or os.environ.get("windir") or ""
    if system_root:
        candidate = os.path.join(system_root, "System32", "taskkill.exe")
        if os.path.isfile(candidate):
            return candidate
    return "taskkill.exe"


def _kill_tree_windows(pid: int, poll: Callable[[], int | None] | None) -> None:
    returncode: int | None = None
    try:
        completed = subprocess.run(
            [_taskkill_path(), "/T", "/F", "/PID", str(pid)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=_TASKKILL_TIMEOUT_S,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        returncode = completed.returncode
    except (OSError, subprocess.SubprocessError):
        returncode = None
    if returncode == 0 or poll is None:
        return
    # While the caller's Popen object holds the process handle, Windows does
    # not reuse the pid, so this cannot hit an unrelated process.
    if poll() is None:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass


if sys.platform == "win32":
    import ctypes
    import functools
    from ctypes import wintypes
    from typing import Any

    # OpenProcess rights AssignProcessToJobObject needs.
    _PROCESS_SET_QUOTA = 0x0100
    _PROCESS_TERMINATE = 0x0001

    @functools.lru_cache(maxsize=1)
    def _job_functions() -> dict[str, Any]:
        """The kernel32 functions for job objects, with declared types."""
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        def declare(name: str, argtypes: list[Any], restype: Any) -> Any:
            function: Any = getattr(kernel32, name)
            function.argtypes = argtypes
            function.restype = restype
            return function

        return {
            "CreateJobObjectW": declare(
                "CreateJobObjectW", [wintypes.LPVOID, wintypes.LPCWSTR], wintypes.HANDLE
            ),
            "OpenProcess": declare(
                "OpenProcess", [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE
            ),
            "AssignProcessToJobObject": declare(
                "AssignProcessToJobObject", [wintypes.HANDLE, wintypes.HANDLE], wintypes.BOOL
            ),
            "TerminateJobObject": declare(
                "TerminateJobObject", [wintypes.HANDLE, wintypes.UINT], wintypes.BOOL
            ),
            "CloseHandle": declare("CloseHandle", [wintypes.HANDLE], wintypes.BOOL),
        }

    def _job_for(pid: int) -> int | None:
        try:
            functions = _job_functions()
            job = functions["CreateJobObjectW"](None, None)
            if not job:
                return None
            process = functions["OpenProcess"](_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, pid)
            if not process:
                functions["CloseHandle"](job)
                return None
            try:
                assigned = functions["AssignProcessToJobObject"](job, process)
            finally:
                functions["CloseHandle"](process)
            if not assigned:
                functions["CloseHandle"](job)
                return None
            return int(job)
        except (OSError, AttributeError):
            return None

    def _terminate_job(handle: int) -> None:
        try:
            _job_functions()["TerminateJobObject"](handle, 1)
        except (OSError, AttributeError):
            pass

    def _close_handle(handle: int) -> None:
        try:
            _job_functions()["CloseHandle"](handle)
        except (OSError, AttributeError):
            pass

    @functools.lru_cache(maxsize=1)
    def _codepage_functions() -> tuple[Any, Any]:
        """GetConsoleOutputCP and GetOEMCP from a private WinDLL with declared types."""
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        get_console_output_cp: Any = kernel32.GetConsoleOutputCP
        get_console_output_cp.argtypes = []
        get_console_output_cp.restype = ctypes.c_uint
        get_oemcp: Any = kernel32.GetOEMCP
        get_oemcp.argtypes = []
        get_oemcp.restype = ctypes.c_uint
        return get_console_output_cp, get_oemcp

    def console_codepage() -> int | None:
        """The console output code page, or the OEM code page without a console."""
        try:
            get_console_output_cp, get_oemcp = _codepage_functions()
            codepage = int(get_console_output_cp())
            if codepage == 0:
                codepage = int(get_oemcp())
        except (OSError, AttributeError):
            return None
        return codepage or None

else:

    def console_codepage() -> int | None:
        """None: console code pages exist only on Windows."""
        return None

    def _job_for(pid: int) -> int | None:
        """None: job objects exist only on Windows."""
        return None

    def _terminate_job(handle: int) -> None:
        """Nothing to do off Windows."""

    def _close_handle(handle: int) -> None:
        """Nothing to do off Windows."""

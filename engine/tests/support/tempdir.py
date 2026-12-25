"""The temporary directory every test uses.

`TemporaryDirectory` is `tempfile.TemporaryDirectory` with one change: when
its cleanup fails with an error Windows reports while another process
still has something open or is still adding entries in the tree, the
cleanup is tried again, `fileops.RETRY_ATTEMPTS` times with
`fileops.RETRY_DELAY_S` between attempts (the schedule ulak uses for a busy
target). The errors retried are those whose `winerror` is

- 145 ERROR_DIR_NOT_EMPTY: an entry appeared after the directory was
  listed, or a deleted file is still pending deletion because another
  handle (an antivirus scan, an indexer, a sync client) has it open;
- 32 ERROR_SHARING_VIOLATION and 5 ERROR_ACCESS_DENIED: a file or
  directory is still open in another process, or a child process that
  is ending still has its working directory in the tree.

Why: the first Python 3.14 run on Windows failed twelve unrelated tests
in `TemporaryDirectory.cleanup` with WinError 145, and a golden scenario
listed a file named `REDACTION-MAP.JSON.tmp` that was gone when read.
ulak never writes that name, and no test left a descriptor or a child
process open in the directory (checked on macOS for every affected
module), so another process was working in the fresh directories.

What is not hidden: an error without `winerror` (every POSIX error) and a
Windows error outside the three codes are raised unchanged at the first
attempt, so cleanup on Linux and macOS behaves exactly as before. When
the transient error persists through every attempt, `CleanupError` is
raised naming the entries still in the tree, so a handle ulak keeps open
fails the test and says which file it is. `ignore_cleanup_errors=True`
keeps its standard meaning (nothing raised, nothing retried).
"""

from __future__ import annotations

import os
import tempfile
import time

from ulak.platform.fileops import RETRY_ATTEMPTS, RETRY_DELAY_S

__all__ = [
    "TRANSIENT_WINERRORS",
    "CleanupError",
    "TemporaryDirectory",
    "is_transient",
    "wait_before_retry",
]

# ERROR_ACCESS_DENIED, ERROR_SHARING_VIOLATION, ERROR_DIR_NOT_EMPTY.
TRANSIENT_WINERRORS = frozenset({5, 32, 145})

# Entries named in a CleanupError message at most.
_NAMES_SHOWN = 20


class CleanupError(OSError):
    """A temporary directory could not be removed after every attempt."""


# Taken when the module is imported: a test that patches `time.sleep` and
# stops the patch only after a temporary directory's cleanup (cleanups run
# last in, first out) must not turn the retry wait into no wait at all.
# Tests of this module patch `_sleep` instead.
_time_sleep = time.sleep


def _sleep(seconds: float) -> None:
    _time_sleep(seconds)


def wait_before_retry() -> None:
    """Wait `fileops.RETRY_DELAY_S` before the next attempt (also used by golden)."""
    _sleep(RETRY_DELAY_S)


def is_transient(error: BaseException) -> bool:
    """True for an OSError whose `winerror` is in TRANSIENT_WINERRORS."""
    return isinstance(error, OSError) and getattr(error, "winerror", None) in TRANSIENT_WINERRORS


def _left_over(path: str) -> list[str]:
    """Everything still under `path`, relative, with forward slashes."""
    names: list[str] = []
    for current, dirs, files in os.walk(path):
        dirs.sort()
        for name in [*dirs, *sorted(files)]:
            names.append(os.path.relpath(os.path.join(current, name), path).replace(os.sep, "/"))
    return names


class TemporaryDirectory(tempfile.TemporaryDirectory[str]):
    """`tempfile.TemporaryDirectory` whose cleanup retries transient Windows errors."""

    def cleanup(self) -> None:
        for attempt in range(1, RETRY_ATTEMPTS + 1):
            try:
                # The base cleanup runs again while the directory exists.
                super().cleanup()
                return
            except OSError as error:
                if not is_transient(error):
                    raise
                if attempt == RETRY_ATTEMPTS:
                    left = _left_over(self.name)
                    shown = ", ".join(left[:_NAMES_SHOWN]) or "nothing listed"
                    if len(left) > _NAMES_SHOWN:
                        shown += f" and {len(left) - _NAMES_SHOWN} more"
                    raise CleanupError(
                        f"cannot remove the temporary directory {self.name} after "
                        f"{RETRY_ATTEMPTS} attempts ({error}); still there: {shown}"
                    ) from error
                wait_before_retry()

from __future__ import annotations

import contextlib
import errno
import os
import stat
import sys
from collections.abc import Iterator, Sequence
from typing import Any, NoReturn, TextIO, cast

_YELLOW = "\x1b[33m"
_RESET = "\x1b[0m"


def color_enabled() -> bool:
    """Colour is off unless the environment variable ULAK_COLOR is 1."""
    return os.environ.get("ULAK_COLOR") == "1"


def say(text: str) -> None:
    """Print one line to the current stdout."""
    print(text, file=sys.stdout)


def warn(text: str) -> None:
    """Print one line to the current stderr, in yellow when colour is enabled."""
    if color_enabled():
        text = f"{_YELLOW}{text}{_RESET}"
    print(text, file=sys.stderr)


def discard_output() -> None:
    """Point stdout and stderr at the null device after a broken pipe.

    The pattern of the Python documentation (signal module, "Note on
    SIGPIPE"): what is still buffered goes nowhere, so the flush at
    interpreter exit cannot raise BrokenPipeError again. Streams without
    a file descriptor (tests) are left alone.
    """
    try:
        null = os.open(os.devnull, os.O_WRONLY)
    except OSError:
        return
    try:
        for stream in (sys.stdout, sys.stderr):
            try:
                os.dup2(null, stream.fileno())
            except (OSError, ValueError, AttributeError):
                pass
    finally:
        os.close(null)


# ERROR_NO_DATA ("The pipe is being closed"): what WriteFile reports on a
# pipe whose reader has gone. The C runtime turns it into errno EINVAL.
_ERROR_NO_DATA = 232


def _as_broken_pipe(error: OSError) -> OSError:
    """BrokenPipeError for the error of a closed Windows pipe; any other error unchanged."""
    if error.errno == errno.EINVAL or getattr(error, "winerror", None) == _ERROR_NO_DATA:
        return BrokenPipeError(errno.EPIPE, "the reader of the pipe has gone")
    return error


class ClosedStdoutPipe(Exception):
    """Stop the invocation without a command or argparse treating it as file I/O."""


class PipeStdout:
    """Standard output on a Windows pipe: a closed pipe raises BrokenPipeError.

    On Windows a write to a pipe whose reader has gone (`ulak log | more`
    quit early) fails with EINVAL, not EPIPE. Only this stream's own
    `write` and `flush` convert that error, so the same errno raised by a
    file ulak reads or writes stays an error that names the file.
    With abort_on_broken_pipe, ClosedStdoutPipe bypasses command OSError
    handlers and argparse's silent OSError handling. Everything else
    comes from the wrapped stream.
    """

    def __init__(self, stream: TextIO, *, abort_on_broken_pipe: bool = False) -> None:
        self.stream = stream
        self.abort_on_broken_pipe = abort_on_broken_pipe

    def _raise_output_error(self, error: OSError) -> NoReturn:
        converted = _as_broken_pipe(error)
        if self.abort_on_broken_pipe and isinstance(converted, BrokenPipeError):
            # OSError handlers report file errors, and argparse swallows them.
            # Neither should intercept a closed stdout at the CLI boundary.
            raise ClosedStdoutPipe from error
        raise converted from error

    def write(self, text: str) -> int:
        try:
            return self.stream.write(text)
        except OSError as error:
            self._raise_output_error(error)

    def flush(self) -> None:
        try:
            self.stream.flush()
        except OSError as error:
            self._raise_output_error(error)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.stream, name)


def _windows_pipe(stream: object, platform: str) -> bool:
    """True when `stream` is a pipe and the platform is Windows."""
    if platform != "win32" or isinstance(stream, PipeStdout):
        return False
    try:
        fileno = getattr(stream, "fileno", None)
        if not callable(fileno):
            return False
        return stat.S_ISFIFO(os.fstat(fileno()).st_mode)
    except (OSError, ValueError):
        return False


@contextlib.contextmanager
def windows_pipe_stdout(*, abort_on_broken_pipe: bool = False) -> Iterator[None]:
    """While the block runs, a closed stdout pipe on Windows raises BrokenPipeError.

    Standard output that is a terminal, a file or not Windows is left as
    it is. The original stream is put back at the end. At the CLI boundary,
    abort_on_broken_pipe uses ClosedStdoutPipe instead of BrokenPipeError.
    """
    original = sys.stdout
    if not _windows_pipe(original, sys.platform):
        yield
        return
    wrapper = cast(TextIO, PipeStdout(original, abort_on_broken_pipe=abort_on_broken_pipe))
    sys.stdout = wrapper
    try:
        yield
    finally:
        if sys.stdout is wrapper:
            sys.stdout = original


def flush_stdout() -> None:
    """Flush standard output now, so a closed pipe fails here, not at exit.

    The interpreter's own flush at exit would print "Exception ignored"
    and exit 120. A closed stream (ValueError) has nothing to flush.
    """
    flush = getattr(sys.stdout, "flush", None)
    if callable(flush):
        with contextlib.suppress(ValueError):
            flush()


def format_table(rows: Sequence[Sequence[str]]) -> list[str]:
    """Align columns with two spaces between them; trailing spaces are removed."""
    if not rows:
        return []
    columns = max(len(row) for row in rows)
    widths = [0] * columns
    for row in rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))
    lines: list[str] = []
    for row in rows:
        cells = [cell.ljust(widths[index]) for index, cell in enumerate(row)]
        lines.append("  ".join(cells).rstrip())
    return lines


def table(rows: Sequence[Sequence[str]]) -> None:
    """Print rows as an aligned table."""
    for line in format_table(rows):
        say(line)

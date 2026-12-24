"""Clipboard access per platform (DESIGN.md 8.8, ADR 0008).

`system_clipboard(env)` picks the implementation for this machine:

- Windows: `ctypes` against user32 and kernel32 (`win32`). Every function
  is loaded from a private `WinDLL(..., use_last_error=True)` with
  `argtypes` and `restype` declared, so 64-bit handles are never cut to
  32 bits. `OpenClipboard` gets the handle of a hidden window (a `STATIC`
  window without WS_VISIBLE), because `SetClipboardData` fails after
  `OpenClipboard(NULL)`, and is retried for 500 ms in 10 ms steps while
  another program holds the clipboard. Writing converts line endings to
  CR LF and hands a GMEM_MOVEABLE block with UTF-16LE text and a final NUL
  to `SetClipboardData`; after that call succeeds the block belongs to
  the system and is not freed. Reading returns "" when no
  CF_UNICODETEXT is available, reads up to the first NUL and turns CR LF
  into LF. `sequence()` is `GetClipboardSequenceNumber`.
- Windows fallback (`powershell_fallback = true`, used when the ctypes
  setup raises): `powershell.exe` with cmdlets only, because Constrained
  Language Mode forbids .NET method calls: `Get-Clipboard -Raw` piped to
  `Out-File -Encoding utf8` and `Set-Clipboard -Value (Get-Content -Raw
  -Encoding UTF8 ...)`, both through a temporary file so that the console
  code page never touches the text. The BOM Windows PowerShell 5.1 writes
  is stripped.
- macOS: `pbpaste` and `pbcopy` with LC_CTYPE and LC_ALL set to
  en_US.UTF-8 in the child environment.
- Linux and other POSIX systems: with WAYLAND_DISPLAY set and wl-copy and
  wl-paste installed, `wl-paste -n -t text` and `wl-copy`; else with
  DISPLAY set, `xclip -selection clipboard`, else `xsel --clipboard`.
  An xclip read first lists the offered targets (`-t TARGETS -o`) and
  reads text only when a text target is listed: the xclip process that
  owns an image answers a text read with the image bytes (measured
  2026-10-26, docs/RISKS.md row 45). xclip output that is not UTF-8 or
  holds a NUL also counts as no text, so the reply polling never sees
  binary data. The other tools' output is decoded with replacement
  characters, so a reply with one bad byte is not lost.
  wl-copy and xclip fork and keep serving the selection, so a writer's
  stdout goes to DEVNULL and its stderr to a temporary file, never to a
  pipe (a captured pipe would stay open and block). wl-clipboard needs a
  compositor with a seat; without one its message is reported with the
  fix, not read as an empty clipboard. Without a display and with ULAK_OSC52=1, writing sends the OSC
  52 escape sequence to the terminal; reading is not possible that way.

`FileClipboard(path)` (`[backends.clipboard] file`, `--clipboard-file`)
and `MemoryClipboard()` work everywhere.

Errors are `ClipboardError`, a `BackendError`: the step machine stays in
AWAITING_REPLY. `ClipboardUnavailable` means no implementation fits this
machine. No message ever contains clipboard text, because the clipboard
may hold a password the user copied for something else. When a clipboard
program cannot be started, the error keeps the program as `filename` and
the Windows error code as `winerror` (None elsewhere), and the message
names application control for the codes it uses (`procs.app_control_note`),
so that the CLI can print the request for IT.
"""

from __future__ import annotations

import base64
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Protocol, runtime_checkable

from ulak.core.types import BackendError
from ulak.platform import procs
from ulak.platform.fileops import atomic_write_bytes

__all__ = [
    "Clipboard",
    "ClipboardError",
    "ClipboardUnavailable",
    "CommandClipboard",
    "FileClipboard",
    "MemoryClipboard",
    "Osc52Clipboard",
    "PowerShellClipboard",
    "empty_clipboard_message",
    "run_writer",
    "system_clipboard",
    "tool_detail",
]

# Seconds a clipboard tool may take before the call is abandoned.
COMMAND_TIMEOUT_S = 10.0
# powershell.exe can take several seconds to start on a managed laptop.
POWERSHELL_TIMEOUT_S = 30.0
# OpenClipboard is retried this long while another program holds the clipboard.
OPEN_RETRY_S = 0.5
OPEN_RETRY_STEP_S = 0.01

_UTF8_LOCALE = "en_US.UTF-8"
_BOM = b"\xef\xbb\xbf"
_FALLBACK_HINT = (
    "use --clipboard-file PATH (or [backends.clipboard] file) instead, or work without a "
    "clipboard: `ulak next --print` shows the request, `ulak apply --stdin` takes the "
    "reply, then `ulak next` prepares the next request"
)
# Error output of a reading tool whose clipboard is simply empty.
# Measured 2026-10-26 in Docker (Debian 13; docs/verified-facts.md): on an
# empty clipboard `xclip -o` 0.13 exits 1 with "Error: target STRING not
# available" ("target image/png not available" with -t image/png);
# wl-paste 2.2.1 exits 1 with "Nothing is copied", and with "Clipboard
# content is not available as requested type "text"" when the clipboard
# holds no text; `xsel --output` 1.2.1 prints nothing and exits 0. "No
# selection" and "No suitable type of content copied" were not seen with
# wl-clipboard 2.2.1 and stay for other versions. A different message
# makes an empty clipboard a ClipboardError instead of "".
_EMPTY_MARKERS = ("nothing is copied", "no selection", "not available", "no suitable type")
# The X11 targets that carry text. `xclip -t TARGETS -o` lists what the
# selection owner offers; with none of these offered there is no text.
TEXT_TARGETS = frozenset(
    {"UTF8_STRING", "STRING", "TEXT", "text/plain", "text/plain;charset=utf-8"}
)
# What wl-clipboard prints when the compositor offers no seat, as
# weston --backend=headless does (measured with weston 14.0.2): every
# wl-copy and wl-paste call fails with it.
_NO_SEAT_MARKER = "does not seem to implement seat"
_NO_SEAT_HINT = (
    "wl-clipboard needs a Wayland compositor with a seat, and a headless one such as "
    "weston --backend=headless has none; run ulak in a desktop session, or unset "
    "WAYLAND_DISPLAY in an X11 session (DISPLAY set) so that ulak uses {fallback}"
)


def empty_clipboard_message(detail: str) -> bool:
    """True when a reading tool's error line only says the clipboard is empty."""
    lowered = detail.lower()
    return any(marker in lowered for marker in _EMPTY_MARKERS)


def tool_detail(detail: str, fallback: str = "xclip or xsel") -> str:
    """A tool's error line for a ClipboardError, with the fix for a missing Wayland seat.

    `fallback` names the X11 tools the caller would use instead: the
    image clipboard supports only xclip, the text clipboard xclip and xsel.
    """
    if _NO_SEAT_MARKER in detail.lower():
        return f"{detail}; {_NO_SEAT_HINT.format(fallback=fallback)}"
    return detail


def run_writer(
    argv: Sequence[str],
    data: bytes,
    *,
    env: Mapping[str, str] | None = None,
    timeout: float = COMMAND_TIMEOUT_S,
) -> tuple[int, str]:
    """Run a clipboard writing tool; (exit code, first line of its error output).

    `data` goes to stdin. stdout goes to DEVNULL and stderr to an unnamed
    temporary file, never to a pipe: xclip and wl-copy fork a process
    that keeps serving the selection and inherits both, so a pipe stays
    open until that process ends and the call waits for `timeout`
    (measured 2026-10-26: xclip 0.13 and wl-copy 2.2.1 hold captured
    pipes, xsel 1.2.1 does not). Raises subprocess.TimeoutExpired and
    OSError as subprocess.run does.
    """
    with tempfile.TemporaryFile() as errors:
        completed = subprocess.run(
            list(argv),
            input=data,
            stdout=subprocess.DEVNULL,
            stderr=errors,
            env=env,
            timeout=timeout,
            check=False,
        )
        errors.seek(0)
        return completed.returncode, _first_line(errors.read(4096))


class ClipboardError(BackendError):
    """The clipboard could not be read or written; the message never holds clipboard text.

    `filename` is the clipboard program that could not be started and
    `winerror` the Windows error code of that start; both are None for
    every other failure.
    """

    filename: str | None = None
    winerror: int | None = None


class ClipboardUnavailable(ClipboardError):
    """No clipboard implementation works on this machine; the message names the fix."""


@runtime_checkable
class Clipboard(Protocol):
    """Plain-text clipboard (DESIGN.md 8.8)."""

    # "win32", "powershell", "pbcopy", "wl-clipboard", "xclip", "xsel", "osc52", "file", "memory"
    name: str

    def read_text(self) -> str:
        """The text on the clipboard; "" when it holds no text."""
        ...

    def write_text(self, text: str) -> None:
        """Replace the clipboard content with `text`."""
        ...

    def clear(self) -> None:
        """Leave the clipboard without text."""
        ...

    def sequence(self) -> int | None:
        """A number that changes whenever the clipboard changes (Windows); None elsewhere."""
        ...


def _to_lf(text: str) -> str:
    return text.replace("\r\n", "\n")


def _to_crlf(text: str) -> str:
    return _to_lf(text).replace("\n", "\r\n")


def _utf8(text: str, name: str) -> bytes:
    """`text` as UTF-8; a ClipboardError (never naming the text) when it cannot be encoded.

    A lone surrogate (from a POSIX argv byte or a file name decoded with
    surrogateescape) has no UTF-8 form. ClipboardTransport makes its text
    encodable before writing, so this guards other callers.
    """
    try:
        return text.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ClipboardError(
            f"{name}: the text holds a character UTF-8 cannot encode (a lone surrogate "
            f"at offset {exc.start}); nothing was written"
        ) from None


def _tool_text(data: bytes) -> str:
    """A tool's error output as text: UTF-8, else the console code page (Windows).

    Windows PowerShell 5.1 writes redirected error output in the console
    (OEM) code page, so a Turkish message or a profile path with Turkish
    letters is not UTF-8 (M1.F audit; DESIGN.md 10.3 decodes command
    output the same way).
    """
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    codepage = procs.console_codepage()
    if codepage and codepage != 65001:
        try:
            return data.decode(f"cp{codepage}", errors="replace")
        except LookupError:
            pass
    return data.decode("utf-8", errors="replace")


def _first_line(data: bytes | None, limit: int = 200) -> str:
    """The first non-empty line of a tool's error output, shortened."""
    if not data:
        return ""
    for line in _tool_text(data).splitlines():
        line = line.strip()
        if line:
            return line[:limit]
    return ""


def _start_failure(what: str, program: str, exc: OSError) -> ClipboardError:
    """The ClipboardError for a clipboard program that could not be started."""
    error = ClipboardError(
        f"{what}: cannot run {program}: {exc.strerror or exc}{procs.app_control_note(exc)}"
    )
    error.filename = program
    error.winerror = procs.start_error_code(exc)
    return error


class MemoryClipboard(Clipboard):
    """A clipboard held in memory, for tests. Text is kept exactly as written."""

    name = "memory"

    def __init__(self, text: str = "") -> None:
        self._text = text

    def read_text(self) -> str:
        return self._text

    def write_text(self, text: str) -> None:
        self._text = text

    def clear(self) -> None:
        self._text = ""

    def sequence(self) -> int | None:
        return None


class FileClipboard(Clipboard):
    """A file used as the clipboard (`--clipboard-file`; tests, SSH sessions).

    The file holds UTF-8. Reading strips a BOM that an editor added and
    keeps line endings as they are; a missing file is an empty clipboard.
    Writing replaces the file atomically (fileops) with UTF-8 without BOM,
    creating missing parent directories.
    """

    name = "file"

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)

    def read_text(self) -> str:
        try:
            data = self.path.read_bytes()
        except FileNotFoundError:
            return ""
        except OSError as exc:
            raise ClipboardError(
                f"cannot read the clipboard file {self.path}: {exc.strerror or exc}"
            ) from None
        try:
            return data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ClipboardError(
                f"the clipboard file {self.path} is not UTF-8 (invalid byte at offset "
                f"{exc.start}); save it as UTF-8"
            ) from None

    def write_text(self, text: str) -> None:
        self._write(_utf8(text, "file"))

    def clear(self) -> None:
        self._write(b"")

    def sequence(self) -> int | None:
        return None

    def _write(self, data: bytes) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_bytes(self.path, data)
        except OSError as exc:
            raise ClipboardError(
                f"cannot write the clipboard file {self.path}: {exc.strerror or exc}"
            ) from None


class CommandClipboard(Clipboard):
    """A clipboard behind command line tools (pbcopy, wl-clipboard, xclip, xsel).

    `read_argv` prints the clipboard on stdout. `write_argv` reads the new
    text on stdin and runs through `run_writer`: its stdout goes to
    DEVNULL and its stderr to a temporary file because wl-copy and xclip
    fork a process that keeps serving the selection and would hold
    captured pipes open. `clear_argv` empties the clipboard;
    without it, `clear` writes "". `env` is the complete child
    environment, None for the inherited one.

    `targets_argv` (xclip only) prints the offered targets, one per line;
    when it is set, a read runs it first and reads text only when one of
    TEXT_TARGETS is offered, else returns "", and its output that does not
    decode as UTF-8 or holds a NUL reads as "" too. Without it (xsel,
    wl-paste, pbpaste) the output is decoded with replacement characters,
    so a reply with one bad byte is not lost as an empty clipboard.
    """

    def __init__(
        self,
        name: str,
        read_argv: Sequence[str],
        write_argv: Sequence[str],
        *,
        clear_argv: Sequence[str] | None = None,
        targets_argv: Sequence[str] | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self.name = name
        self.read_argv = list(read_argv)
        self.write_argv = list(write_argv)
        self.clear_argv = list(clear_argv) if clear_argv is not None else None
        self.targets_argv = list(targets_argv) if targets_argv is not None else None
        self.env = dict(env) if env is not None else None

    def read_text(self) -> str:
        if self.targets_argv is None:
            return self._read_output(self.read_argv).decode("utf-8", errors="replace")
        listed = self._read_output(self.targets_argv)
        targets = set(listed.decode("utf-8", errors="replace").split())
        if not targets & TEXT_TARGETS:
            return ""
        data = self._read_output(self.read_argv)
        if b"\x00" in data:
            return ""
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            return ""

    def _read_output(self, argv: list[str]) -> bytes:
        """stdout of a reading tool; b"" when the tool says the clipboard is empty."""
        try:
            completed = subprocess.run(
                argv,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                env=self.env,
                timeout=COMMAND_TIMEOUT_S,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise ClipboardError(
                f"{self.name}: reading the clipboard did not finish within {COMMAND_TIMEOUT_S:g} s"
            ) from None
        except OSError as exc:
            raise _start_failure(self.name, argv[0], exc) from None
        if completed.returncode != 0:
            detail = _first_line(completed.stderr)
            if empty_clipboard_message(detail):
                return b""
            raise ClipboardError(
                f"{self.name}: reading the clipboard failed (exit {completed.returncode})"
                + (f": {tool_detail(detail)}" if detail else "")
            )
        return completed.stdout or b""

    def write_text(self, text: str) -> None:
        self._run_writer(self.write_argv, _utf8(text, self.name))

    def clear(self) -> None:
        if self.clear_argv is None:
            self._run_writer(self.write_argv, b"")
        else:
            self._run_writer(self.clear_argv, b"")

    def sequence(self) -> int | None:
        return None

    def _run_writer(self, argv: list[str], data: bytes) -> None:
        try:
            returncode, detail = run_writer(argv, data, env=self.env, timeout=COMMAND_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            raise ClipboardError(
                f"{self.name}: writing the clipboard did not finish within {COMMAND_TIMEOUT_S:g} s"
            ) from None
        except OSError as exc:
            raise _start_failure(self.name, argv[0], exc) from None
        if returncode != 0:
            raise ClipboardError(
                f"{self.name}: writing the clipboard failed (exit {returncode})"
                + (f": {tool_detail(detail)}" if detail else "")
            )


def _ps_quote(value: str) -> str:
    """A PowerShell single-quoted string literal."""
    return "'" + value.replace("'", "''") + "'"


class PowerShellClipboard(Clipboard):
    """Windows fallback through powershell.exe, cmdlets only (DESIGN.md 8.8).

    The text passes through a temporary UTF-8 file that is deleted after
    each call. Reading turns CR LF into LF like the ctypes path; writing
    converts line endings to CR LF.

    Assumption: `Set-Clipboard -Value` with one string sets exactly that
    string without a trailing newline, and `Set-Clipboard -Value $null`
    empties the clipboard, in Windows PowerShell 5.1 and PowerShell 7. Not
    verified on Windows.
    """

    name = "powershell"

    def __init__(self, executable: str, *, temp_dir: str | None = None) -> None:
        self.executable = executable
        self.temp_dir = temp_dir

    def read_text(self) -> str:
        path = self._temp_file()
        try:
            self._run(
                "Get-Clipboard -Raw | Out-File -Encoding utf8 -NoNewline -LiteralPath "
                + _ps_quote(path),
                "reading",
            )
            try:
                data = Path(path).read_bytes()
            except OSError as exc:
                raise ClipboardError(
                    f"powershell: cannot read its output file: {exc.strerror or exc}"
                ) from None
        finally:
            _remove(path)
        data = data.removeprefix(_BOM)
        return _to_lf(data.decode("utf-8", errors="replace"))

    def write_text(self, text: str) -> None:
        if not text:
            self.clear()
            return
        data = _utf8(_to_crlf(text), "powershell")
        path = self._temp_file()
        try:
            Path(path).write_bytes(data)
            self._run(
                "Set-Clipboard -Value (Get-Content -Raw -Encoding UTF8 -LiteralPath "
                + _ps_quote(path)
                + ")",
                "writing",
            )
        finally:
            _remove(path)

    def clear(self) -> None:
        self._run("Set-Clipboard -Value $null", "clearing")

    def sequence(self) -> int | None:
        return None

    def _temp_file(self) -> str:
        fd, path = tempfile.mkstemp(prefix="ulak-clip-", suffix=".txt", dir=self.temp_dir)
        os.close(fd)
        return path

    def _run(self, script: str, what: str) -> None:
        argv = [self.executable, "-NoProfile", "-NonInteractive", "-Command", script]
        try:
            completed = subprocess.run(
                argv,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=POWERSHELL_TIMEOUT_S,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired:
            raise ClipboardError(
                f"powershell: {what} the clipboard did not finish within {POWERSHELL_TIMEOUT_S:g} s"
            ) from None
        except OSError as exc:
            raise _start_failure("powershell", self.executable, exc) from None
        if completed.returncode != 0:
            detail = _first_line(completed.stderr)
            raise ClipboardError(
                f"powershell: {what} the clipboard failed (exit {completed.returncode})"
                + (f": {detail}" if detail else "")
            )


def _remove(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


class Osc52Clipboard(Clipboard):
    """Write-only clipboard through the OSC 52 terminal escape (ULAK_OSC52=1).

    The sequence goes to the controlling terminal (`/dev/tty`), never to
    stdout, so piped output stays clean. Terminals that do not support OSC
    52, or a terminal multiplexer that does not pass it through, ignore it
    silently. Reading is not possible.
    """

    name = "osc52"

    def __init__(self, tty_path: str = "/dev/tty") -> None:
        self.tty_path = tty_path

    def read_text(self) -> str:
        raise ClipboardError(
            "the clipboard cannot be read through OSC 52 (ULAK_OSC52=1); " + _FALLBACK_HINT
        )

    def write_text(self, text: str) -> None:
        payload = base64.b64encode(_utf8(text, "osc52"))
        self._emit(b"\x1b]52;c;" + payload + b"\x07")

    def clear(self) -> None:
        self._emit(b"\x1b]52;c;\x07")

    def sequence(self) -> int | None:
        return None

    def _emit(self, data: bytes) -> None:
        try:
            with open(self.tty_path, "wb") as tty:
                tty.write(data)
        except OSError as exc:
            raise ClipboardError(
                f"osc52: cannot write to the terminal {self.tty_path}: {exc.strerror or exc}; "
                + _FALLBACK_HINT
            ) from None


# Selection ---------------------------------------------------------------


def _platform() -> str:
    return sys.platform


def _which(name: str, env: Mapping[str, str]) -> str | None:
    return shutil.which(name, path=env.get("PATH"))


def _powershell_path() -> str | None:
    """powershell.exe under the system root; never a copy found in the current directory."""
    system_root = os.environ.get("SystemRoot") or os.environ.get("windir") or ""
    if system_root:
        candidate = os.path.join(
            system_root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe"
        )
        if os.path.isfile(candidate):
            return candidate
    return None


def _new_win32_clipboard() -> Clipboard:
    if sys.platform == "win32":
        return WindowsClipboard()
    raise ClipboardUnavailable("the win32 clipboard exists only on Windows")


def system_clipboard(
    env: Mapping[str, str] | None = None, *, powershell_fallback: bool = True
) -> Clipboard:
    """The clipboard of this machine (DESIGN.md 8.8).

    `env` decides the selection on Linux (WAYLAND_DISPLAY, DISPLAY,
    ULAK_OSC52, PATH) and is the environment of the clipboard tools;
    None means `os.environ`. `powershell_fallback` is
    `[backends.clipboard] powershell_fallback`. Raises
    ClipboardUnavailable with the fix when nothing fits.
    """
    environ: Mapping[str, str] = os.environ if env is None else env
    platform = _platform()
    if platform == "win32":
        return _windows_clipboard(powershell_fallback)
    if platform == "darwin":
        return _macos_clipboard(environ)
    return _posix_clipboard(environ)


def _windows_clipboard(powershell_fallback: bool) -> Clipboard:
    try:
        return _new_win32_clipboard()
    except (ClipboardError, OSError, AttributeError) as exc:
        if not powershell_fallback:
            if isinstance(exc, ClipboardError):
                raise
            raise ClipboardError(f"win32: clipboard setup failed: {exc}") from None
        reason = str(exc)
    executable = _powershell_path()
    if executable is None:
        raise ClipboardUnavailable(
            f"the Windows clipboard is not usable ({reason}) and powershell.exe was not "
            f"found for the fallback; {_FALLBACK_HINT}"
        )
    return PowerShellClipboard(executable)


def _macos_clipboard(environ: Mapping[str, str]) -> Clipboard:
    pbcopy = _which("pbcopy", environ)
    pbpaste = _which("pbpaste", environ)
    if pbcopy is None or pbpaste is None:
        raise ClipboardUnavailable(f"pbcopy and pbpaste were not found on PATH; {_FALLBACK_HINT}")
    child = dict(environ)
    child["LC_CTYPE"] = _UTF8_LOCALE
    child["LC_ALL"] = _UTF8_LOCALE
    return CommandClipboard("pbcopy", [pbpaste], [pbcopy], env=child)


def _posix_clipboard(environ: Mapping[str, str]) -> Clipboard:
    child = dict(environ)
    if environ.get("WAYLAND_DISPLAY"):
        wl_copy = _which("wl-copy", environ)
        wl_paste = _which("wl-paste", environ)
        if wl_copy is not None and wl_paste is not None:
            return CommandClipboard(
                "wl-clipboard",
                [wl_paste, "-n", "-t", "text"],
                [wl_copy],
                clear_argv=[wl_copy, "--clear"],
                env=child,
            )
    if environ.get("DISPLAY"):
        xclip = _which("xclip", environ)
        if xclip is not None:
            return CommandClipboard(
                "xclip",
                [xclip, "-selection", "clipboard", "-o"],
                [xclip, "-selection", "clipboard"],
                targets_argv=[xclip, "-selection", "clipboard", "-t", "TARGETS", "-o"],
                env=child,
            )
        xsel = _which("xsel", environ)
        if xsel is not None:
            return CommandClipboard(
                "xsel",
                [xsel, "--clipboard", "--output"],
                [xsel, "--clipboard", "--input"],
                clear_argv=[xsel, "--clipboard", "--clear"],
                env=child,
            )
        raise ClipboardUnavailable(
            "no clipboard tool found: install xclip or xsel (or wl-clipboard on Wayland); "
            + _FALLBACK_HINT
        )
    if environ.get("WAYLAND_DISPLAY"):
        raise ClipboardUnavailable(
            "no clipboard tool found: install wl-clipboard (wl-copy and wl-paste); "
            + _FALLBACK_HINT
        )
    if environ.get("ULAK_OSC52") == "1":
        return Osc52Clipboard()
    raise ClipboardUnavailable(
        "no display (DISPLAY and WAYLAND_DISPLAY are unset), so there is no clipboard; "
        + _FALLBACK_HINT
        + "; set ULAK_OSC52=1 to write requests through the terminal (OSC 52)"
    )


# Windows -----------------------------------------------------------------

if sys.platform == "win32":
    import contextlib
    import ctypes
    import functools
    import time
    from collections.abc import Iterator
    from ctypes import wintypes
    from typing import Any

    _CF_UNICODETEXT = 13
    _GMEM_MOVEABLE = 0x0002

    class _Win32Api:
        """The user32 and kernel32 functions, each with argtypes and restype declared.

        Private WinDLL instances keep these declarations away from
        ctypes.windll, which other code may use with its own argtypes.
        Handles and pointers are c_void_p; sizes are c_size_t.
        """

        def __init__(self) -> None:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            handle = ctypes.c_void_p

            def declare(dll: Any, name: str, argtypes: list[Any], restype: Any) -> Any:
                function: Any = getattr(dll, name)
                function.argtypes = argtypes
                function.restype = restype
                return function

            self.OpenClipboard = declare(user32, "OpenClipboard", [handle], wintypes.BOOL)
            self.CloseClipboard = declare(user32, "CloseClipboard", [], wintypes.BOOL)
            self.EmptyClipboard = declare(user32, "EmptyClipboard", [], wintypes.BOOL)
            self.GetClipboardData = declare(user32, "GetClipboardData", [wintypes.UINT], handle)
            self.SetClipboardData = declare(
                user32, "SetClipboardData", [wintypes.UINT, handle], handle
            )
            self.IsClipboardFormatAvailable = declare(
                user32, "IsClipboardFormatAvailable", [wintypes.UINT], wintypes.BOOL
            )
            self.GetClipboardSequenceNumber = declare(
                user32, "GetClipboardSequenceNumber", [], wintypes.DWORD
            )
            self.CreateWindowExW = declare(
                user32,
                "CreateWindowExW",
                [
                    wintypes.DWORD,  # dwExStyle
                    wintypes.LPCWSTR,  # lpClassName
                    wintypes.LPCWSTR,  # lpWindowName
                    wintypes.DWORD,  # dwStyle
                    ctypes.c_int,  # X
                    ctypes.c_int,  # Y
                    ctypes.c_int,  # nWidth
                    ctypes.c_int,  # nHeight
                    handle,  # hWndParent
                    handle,  # hMenu
                    handle,  # hInstance
                    handle,  # lpParam
                ],
                handle,
            )
            self.DestroyWindow = declare(user32, "DestroyWindow", [handle], wintypes.BOOL)
            self.GlobalAlloc = declare(
                kernel32, "GlobalAlloc", [wintypes.UINT, ctypes.c_size_t], handle
            )
            self.GlobalLock = declare(kernel32, "GlobalLock", [handle], handle)
            self.GlobalUnlock = declare(kernel32, "GlobalUnlock", [handle], wintypes.BOOL)
            self.GlobalFree = declare(kernel32, "GlobalFree", [handle], handle)
            self.GlobalSize = declare(kernel32, "GlobalSize", [handle], ctypes.c_size_t)

        def functions(self) -> dict[str, Any]:
            """Every declared function by name (tests check the declarations)."""
            return {name: value for name, value in vars(self).items() if name[:1].isupper()}

    @functools.lru_cache(maxsize=1)
    def _win32_api() -> _Win32Api:
        return _Win32Api()

    def _win_error(what: str) -> ClipboardError:
        return ClipboardError(f"win32: {what} failed (Windows error {ctypes.get_last_error()})")

    class WindowsClipboard(Clipboard):
        """The Windows clipboard through ctypes (DESIGN.md 8.8).

        Each operation creates the hidden owner window, opens the
        clipboard with it, and destroys the window after CloseClipboard.
        A window that outlived the operation would belong to a thread that
        never pumps messages. Assumption: Windows sends WM_DESTROYCLIPBOARD
        to the owner window when another program empties the clipboard, so
        a long-lived window would receive messages nobody handles. Not
        verified on Windows (docs/verified-facts.md).

        Reading decodes with errors="replace", like every other
        implementation: a lone surrogate another program put on the
        clipboard becomes U+FFFD instead of travelling on into the reply.
        ClipboardTransport never places one (it escapes them first), so its
        own messages still read back unchanged.
        """

        name = "win32"

        def __init__(self) -> None:
            self._api = _win32_api()
            # Fail here, during selection, when windows cannot be created,
            # so that system_clipboard can fall back to PowerShell.
            self._api.DestroyWindow(self._create_window())

        def _create_window(self) -> int:
            hwnd = self._api.CreateWindowExW(
                0, "STATIC", "ulak", 0, 0, 0, 0, 0, None, None, None, None
            )
            if not hwnd:
                raise _win_error("CreateWindowExW (hidden clipboard window)")
            return int(hwnd)

        @contextlib.contextmanager
        def _opened(self) -> Iterator[None]:
            """OpenClipboard with a fresh hidden window, retried for 500 ms."""
            api = self._api
            hwnd = self._create_window()
            try:
                deadline = time.monotonic() + OPEN_RETRY_S
                while not api.OpenClipboard(hwnd):
                    if time.monotonic() >= deadline:
                        raise ClipboardError(
                            "win32: the clipboard stayed in use by another program for "
                            f"{int(OPEN_RETRY_S * 1000)} ms (Windows error "
                            f"{ctypes.get_last_error()}); try again"
                        )
                    time.sleep(OPEN_RETRY_STEP_S)
                try:
                    yield
                finally:
                    api.CloseClipboard()
            finally:
                api.DestroyWindow(hwnd)

        def read_text(self) -> str:
            api = self._api
            if not api.IsClipboardFormatAvailable(_CF_UNICODETEXT):
                return ""
            with self._opened():
                handle = api.GetClipboardData(_CF_UNICODETEXT)
                if not handle:
                    if not api.IsClipboardFormatAvailable(_CF_UNICODETEXT):
                        return ""
                    raise _win_error("GetClipboardData")
                pointer = api.GlobalLock(handle)
                if not pointer:
                    raise _win_error("GlobalLock")
                try:
                    size = int(api.GlobalSize(handle))
                    data = ctypes.string_at(pointer, size - size % 2)
                finally:
                    api.GlobalUnlock(handle)
            text = data.decode("utf-16-le", errors="replace")
            nul = text.find("\x00")
            if nul >= 0:
                text = text[:nul]
            return _to_lf(text)

        def write_text(self, text: str) -> None:
            data = _to_crlf(text).encode("utf-16-le", errors="surrogatepass") + b"\x00\x00"
            api = self._api
            with self._opened():
                if not api.EmptyClipboard():
                    raise _win_error("EmptyClipboard")
                handle = api.GlobalAlloc(_GMEM_MOVEABLE, len(data))
                if not handle:
                    raise _win_error("GlobalAlloc")
                try:
                    pointer = api.GlobalLock(handle)
                    if not pointer:
                        raise _win_error("GlobalLock")
                    try:
                        ctypes.memmove(pointer, data, len(data))
                    finally:
                        api.GlobalUnlock(handle)
                    if not api.SetClipboardData(_CF_UNICODETEXT, handle):
                        raise _win_error("SetClipboardData")
                except BaseException:
                    # Only a block the system did not take is ours to free;
                    # after SetClipboardData succeeds it belongs to the system.
                    api.GlobalFree(handle)
                    raise

        def clear(self) -> None:
            with self._opened():
                if not self._api.EmptyClipboard():
                    raise _win_error("EmptyClipboard")

        def sequence(self) -> int | None:
            return int(self._api.GetClipboardSequenceNumber())

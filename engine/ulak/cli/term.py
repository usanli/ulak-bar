"""Terminal layer of the ulak shell: keys, raw mode, paste, styles.

Three terminals implement one interface:

- `PosixTerminal` reads bytes from the input file descriptor with
  `termios` and `select`, and turns on bracketed paste.
- `WindowsTerminal` reads keys with `msvcrt.getwch` and `kbhit` and sets
  the console modes with `ctypes` (virtual terminal output and input).
- `PlainTerminal` is used when stdin or stdout is not a terminal or
  TERM=dumb: no raw mode, no colour unless ULAK_COLOR=1, lines only.

Text from outside ulak (model replies, command output, file names) goes
through `sanitize` before it is drawn, so it can never act as a terminal
control sequence; `display_width` measures text in terminal cells.
Leaving raw mode and `close` put back what the shell changed on the
screen: a hidden cursor is shown again and an open style is reset.

Key decoding is one pure function, `parse_keys`, shared by the POSIX and
Windows terminals. A paste arrives either as a bracketed paste
(ESC[200~ ... ESC[201~) or, when the terminal does not bracket it, as a
burst: text that arrives in one read and contains a line break becomes a
single `paste` key, so a multi-line paste is never submitted line by line.
One line followed by a single line break is typed text and Enter.

curses is never imported: it is missing on Windows.
"""

from __future__ import annotations

import codecs
import contextlib
import importlib
import os
import re
import shutil
import sys
import time
import unicodedata
from collections import deque
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any, Protocol, TextIO

KEY_NAMES = frozenset(
    {
        "char",
        "enter",
        "backspace",
        "delete",
        "left",
        "right",
        "up",
        "down",
        "home",
        "end",
        "page_up",
        "page_down",
        "tab",
        "esc",
        "ctrl_c",
        "ctrl_d",
        "paste",
        "alt_v",
    }
)


@dataclass(frozen=True)
class Key:
    """One key press. `char` holds the character, or the text of a paste."""

    name: str
    char: str = ""

    def __post_init__(self) -> None:
        if self.name not in KEY_NAMES:
            raise ValueError(f"unknown key name: {self.name!r}")


# Seconds to wait for the rest of an escape sequence after ESC. A lone
# ESC is the Esc key once this passes without more input.
ESC_WAIT = 0.05
# Seconds to wait for more of a bracketed paste whose end marker has not
# arrived yet.
PASTE_WAIT = 0.5
# Seconds to wait after a read for input that belongs to the same burst.
BURST_WAIT = 0.01

ESC = "\x1b"
PASTE_START = "\x1b[200~"
PASTE_END = "\x1b[201~"

# Windows console mode flags (SetConsoleMode).
ENABLE_PROCESSED_INPUT = 0x0001
ENABLE_LINE_INPUT = 0x0002
ENABLE_ECHO_INPUT = 0x0004
ENABLE_VIRTUAL_TERMINAL_INPUT = 0x0200
ENABLE_PROCESSED_OUTPUT = 0x0001
ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004

_STYLES = {
    "bold": "1",
    "dim": "2",
    "italic": "3",
    "underline": "4",
    "red": "31",
    "green": "32",
    "yellow": "33",
    "blue": "34",
    "magenta": "35",
    "cyan": "36",
    "gray": "90",
}

_ANSI_RE = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]"  # CSI
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"  # OSC
    r"|\x1b[@-Z\\-_]"  # two-character escapes
)


# Text that must never reach the terminal as control: escape sequences
# (CSI, OSC, DCS, SOS, PM, APC and two-character escapes, in their 7-bit
# and 8-bit forms) are removed whole, then every remaining C0 and C1
# control character except newline and tab, and the bidirectional
# formatting characters that can make a command read differently from
# what runs (U+061C, U+200E, U+200F, U+202A to U+202E, U+2066 to U+2069).
_CONTROL_SEQUENCE = re.compile(
    r"(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]"  # CSI
    r"|(?:\x1b[\]PX^_]|[\x90\x98\x9d\x9e\x9f])[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c)"  # strings
    r"|\x1b[ -/]*[0-~]"  # other escapes: ESC c, ESC 7, ESC ( B
)
_UNSAFE_CHARACTER = re.compile(
    "[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]"
)
_SGR = re.compile(r"\x1b\[([0-9;:]*)m")
SHOW_CURSOR = "\x1b[?25h"
HIDE_CURSOR = "\x1b[?25l"
RESET = "\x1b[0m"


def sanitize(text: str, *, single_line: bool = False) -> str:
    """`text` with nothing a terminal would act on: safe to draw.

    Escape sequences are removed whole (a colour code, a cursor move, a
    window title, an OSC 52 clipboard write, a hyperlink), then the other
    control characters except newline and tab, and the bidirectional
    formatting characters. An unterminated sequence loses its introducer
    and the rest shows as text. With `single_line`, newlines and tabs
    become spaces (for a path or a command in a one-line header).
    """
    cleaned = _UNSAFE_CHARACTER.sub("", _CONTROL_SEQUENCE.sub("", text))
    if single_line:
        cleaned = cleaned.replace("\n", " ").replace("\t", " ")
    return cleaned


def style(text: str, *names: str, color: bool) -> str:
    """Wrap `text` in the ANSI codes for `names` when `color` is true."""
    codes = []
    for name in names:
        code = _STYLES.get(name)
        if code is None:
            raise ValueError(f"unknown style: {name!r}")
        codes.append(code)
    if not color or not codes:
        return text
    return f"\x1b[{';'.join(codes)}m{text}{RESET}"


def strip_ansi(text: str) -> str:
    """Remove ANSI escape sequences."""
    return _ANSI_RE.sub("", text)


def display_width(text: str) -> int:
    """Columns `text` takes on a terminal: ANSI codes, control characters,
    combining marks and format characters (zero width joiner, bidi marks)
    take none, East Asian wide and full-width characters take two.

    Limitation: a grapheme cluster (an emoji joined with U+200D, a flag)
    is counted per code point, so it may measure wider than a terminal
    draws it; terminals disagree on those too.
    """
    width = 0
    for char in strip_ansi(text):
        if char < " " or "\x7f" <= char <= "\x9f":
            continue
        if unicodedata.combining(char) or unicodedata.category(char) in ("Mn", "Me", "Cf"):
            continue
        if unicodedata.east_asian_width(char) in ("W", "F"):
            width += 2
        else:
            width += 1
    return width


def erase_line() -> str:
    """Erase the whole current line (the cursor does not move)."""
    return "\x1b[2K"


def erase_down() -> str:
    """Erase from the cursor to the end of the screen."""
    return "\x1b[J"


def _move(count: int, final: str) -> str:
    return f"\x1b[{count}{final}" if count > 0 else ""


def cursor_up(count: int = 1) -> str:
    return _move(count, "A")


def cursor_down(count: int = 1) -> str:
    return _move(count, "B")


def cursor_right(count: int = 1) -> str:
    return _move(count, "C")


def cursor_left(count: int = 1) -> str:
    return _move(count, "D")


def cursor_column(column: int) -> str:
    """Move the cursor to `column` (0-based) on the current line."""
    return f"\x1b[{max(column, 0) + 1}G"


def hide_cursor() -> str:
    return HIDE_CURSOR


def show_cursor() -> str:
    return SHOW_CURSOR


# Key decoding.

_CONTROL_KEYS = {
    "\r": "enter",
    "\n": "enter",
    "\x7f": "backspace",
    "\x08": "backspace",
    "\t": "tab",
    "\x03": "ctrl_c",
    "\x04": "ctrl_d",
    "\x01": "home",
    "\x05": "end",
    "\x02": "left",
    "\x06": "right",
    "\x10": "up",
    "\x0e": "down",
}

_CSI_LETTERS = {"A": "up", "B": "down", "C": "right", "D": "left", "H": "home", "F": "end"}
_CSI_TILDE = {
    "1": "home",
    "7": "home",
    "4": "end",
    "8": "end",
    "3": "delete",
    "5": "page_up",
    "6": "page_down",
}


def _is_text(char: str) -> bool:
    if char in "\r\n\t":
        return True
    return char >= " " and char != "\x7f" and not "\x80" <= char <= "\x9f"


def _normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _escape(text: str, index: int) -> tuple[int, Key | None, bool]:
    """Decode the escape sequence at `index`.

    Returns (characters consumed, key or None, incomplete). An unknown
    complete sequence is consumed and yields no key. ESC followed by a
    character that does not start a sequence is the Esc key alone.
    """
    end = len(text)
    if index + 1 >= end:
        return 0, None, True
    second = text[index + 1]
    if second == "[":
        pos = index + 2
        while pos < end and "\x30" <= text[pos] <= "\x3f":
            pos += 1
        params = text[index + 2 : pos]
        while pos < end and "\x20" <= text[pos] <= "\x2f":
            pos += 1
        if pos >= end:
            return 0, None, True
        final = text[pos]
        if not "\x40" <= final <= "\x7e":
            return 1, Key("esc"), False
        consumed = pos - index + 1
        name: str | None = None
        if final in _CSI_LETTERS:
            name = _CSI_LETTERS[final]
        elif final == "~":
            name = _CSI_TILDE.get(params.split(";")[0])
        return consumed, Key(name) if name else None, False
    if second == "O":
        if index + 2 >= end:
            return 0, None, True
        name = _CSI_LETTERS.get(text[index + 2])
        return 3, Key(name) if name else None, False
    if second in ("v", "V"):
        # Alt+V: terminals send ESC v (ADR 0034, paste an image).
        return 2, Key("alt_v"), False
    return 1, Key("esc"), False


def _strip_one_break(run: str) -> str:
    """`run` without one trailing line break (CRLF, CR or LF)."""
    for ending in ("\r\n", "\r", "\n"):
        if run.endswith(ending):
            return run[: -len(ending)]
    return run


def parse_keys(text: str, *, final: bool) -> tuple[list[Key], str]:
    """Decode terminal input into keys.

    Returns the keys and the unconsumed rest: an escape sequence or a
    bracketed paste that may still be completed by more input. With
    `final` true nothing is left over: a lone ESC is the Esc key and an
    open paste ends where the text ends.

    A run of text characters that contains a line break and something
    else is one `paste` key (an unbracketed paste); line breaks in a
    paste become "\\n". The exception is one line followed by a single
    line break: that is the line's characters and then Enter, so a line
    typed ahead or written in one piece is submitted.
    """
    keys: list[Key] = []
    index = 0
    end = len(text)
    while index < end:
        char = text[index]
        if char == ESC:
            if text.startswith(PASTE_START, index):
                start = index + len(PASTE_START)
                stop = text.find(PASTE_END, start)
                if stop < 0:
                    if not final:
                        return keys, text[index:]
                    stop = after = end
                else:
                    after = stop + len(PASTE_END)
                body = _normalize_newlines(text[start:stop])
                if body:
                    keys.append(Key("paste", body))
                index = after
                continue
            consumed, key, incomplete = _escape(text, index)
            if incomplete:
                if not final:
                    return keys, text[index:]
                keys.append(Key("esc"))
                index += 1
                continue
            if key is not None:
                keys.append(key)
            index += consumed
            continue
        if _is_text(char):
            stop = index
            while stop < end and _is_text(text[stop]):
                stop += 1
            run = text[index:stop]
            line = _strip_one_break(run)
            if line != run and line and "\r" not in line and "\n" not in line:
                # One line and its Enter in one read (typeahead, a line
                # written at once): typed text, then Enter.
                keys.extend(Key("char", item) for item in line)
                keys.append(Key("enter"))
            elif ("\r" in run or "\n" in run) and run.strip("\r\n"):
                keys.append(Key("paste", _normalize_newlines(run)))
            else:
                for item in run:
                    if item in _CONTROL_KEYS:
                        keys.append(Key(_CONTROL_KEYS[item]))
                    else:
                        keys.append(Key("char", item))
            index = stop
            continue
        name = _CONTROL_KEYS.get(char)
        if name is not None:
            keys.append(Key(name))
        index += 1
    return keys, ""


# Environment.


def color_wanted(interactive: bool, environ: Mapping[str, str]) -> bool:
    """Whether to colour output.

    ULAK_COLOR=1 or 0 decides first; then a non-empty NO_COLOR or
    TERM=dumb turns colour off; otherwise interactive terminals get colour.
    """
    setting = environ.get("ULAK_COLOR")
    if setting == "1":
        return True
    if setting == "0":
        return False
    if environ.get("NO_COLOR"):
        return False
    if environ.get("TERM") == "dumb":
        return False
    return interactive


def _isatty(stream: TextIO) -> bool:
    try:
        return bool(stream.isatty())
    except (AttributeError, OSError, ValueError):
        return False


def is_interactive(stdin: TextIO, stdout: TextIO, environ: Mapping[str, str]) -> bool:
    """Both streams are terminals and TERM is not dumb."""
    if environ.get("TERM") == "dumb":
        return False
    return _isatty(stdin) and _isatty(stdout)


# Terminals.


class Terminal:
    """The interface the shell uses; also the shared output code."""

    interactive: bool = False
    # Whether the shell may split a clipboard poll interval into short
    # key reads to animate the relay card (ADR 0032). The real key
    # terminals do; a plain terminal and the scripted test terminal,
    # whose timeouts stand for whole polls, do not.
    animates: bool = False

    def __init__(self, stdin: TextIO, stdout: TextIO, *, color: bool) -> None:
        self.stdin = stdin
        self.stdout = stdout
        self.color = color
        self._raw_depth = 0
        # What the output left changed on the screen (see `_track`).
        self._cursor_hidden = False
        self._styled = False

    @property
    def encoding(self) -> str:
        return getattr(self.stdout, "encoding", None) or "utf-8"

    def can_encode(self, text: str) -> bool:
        """Whether stdout can encode `text` (for glyph fallbacks)."""
        try:
            text.encode(self.encoding)
        except (UnicodeEncodeError, LookupError):
            return False
        return True

    def width(self) -> int:
        """Columns of the terminal; 80 when unknown, never below 20."""
        columns = 0
        try:
            columns = os.get_terminal_size(self.stdout.fileno()).columns
        except (AttributeError, OSError, ValueError):
            columns = shutil.get_terminal_size((80, 24)).columns
        return max(columns, 20)

    def height(self) -> int:
        """Rows of the terminal; 24 when unknown, never below 3."""
        rows = 0
        try:
            rows = os.get_terminal_size(self.stdout.fileno()).lines
        except (AttributeError, OSError, ValueError):
            rows = shutil.get_terminal_size((80, 24)).lines
        return max(rows, 3) if rows else 24

    def stdout_is_terminal(self) -> bool:
        """Whether stdout is a terminal (a console, not a pipe or a file)."""
        return _isatty(self.stdout)

    def write(self, text: str) -> None:
        """Write text; characters stdout cannot encode become '?'.

        Line ends are written as "\\n" and left to the stream: sys.stdout
        writes them as os.linesep on Windows and as LF elsewhere, on both
        paths here (the failed write raises before anything is written).
        """
        self._track(text)
        try:
            self.stdout.write(text)
        except UnicodeEncodeError:
            encoding = self.encoding
            self.stdout.write(text.encode(encoding, "replace").decode(encoding))

    def _track(self, text: str) -> None:
        """Remember whether the output leaves the cursor hidden or a style open."""
        if "\x1b" not in text:
            return
        hidden = text.rfind(HIDE_CURSOR)
        shown = text.rfind(SHOW_CURSOR)
        if hidden != shown:
            self._cursor_hidden = hidden > shown
        last = None
        for last in _SGR.finditer(text):
            pass
        if last is not None:
            self._styled = last.group(1) not in ("", "0")

    def restore_output(self) -> None:
        """Reset an open style and show a hidden cursor; nothing if neither.

        Called when raw mode ends and from `close`, so a normal exit, an
        exception and an interrupt all leave a usable terminal behind. A
        stream that is already closed is ignored.
        """
        repair = (RESET if self._styled else "") + (SHOW_CURSOR if self._cursor_hidden else "")
        if not repair:
            return
        self._styled = False
        self._cursor_hidden = False
        self._write_repair(repair)

    def _write_repair(self, text: str) -> None:
        """Write the repair sequences of `restore_output`; a closed stream is ignored."""
        with contextlib.suppress(OSError, ValueError):
            self.stdout.write(text)
            self.stdout.flush()

    def flush(self) -> None:
        self.stdout.flush()

    def read_key(self, timeout: float | None) -> Key | None:
        """The next key, or None when `timeout` seconds pass without one."""
        raise NotImplementedError

    @contextlib.contextmanager
    def raw(self) -> Iterator[None]:
        """Raw mode for the duration of the block. Nested blocks are fine."""
        self._raw_depth += 1
        try:
            if self._raw_depth == 1:
                self._enter_raw()
            yield
        finally:
            self._raw_depth -= 1
            if self._raw_depth == 0:
                self._leave_raw()

    def _enter_raw(self) -> None:
        """Switch the terminal to raw mode (nothing for a plain terminal)."""

    def _leave_raw(self) -> None:
        """Undo `_enter_raw`."""

    def read_line(self, prompt: str) -> str | None:
        """Read one line in cooked mode; None at end of input.

        Ctrl+C raises KeyboardInterrupt, as for any cooked read: the line
        editor shows a hint at the first and quits at the second, and a
        question takes its default.
        """
        self.write(prompt)
        self.flush()
        line = self.stdin.readline()
        if not line:
            return None
        return line.removesuffix("\n").removesuffix("\r")

    def close(self) -> None:
        """Restore what the terminal changed: the screen state (`restore_output`)
        and, on Windows, the console output mode."""
        self.restore_output()


class PlainTerminal(Terminal):
    """Not a terminal, or TERM=dumb: plain lines, no raw mode."""

    interactive = False

    def read_key(self, timeout: float | None) -> Key | None:
        """With a timeout: wait and return None (keys cannot be read).
        Without: read a line and return it as a paste, ctrl_d at the end."""
        if timeout is not None:
            if timeout > 0:
                time.sleep(timeout)
            return None
        try:
            line = self.read_line("")
        except KeyboardInterrupt:
            self.write("\n")
            return Key("ctrl_c")
        if line is None:
            return Key("ctrl_d")
        return Key("paste", line)


class _KeyTerminal(Terminal):
    """Shared key reading over a source of decoded text chunks."""

    interactive = True
    animates = True

    def __init__(self, stdin: TextIO, stdout: TextIO, *, color: bool) -> None:
        super().__init__(stdin, stdout, color=color)
        self._queue: deque[Key] = deque()

    def _read_chunk(self, timeout: float | None) -> str:
        """Text available within `timeout` seconds ('' if none)."""
        raise NotImplementedError

    def read_key(self, timeout: float | None) -> Key | None:
        if self._queue:
            return self._queue.popleft()
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            remaining = None if deadline is None else max(deadline - time.monotonic(), 0.0)
            chunk = self._read_chunk(remaining)
            if chunk:
                keys = self._decode(chunk)
                if keys:
                    self._queue.extend(keys[1:])
                    return keys[0]
            if deadline is not None and time.monotonic() >= deadline:
                return None

    def _decode(self, chunk: str) -> list[Key]:
        buffer = chunk
        while True:
            more = self._read_chunk(BURST_WAIT)
            if more:
                buffer += more
                continue
            keys, rest = parse_keys(buffer, final=False)
            if not rest:
                return keys
            wait = PASTE_WAIT if rest.startswith(PASTE_START) else ESC_WAIT
            more = self._read_chunk(wait)
            if not more:
                return parse_keys(buffer, final=True)[0]
            buffer += more

    def _enable_paste(self) -> None:
        self.write("\x1b[?2004h")
        self.flush()

    def _disable_paste(self) -> None:
        self.write("\x1b[?2004l")
        self.flush()


class PosixTerminal(_KeyTerminal):
    """A POSIX terminal read through its file descriptor."""

    def __init__(
        self, fd: int, stdout: TextIO, *, color: bool, stdin: TextIO | None = None
    ) -> None:
        super().__init__(stdin if stdin is not None else sys.stdin, stdout, color=color)
        self._fd = fd
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self._saved: list[Any] | None = None

    def _read_chunk(self, timeout: float | None) -> str:
        import select

        ready, _, _ = select.select([self._fd], [], [], timeout)
        if not ready:
            return ""
        data = os.read(self._fd, 4096)
        if not data:
            return "\x04"
        return self._decoder.decode(data)

    def _enter_raw(self) -> None:
        if sys.platform == "win32":
            raise OSError("termios is not available on Windows")
        import termios

        saved = termios.tcgetattr(self._fd)
        attrs = termios.tcgetattr(self._fd)
        attrs[0] &= ~(termios.ICRNL | termios.INLCR | termios.IGNCR | termios.IXON)
        attrs[3] &= ~(termios.ICANON | termios.ECHO | termios.ISIG | termios.IEXTEN)
        attrs[6][termios.VMIN] = 1
        attrs[6][termios.VTIME] = 0
        termios.tcsetattr(self._fd, termios.TCSANOW, attrs)
        self._saved = saved
        self._enable_paste()

    def _leave_raw(self) -> None:
        if sys.platform == "win32":
            return
        import termios

        try:
            try:
                self.restore_output()
            finally:
                self._disable_paste()
        finally:
            if self._saved is not None:
                termios.tcsetattr(self._fd, termios.TCSANOW, self._saved)
                self._saved = None


class MsvcrtLike(Protocol):
    def getwch(self) -> str: ...

    def kbhit(self) -> bool: ...


class ConsoleModes(Protocol):
    """Reads and sets the console mode of stdin ('in') or stdout ('out')."""

    def get_mode(self, which: str) -> int | None: ...

    def set_mode(self, which: str, mode: int) -> bool: ...


class Win32Console:
    """GetConsoleMode and SetConsoleMode through ctypes (Windows only)."""

    _STD_INPUT_HANDLE = 0xFFFFFFF6  # (DWORD)-10
    _STD_OUTPUT_HANDLE = 0xFFFFFFF5  # (DWORD)-11

    def __init__(self) -> None:
        import ctypes

        win_dll = getattr(ctypes, "WinDLL")  # noqa: B009 (only defined on Windows)
        kernel32 = win_dll("kernel32", use_last_error=True)
        kernel32.GetStdHandle.argtypes = [ctypes.c_uint32]
        kernel32.GetStdHandle.restype = ctypes.c_void_p
        kernel32.GetConsoleMode.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
        kernel32.GetConsoleMode.restype = ctypes.c_int
        kernel32.SetConsoleMode.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel32.SetConsoleMode.restype = ctypes.c_int
        self._ctypes = ctypes
        self._kernel32 = kernel32
        self._invalid = ctypes.c_void_p(-1).value

    def _handle(self, which: str) -> int | None:
        number = self._STD_INPUT_HANDLE if which == "in" else self._STD_OUTPUT_HANDLE
        handle = self._kernel32.GetStdHandle(number)
        if handle is None or handle == self._invalid:
            return None
        return int(handle)

    def get_mode(self, which: str) -> int | None:
        handle = self._handle(which)
        if handle is None:
            return None
        mode = self._ctypes.c_uint32()
        if not self._kernel32.GetConsoleMode(handle, self._ctypes.byref(mode)):
            return None
        return int(mode.value)

    def set_mode(self, which: str, mode: int) -> bool:
        handle = self._handle(which)
        if handle is None:
            return False
        return bool(self._kernel32.SetConsoleMode(handle, mode))


# Extended keys from msvcrt.getwch: a '\x00' or '\xe0' prefix and a code.
# The empty string drops the key (function keys and Insert).
_WIN_EXTENDED = {
    "H": "\x1b[A",
    "P": "\x1b[B",
    "M": "\x1b[C",
    "K": "\x1b[D",
    "G": "\x1b[H",
    "O": "\x1b[F",
    "S": "\x1b[3~",
    "s": "\x1b[D",  # Ctrl+Left
    "t": "\x1b[C",  # Ctrl+Right
    "w": "\x1b[H",  # Ctrl+Home
    "u": "\x1b[F",  # Ctrl+End
    "\x8d": "\x1b[A",  # Ctrl+Up
    "\x91": "\x1b[B",  # Ctrl+Down
    "R": "",
    "I": "\x1b[5~",
    "Q": "\x1b[6~",
    "\x92": "",
    "\x93": "",
    "\x85": "",
    "\x86": "",
    **{chr(code): "" for code in range(0x3B, 0x45)},  # F1 to F10
}


class WindowsTerminal(_KeyTerminal):
    """A Windows console read with msvcrt.

    Assumption (not verified on a Windows machine at implementation time):
    with ENABLE_VIRTUAL_TERMINAL_INPUT set, msvcrt.getwch returns the VT
    sequences (ESC [ A) for cursor keys; without it, the '\\xe0' prefixed
    codes. Both are decoded. With ENABLE_PROCESSED_INPUT cleared, Ctrl+C
    arrives as '\\x03'; a KeyboardInterrupt raised while reading is also
    turned into ctrl_c. Windows Terminal brackets pastes when asked with
    ESC[?2004h; the classic console does not, and a paste is then
    recognised as a burst of keys.

    '\xe0' is the extended-key prefix only when VT input could not be
    turned on, and never inside a bracketed paste; otherwise it is the
    letter a with grave accent. getwch returns UTF-16 code units, so the
    two halves of a surrogate pair (an emoji) are joined into one
    character, also when they arrive in two reads.
    """

    def __init__(
        self,
        stdout: TextIO,
        *,
        color: bool,
        msvcrt_module: MsvcrtLike | None = None,
        console: ConsoleModes | None = None,
        stdin: TextIO | None = None,
    ) -> None:
        super().__init__(stdin if stdin is not None else sys.stdin, stdout, color=color)
        if msvcrt_module is None:
            msvcrt_module = _load_msvcrt()
        self._msvcrt = msvcrt_module
        self._console = console if console is not None else Win32Console()
        self._saved_in: int | None = None
        self._restore_out: int | None = None
        # ENABLE_VIRTUAL_TERMINAL_INPUT is on (set in raw mode).
        self._vt_input = False
        self._paste_open = False
        self._held = ""

    def _getwch(self) -> str:
        try:
            return self._msvcrt.getwch()
        except KeyboardInterrupt:
            return "\x03"

    def _read_chunk(self, timeout: float | None) -> str:
        deadline = None if timeout is None else time.monotonic() + timeout
        while not self._msvcrt.kbhit():
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return ""
                time.sleep(min(remaining, 0.01))
            else:
                time.sleep(0.01)
        parts: list[str] = [self._held] if self._held else []
        self._held = ""
        while self._msvcrt.kbhit():
            char = self._getwch()
            # '\xe0' is also the extended-key prefix of the console without
            # VT input; with VT input the cursor keys arrive as escape
            # sequences and '\xe0' is the letter a with grave accent. It is
            # never a prefix inside a bracketed paste.
            prefix = char == "\x00" or (
                char == "\xe0" and not self._vt_input and not self._in_paste(parts)
            )
            if prefix:
                if char == "\x00" or self._msvcrt.kbhit():
                    code = self._getwch()
                    sequence = _WIN_EXTENDED.get(code)
                    if sequence is not None:
                        parts.append(sequence)
                    elif char == "\xe0":
                        parts.append(char + code)
                else:
                    parts.append(char)
                continue
            if char == "\x1a":  # Ctrl+Z, end of input on Windows
                char = "\x04"
            parts.append(char)
        text = "".join(parts)
        if text and "\ud800" <= text[-1] <= "\udbff":
            # getwch returns UTF-16 code units: keep the first half of a
            # surrogate pair until its second half arrives.
            self._held = text[-1]
            text = text[:-1]
        self._paste_open = self._in_paste([text])
        # Join surrogate pairs (an emoji arrives as two code units); a
        # lone surrogate becomes U+FFFD.
        return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")

    def _in_paste(self, parts: list[str]) -> bool:
        """Whether a bracketed paste is open after this chunk's text so far."""
        text = "".join(parts)
        start = text.rfind(PASTE_START)
        end = text.rfind(PASTE_END)
        if start < 0 and end < 0:
            return self._paste_open
        return start > end

    def _enter_raw(self) -> None:
        mode = self._console.get_mode("in")
        if mode is not None:
            base = mode & ~(ENABLE_PROCESSED_INPUT | ENABLE_LINE_INPUT | ENABLE_ECHO_INPUT)
            self._vt_input = self._console.set_mode("in", base | ENABLE_VIRTUAL_TERMINAL_INPUT)
            if not self._vt_input:
                self._console.set_mode("in", base)
            self._saved_in = mode
        self._enable_paste()

    def _leave_raw(self) -> None:
        try:
            try:
                self.restore_output()
            finally:
                self._disable_paste()
        finally:
            self._vt_input = False
            if self._saved_in is not None:
                self._console.set_mode("in", self._saved_in)
                self._saved_in = None

    def close(self) -> None:
        # The repair sequences need virtual terminal processing: write them
        # before the output mode goes back.
        try:
            self.restore_output()
        finally:
            if self._restore_out is not None:
                self._console.set_mode("out", self._restore_out)
                self._restore_out = None


# Console control events (SetConsoleCtrlHandler) that end the process.
CTRL_CLOSE_EVENT = 2
CTRL_LOGOFF_EVENT = 5
CTRL_SHUTDOWN_EVENT = 6


def install_close_handler(callback: Callable[[], None]) -> Callable[[], None]:
    """Call `callback` when the console window is closed; returns the remover.

    Windows only (elsewhere nothing is installed: SIGHUP covers a closed
    terminal). Closing the console window, logging off and shutting down
    send a console control event, and the process is ended when the
    handler returns, without running `finally` blocks. The handler runs
    `callback` on the thread the system creates for it and then returns.

    Assumption (not verified on a Windows machine at implementation time):
    the system waits for the handler for about five seconds before it
    ends the process, enough to finish a session.
    """
    if sys.platform != "win32":
        return _no_op
    try:
        import ctypes

        win_dll = getattr(ctypes, "WinDLL")  # noqa: B009 (only defined on Windows)
        win_functype = getattr(ctypes, "WINFUNCTYPE")  # noqa: B009
        kernel32 = win_dll("kernel32", use_last_error=True)
        routine_type = win_functype(ctypes.c_int, ctypes.c_uint32)

        def handler(event: int) -> int:
            if event not in (CTRL_CLOSE_EVENT, CTRL_LOGOFF_EVENT, CTRL_SHUTDOWN_EVENT):
                return 0  # Ctrl+C and Ctrl+Break go on to Python's handler.
            with contextlib.suppress(BaseException):
                callback()
            return 1

        routine = routine_type(handler)
        kernel32.SetConsoleCtrlHandler.argtypes = [routine_type, ctypes.c_int]
        kernel32.SetConsoleCtrlHandler.restype = ctypes.c_int
        if not kernel32.SetConsoleCtrlHandler(routine, 1):
            return _no_op
    except (AttributeError, OSError):
        return _no_op

    def remove() -> None:
        # `routine` must stay referenced while it is installed.
        kernel32.SetConsoleCtrlHandler(routine, 0)

    return remove


def _no_op() -> None:
    return None


def _load_msvcrt() -> MsvcrtLike:
    module: MsvcrtLike = importlib.import_module("msvcrt")
    return module


def open_windows_terminal(
    stdin: TextIO,
    stdout: TextIO,
    environ: Mapping[str, str],
    *,
    msvcrt_module: MsvcrtLike | None = None,
    console: ConsoleModes | None = None,
) -> Terminal:
    """A WindowsTerminal with virtual terminal output turned on, or a
    PlainTerminal when either stream is not a console or the console
    cannot process escape sequences (Windows before 10)."""
    if not is_interactive(stdin, stdout, environ):
        return PlainTerminal(stdin, stdout, color=color_wanted(False, environ))
    owned = console is None
    if console is None:
        try:
            console = Win32Console()
        except (AttributeError, OSError):
            return PlainTerminal(stdin, stdout, color=False)
    # isatty() is also true for the NUL device; a console has a mode.
    out_mode = console.get_mode("out")
    if out_mode is None or console.get_mode("in") is None:
        return PlainTerminal(stdin, stdout, color=False)
    wanted = out_mode | ENABLE_PROCESSED_OUTPUT | ENABLE_VIRTUAL_TERMINAL_PROCESSING
    if wanted != out_mode and not console.set_mode("out", wanted):
        return PlainTerminal(stdin, stdout, color=False)
    terminal = WindowsTerminal(
        stdout,
        color=color_wanted(True, environ),
        msvcrt_module=msvcrt_module,
        console=console,
        stdin=stdin,
    )
    if wanted != out_mode:
        terminal._restore_out = out_mode
        if owned:
            import atexit

            atexit.register(terminal.close)
    return terminal


def open_terminal(
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    environ: Mapping[str, str] | None = None,
) -> Terminal:
    """The terminal for this process: POSIX, Windows or plain."""
    stdin = stdin if stdin is not None else sys.stdin
    stdout = stdout if stdout is not None else sys.stdout
    environ = environ if environ is not None else os.environ
    if not is_interactive(stdin, stdout, environ):
        return PlainTerminal(stdin, stdout, color=color_wanted(False, environ))
    if sys.platform == "win32":
        return open_windows_terminal(stdin, stdout, environ)
    try:
        import termios
    except ImportError:
        return PlainTerminal(stdin, stdout, color=color_wanted(False, environ))
    try:
        fd = stdin.fileno()
        termios.tcgetattr(fd)
    except (AttributeError, OSError, ValueError, termios.error):
        return PlainTerminal(stdin, stdout, color=color_wanted(False, environ))
    return PosixTerminal(fd, stdout, color=color_wanted(True, environ), stdin=stdin)

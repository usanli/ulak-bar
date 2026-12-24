"""Command runner, output cleaning and truncation (DESIGN.md 10.3 and 10.5).

`CommandRunner.run(command)` runs one command line from the repository
root through the platform shell and returns a `CommandOutput`:

- Shell: "auto" (or None, or "") is, on Windows, the single string
  `<COMSPEC> /d /s /c "<command>"` passed to subprocess as a str (a list
  would go through list2cmdline, which escapes embedded double quotes in a
  way cmd.exe does not understand), and elsewhere
  `["/bin/sh", "-c", command]`. Any other value is a prefix split with
  shlex (POSIX rules) with the command appended as one argument, for
  example `pwsh -NoProfile -Command` or `bash -lc`.
- stdin is DEVNULL; stderr is merged into stdout so the order is kept.
- Environment: see `child_environment`.
- Output: the bytes are decoded as UTF-8 with errors="replace" (on
  Windows, when the first 4 KiB are not valid UTF-8, decoded again with the
  console code page, see `decode_output`), ANSI escape sequences are
  removed, CRLF becomes LF, and the text passes through the redactor before
  it is stored or returned. At most `MAX_CAPTURE_BYTES` are kept; the rest
  is read and dropped, and a line saying so ends the output.
- Timeout: on POSIX the command runs in a new session; on timeout the
  whole process tree is ended with `procs.kill_tree` (SIGTERM, then
  SIGKILL after `KILL_GRACE_S`). On Windows the command's process is put
  into a job object (`procs.ProcessJob`) right after it starts, and the
  job is terminated, then taskkill /T /F runs as well. The output read
  until then is kept, `exit_code` is None and `timed_out` is True. When
  the command exits but a process it left behind keeps the output pipe
  open, the runner reads until the timeout, then ends that tree too (the
  job on Windows, where taskkill no longer finds the descendants of a
  process that is gone) and reports the command's exit code.
- A shell or program that cannot be started raises `CommandStartError`
  (a UlakError) with the program as `filename` and the Windows error code
  as `winerror`; when application control refused the start, the message
  says so (`procs.app_control_note`). RUN results and check results carry
  that message.
- Windows: cmd.exe is started by its absolute path, the environment
  holds `NoDefaultCurrentDirectoryInExePath` so that cmd.exe does not run
  a program from the repository root by its bare name, and a UNC root is
  handled by `windows_invocation`.
- The full (redacted) output is written as UTF-8 to
  `<output_dir>/run-<k>.txt`, k counting from 1 over the files already in
  that directory. `full_output_ref` is that path relative to the session
  directory ("turns/t7/run-1.txt") when `output_dir` is
  `<session>/turns/t<N>`, else the absolute path in POSIX form.
- `truncated_for_model` is `truncate_output(output, output_max_chars)`
  with the marker naming "session turn t<N> run <k>". When an output filter
  is set (`[commands] output_filter`, or a check's `filter` passed to
  `run`), `filter_output` is applied first (DESIGN.md 10.5); `output` and
  the file always hold the whole output.

The command text itself is kept exactly as given (DESIGN.md 11.5: the
result line uses the command as the model sent it).
"""

from __future__ import annotations

import codecs
import ntpath
import os
import re
import shlex
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import IO

from ulak.core.redact import Redactor
from ulak.core.types import ConfigError, UlakError
from ulak.platform import fileops, procs

# `[commands] output_max_chars` default (DESIGN.md 14).
DEFAULT_OUTPUT_MAX_CHARS = 12000
DEFAULT_HEAD_LINES = 20
# Lines kept before and after each line the output filter matches (DESIGN.md 10.5).
FILTER_CONTEXT_LINES = 2
# Seconds between SIGTERM and SIGKILL on timeout (DESIGN.md 10.3).
KILL_GRACE_S = procs.KILL_GRACE_S
# Seconds to wait for the rest of the output once the process tree is ended.
DRAIN_AFTER_KILL_S = 2.0
# Output beyond this many bytes is read and dropped, so that a command that
# prints without end cannot exhaust memory.
MAX_CAPTURE_BYTES = 32 * 1024 * 1024
# How much of the output must be valid UTF-8 before the Windows code page
# fallback is skipped (DESIGN.md 10.3: "the first 4 KiB").
UTF8_CHECK_BYTES = 4096
_READ_CHUNK = 65536

# Variables every command gets (DESIGN.md 10.3). CI is deliberately absent:
# it changes how test runners behave.
ENV_OVERRIDES: Mapping[str, str] = MappingProxyType(
    {
        "ULAK": "1",
        "NO_COLOR": "1",
        "TERM": "dumb",
        "PYTHONUNBUFFERED": "1",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
        "FORCE_COLOR": "0",
        "CLICOLOR": "0",
        "GIT_PAGER": "cat",
        "PAGER": "cat",
    }
)

# Set last for every command on Windows (M1.F audit): without it cmd.exe
# looks for a program in the current directory, the repository root, before
# PATH, so a `git.bat` the model created there would run for `git status`.
# cmd.exe only tests whether the variable exists, so `[commands] env` cannot
# turn it off. Assumption (documented Windows behaviour, not run here):
# NeedCurrentDirectoryForExePath, which cmd.exe consults, honours it.
WINDOWS_ENV_OVERRIDES: Mapping[str, str] = MappingProxyType(
    {"NoDefaultCurrentDirectoryInExePath": "1"}
)

# Inherited variables whose names match this are not passed to commands
# unless listed in `[commands] env_passthrough`.
SECRET_ENV_RE = re.compile(r"(?i)(KEY|SECRET|TOKEN|PASSWORD|PASSWD|CREDENTIAL)")

# The origin label command output is redacted under. The leading "/" makes
# it absolute, so the redactor never matches it against `[redact]
# allow_paths` (a pattern such as "**" would otherwise exempt every
# command's output from the rule table; DESIGN 10.3 redacts all output).
OUTPUT_ORIGIN = "/<command output>"

_RUN_FILE_RE = re.compile(r"run-(\d+)\.txt")
_TURN_DIR_RE = re.compile(r"t\d+")

_ANSI_RE = re.compile(
    r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"  # OSC, ended by BEL or ST
    r"|\x1b[PX^_][^\x1b]*\x1b\\"  # DCS, SOS, PM, APC strings, ended by ST
    r"|\x1b\[[0-?]*[ -/]*[@-~]"  # CSI
    r"|\x9b[0-?]*[ -/]*[@-~]"  # CSI as one C1 character
    r"|\x1b[ -/]*[0-~]"  # other escape sequences (nF, Fp, Fe, Fs)
    r"|\x1b"  # a lone ESC
)


@dataclass(frozen=True)
class CommandOutput:
    command: str
    exit_code: int | None  # None when killed by timeout
    timed_out: bool
    duration_s: float
    output: str  # merged stdout and stderr, ANSI stripped, decoded, redacted
    truncated_for_model: str  # per DESIGN.md 10.5
    full_output_ref: str  # session-relative path of the full output file


def strip_ansi(text: str) -> str:
    """Remove ANSI escape sequences (CSI, OSC, DCS and the other ESC forms).

    An OSC or DCS string without its terminator loses only its introducer,
    so a stray ESC never swallows the rest of the output.
    """
    if "\x1b" not in text and "\x9b" not in text:
        return text
    return _ANSI_RE.sub("", text)


def decode_output(data: bytes, fallback: Callable[[], int | None] | None) -> str:
    """Decode command output: UTF-8 with replacement, or the console code page.

    When the first `UTF8_CHECK_BYTES` bytes are not valid UTF-8 and
    `fallback` is given (Windows), `fallback()` names a code page and the
    whole output is decoded with it instead. A code page Python does not
    know, 65001 (UTF-8) or None keeps the UTF-8 result.
    """
    text = data.decode("utf-8", errors="replace")
    if fallback is None:
        return text
    head = codecs.getincrementaldecoder("utf-8")(errors="strict")
    try:
        # final=False: a character cut at the 4 KiB boundary is not an error.
        head.decode(data[:UTF8_CHECK_BYTES], final=False)
        return text
    except UnicodeDecodeError:
        pass
    codepage = fallback()
    if not codepage or codepage == 65001:
        return text
    try:
        codec = codecs.lookup(f"cp{codepage}")
    except LookupError:
        return text
    return data.decode(codec.name, errors="replace")


def truncate_output(
    text: str, max_chars: int, head_lines: int = DEFAULT_HEAD_LINES, marker_ref: str = ""
) -> str:
    """Keep the first `head_lines` lines and as much of the tail as fits.

    Text of at most `max_chars` characters is returned unchanged. Otherwise
    the result is the head, one marker line
    `[... N lines omitted; full output in <marker_ref> ...]` (without the
    "; full output in" part when `marker_ref` is empty), and the longest
    run of whole last lines that fits, so the result is at most
    `max_chars` characters (unless `max_chars` is shorter than the marker
    itself). The head takes at most half of the room, so that long head
    lines cannot crowd out the summary that test runners and compilers
    print last. When not even the last line fits whole, its end is kept and
    it counts as omitted. Lines are split on "\\n" only.
    """
    if len(text) <= max_chars:
        return text
    parts = text.split("\n")
    lines = [part + "\n" for part in parts[:-1]]
    if parts[-1]:
        lines.append(parts[-1])
    total = len(lines)
    where = f"; full output in {marker_ref}" if marker_ref else ""

    def marker(omitted: int) -> str:
        noun = "line" if omitted == 1 else "lines"
        return f"[... {omitted} {noun} omitted{where} ...]\n"

    # The longest marker this text can need: more digits never come later.
    available = max_chars - len(f"[... {total} lines omitted{where} ...]\n")
    if available <= 0:
        return marker(total)

    head: list[str] = []
    head_used = 0
    for line in lines[: max(head_lines, 0)]:
        if head_used + len(line) > available // 2:
            break
        head.append(line)
        head_used += len(line)

    tail_start = total
    tail_used = 0
    while (
        tail_start > len(head) and head_used + tail_used + len(lines[tail_start - 1]) <= available
    ):
        tail_start -= 1
        tail_used += len(lines[tail_start])

    if tail_start == total:
        # Not even the last line fits whole: keep its end.
        room = available - head_used
        partial = lines[-1][-room:] if room > 0 else ""
        return "".join(head) + marker(total - len(head)) + partial

    # The real marker may be shorter than the bound; use the room it leaves.
    while tail_start > len(head) + 1:
        candidate = lines[tail_start - 1]
        omitted = tail_start - 1 - len(head)
        if head_used + tail_used + len(candidate) + len(marker(omitted)) > max_chars:
            break
        tail_start -= 1
        tail_used += len(candidate)
    return "".join(head) + marker(tail_start - len(head)) + "".join(lines[tail_start:])


def _compile_filter(pattern: str) -> re.Pattern[str]:
    try:
        return re.compile(pattern)
    except re.error as error:
        raise ConfigError(
            f"output filter {pattern!r} is not a valid regular expression: {error}"
        ) from None


def filter_output(text: str, pattern: str, context: int = FILTER_CONTEXT_LINES) -> str:
    """Keep the lines matching `pattern` (re.search) and `context` lines around each.

    Each run of dropped lines becomes one line
    `[... N lines not matching the filter ...]`. An empty pattern, or one
    that matches no line, returns `text` unchanged, so the model never gets
    an empty result because of a filter. An invalid pattern raises
    `ConfigError`. Lines are split on "\n" only.
    """
    if not pattern:
        return text
    regex = _compile_filter(pattern)
    parts = text.split("\n")
    lines = [part + "\n" for part in parts[:-1]]
    if parts[-1]:
        lines.append(parts[-1])
    keep = [False] * len(lines)
    for index, line in enumerate(lines):
        if regex.search(line.rstrip("\n")):
            for near in range(max(0, index - context), min(len(lines), index + context + 1)):
                keep[near] = True
    if not any(keep):
        return text

    def marker(count: int) -> str:
        noun = "line" if count == 1 else "lines"
        return f"[... {count} {noun} not matching the filter ...]\n"

    result: list[str] = []
    skipped = 0
    for line, kept in zip(lines, keep):
        if not kept:
            skipped += 1
            continue
        if skipped:
            result.append(marker(skipped))
            skipped = 0
        result.append(line)
    if skipped:
        result.append(marker(skipped))
    return "".join(result)


def shell_argv(shell: str | None, command: str) -> str | list[str]:
    """The subprocess argument for `command` under `[commands] shell`."""
    if shell is None or shell.strip() in ("", "auto"):
        if sys.platform == "win32":
            return f'{_comspec(os.environ)} /d /s /c "{command}"'
        return ["/bin/sh", "-c", command]
    try:
        prefix = shlex.split(shell, posix=True)
    except ValueError as error:
        raise ConfigError(f"[commands] shell {shell!r} cannot be split: {error}") from None
    if not prefix:
        raise ConfigError(f"[commands] shell {shell!r} names no program")
    return [*prefix, command]


def _comspec(environ: Mapping[str, str]) -> str:
    """cmd.exe by an absolute path: `COMSPEC`, else `%SystemRoot%\\System32\\cmd.exe`.

    A bare `cmd.exe` would be looked for in the working directory first.
    """
    found = environ.get("COMSPEC") or environ.get("ComSpec") or ""
    if found and ntpath.isabs(found):
        return found
    system_root = environ.get("SystemRoot") or environ.get("windir") or "C:\\Windows"
    return ntpath.join(system_root, "System32", "cmd.exe")


def windows_invocation(
    command: str,
    root: str,
    *,
    environ: Mapping[str, str],
    start: str | None,
    realpath: Callable[[str], str] = os.path.realpath,
) -> tuple[str, str]:
    """The cmd.exe argument string and the working directory for `command` on Windows.

    cmd.exe refuses a UNC working directory and runs in the Windows
    directory instead (M1.F audit). The root is UNC when it lies on a
    mapped network drive (`Path.resolve` turns `H:\\repo` into
    `\\\\server\\share\\repo`) or on a network or WSL path from the start.
    For a mapped drive the directory the user started in (`start`) or one
    of its parents names the root by its drive letter; that form is used.
    Otherwise the command runs after `pushd`, which maps a drive letter for
    the UNC path, from the Windows directory, and `popd` removes that
    letter afterwards (M1.F review: the mapping outlives cmd.exe, so
    without `popd` every command would use up one letter). The command's
    exit code is kept across `popd` in `ULAK_EXIT` (`call` expands
    `%^errorlevel%` when it runs, not when the line is read) and returned
    by a second cmd.exe; when `pushd` fails, nothing runs and the exit
    code is 1. Assumption (documented cmd.exe behaviour, not run here):
    `pushd` accepts a UNC path, `popd` removes its drive letter, and
    `cmd /c` returns the exit code of the last command of the line.
    """
    comspec = _comspec(environ)
    if not root.startswith("\\\\") or root.startswith("\\\\?\\"):
        return f'{comspec} /d /s /c "{command}"', root
    wanted = ntpath.normcase(root.rstrip("\\"))
    current = start
    while current:
        if not current.startswith("\\\\"):
            try:
                same = ntpath.normcase(realpath(current).rstrip("\\")) == wanted
            except (OSError, ValueError):
                same = False
            if same:
                return f'{comspec} /d /s /c "{command}"', current
        parent = ntpath.dirname(current)
        if parent == current:
            break
        current = parent
    system_root = environ.get("SystemRoot") or environ.get("windir") or "C:\\Windows"
    line = (
        f'pushd "{root}" || exit 1 & {command} & call set ULAK_EXIT=%^errorlevel% & popd & '
        f'call "{comspec}" /d /c exit %^ULAK_EXIT%'
    )
    return f'{comspec} /d /s /c "{line}"', system_root


def child_environment(
    base: Mapping[str, str],
    *,
    overrides: Mapping[str, str],
    passthrough: Sequence[str],
    drop: str | None,
    windows: bool | None = None,
) -> dict[str, str]:
    """The environment for a command (DESIGN.md 10.3).

    `base` minus the variable named `drop` (the active backend's
    `api_key_env`; it never passes, not even when listed in `passthrough`)
    and minus every variable whose name matches `SECRET_ENV_RE` unless it is
    in `passthrough`; then `ENV_OVERRIDES`, then `overrides` (`[commands]
    env`), then on Windows `WINDOWS_ENV_OVERRIDES`. Names compare
    case-insensitively on Windows. `windows` defaults to the platform.
    """
    if windows is None:
        windows = sys.platform == "win32"

    def norm(name: str) -> str:
        return name.upper() if windows else name

    allowed = {norm(name) for name in passthrough}
    dropped = norm(drop) if drop else None
    env: dict[str, str] = {}
    for name, value in base.items():
        key = norm(name)
        if key == dropped:
            continue
        if SECRET_ENV_RE.search(name) and key not in allowed:
            continue
        env[name] = value
    for source in (ENV_OVERRIDES, overrides, WINDOWS_ENV_OVERRIDES if windows else {}):
        for name, value in source.items():
            if windows:
                for existing in [k for k in env if k.upper() == name.upper()]:
                    del env[existing]
            env[name] = str(value)
    return env


class _Collector:
    """Reads a pipe on a daemon thread until end of file."""

    def __init__(self, stream: IO[bytes]) -> None:
        self._stream = stream
        self._chunks: list[bytes] = []
        self._kept = 0
        self._dropped = 0
        self._lock = threading.Lock()
        self._thread = threading.Thread(target=self._read, name="ulak-output", daemon=True)
        self._thread.start()

    def _read(self) -> None:
        read = getattr(self._stream, "read1", self._stream.read)
        try:
            while True:
                chunk = read(_READ_CHUNK)
                if not chunk:
                    break
                with self._lock:
                    room = MAX_CAPTURE_BYTES - self._kept
                    if room > 0:
                        self._chunks.append(chunk[:room])
                        self._kept += min(room, len(chunk))
                    self._dropped += max(len(chunk) - max(room, 0), 0)
        except (OSError, ValueError):
            pass
        finally:
            try:
                self._stream.close()
            except OSError:
                pass

    def join(self, timeout_s: float) -> bool:
        """Wait up to `timeout_s` for end of file; True when it was reached."""
        self._thread.join(max(timeout_s, 0.0))
        return not self._thread.is_alive()

    def result(self) -> tuple[bytes, int]:
        """The bytes kept so far and the number of bytes dropped."""
        with self._lock:
            return b"".join(self._chunks), self._dropped


class CommandStartError(UlakError):
    """The shell or program of a command could not be started.

    `filename` is the program (cmd.exe by its path, `/bin/sh`, or the first
    word of `[commands] shell`); `winerror` is the Windows error code of the
    failed start, None elsewhere. The CLI reads both to print the request
    for IT when application control refused the program (DESIGN.md 3.2).
    """

    def __init__(
        self, message: str, *, filename: str | None = None, winerror: int | None = None
    ) -> None:
        super().__init__(message)
        self.filename = filename
        self.winerror = winerror


class CommandRunner:
    """Runs command lines for checks and RUN actions; see the module docstring."""

    def __init__(
        self,
        root: Path,
        shell: str | None,
        timeout_s: float,
        env_overrides: Mapping[str, str],
        env_passthrough: Sequence[str],
        drop_env_var: str | None,
        output_dir: Path,
        redactor: Redactor,
        *,
        output_max_chars: int = DEFAULT_OUTPUT_MAX_CHARS,
        output_filter: str = "",
    ) -> None:
        self.root = Path(root)
        self.shell = shell
        self.timeout_s = timeout_s
        self.env_overrides = dict(env_overrides)
        self.env_passthrough = tuple(env_passthrough)
        self.drop_env_var = drop_env_var
        self.output_dir = Path(output_dir)
        self.redactor = redactor
        self.output_max_chars = output_max_chars
        if output_filter:
            _compile_filter(output_filter)
        self.output_filter = output_filter

    def run(
        self,
        command: str,
        timeout_s: float | None = None,
        *,
        output_filter: str | None = None,
    ) -> CommandOutput:
        """Run `command`.

        `timeout_s` overrides the runner's timeout and `output_filter` the
        runner's filter for this call (a check's `timeout` and `filter`); an
        empty `output_filter` turns filtering off.
        """
        limit = self.timeout_s if timeout_s is None else timeout_s
        pattern = self.output_filter if output_filter is None else output_filter
        if pattern:
            _compile_filter(pattern)
        args = shell_argv(self.shell, command)
        cwd = str(self.root)
        if sys.platform == "win32" and isinstance(args, str):
            try:
                start_dir: str | None = os.getcwd()
            except OSError:
                start_dir = None
            args, cwd = windows_invocation(command, cwd, environ=os.environ, start=start_dir)
        env = child_environment(
            os.environ,
            overrides=self.env_overrides,
            passthrough=self.env_passthrough,
            drop=self.drop_env_var,
        )
        start = time.monotonic()
        deadline = start + limit
        try:
            proc = subprocess.Popen(
                args,
                cwd=cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                start_new_session=sys.platform != "win32",
            )
        except OSError as error:
            program = args if isinstance(args, str) else args[0]
            reason = error.strerror or type(error).__name__
            raise CommandStartError(
                f"cannot start {program!r}: {reason}{procs.app_control_note(error)}",
                # A str is the cmd.exe line of shell_argv or windows_invocation,
                # which both start _comspec(os.environ).
                filename=_comspec(os.environ) if isinstance(args, str) else args[0],
                winerror=procs.start_error_code(error),
            ) from None
        except ValueError as error:
            # An embedded NUL character: no operating system accepts one.
            raise UlakError(f"cannot run the command: {error}") from None
        assert proc.stdout is not None
        # Windows: every process the command starts joins this job, so that
        # the tree can be ended after the command itself has exited (taskkill
        # /T finds no descendants of a process that is gone). None elsewhere.
        job = procs.ProcessJob.attach(proc.pid)
        collector = _Collector(proc.stdout)
        timed_out = False
        try:
            try:
                proc.wait(timeout=limit)
            except subprocess.TimeoutExpired:
                timed_out = True
                if job is not None:
                    job.terminate()
                procs.kill_tree(proc.pid, grace_s=KILL_GRACE_S, poll=proc.poll)
                _wait_quietly(proc, KILL_GRACE_S + DRAIN_AFTER_KILL_S)
            else:
                if not collector.join(deadline - time.monotonic()):
                    # The command exited but something it started holds the
                    # pipe open; end that tree as well.
                    if job is not None:
                        job.terminate()
                    procs.kill_tree(proc.pid, grace_s=KILL_GRACE_S)
        except BaseException:
            # Ctrl+C or any other failure: the commands must not outlive us
            # (in a new session they do not get the terminal's SIGINT).
            if job is not None:
                job.terminate()
            procs.kill_tree(proc.pid, grace_s=0.0, poll=proc.poll)
            raise
        finally:
            if job is not None:
                job.close()
        collector.join(DRAIN_AFTER_KILL_S)
        duration = time.monotonic() - start
        data, dropped = collector.result()

        fallback = procs.console_codepage if sys.platform == "win32" else None
        text = decode_output(data, fallback)
        text = strip_ansi(text).replace("\r\n", "\n")
        if dropped:
            if text and not text.endswith("\n"):
                text += "\n"
            text += f"[... {dropped} more bytes of output not kept ...]\n"
        text = self.redactor.redact(text, OUTPUT_ORIGIN).text

        index, path = self._next_output_path()
        fileops.atomic_write_bytes(path, text.encode("utf-8", "backslashreplace"))
        if _TURN_DIR_RE.fullmatch(self.output_dir.name):
            marker_ref = f"session turn {self.output_dir.name} run {index}"
        else:
            marker_ref = self._output_ref(path)
        return CommandOutput(
            command=command,
            exit_code=None if timed_out else proc.returncode,
            timed_out=timed_out,
            duration_s=duration,
            output=text,
            truncated_for_model=truncate_output(
                filter_output(text, pattern), self.output_max_chars, marker_ref=marker_ref
            ),
            full_output_ref=self._output_ref(path),
        )

    def _next_output_path(self) -> tuple[int, Path]:
        """The first free `run-<k>.txt` after the highest one in output_dir."""
        self.output_dir.mkdir(parents=True, exist_ok=True)
        highest = 0
        for entry in os.listdir(self.output_dir):
            match = _RUN_FILE_RE.fullmatch(entry)
            if match:
                highest = max(highest, int(match.group(1)))
        index = highest + 1
        return index, self.output_dir / f"run-{index}.txt"

    def _output_ref(self, path: Path) -> str:
        if self.output_dir.parent.name == "turns" and _TURN_DIR_RE.fullmatch(self.output_dir.name):
            return f"turns/{self.output_dir.name}/{path.name}"
        return path.absolute().as_posix()


def _wait_quietly(proc: subprocess.Popen[bytes], timeout_s: float) -> None:
    try:
        proc.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        pass

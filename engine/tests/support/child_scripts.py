"""Child programs for the command runner tests.

Each child is a Python source run as `sys.executable -c <code>` through the
platform shell. The source travels base64-encoded, so the command line holds
only letters, digits, `+`, `/`, `=` and a few punctuation characters that
neither `/bin/sh` nor `cmd.exe` interprets inside double quotes, and no
newline (cmd.exe ends a command at a newline). `python_command` builds that
command line; the constants and functions below are the sources.
"""

from __future__ import annotations

import base64
import os
import shlex
import sys
import time

# The fake AWS key is assembled inside the child, so neither this file nor
# the command line holds it as one literal (push protection scans both).
FAKE_AWS_KEY = "AKIA" + "Q2Z3" * 4


def quote_executable(path: str) -> str:
    """`path` quoted as the first word of a platform shell command line."""
    if sys.platform == "win32":
        return f'"{path}"'
    return shlex.quote(path)


def python_command(source: str) -> str:
    """A shell command line that runs `source` with this interpreter."""
    encoded = base64.b64encode(source.encode("utf-8")).decode("ascii")
    code = f"import base64;exec(base64.b64decode('{encoded}').decode('utf-8'))"
    return f'{quote_executable(sys.executable)} -c "{code}"'


def print_lines(*lines: str) -> str:
    return "".join(f"print({line!r})\n" for line in lines)


def exit_with(code: int, text: str = "") -> str:
    return f"import sys\nprint({text!r})\nsys.exit({code})\n"


MERGED_ORDER = """\
import sys
sys.stdout.write('one\\n'); sys.stdout.flush()
sys.stderr.write('two\\n'); sys.stderr.flush()
sys.stdout.write('three\\n'); sys.stdout.flush()
sys.stderr.write('four\\n'); sys.stderr.flush()
"""

READ_STDIN = """\
import sys
data = sys.stdin.read()
print('stdin', len(data))
"""

EMIT_ANSI = """\
import sys
E = chr(27)
sys.stdout.write(E + '[31mred' + E + '[0m plain' + E + '[1;4mbold' + E + '[m\\n')
sys.stdout.write(E + ']0;window title' + chr(7) + 'after-osc\\n')
sys.stdout.write(E + ']8;;http://example.invalid' + E + '\\\\link' + E + ']8;;' + E + '\\\\\\n')
sys.stdout.write(E + '(B' + E + '=keypad' + E + '[?25l' + E + '[2K' + E + '[1Gdone\\n')
sys.stdout.flush()
"""

PRINT_ENV = """\
import json, os
print(json.dumps(dict(os.environ), sort_keys=True))
"""

PRINT_CWD = """\
import os
print(os.getcwd())
"""

PRINT_FAKE_AWS_KEY = """\
key = 'AKIA' + 'Q2Z3' * 4
print('aws_access_key_id = ' + key)
"""

CRLF_OUTPUT = """\
import sys
sys.stdout.buffer.write(b'first\\r\\nsecond\\r\\n')
sys.stdout.flush()
"""

INVALID_UTF8 = """\
import sys
sys.stdout.buffer.write(b'ok \\xff\\xfe end\\n')
sys.stdout.flush()
"""

# Turkish text in Windows code page 1254 (not valid UTF-8).
CP1254_OUTPUT = """\
import sys
sys.stdout.buffer.write('\\u015fi\\u015f \\u0131\\u011f\\u0131r\\n'.encode('cp1254'))
sys.stdout.flush()
"""
CP1254_TEXT = "şiş ığır\n"


def spawn_grandchild_and_sleep(seconds: float) -> str:
    """Print 'pids <own> <grandchild>' and sleep; the grandchild sleeps too."""
    return (
        "import os, subprocess, sys, time\n"
        f"g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep({seconds})'])\n"
        "print('pids', os.getpid(), g.pid, flush=True)\n"
        f"time.sleep({seconds})\n"
    )


def ignore_sigterm_and_sleep(seconds: float) -> str:
    """POSIX only: ignore SIGTERM, print 'pid <own>' and sleep."""
    return (
        "import os, signal, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "print('pid', os.getpid(), flush=True)\n"
        f"time.sleep({seconds})\n"
    )


def print_numbered_lines(count: int) -> str:
    return f"for i in range({count}):\n    print('line', i)\n"


# Process checks used by the timeout tests.

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    _STILL_ACTIVE = 259

    def pid_alive(pid: int) -> bool:
        """True while process `pid` exists and has not exited."""
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        open_process = kernel32.OpenProcess
        open_process.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        open_process.restype = wintypes.HANDLE
        get_exit_code = kernel32.GetExitCodeProcess
        get_exit_code.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        get_exit_code.restype = wintypes.BOOL
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = [wintypes.HANDLE]
        close_handle.restype = wintypes.BOOL
        handle = open_process(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            if not get_exit_code(handle, ctypes.byref(code)):
                return False
            return code.value == _STILL_ACTIVE
        finally:
            close_handle(handle)

    def _kill(pid: int) -> None:
        try:
            os.kill(pid, 9)
        except OSError:
            pass

else:
    import signal

    def pid_alive(pid: int) -> bool:
        """True while process `pid` exists and is not a zombie."""
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        try:
            reaped, _ = os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            # Not our child: a zombie waiting for init counts as dead when
            # ps says so; a plain existing process is alive.
            return not _is_zombie(pid)
        return reaped == 0

    def _is_zombie(pid: int) -> bool:
        import subprocess

        try:
            state = subprocess.run(
                ["ps", "-o", "stat=", "-p", str(pid)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            ).stdout.strip()
        except OSError:
            return False
        return state == "" or state.startswith("Z")

    def _kill(pid: int) -> None:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def force_kill(pid: int, timeout_s: float = 5.0) -> None:
    """Kill `pid` and wait until it is gone, at most `timeout_s` seconds.

    A killed process can still hold its working directory and open files
    for a moment; on Windows that keeps a temporary directory from being
    removed (T6), so cleanups wait here before the directory goes.
    """
    _kill(pid)
    wait_until_dead(pid, timeout_s)


def wait_until_dead(pid: int, timeout_s: float = 5.0) -> bool:
    """Poll until `pid` is gone; True when it went away within the timeout."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if not pid_alive(pid):
            return True
        time.sleep(0.05)
    return not pid_alive(pid)

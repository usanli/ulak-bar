"""Images on the system clipboard (ADR 0034).

The shell reads an image from the clipboard when the user presses Alt+V,
and for the clipboard relay it puts each attached image on the clipboard
after the request, for the user's second paste into the web chat. A
terminal passes only text with Ctrl+V, so this goes through the system's
own tools, one short process per call:

- Windows: powershell.exe with System.Windows.Forms (`Clipboard.GetImage`,
  saved as PNG; a copied image file from Explorer is taken as that file;
  `Clipboard.SetImage`).
- macOS: osascript with the clipboard class `PNGf` (and `JPEG` for a JPEG
  to write).
- Linux: `wl-paste` / `wl-copy` on Wayland, else `xclip`, with the
  media type of the image. A read first lists the offered types
  (`wl-paste --list-types`, `xclip -t TARGETS -o`) and reads only an
  image type that is listed: an xclip process that owns text answers
  every target, image/png included, with that text. A write runs
  through `clipboard.run_writer`, stdout to DEVNULL and stderr to a
  temporary file, because wl-copy and xclip fork a selection owner that
  would hold captured pipes open until the timeout.

The Linux commands were measured on 2026-10-26 in Docker (Debian 13,
xclip 0.13, wl-clipboard 2.2.1 on headless sway; docs/verified-facts.md).
Assumption: the Windows and macOS commands behave as written on Windows
10 and 11 (Windows PowerShell 5.1) and macOS 13 and later; not verified
at implementation time. The test suite never touches the real
clipboard: the shell takes an `ImageClipboard` and the tests give it a
fake.

A read that finds no image returns None; a tool that is missing or
fails (wl-clipboard without a compositor seat, xclip without a display)
raises `ClipboardError` with what to do instead.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Protocol

from ulak.platform.clipboard import (
    ClipboardError,
    empty_clipboard_message,
    run_writer,
    tool_detail,
)

__all__ = ["ImageClipboard", "SystemImageClipboard", "system_image_clipboard"]

TIMEOUT_S = 20.0
# The image types a Linux read takes, in this order of preference.
_IMAGE_TYPES = ("image/png", "image/jpeg", "image/webp", "image/gif")
# What a Windows read prints when the clipboard holds a copied file.
_FILE_MARK = "file:"
# The one X11 tool the image clipboard uses, named in the no-seat hint
# (the text clipboard also falls back to xsel).
_X11_TOOL = "xclip"


class ImageClipboard(Protocol):
    """Reads and writes images on the clipboard."""

    def read_image(self) -> tuple[bytes, str] | None:
        """(bytes, a display name) of the image on the clipboard, or None when there is none."""
        ...

    def write_image(self, path: Path, media_type: str) -> None:
        """Put the image file at `path` on the clipboard."""
        ...


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _run(
    argv: list[str], what: str, *, stdin: bytes | None = None
) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(
            argv,
            input=stdin,
            stdin=None if stdin is not None else subprocess.DEVNULL,
            capture_output=True,
            timeout=TIMEOUT_S,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        raise ClipboardError(f"{what} did not finish within {TIMEOUT_S:g} s") from None
    except OSError as error:
        raise ClipboardError(f"{what}: cannot start {argv[0]} ({error.strerror})") from None


def _detail(data: bytes) -> str:
    text = data.decode("utf-8", "replace").strip().splitlines()
    return text[0][:200] if text else ""


class SystemImageClipboard:
    """The image clipboard of this machine; `platform` and `env` pick the tools."""

    def __init__(self, platform: str | None = None, env: Mapping[str, str] | None = None) -> None:
        self.platform = platform or sys.platform
        self.env: Mapping[str, str] = os.environ if env is None else env

    # Reading

    def read_image(self) -> tuple[bytes, str] | None:
        folder = tempfile.mkdtemp(prefix="ulak-image-")
        target = Path(folder) / "clipboard.png"
        try:
            if self.platform == "win32":
                return self._read_windows(target)
            if self.platform == "darwin":
                return self._read_macos(target)
            return self._read_linux()
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def _read_windows(self, target: Path) -> tuple[bytes, str] | None:
        script = (
            "Add-Type -AssemblyName System.Windows.Forms; Add-Type -AssemblyName System.Drawing; "
            "$files = [System.Windows.Forms.Clipboard]::GetFileDropList(); "
            "if ($files.Count -ge 1) { Write-Output ('" + _FILE_MARK + "' + $files[0]); exit 0 }; "
            "$image = [System.Windows.Forms.Clipboard]::GetImage(); "
            "if ($image -eq $null) { exit 3 }; "
            "$image.Save(" + _ps_quote(str(target)) + ", [System.Drawing.Imaging.ImageFormat]::Png)"
        )
        done = _run(
            [_powershell(), "-NoProfile", "-NonInteractive", "-STA", "-Command", script],
            "reading an image from the clipboard",
        )
        if done.returncode == 3:
            return None
        if done.returncode != 0:
            raise ClipboardError(
                f"reading an image from the clipboard failed (exit {done.returncode}): "
                f"{_detail(done.stderr)}"
            )
        printed = done.stdout.decode("utf-8", "replace").strip()
        if printed.startswith(_FILE_MARK):
            path = Path(printed[len(_FILE_MARK) :])
            try:
                return path.read_bytes(), path.name
            except OSError as error:
                raise ClipboardError(f"{path.name}: cannot read it ({error.strerror})") from None
        return _read_file(target)

    def _read_macos(self, target: Path) -> tuple[bytes, str] | None:
        script = [
            "-e",
            f'set target to open for access (POSIX file "{_osa(target)}") with write permission',
            "-e",
            "try",
            "-e",
            "write (the clipboard as \u00abclass PNGf\u00bb) to target",
            "-e",
            "on error",
            "-e",
            "close access target",
            "-e",
            "error number 3",
            "-e",
            "end try",
            "-e",
            "close access target",
        ]
        done = _run(["osascript", *script], "reading an image from the clipboard")
        if done.returncode != 0:
            return None
        return _read_file(target)

    def _read_linux(self) -> tuple[bytes, str] | None:
        search = self.env.get("PATH")
        wl_paste = (
            shutil.which("wl-paste", path=search) if self.env.get("WAYLAND_DISPLAY") else None
        )
        xclip = shutil.which("xclip", path=search)
        if wl_paste:
            list_argv = [wl_paste, "--list-types"]
        elif xclip:
            list_argv = [xclip, "-selection", "clipboard", "-t", "TARGETS", "-o"]
        else:
            raise ClipboardError(
                "no wl-paste or xclip to read an image; install one, or paste the image's file path"
            )
        listed = _linux_output(list_argv, "listing the clipboard types")
        types = listed.decode("utf-8", "replace").split() if listed else []
        kind = next((name for name in _IMAGE_TYPES if name in types), None)
        if kind is None:
            return None
        if wl_paste:
            read_argv = [wl_paste, "--type", kind]
        else:
            read_argv = [list_argv[0], "-selection", "clipboard", "-t", kind, "-o"]
        data = _linux_output(read_argv, "reading an image from the clipboard")
        return (data, "clipboard.png") if data else None

    # Writing

    def write_image(self, path: Path, media_type: str) -> None:
        if self.platform == "win32":
            script = (
                "Add-Type -AssemblyName System.Windows.Forms; "
                "Add-Type -AssemblyName System.Drawing; "
                "$image = [System.Drawing.Image]::FromFile(" + _ps_quote(str(path)) + "); "
                "[System.Windows.Forms.Clipboard]::SetImage($image)"
            )
            done = _run(
                [_powershell(), "-NoProfile", "-NonInteractive", "-STA", "-Command", script],
                "putting the image on the clipboard",
            )
        elif self.platform == "darwin":
            kind = "JPEG" if media_type == "image/jpeg" else "PNGf"
            line = (
                f'set the clipboard to (read (POSIX file "{_osa(path)}") '
                f"as \u00abclass {kind}\u00bb)"
            )
            done = _run(["osascript", "-e", line], "putting the image on the clipboard")
        else:
            self._write_linux(path, media_type)
            return
        if done.returncode != 0:
            raise ClipboardError(
                f"putting the image on the clipboard failed (exit {done.returncode}): "
                f"{_detail(done.stderr)}"
            )

    def _write_linux(self, path: Path, media_type: str) -> None:
        search = self.env.get("PATH")
        wl_copy = shutil.which("wl-copy", path=search) if self.env.get("WAYLAND_DISPLAY") else None
        xclip = shutil.which("xclip", path=search)
        if wl_copy:
            argv = [wl_copy, "--type", media_type]
        elif xclip:
            argv = [xclip, "-selection", "clipboard", "-t", media_type, "-i"]
        else:
            raise ClipboardError("no wl-copy or xclip to put an image on the clipboard")
        what = "putting the image on the clipboard"
        try:
            data = path.read_bytes()
        except OSError as error:
            raise ClipboardError(f"{path.name}: cannot read it ({error.strerror})") from None
        try:
            returncode, detail = run_writer(argv, data, timeout=TIMEOUT_S)
        except subprocess.TimeoutExpired:
            raise ClipboardError(f"{what} did not finish within {TIMEOUT_S:g} s") from None
        except OSError as error:
            raise ClipboardError(f"{what}: cannot start {argv[0]} ({error.strerror})") from None
        if returncode != 0:
            raise ClipboardError(
                f"{what} failed (exit {returncode})"
                + (f": {tool_detail(detail, _X11_TOOL)}" if detail else "")
            )


def _linux_output(argv: list[str], what: str) -> bytes | None:
    """stdout of a Linux reading tool; None when it says the clipboard has nothing of that type."""
    done = _run(argv, what)
    if done.returncode == 0:
        return done.stdout
    detail = _detail(done.stderr)
    if empty_clipboard_message(detail):
        return None
    raise ClipboardError(
        f"{what} failed (exit {done.returncode})"
        + (f": {tool_detail(detail, _X11_TOOL)}" if detail else "")
    )


def _read_file(target: Path) -> tuple[bytes, str] | None:
    try:
        data = target.read_bytes()
    except OSError:
        return None
    return (data, "clipboard.png") if data else None


def _osa(path: Path) -> str:
    """A path inside an AppleScript string literal."""
    return str(path).replace("\\", "\\\\").replace('"', '\\"')


def _powershell() -> str:
    system_root = os.environ.get("SystemRoot") or os.environ.get("windir") or ""
    candidate = os.path.join(system_root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    if system_root and os.path.isfile(candidate):
        return candidate
    raise ClipboardError("powershell.exe was not found; paste the image's file path instead")


def system_image_clipboard() -> ImageClipboard:
    """The image clipboard of this machine."""
    return SystemImageClipboard()

"""What ulak can tell about a project folder by looking at it."""

from __future__ import annotations

import json
import os
import re
import shutil
from collections.abc import Mapping
from pathlib import Path

from ulak.core.config import PROJECT_FILE
from ulak.core.home import holds_home

# Marker files in the project folder, and the command that runs its tests.
_TESTS: tuple[tuple[tuple[str, ...], str], ...] = (
    (
        ("pyproject.toml", "setup.py", "setup.cfg", "tox.ini", "pytest.ini"),
        "python -m pytest -q",
    ),
    (("package.json",), "npm test"),
    (("Cargo.toml",), "cargo test"),
    (("go.mod",), "go test ./..."),
    (("Package.swift",), "swift test"),
    (("pom.xml",), "mvn -q test"),
    (("build.gradle", "build.gradle.kts"), "gradle test"),
    (("*.sln", "*.csproj", "*.fsproj"), "dotnet test"),
    (("Makefile", "makefile", "GNUmakefile"), "make test"),
)
# A Makefile rule line: target names, then one colon (not `:=` or `::=`).
_MAKE_RULE = re.compile(
    r"^([A-Za-z0-9_][A-Za-z0-9_.+/-]*(?:[ \t]+[A-Za-z0-9_][A-Za-z0-9_.+/-]*)*)[ \t]*:(?![:=])"
)
_MAX_BYTES = 1024 * 1024
# The text of the test script `npm init` writes; that script only fails.
_NPM_PLACEHOLDER = "no test specified"


def test_commands(root: Path) -> list[str]:
    """The commands that run the project's tests, from the marker files in `root`."""
    found: list[str] = []
    for markers, command in _TESTS:
        for marker in markers:
            try:
                if "*" in marker:
                    present = any(path.is_file() for path in root.glob(marker))
                else:
                    present = (root / marker).is_file()
            except OSError:
                present = False
            if not present:
                continue
            if command.startswith("python "):
                command = _python(root) + command.removeprefix("python")
            if command == "npm test":
                present = _has_npm_test(root / marker)
            elif command == "make test":
                present = "test" in make_targets(root / marker)
            if present:
                found.append(command)
            break
    return found


def _python(root: Path) -> str:
    """The project's own Python, or the name this computer has for it."""
    for folder in (".venv", "venv"):
        for program in ("bin/python", "Scripts/python.exe"):
            if (root / folder / program).exists():
                return f"{folder}/{program}"
    return "python" if shutil.which("python") or not shutil.which("python3") else "python3"


def make_targets(path: Path) -> list[str]:
    """The explicit targets of a Makefile in file order; [] when it cannot be read."""
    targets: dict[str, None] = {}
    for line in _head(path).decode("utf-8", errors="replace").splitlines():
        match = _MAKE_RULE.match(line)
        for name in match.group(1).split() if match is not None else ():
            targets.setdefault(name, None)
    return list(targets)


def _has_npm_test(path: Path) -> bool:
    try:
        value = json.loads(_head(path).decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return False
    scripts = value.get("scripts") if isinstance(value, Mapping) else None
    command = scripts.get("test") if isinstance(scripts, Mapping) else None
    return isinstance(command, str) and bool(command.strip()) and _NPM_PLACEHOLDER not in command


def _head(path: Path) -> bytes:
    try:
        with open(path, "rb") as handle:
            return handle.read(_MAX_BYTES)
    except OSError:
        return b""


def refused_folder(folder: Path) -> str:
    """Why `folder` cannot be opened; "" when it can.

    ulak's own folder and whatever holds it: an EDIT there would go around
    the checks of the memory and of the settings. And the home folder or a
    drive root, unless it is a project itself.
    """
    if holds_home(folder):
        return (
            "This folder holds ulak's own folder; change memory from the Memory page or by hand."
        )
    if _is_top(folder):
        return f"{folder} is not a project folder; choose the project's own folder"
    return ""


def _is_top(folder: Path) -> bool:
    try:
        if (folder / ".git").exists() or (folder / PROJECT_FILE).is_file():
            return False
    except OSError:
        pass
    try:
        here = folder.resolve()
    except OSError:
        return True
    if here.parent == here:
        return True
    try:
        home = Path.home().resolve()
        # By identity too: a file system that ignores case, and the macOS
        # firmlink /System/Volumes/Data, keep another spelling of the same folder.
        return here == home or os.path.samefile(here, home)
    except (OSError, RuntimeError):
        return False

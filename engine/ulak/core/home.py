"""ulak's own folder: settings, memory and what it keeps about the folders it opened.

    config.toml, trusted.json     the user's settings
    project-settings/<slug>.toml  the settings of a project in memory
    memory/                       the memory, a git repository of its own
    state/                        sessions, caches, locks

Nothing of ulak's own is written into a project folder. What belongs to one is
in `state/folders/<key16>/`, where the key is made from its path.
"""

from __future__ import annotations

import hashlib
import json
import os
import posixpath
import shutil
import sys
import unicodedata
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ulak.platform import fileops
from ulak.platform.lock import FileLock

CONFIG_FILE = "config.toml"
TRUST_FILE = "trusted.json"
FOLDER_FILE = "folder.json"
# How long a change of the memory waits for another process.
LOCK_TIMEOUT_S = 15.0
_FOLDS_CASE = ("win32", "darwin")


def ulak_home(env: Mapping[str, str] | None = None, platform: str | None = None) -> Path:
    """Where ulak's folder is.

    ULAK_HOME wins when it is absolute, then ULAK_CONFIG_DIR, its older name.
    Windows: %LOCALAPPDATA%\\ulak. Elsewhere $XDG_CONFIG_HOME/ulak when that is
    absolute, else ~/.config/ulak.
    """
    env = os.environ if env is None else env
    platform = platform or sys.platform
    named = env.get("ULAK_HOME", "")
    if named and (os.path.isabs(named) or posixpath.isabs(named)):
        return Path(named)
    older = env.get("ULAK_CONFIG_DIR", "")
    if older:
        return Path(older)
    if platform == "win32":
        local = env.get("LOCALAPPDATA", "")
        if local:
            return Path(local) / "ulak"
        return _user_folder(env, "USERPROFILE") / "AppData" / "Local" / "ulak"
    xdg = env.get("XDG_CONFIG_HOME", "")
    # The XDG specification says relative paths are invalid and ignored.
    if xdg and posixpath.isabs(xdg):
        return Path(xdg) / "ulak"
    return _user_folder(env, "HOME") / ".config" / "ulak"


def _user_folder(env: Mapping[str, str], name: str) -> Path:
    value = env.get(name, "")
    return Path(value) if value else Path.home()


# Folders


def fold_path(path: str | os.PathLike[str], platform: str | None = None) -> str:
    """A path as it is compared: absolute, `/`, NFC, and without case where files have none."""
    text = unicodedata.normalize("NFC", os.path.abspath(path).replace("\\", "/"))
    return text.casefold() if (platform or sys.platform) in _FOLDS_CASE else text


def within(key: str, folder: str) -> bool:
    """Whether the folded path `key` is the folded path `folder` or below it."""
    return key == folder or key.startswith(folder.rstrip("/") + "/")


def folder_key(root: Path) -> str:
    return fold_path(root.resolve())


def key16(root: Path) -> str:
    return hashlib.sha256(folder_key(root).encode("utf-8", "surrogatepass")).hexdigest()[:16]


def state_dir(root: Path) -> Path:
    """Where everything about the folder `root` is kept."""
    return ulak_home() / "state" / "folders" / key16(root)


def read_folder(root: Path) -> dict[str, Any]:
    """What is known about the folder: its project, and what the user decided about it."""
    return read_json(state_dir(root) / FOLDER_FILE)


def update_folder(root: Path, **changes: Any) -> dict[str, Any]:
    """Change fields of `folder.json`; a field set to None goes."""
    data = {**read_folder(root), "root": str(root), **changes}
    data = {name: value for name, value in data.items() if value is not None}
    write_json(state_dir(root) / FOLDER_FILE, data)
    return data


def holds_home(folder: Path) -> bool:
    """Whether `folder` is ulak's folder, lies in it or holds it."""
    home = ulak_home()
    for one, other in ((folder, home), (folder.resolve(), home.resolve())):
        here, there = fold_path(one), fold_path(other)
        if within(here, there) or within(there, here):
            return True
    # By identity too, for another spelling of the same folder.
    for inner, outer in ((home.resolve(), folder), (folder.resolve(), home)):
        for path in (inner, *inner.parents):
            try:
                if os.path.samefile(path, outer):
                    return True
            except OSError:
                continue
    return False


def ignores_case(root: Path) -> bool:
    """Whether the folder's file system takes `A` and `a` for one name; nothing is written."""
    known = read_folder(root)
    if isinstance(known.get("case_insensitive"), bool):
        return bool(known["case_insensitive"])
    found = _measure_case(root)
    if found is None:
        return sys.platform in _FOLDS_CASE
    if known:
        try:
            update_folder(root, case_insensitive=found)
        except (OSError, fileops.FileOpError):
            pass
    return found


def _measure_case(root: Path) -> bool | None:
    try:
        entry = next((e for e in root.iterdir() if _swapped(e.name) != e.name), root)
    except OSError:
        return None
    other = _swapped(entry.name)
    if other == entry.name:
        return None
    try:
        return os.path.samefile(entry, entry.with_name(other))
    except FileNotFoundError:
        return False
    except OSError:
        return None


def _swapped(name: str) -> str:
    return "".join(c.swapcase() if c.isascii() else c for c in name)


# Files of `state/`


def read_json(path: Path) -> dict[str, Any]:
    """The object in a JSON file; {} when there is none that can be read."""
    try:
        data = json.loads(path.read_bytes().decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def write_json(path: Path, data: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # ASCII escapes, for a path that is not valid Unicode.
    payload = json.dumps(data, indent=2, sort_keys=True).encode("ascii") + b"\n"
    fileops.atomic_write_bytes(path, payload)


def memory_lock(home: Path | None = None) -> FileLock:
    """The lock for every change of the memory and of the files in `state/` about it."""
    return FileLock((home or ulak_home()) / "state" / "memory.lock")


# Setting up


def no_hooks(home: Path) -> Path:
    return home / "state" / "no-hooks"


def set_up(env: Mapping[str, str] | None = None, platform: str | None = None) -> list[str]:
    """Make ulak's folder; what the user should be told. Call it with the memory lock held."""
    env = os.environ if env is None else env
    platform = platform or sys.platform
    home = ulak_home(env, platform)
    for folder in (no_hooks(home), home / "state" / "idle"):
        folder.mkdir(parents=True, exist_ok=True)
    ignore = home / ".gitignore"
    if not ignore.exists():
        # A dotfiles repository around it must not take the memory along.
        fileops.atomic_write_bytes(ignore, b"*\n")
    return _from_roaming(env, home) if platform == "win32" else []


def _from_roaming(env: Mapping[str, str], home: Path) -> list[str]:
    """Copy the settings from %APPDATA%\\ulak, where they were before."""
    if env.get("ULAK_HOME") or env.get("ULAK_CONFIG_DIR"):
        return []
    roaming = env.get("APPDATA", "")
    base = Path(roaming) if roaming else _user_folder(env, "USERPROFILE") / "AppData" / "Roaming"
    old = base / "ulak"
    if (home / CONFIG_FILE).exists() or not (old / CONFIG_FILE).is_file():
        return []
    for name in (CONFIG_FILE, TRUST_FILE):
        if (old / name).is_file() and not (home / name).exists():
            shutil.copyfile(old / name, home / name)
    return [f"Copied your settings from {old} to {home}."]

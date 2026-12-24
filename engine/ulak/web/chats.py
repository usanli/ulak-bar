"""Chats and folders of the gui session (G4).

`ChatsMixin` lists the stored sessions of every known folder as chats,
renames, starts and deletes chats, switches the open folder and lists
subfolders for the folder picker. The folder list is kept in
`gui-folders.json` in the global directory (`read_folders`,
`write_folders`); a chat's title in `title.txt` in its session
directory.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import string
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ulak.cli import i18n
from ulak.cli.commands_session import _delete_session_dir, _is_junction, printable_error
from ulak.cli.commands_setup import home_or_drive_root
from ulak.cli.shell import _error_text
from ulak.core.config import PROJECT_FILE
from ulak.core.loop import action_types, load_session
from ulak.core.session import EVENTS_FILE, STATE_FILE, Session, sessions_dir
from ulak.core.types import UlakError
from ulak.platform import fileops
from ulak.tools import ToolRegistry
from ulak.web.core import NEEDS_FOLDER, NOT_A_CHAT_FOLDER, Loaded, SessionCore

# The title the user gave a chat, inside its session directory.
TITLE_FILE = "title.txt"
# The longest chat title, in characters.
MAX_TITLE = 80
UNTITLED = "Untitled chat"
# G4: the folders the chat list shows, newest first, in the global directory.
FOLDERS_FILE = "gui-folders.json"
MAX_FOLDERS = 30
# The most subfolders `browse` lists.
MAX_BROWSE = 2000
_SESSION_ID = re.compile(r"\d{8}T\d{6}Z-[0-9a-f]{4}")
_STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


class ChatsMixin(SessionCore):
    """The chat list and its folders (G4): list, rename, new, delete, open, browse."""

    def sessions(self) -> list[dict[str, Any]]:
        """The stored sessions of the repository, the last updated first (read only)."""
        result: list[dict[str, Any]] = self.session_list()["sessions"]
        return result

    def session_list(self) -> dict[str, Any]:
        """The chats for the page: `{"current": id or None, "sessions": [...]}`.

        Each entry has the title, when the session was created and last
        updated (events.jsonl), its state, mode, turn and backend, whether
        it can be opened with the backend in use, and whether it is the
        open one. The backend and first line of a session are kept while
        the size and time of its files stay the same.
        """
        with self.cond:
            machine = self.machine
            current = machine.session.id if machine is not None else None
            backend = self.backend.spec.name
            registry = self.registry
        types = action_types(registry)
        items: list[tuple[float, str, dict[str, Any]]] = []
        folders = self.known_folders()
        roots = [Path(item["path"]) for item in folders if item["exists"]]
        if not self.needs_folder and self.root not in roots:
            roots.insert(0, self.root)
        for root in roots:
            try:
                self._list_folder(root, types, backend, current, items)
            except (UlakError, OSError):
                continue
        items.sort(key=lambda item: (item[0], item[1]), reverse=True)
        listed = {item[1] for item in items}
        key = f"{self.root}|{current}" if current is not None else None
        return {
            "current": current if key in listed else None,
            "root": str(self.root),
            "folders": folders,
            "sessions": [item[2] for item in items],
        }

    def _list_folder(
        self,
        root: Path,
        types: Any,
        backend: str,
        current: str | None,
        items: list[tuple[float, str, dict[str, Any]]],
    ) -> None:
        """Add the chats of the folder `root` to `items` (key `<root>|<id>`)."""
        base = sessions_dir(root)
        if not base.is_dir():
            return
        here = root == self.root
        for summary in Session.list_sessions(root, action_types=types):
            folder = base / summary.id
            created = summary.created.timestamp()
            updated = created
            try:
                state_stat = os.stat(folder / STATE_FILE)
            except OSError:
                continue
            stamp: tuple[int, ...] = (state_stat.st_mtime_ns, state_stat.st_size)
            try:
                events_stat = os.stat(folder / EVENTS_FILE)
            except OSError:
                pass
            else:
                updated = events_stat.st_mtime
                stamp += (events_stat.st_mtime_ns, events_stat.st_size)
            cache_key = f"{root}|{summary.id}"
            with self._listing_lock:
                cached = self._listing.get(cache_key)
            if cached is not None and cached[0] == stamp:
                session_backend, first = cached[1], cached[2]
            else:
                try:
                    loaded = Session.load(root, summary.id, action_types=types)
                except UlakError:
                    continue
                session_backend = loaded.state.backend
                first = _first_line(loaded.state.task)
                with self._listing_lock:
                    self._listing[cache_key] = (stamp, session_backend, first)
            custom = _read_title(folder)
            entry = {
                "id": summary.id,
                "title": custom or first or UNTITLED,
                "custom_title": bool(custom),
                "created": _stamp(created),
                "updated": _stamp(updated),
                "state": summary.state,
                "mode": summary.mode,
                "turn": summary.turn,
                "backend": session_backend,
                "usable": session_backend == backend,
                "current": here and summary.id == current,
                "root": str(root),
                "folder": root.name or str(root),
            }
            items.append((updated, cache_key, entry))

    def _chat_dir(self, session_id: str, root: object = None) -> Path:
        """The directory of the stored session `session_id`; UlakError when there is none.

        `root` names a known folder (G4); without it the open folder.
        """
        if not _SESSION_ID.fullmatch(session_id):
            raise UlakError("no such chat")
        path = sessions_dir(self._known_root(root)) / session_id
        if not (path / STATE_FILE).is_file():
            raise UlakError("no such chat")
        return path

    def rename(self, session_id: str, title: object, root: object = None) -> None:
        """`chat_rename`: give a chat a title; an empty one goes back to the first message.

        Characters that are not printable become spaces, runs of white
        space one space, and the title is cut at `MAX_TITLE` characters.
        Allowed at any time: it changes only `title.txt` of the session.
        """
        if title is not None and not isinstance(title, str):
            raise UlakError("the title must be text")
        path = self._chat_dir(session_id, root) / TITLE_FILE
        clean = _clean_title(title or "")
        if clean:
            fileops.atomic_write_bytes(path, clean.encode("utf-8"))
        else:
            with contextlib.suppress(FileNotFoundError):
                path.unlink()
        self._chats_changed()

    def _chat_new(self) -> None:
        """`chat_new`: an empty transcript; the open chat stays as it is and can be reopened."""
        with self.cond:
            self.machine = None
            self.relay = None
            self.note = None
            self.last_session = None
            self._baseline_notes = []
            self.blocks.clear()
            self.epoch += 1
            self.chats_version += 1
            self._changed()

    def _delete_chat(self, session_id: str, root: object = None) -> None:
        """`chat_delete`: delete a stored session; the open one leaves the page first."""
        path = self._chat_dir(session_id, root)
        here = path.parent == sessions_dir(self.root)
        if os.path.islink(path) or _is_junction(path):
            raise UlakError(f"{path} is a link; not deleted")
        machine = self.machine
        if here and machine is not None and machine.session.id == session_id:
            with self.cond:
                self.machine = None
                self.relay = None
                self.note = None
                self.blocks.clear()
                self.epoch += 1
                self._changed()
        if here and self.last_session == session_id:
            self.last_session = None
        try:
            _delete_session_dir(path)
        finally:
            with self._listing_lock:
                self._listing.pop(f"{path.parent.parent.parent}|{session_id}", None)
            self._chats_changed()

    # Folders (G4)

    def known_folders(self) -> list[dict[str, Any]]:
        """The folders of the chat list, newest first: path, name, whether it exists, current."""
        with self.cond:
            folders = list(self._folders)
            root = None if self.needs_folder else str(self.root)
        result: list[dict[str, Any]] = []
        for text in folders:
            path = Path(text)
            try:
                exists = path.is_dir()
            except OSError:
                exists = False
            result.append(
                {
                    "path": text,
                    "name": path.name or text,
                    "exists": exists,
                    "current": text == root,
                }
            )
        return result

    def _known_root(self, root: object) -> Path:
        """The folder `root` names when it is the open one or a known one; UlakError otherwise."""
        if root is None or root == "" or root == str(self.root):
            return self.root
        if not isinstance(root, str):
            raise UlakError("the folder must be text")
        with self.cond:
            known = root in self._folders
        if not known:
            raise UlakError("no such chat")
        return Path(root)

    def _open_folder(self, root: object) -> bool:
        """Make `root` the folder of the open chat; False (and an error shown) when it cannot.

        The configuration and backend are loaded for the folder as `ulak
        gui --root` would; a project file question is asked in the page.
        The open chat is left as it is, as New chat leaves it. The home
        folder and a drive root are refused unless they hold `ulak.toml`
        or `.git`, as the terminal refuses them (R3).
        """
        if root is None or root == "":
            if self.needs_folder:
                self.add("notice", NEEDS_FOLDER)
                return False
            return True
        target = self._load_folder(root, picked=True)
        if target is None:
            return False
        self._enter_folder(*target)
        return True

    def _load_folder(
        self, root: object, *, picked: bool = False
    ) -> tuple[Path, Loaded | None] | None:
        """The folder `root` and its configuration loaded, not used yet; None (and an error shown).

        The configuration is None for the open folder, which needs no load.
        `picked` (a folder chosen for a new chat) refuses the home folder
        and a drive root without `ulak.toml` or `.git`; the open folder
        stays usable unless the page still asks for one.
        """
        if not isinstance(root, str):
            self.add("error", "the folder must be text")
            return None
        try:
            path = Path(root).expanduser()
            if not path.is_absolute():
                raise UlakError(f"{root} is not a full path")
            path = path.resolve()
            if not path.is_dir():
                raise UlakError(f"{root} is not a folder")
        except OSError as error:
            self.add("error", printable_error(f"{root} is not a folder: {error}", self.config))
            return None
        except UlakError as error:
            self.add("error", printable_error(str(error), self.config))
            return None
        if picked and (self.needs_folder or path != self.root) and refused_folder(path):
            text = i18n.tr(NOT_A_CHAT_FOLDER, folder=str(path))
            self.add("error", printable_error(text, self.config))
            return None
        if path == self.root:
            return path, None
        loader = self.load_root
        if loader is None:
            self.add("error", "cannot open another folder here; start ulak gui in that folder")
            return None
        try:
            loaded = loader(path)
        except (UlakError, OSError) as error:
            self.add("error", printable_error(_error_text(error), self.config))
            return None
        return path, loaded

    def _enter_folder(self, path: Path, loaded: Loaded | None) -> None:
        """Switch to the folder `_load_folder` loaded (None: the open folder)."""
        if loaded is not None:
            with self.cond:
                self.root = path
            self._apply(loaded)
            self.mode = loaded.config.core.default_mode
        self._remember(path)
        if loaded is not None:
            for note in loaded.notes:
                self.add("warning" if note.startswith("warning:") else "notice", note)

    def _open_chat(self, root: object, session_id: str) -> None:
        """`session`: open a saved chat, in its own folder.

        The chat is loaded before anything switches: when it cannot be
        opened, the open folder, backend and chat stay as they are, so the
        next message cannot start in the other folder under this one's
        history.
        """
        if root is None or root == "":
            if self.needs_folder:
                self.add("notice", NEEDS_FOLDER)
                return
            self._select(session_id)
            return
        target = self._load_folder(root)
        if target is None:
            return
        path, loaded = target
        if loaded is not None:
            registry = ToolRegistry.discover(loaded.config.core.plugins)
            try:
                session = load_session(path, session_id, registry)
            except (UlakError, OSError) as error:
                self.add("error", printable_error(_error_text(error), self.config))
                return
            if session.state.backend != loaded.backend.spec.name:
                self.add("error", "that session used another backend; start ulak gui with it")
                return
        self._enter_folder(path, loaded)
        self._select(session_id)

    def _remember(self, root: Path) -> None:
        """Put `root` first in the folder list and store the list; not stored without a global directory."""
        with self.cond:
            self.needs_folder = False
            self._folders = _with_folder(self._folders, root)
            folders = list(self._folders)
            self.chats_version += 1
            self._changed()
        if self.global_dir is not None:
            write_folders(self.global_dir, folders)

    def browse(self, path: str) -> dict[str, Any]:
        """The subfolders of `path` for the folder picker (read only; G4).

        An empty path starts at the home directory. Names that start with
        a dot or a dollar sign are left out; `project` says whether a
        folder holds `.git` or `ulak.toml`. `drives` lists the drive
        letters on Windows. UlakError when `path` is not a folder.
        """
        start = Path(path).expanduser() if path else Path.home()
        if not start.is_absolute():
            raise UlakError(f"{path} is not a full path")
        try:
            folder = start.resolve()
            if not folder.is_dir():
                raise UlakError(f"{path} is not a folder")
            entries: list[dict[str, Any]] = []
            with os.scandir(folder) as found:
                for entry in found:
                    if entry.name.startswith((".", "$")):
                        continue
                    try:
                        if not entry.is_dir():
                            continue
                    except OSError:
                        continue
                    child = folder / entry.name
                    entries.append(
                        {"name": entry.name, "path": str(child), "project": _is_project(child)}
                    )
                    if len(entries) >= MAX_BROWSE:
                        break
        except PermissionError:
            raise UlakError(f"cannot read {path}: permission denied") from None
        except OSError as error:
            raise UlakError(f"cannot read {path}: {error.strerror or error}") from None
        entries.sort(key=lambda entry: str(entry["name"]).casefold())
        parent = folder.parent
        return {
            "path": str(folder),
            "name": folder.name or str(folder),
            "parent": str(parent) if parent != folder else None,
            "project": _is_project(folder),
            "home": str(Path.home()),
            "drives": _drives(),
            "dirs": entries,
        }


def read_folders(global_dir: Path | None) -> list[str]:
    """The stored folder list of `ulak gui` (G4); empty when there is none or it is damaged."""
    if global_dir is None:
        return []
    try:
        with open(global_dir / FOLDERS_FILE, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return []
    found: list[str] = []
    items = data.get("folders") if isinstance(data, dict) else None
    for item in items if isinstance(items, list) else []:
        text = item.get("path") if isinstance(item, dict) else None
        if isinstance(text, str) and text and text not in found:
            found.append(text)
    return found[:MAX_FOLDERS]


def write_folders(global_dir: Path, folders: Sequence[str]) -> None:
    """Store the folder list; a failure only means the list is not kept for the next start."""
    stamp = datetime.now(UTC).strftime(_STAMP_FORMAT)
    data = {"folders": [{"path": text, "used": stamp} for text in folders[:MAX_FOLDERS]]}
    with contextlib.suppress(OSError):
        global_dir.mkdir(parents=True, exist_ok=True)
        fileops.atomic_write_bytes(
            global_dir / FOLDERS_FILE,
            (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
        )


def _with_folder(folders: Sequence[str], root: Path) -> list[str]:
    text = str(root)
    return [text, *(item for item in folders if item != text)][:MAX_FOLDERS]


def refused_folder(folder: Path) -> bool:
    """R3 in the gui (G4): the home folder or a drive root without `ulak.toml` or `.git`."""
    return home_or_drive_root(folder) and not _is_project(folder)


def _is_project(folder: Path) -> bool:
    try:
        return (folder / ".git").exists() or (folder / PROJECT_FILE).is_file()
    except OSError:
        return False


def _drives() -> list[str]:
    """The drive roots on Windows (`C:\\`), none elsewhere."""
    if sys.platform != "win32":
        return []
    found: list[str] = []
    for letter in string.ascii_uppercase:
        drive = f"{letter}:\\"
        with contextlib.suppress(OSError):
            if os.path.isdir(drive):
                found.append(drive)
    return found


def _clean_title(text: str) -> str:
    """A title as the list shows it: printable, one line, at most `MAX_TITLE` characters."""
    shown = "".join(char if char.isprintable() else " " for char in text)
    return " ".join(shown.split())[:MAX_TITLE].rstrip()


def _first_line(task: str) -> str:
    """The first line of a session's first message that holds text, cleaned; "" without one."""
    for line in task.splitlines():
        clean = _clean_title(line)
        if clean:
            return clean
    return ""


def _read_title(folder: Path) -> str:
    """The title the user gave the session in `folder`; "" when there is none."""
    try:
        data = (folder / TITLE_FILE).read_bytes()
    except OSError:
        return ""
    return _clean_title(data[: MAX_TITLE * 4].decode("utf-8", errors="replace"))


def _title(folder: Path, task: str) -> str:
    return _read_title(folder) or _first_line(task) or UNTITLED


def _stamp(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, UTC).strftime(_STAMP_FORMAT)

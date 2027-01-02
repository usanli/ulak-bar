"""What versions before the memory left in a project folder, taken over once.

- `.ulak/sessions/` goes to ulak's own folder;
- `ulak.toml` goes into the settings of the project, and stays where it is;
- `.ulak/notes.md` goes into the project's memory, and stays where it is.

What was done is in `state/migrations.json`, under `folders` by the key of the
folder. ulak deletes `.ulak/` only when the user says so (`clean`).
"""

from __future__ import annotations

import hashlib
import shutil
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

from ulak.core import home as homes
from ulak.core import notes
from ulak.core.config import PROJECT_FILE, offer_project_file
from ulak.core.memory import fmt, guard, messages, paths, settings
from ulak.core.memory.settings import Settings
from ulak.core.memory.store import MemoryStore
from ulak.core.session import SESSIONS_DIR, ULAK_DIR, is_session_id, sessions_dir
from ulak.core.types import ConfigError, UlakError
from ulak.platform import fileops

# project.md takes old notes up to this part of its size.
NOTES_SHARE = 0.7
OLD_NOTES_ABOUT = "Notes from before memory"
_KNOWN = frozenset({".gitignore", "cache", "sessions", "notes.md", ".DS_Store"})


def _file(home: Path) -> Path:
    return home / "state" / "migrations.json"


def done(home: Path, root: Path) -> dict[str, Any]:
    """What was done for the folder."""
    folders = homes.read_json(_file(home)).get("folders")
    found = folders.get(homes.key16(root)) if isinstance(folders, dict) else None
    return dict(found) if isinstance(found, dict) else {}


def _mark(home: Path, root: Path, **what: object) -> None:
    data = homes.read_json(_file(home))
    folders = data.get("folders")
    folders = dict(folders) if isinstance(folders, dict) else {}
    folders[homes.key16(root)] = {**done(home, root), **what}
    homes.write_json(_file(home), {**data, "folders": folders})


def old_folder(root: Path) -> Path | None:
    """`.ulak` in the project, when it is a folder of its own."""
    path = root / ULAK_DIR
    return path if path.is_dir() and not path.is_symlink() else None


def move_sessions(root: Path) -> int:
    """Move the sessions out of the project; how many. What is in use stays for the next time."""
    old = old_folder(root)
    source = old / SESSIONS_DIR if old is not None else None
    if source is None or source.is_symlink() or not source.is_dir():
        return 0
    target = sessions_dir(root)
    moved = 0
    for entry in sorted(source.iterdir()):
        if not is_session_id(entry.name) or entry.is_symlink() or not entry.is_dir():
            continue
        if (target / entry.name).exists():
            continue
        try:
            target.mkdir(parents=True, exist_ok=True)
            shutil.move(entry, target / entry.name)
            moved += 1
        except OSError:
            continue
    return moved


# ulak.toml


def file_digest(root: Path) -> str:
    """The hash of the folder's ulak.toml; "" without one."""
    try:
        return hashlib.sha256((root / PROJECT_FILE).read_bytes()).hexdigest()
    except OSError:
        return ""


def import_settings(
    home: Path,
    root: Path,
    project: Settings,
    confirm: Callable[[str], bool | None],
    lock: Callable[[], object],
    *,
    again: bool = False,
) -> tuple[Settings, list[str]]:
    """Take ulak.toml over into the project's settings; what to tell the user."""
    digest = file_digest(root)
    if not digest or (project.ulak_toml_sha and not again) or digest == project.ulak_toml_sha:
        return project, []
    unanswered = False

    def ask(text: str) -> bool | None:
        nonlocal unanswered
        answer = confirm(text)
        unanswered = answer is None
        return answer

    try:
        offered = offer_project_file(root, home, ask)
        text = (root / PROJECT_FILE).read_text(encoding="utf-8-sig")
    except (ConfigError, OSError, UnicodeDecodeError) as error:
        return project, [f"ulak.toml was not taken over: {error}"]
    if offered is None or unanswered or offered.digest != digest:
        return project, []
    with lock():  # type: ignore[attr-defined]
        both = settings.take_over(home, project, text, digest, offered.dropped)
        project = settings.read(home, project.slug)
        _mark(home, root, settings_kept=both)
    return project, list(offered.warnings)


# Notes


def import_notes(store: MemoryStore, root: Path) -> list[str]:
    """Move the notes of the folder to the project's memory. Called with the lock held."""
    project = store.project
    before = done(store.home, root)
    if project is None or before.get("notes"):
        return []
    found = notes.read(root) if old_folder(root) is not None else []
    try:
        changed = (root / notes.NOTES_FILE).stat().st_mtime
        day = date.fromtimestamp(changed).isoformat()
    except (OSError, OverflowError, ValueError):
        day = fmt.today()
    folder = f"projects/{project.slug}"
    rel, old_rel = f"{folder}/{paths.PROJECT_FILE}", f"{folder}/{paths.OLD_NOTES}"
    doc, old = store.load(rel) or fmt.Doc(), store.load(old_rel) or fmt.Doc()
    if doc.broken or old.broken:
        return []
    room = int(store.limits.project_chars * NOTES_SHARE)
    here = later = 0
    withheld: list[str] = []
    seen: set[str] = set()
    for text in found:
        if text in seen:
            continue
        seen.add(text)
        try:
            guard.check_secret(text, store.redactor)
        except UlakError:
            withheld.append(fmt.short(text.split()[0], 20) if text.split() else "")
            continue
        line = fmt.fact(text, day)
        longer = doc.copy()
        longer.add(line, "notes")
        fits = not later and len(text) <= store.limits.line_chars
        if fits and store.size(rel, longer) <= room:
            doc = longer
            here += 1
        else:
            old.add(line)
            later += 1
    store.history.commit_foreign()
    for name, file, count in ((rel, doc, here), (old_rel, old, later)):
        if count:
            if name == old_rel:
                file.set("description", OLD_NOTES_ABOUT)
            file.touch()
            path = store.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            fileops.atomic_write_bytes(path, file.encode())
    if here or later:
        store.history.commit_own(
            f"mem: import notes from {root}", by="migration",
            trailers={"Ulak-Project": project.slug},
        )  # fmt: skip
    _mark(store.home, root, notes=True, withheld=len(withheld))
    told = [messages.NOTES_MOVED.format(n=here + later, m=later)] if here or later else []
    if withheld:
        told.append(_withheld(len(withheld)))
    return told


def _withheld(count: int) -> str:
    return (
        f"{count} old note{'' if count == 1 else 's'} in {notes.NOTES_FILE} may hold a secret and "
        "stayed there; look before you delete the folder."
    )


# The old folder


def leftovers(root: Path) -> list[str] | None:
    """What stands in the way of deleting `.ulak`: names ulak does not know; None without one."""
    old = old_folder(root)
    if old is None:
        return None
    try:
        return sorted(entry.name for entry in old.iterdir() if entry.name not in _KNOWN)
    except OSError:
        return []


def _sessions_left(root: Path) -> bool:
    try:
        return any(is_session_id(e.name) for e in (root / ULAK_DIR / SESSIONS_DIR).iterdir())
    except OSError:
        return False


def old_state(home: Path, root: Path) -> dict[str, Any] | None:
    """What the Memory page shows of the old folder; None when there is none."""
    unknown = leftovers(root)
    if unknown is None:
        return None
    was = done(home, root)
    moved = not _sessions_left(root) and (
        bool(was.get("notes")) or not (root / notes.NOTES_FILE).exists()
    )
    return {
        "path": str(root / ULAK_DIR),
        "unknown": unknown,
        "withheld": was.get("withheld", 0),
        "can_delete": moved and not unknown,
    }


def tell_old(home: Path, root: Path) -> list[str]:
    """That the old folder can go, once. Called with the lock held."""
    state = old_state(home, root)
    if state is None or not state["can_delete"] or done(home, root).get("told"):
        return []
    _mark(home, root, told=True)
    return [messages.OLD_FOLDER]


def clean(home: Path, root: Path) -> None:
    """Delete `.ulak`, for the user."""
    state = old_state(home, root)
    if state is None:
        raise UlakError(f"there is no {ULAK_DIR} folder in {root}")
    if state["unknown"]:
        raise UlakError(
            f"{root / ULAK_DIR} holds files ulak does not know: {', '.join(state['unknown'])}"
        )
    if not state["can_delete"]:
        raise UlakError(f"{root / ULAK_DIR} holds notes or chats that were not moved yet")
    shutil.rmtree(root / ULAK_DIR)


def warnings(home: Path, root: Path, project: Settings | None) -> list[str]:
    """What the Memory page says about the folder."""
    was = done(home, root)
    out: list[str] = []
    digest = file_digest(root)
    if project is not None and project.ulak_toml_sha and digest not in ("", project.ulak_toml_sha):
        out.append(messages.TOML_CHANGED)
    kept = was.get("settings_kept")
    if isinstance(kept, list) and kept:
        out.append(
            f"ulak.toml also sets {', '.join(map(str, kept))}; the project's settings win."
        )
    if was.get("withheld") and old_folder(root) is not None:
        out.append(_withheld(int(was["withheld"])))
    return out

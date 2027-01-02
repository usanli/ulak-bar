"""`ulak memory <command>`: what the Memory page does, without the app.

    log [-n 20]                     what changed, the latest first
    undo <session> <turn>           take a change of `log` back
    path                            where the memory is
    edit profile|rules|project <slug>
    rename <slug> <new name>
    link <slug> <folder>
    forget-folder <folder>
    clean <folder>                  delete the folder's old .ulak
"""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path

from ulak.core import home as homes
from ulak.core.memory import migrate, paths, projects, render
from ulak.core.memory.history import History, note
from ulak.core.memory.store import Limits, MemoryStore
from ulak.core.project import refused_folder
from ulak.core.redact.redactor import Redactor
from ulak.core.types import UlakError

COMMANDS = ("log", "undo", "path", "edit", "rename", "link", "forget-folder", "clean")


def main(args: Sequence[str]) -> int:
    """Run one command; the exit code."""
    if not args or args[0] not in COMMANDS:
        print((__doc__ or "").split("\n", 2)[2].strip("\n"), file=sys.stderr)
        return 2
    try:
        _run(args[0], list(args[1:]))
    except (UlakError, OSError) as error:
        print(f"ulak: {error}", file=sys.stderr)
        return 1
    return 0


def _run(name: str, args: list[str]) -> None:
    home = homes.ulak_home()
    if name == "path":
        _take(args, 0)
        print(home / "memory")
        return
    home.mkdir(parents=True, exist_ok=True)
    lock = homes.memory_lock(home)
    if not lock.acquire(homes.LOCK_TIMEOUT_S):
        raise UlakError("Memory is busy; try again.")
    try:
        history = History(home)
        for text in [*homes.set_up(), *history.set_up()]:
            print(text, file=sys.stderr)
        work = projects.Projects(home, history)
        if name == "log":
            _log(history, args)
        elif name == "undo":
            _undo(home, history, args)
        elif name == "rename":
            slug, new = _take(args[:1] + [" ".join(args[1:])] if len(args) > 1 else args, 2)
            project = work.rename(slug, new)
            print(f"{slug} is now {project.slug} ({project.name})")
        elif name == "link":
            slug, folder = _take(args, 2)
            root = _folder(folder)
            refused = refused_folder(root)
            if refused:
                raise UlakError(refused)
            origin = projects.remotes(root).get("origin", "")
            print(f"{root} is now part of {work.link(root, slug, origin=origin).name}")
        elif name == "forget-folder":
            root = _folder(_take(args, 1)[0])
            was = work.forget_folder(root)
            print(f"{root} has no project now" + (f"; {was} stays in memory" if was else ""))
        elif name == "clean":
            root = _folder(_take(args, 1)[0])
            migrate.clean(home, root)
            print(f"deleted {root / '.ulak'}")
    finally:
        lock.release()
    if name == "edit":
        _edit(home, args)


def _take(args: list[str], count: int) -> list[str]:
    if len(args) != count:
        raise UlakError(f"wrong arguments; run `memory` alone for the list ({count} expected)")
    return args


def _folder(text: str) -> Path:
    root = Path(text).expanduser().absolute().resolve()
    if not root.is_dir():
        raise UlakError(f"{text} is not a folder")
    return root


def _log(history: History, args: list[str]) -> None:
    count = 20
    if args:
        flag, number = _take(args, 2)
        if flag != "-n" or not number.isdecimal():
            raise UlakError("log takes only -n <number>")
        count = int(number)
    if not history.health():
        history.commit_foreign()
    for change in history.changes()[:count]:
        at = time.strftime("%Y-%m-%d %H:%M", time.localtime(change.time))
        taken = "  (taken back)" if change.undone_by else ""
        print(f"{at}  {change.session or '-'} {change.turn}{taken}")
        for commit in reversed(change.commits):
            for line in commit.lines:
                print(f"    {line}")


def _undo(home: Path, history: History, args: list[str]) -> None:
    session, turn = _take(args, 2)
    session = "" if session == "-" else session
    chat = history.chat_of(session, turn)
    lines = history.undo(session, turn)
    if chat:
        redactor = Redactor(
            enabled=True, mode="placeholder", disabled=(), allow_paths=(), entropy=False,
            map_path=None,
        )  # fmt: skip
        render.keep_note(MemoryStore(home, redactor, Limits(), history=history), chat, lines)
    print(note(lines))


def _edit(home: Path, args: list[str]) -> None:
    base = home / "memory"
    if args[:1] == ["project"]:
        path = base / "projects" / _take(args, 2)[1] / paths.PROJECT_FILE
    else:
        found = {"profile": paths.PROFILE, "rules": paths.RULES}.get(_take(args, 1)[0])
        if found is None:
            raise UlakError("edit profile, rules or project <slug>")
        path = base / found
    if not path.is_file() or not path.resolve().is_relative_to(base.resolve()):
        raise UlakError(f"there is no {path}")
    editor = shlex.split(os.environ.get("EDITOR", ""))
    if sys.platform == "win32":
        os.startfile(path)  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.run(["/usr/bin/open", "-t", str(path)], check=True)
    elif editor:
        subprocess.run([*editor, str(path)], check=False)
    else:
        print(path)

"""Which project of memory a folder belongs to, and making and linking them.

A folder is known by its path, then by the address of its git remote `origin`
(read from `.git/config`, git is not started). A folder ulak worked in before
becomes a project; for any other one the user is asked.
"""

from __future__ import annotations

import os
import re
import urllib.parse
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal, TypeAlias

from ulak.core import home as homes
from ulak.core.config import PROJECT_FILE, store_settings_hash
from ulak.core.memory import fmt, messages, paths, settings
from ulak.core.memory.history import History
from ulak.core.memory.render import project_description
from ulak.core.memory.settings import Settings
from ulak.core.notes import NOTES_FILE
from ulak.core.session import SESSIONS_DIR, ULAK_DIR
from ulak.core.types import UlakError
from ulak.platform import fileops

By: TypeAlias = Literal["path", "remote", "new", "none"]
# (text, letters, title of each letter's button, title of the window) -> the letter
Ask: TypeAlias = Callable[[str, tuple[str, ...], dict[str, str], str], "str | None"]
MAX_LISTED = 9
TITLE = "Project memory"


@dataclass(frozen=True)
class Found:
    """What memory knows about a folder."""

    project: Settings | None
    by: By
    # Offered when the user is asked: another remote than `origin` is this project's.
    likely: Settings | None = None
    origin: str = ""
    warnings: list[str] = field(default_factory=list)


# Git addresses


def address(url: str) -> str:
    """A remote's address as it is compared: `host/path`; "" for one that has no host."""
    text = url.strip()
    scheme = re.match(r"([A-Za-z][A-Za-z0-9+.-]*)://", text)
    if scheme:
        if scheme.group(1).lower() == "file":
            return ""
        host, _, path = text[scheme.end() :].partition("/")
        host = re.sub(r":\d*$", "", host.rpartition("@")[2])
    else:
        found = re.match(r"(?:[^@/:]+@)?([^/:@]{2,}):(?!/{2})(.*)", text)
        if not found:
            return ""
        host, path = found.groups()
    path = path.partition("?")[0].strip("/")
    path = re.sub(r"\.git$", "", path).strip("/")
    host = host.lower()
    if not host or not path:
        return ""
    return _azure(host, path) or f"{host}/{path}"


def _azure(host: str, path: str) -> str:
    """The one form of the addresses Azure DevOps has for a repository; "" for others."""
    parts = urllib.parse.unquote(path).split("/")
    if host in ("ssh.dev.azure.com", "vs-ssh.visualstudio.com"):
        if len(parts) != 4 or parts[0].lower() != "v3":
            return ""
        parts = [parts[1], parts[2], "_git", parts[3]]
    elif host.endswith(".visualstudio.com"):
        if parts[0].lower() == "defaultcollection":
            parts = parts[1:]
        parts = [host.split(".")[0], *parts]
    elif host != "dev.azure.com":
        return ""
    if len(parts) == 3 and parts[1].lower() == "_git":
        parts = [parts[0], parts[2], "_git", parts[2]]  # the repository named as its project
    return "/".join(["dev.azure.com", *parts]).lower()


def remotes(root: Path) -> dict[str, str]:
    """The remotes of the repository that holds `root`: name -> address."""
    config = _git_config(root)
    if config is None:
        return {}
    try:
        lines = config.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {}
    found: dict[str, str] = {}
    name = ""
    for line in lines:
        text = line.strip()
        if text.startswith("["):
            section = re.match(r'\[\s*remote\s+"((?:[^"\\]|\\.)*)"\s*\]', text, re.IGNORECASE)
            name = section.group(1) if section else ""
            text = text.partition("]")[2].strip()
        key, _, value = text.partition("=")
        if name and key.strip().lower() == "url" and name not in found:
            where = address(value.strip().strip('"'))
            if where:
                found[name] = where
    return found


def _git_config(root: Path) -> Path | None:
    """The file with the remotes, looked for above `root` too, but not in the home folder."""
    try:
        home: Path | None = Path.home().resolve()
    except (OSError, RuntimeError):
        home = None
    for folder in (root, *root.parents):
        if folder != root and (home in (folder, root) or folder.parent == folder):
            return None
        place = folder / ".git"
        try:
            if place.is_dir():
                return place / "config"
            if not place.is_file():
                continue
            # A worktree or a submodule: the file says where its folder is.
            named = place.read_text(encoding="utf-8", errors="replace").strip()
            if not named.startswith("gitdir:"):
                return None
            real = folder / named.removeprefix("gitdir:").strip()
            common = real / "commondir"
            if common.is_file():
                real = real / common.read_text(encoding="utf-8", errors="replace").strip()
            return real / "config"
        except OSError:
            return None
    return None


# Finding


def find(home: Path, root: Path) -> Found:
    """The project of a folder. Nothing is changed and nobody is asked."""
    known = homes.read_folder(root)
    every, warnings = settings.read_all(home)
    if known.get("memoryless") is True:
        return Found(None, "none", warnings=warnings)
    key = homes.folder_key(root)
    same = [p for p in every if any(homes.fold_path(path) == key for path in p.paths)]
    if len(same) > 1:
        warnings.append(_several("this folder", same))
    if same:
        return Found(same[0], "path", warnings=warnings)
    found = remotes(root)
    origin = found.pop("origin", "")
    same = [p for p in every if origin and origin in p.remotes]
    if len(same) > 1:
        warnings.append(_several(origin, same))
    if same:
        return Found(same[0], "remote", origin=origin, warnings=warnings)
    others = set(found.values())
    likely = next((p for p in every if others & set(p.remotes)), None)
    return Found(None, "none", likely=likely, origin=origin, warnings=warnings)


def _several(what: str, same: Sequence[Settings]) -> str:
    return f"{what} belongs to {', '.join(p.slug for p in same)} in memory; {same[0].slug} is used"


def has_past(root: Path) -> bool:
    """Whether ulak worked in this folder before it had a memory."""
    old = root / ULAK_DIR
    return (
        (root / NOTES_FILE).is_file()
        or (old / SESSIONS_DIR).is_dir()
        or (root / PROJECT_FILE).is_file()
    )


def free_slug(home: Path, name: str) -> str:
    """A name for a project that no other one has."""
    first = paths.slug(name)
    slug, number = first, 1
    while settings.settings_path(home, slug).exists() or (
        home / "memory" / "projects" / slug
    ).exists():
        number += 1
        slug = f"{first[: paths.MAX_SLUG - len(str(number)) - 1].rstrip('-')}-{number}"
    return slug


def inbox_heading(root: Path) -> str:
    """The heading in inbox.md for a folder without a project."""
    return f"folder-{paths.slug(root.name)}"


# Changing. All of these are called with the memory lock held.


class Projects:
    def __init__(self, home: Path, history: History) -> None:
        self.home = home
        self.memory = home / "memory"
        self.history = history

    def _get(self, slug: str) -> Settings:
        if not settings.settings_path(self.home, slug).is_file():
            raise UlakError(f"there is no project {slug} in memory")
        return settings.read(self.home, slug)

    def _commit(self, subject: str, *, project: str = "", by: str = "ulak") -> None:
        if self.history.git is not None and not self.history.health():
            self.history.commit_own(subject, by=by, trailers={"Ulak-Project": project})

    def _foreign(self) -> None:
        """What somebody else changed gets a commit of its own first."""
        if self.history.git is not None and not self.history.health():
            self.history.commit_foreign()

    def create(self, root: Path, *, name: str = "", origin: str = "") -> Settings:
        """Make a project for the folder."""
        source = name or (origin.rsplit("/", 1)[-1] if origin else root.name)
        slug = free_slug(self.home, source)
        project = Settings(
            slug, " ".join((name or source).split()) or slug, (str(root),),
            (origin,) if origin else (), fmt.today(),
        )  # fmt: skip
        self._foreign()
        self._leave(root)
        folder = self.memory / "projects" / slug
        folder.mkdir(parents=True, exist_ok=True)
        fileops.atomic_write_bytes(
            folder / paths.PROJECT_FILE,
            fmt.template(project_description(project.name), fmt.PROJECT_SECTIONS),
        )
        settings.write(self.home, project)
        self._join(root, slug)
        self._commit(f"mem: new project {slug}", project=slug)
        return project

    def link(self, root: Path, slug: str, *, origin: str = "") -> Settings:
        """Make the folder one of the project's."""
        project = self._get(slug)
        self._foreign()
        self._leave(root, but=slug)
        key = homes.folder_key(root)
        paths_ = project.paths
        if not any(homes.fold_path(path) == key for path in paths_):
            paths_ = (*paths_, str(root))
        addresses = project.remotes
        if origin and origin not in addresses:
            addresses = (*addresses, origin)
        project = replace(project, paths=paths_, remotes=addresses)
        settings.write(self.home, project)
        self._join(root, slug)
        self._commit(f"mem: link a folder to {slug}", project=slug)
        return project

    def _join(self, root: Path, slug: str) -> None:
        """The folder is the project's now, and so is what it had in the inbox."""
        heading = homes.read_folder(root).get("inbox_heading")
        if isinstance(heading, str) and heading:
            self._rename_heading(heading, slug)
        homes.update_folder(root, project=slug, memoryless=None, inbox_heading=None)

    def _leave(self, root: Path, but: str = "") -> None:
        key = homes.folder_key(root)
        for project in settings.read_all(self.home)[0]:
            kept = tuple(path for path in project.paths if homes.fold_path(path) != key)
            if project.slug != but and kept != project.paths:
                settings.write(self.home, replace(project, paths=kept))

    def go_without(self, root: Path) -> None:
        homes.update_folder(
            root, project=None, memoryless=True, inbox_heading=inbox_heading(root)
        )

    def forget_folder(self, root: Path) -> str:
        """Take the folder from its project, which stays; the project's name or ""."""
        project = find(self.home, root).project
        self._foreign()
        self._leave(root)
        self.go_without(root)
        if project is None:
            return ""
        if not settings.read(self.home, project.slug).paths:
            # Nobody else would see the lines for it.
            self._rename_heading(project.slug, inbox_heading(root))
        self._commit(f"mem: take a folder from {project.slug}", project=project.slug)
        return project.name

    def clean_paths(self, slug: str) -> list[str]:
        """Drop the folders of the project that are not there any more."""
        project = self._get(slug)
        gone = missing_paths(project)
        if gone:
            kept = tuple(path for path in project.paths if path not in gone)
            settings.write(self.home, replace(project, paths=kept))
        return gone

    def rename(self, slug: str, name: str) -> Settings:
        """Give the project another name, and its files the folder of that name."""
        project = self._get(slug)
        name = " ".join(name.split())
        if not 1 <= len(name) <= 80:
            raise UlakError("a project needs a name of 1 to 80 characters")
        self._foreign()
        new = slug if paths.slug(name) == slug else free_slug(self.home, name)
        described = self.memory / "projects" / slug / paths.PROJECT_FILE
        if described.is_file():
            doc = fmt.Doc.parse(described.read_bytes())
            if not doc.broken and doc.get("description") == project_description(project.name):
                doc.set("description", project_description(name))
                fileops.atomic_write_bytes(described, doc.encode())
        if new != slug:
            old_path, new_path = (settings.settings_path(self.home, s) for s in (slug, new))
            os.replace(old_path, new_path)
            self._move_hash(slug, new)
            if (self.memory / "projects" / slug).is_dir():
                os.replace(self.memory / "projects" / slug, self.memory / "projects" / new)
            self._rename_heading(slug, new)
            for file in (self.home / "state" / "folders").glob(f"*/{homes.FOLDER_FILE}"):
                data = homes.read_json(file)
                if data.get("project") == slug:
                    homes.write_json(file, {**data, "project": new})
        renamed = replace(project, slug=new, name=name)
        settings.write(self.home, renamed)
        self._commit(f"mem: rename {slug} to {new}", project=new, by="user")
        return renamed

    def _move_hash(self, old: str, new: str) -> None:
        known = homes.read_json(settings.settings_hashes(self.home)).get(old)
        store_settings_hash(self.home, old, None)
        if isinstance(known, dict) and isinstance(known.get("sha256"), str):
            shown = known.get("weakened")
            store_settings_hash(
                self.home, new, known["sha256"], shown if isinstance(shown, list) else None
            )

    def _rename_heading(self, old: str, new: str) -> None:
        """Move the lines of one heading of inbox.md under another."""
        path = self.memory / paths.INBOX
        if old == new or not path.is_file() or path.is_symlink():
            return
        doc = fmt.Doc.parse(path.read_bytes())
        section = doc.section(old)
        if doc.broken or section is None:
            return
        lines = [line for line in doc.body[section.start : section.end] if line.strip()]
        del doc.body[section.start - 1 : section.end]
        for line in lines:
            doc.add(line, new, as_is=True)
        fileops.atomic_write_bytes(path, doc.encode())


def missing_paths(project: Settings) -> list[str]:
    return [path for path in project.paths if not Path(path).is_dir()]


def by_last_use(home: Path) -> list[Settings]:
    """The projects, those opened last first."""
    last: dict[str, str] = {}
    for file in (home / "state" / "folders").glob(f"*/{homes.FOLDER_FILE}"):
        data = homes.read_json(file)
        slug, at = data.get("project"), data.get("last_opened")
        if isinstance(slug, str) and isinstance(at, str):
            last[slug] = max(at, last.get(slug, ""))
    return sorted(settings.read_all(home)[0], key=lambda p: last.get(p.slug, ""), reverse=True)


# Asking


def question(home: Path, root: Path, found: Found, ask: Ask) -> tuple[str, str]:
    """What the user wants for a folder: (`new`, ""), (`link`, slug), (`none`, "") or ("", "")."""
    source = found.origin.rsplit("/", 1)[-1] if found.origin else root.name
    others = by_last_use(home)
    link = (
        f"Link it to {found.likely.name}" if found.likely else "Link it to a project in memory"
    )
    letters = ("o", "b", "h") if others else ("o", "h")
    text = [
        f"This folder is not in memory yet: {root}",
        f"o: Make a new project ({free_slug(home, source)})",
        *([f"b: {link}"] if others else []),
        "h: Go on without memory, do not ask again",
    ]
    titles = {"o": "New project", "b": "Link", "h": "No memory"}
    answer = ask("\n".join(text), letters, {k: titles[k] for k in letters}, TITLE)
    if answer == "o":
        return "new", ""
    if answer == "h":
        return "none", ""
    if answer != "b" or not others:
        return "", ""
    if found.likely is not None:
        return "link", found.likely.slug
    shown = others[:MAX_LISTED]
    numbers = tuple(str(n) for n in range(1, len(shown) + 1))
    lines = ["Which project is this folder part of?"]
    lines += [f"{n}: {p.name}" for n, p in zip(numbers, shown, strict=True)]
    if len(others) > len(shown):
        lines.append("Not listed: `memory link <slug> <folder>`")
    picked = ask(
        "\n".join(lines), numbers,
        {n: fmt.short(p.name, 30) for n, p in zip(numbers, shown, strict=True)}, TITLE,
    )  # fmt: skip
    return ("link", shown[int(picked) - 1].slug) if picked in numbers else ("", "")


def attach(
    home: Path,
    root: Path,
    projects: Projects,
    ask: Ask,
    *,
    lock: Callable[[], object],
) -> tuple[Found, list[str]]:
    """Find the folder's project, asking when it has none; and what to tell the user."""
    told: list[str] = []
    found = find(home, root)
    if found.by == "path" or homes.read_folder(root).get("memoryless") is True:
        if found.project is not None:
            with lock():  # type: ignore[attr-defined]
                homes.update_folder(root, project=found.project.slug)
        return found, told
    if found.project is not None:
        with lock():  # type: ignore[attr-defined]
            project = projects.link(root, found.project.slug, origin=found.origin)
        return replace(found, project=project), [messages.LINKED.format(name=project.name)]
    wish, slug = ("new", "") if has_past(root) else question(home, root, found, ask)
    if not wish:
        return found, told
    with lock():  # type: ignore[attr-defined]
        again = find(home, root)  # another process may have been faster
        if again.project is not None:
            return again, told
        if wish == "none":
            projects.go_without(root)
            return found, told
        if wish == "link":
            project = projects.link(root, slug, origin=found.origin)
            return replace(found, project=project, by="path"), told
        project = projects.create(root, origin=found.origin)
    if has_past(root):
        told.append(messages.MADE.format(name=project.name))
    return replace(found, project=project, by="new"), told



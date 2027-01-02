"""Names of memory files: what the model writes, and the file that is meant.

`project/decisions` is `projects/<slug>/decisions.md`; a name with blanks,
capitals or Turkish letters becomes the plain one. Nothing leaves the memory
folder, and no link is followed.
"""

from __future__ import annotations

import os
import re
import stat
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path

from ulak.core.memory.messages import Refusal
from ulak.core.memory.search import fold

INBOX = "inbox.md"
PROFILE = "core/profile.md"
RULES = "core/rules.md"
PROJECT_FILE = "project.md"
OLD_NOTES = "old-notes.md"
FOLDERS = ("core", "projects", "people", "tools", "env", "knowledge")
MAX_NAME = 60
MAX_SLUG = 40
_EXTENSION = re.compile(r"\.(?:md|txt|markdown)$", re.IGNORECASE)
_NAME = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,58}[a-z0-9])?")
_QUOTES = {'"': '"', "'": "'", "`": "`", "\u201c": "\u201d\u201c\"", "\u2018": "\u2019\u2018'"}


@dataclass(frozen=True)
class Target:
    """The file of a command. `rel` is "" for project/ in a folder without a project."""

    rel: str
    section: str = ""
    renamed: bool = False


def take_path(text: str) -> tuple[str, str]:
    """(path, rest): the first word, or what stands in quotes of any kind."""
    text = text.lstrip()
    ends = _QUOTES.get(text[:1])
    if ends:
        for at in range(1, len(text)):
            if text[at] in ends:
                tail = re.match(r"#\S*", text[at + 1 :])
                heading = tail.group() if tail else ""
                return text[1:at].strip() + heading, text[at + 1 + len(heading) :].strip()
    first, _, rest = text.partition(" ")
    return first, rest.strip()


def clean_name(part: str, limit: int = MAX_NAME) -> str:
    """A name as files have it: lower case, ASCII, `-` between words."""
    text = re.sub(r"[\s_.]+", "-", fold(part))
    text = re.sub(r"-+", "-", re.sub(r"[^a-z0-9-]", "", text)).strip("-")
    return text[:limit].rstrip("-")


def slug(name: str) -> str:
    """The name of a project in memory, from that of its folder or repository."""
    text = re.sub(r"[^a-z0-9]+", "-", fold(name)).strip("-")[:MAX_SLUG].rstrip("-")
    while text.startswith("folder-"):
        text = text.removeprefix("folder-")
    return "project" if text in ("", "folder") else text


def is_plain(rel: str) -> bool:
    """Whether the model may write a file of this name."""
    parts = rel.split("/")
    stem = parts[-1].removesuffix(".md")
    if not parts[-1].endswith(".md") or not _NAME.fullmatch(stem) or "--" in stem:
        return False
    if len(parts) == 1:
        return rel == INBOX
    if parts[0] == "projects":
        return len(parts) == 3 and slug(parts[1]) == parts[1]
    if parts[0] == "core":
        return rel in (PROFILE, RULES)
    return len(parts) == 2 and parts[0] in FOLDERS


def split_section(raw: str) -> tuple[str, str]:
    path, _, section = raw.partition("#")
    return path, section.strip()


def tidy(raw: str) -> str:
    """The path as written, without quotes and what stands for the memory folder itself."""
    text = raw.strip().strip("`'\"\u201c\u201d\u2018\u2019").strip().replace("\\", "/")
    while True:
        cut = next((p for p in ("./", "/", "memory/") if text.startswith(p)), None)
        if cut is None:
            return text
        text = text[len(cut) :]


def expand(text: str, project: str | None) -> str | None:
    """`project/...` as the folder it stands for; None when this folder has no project."""
    if text == "project" or text.startswith("project/"):
        return None if project is None else f"projects/{project}{text[len('project') :]}"
    return text


def resolve(raw: str, *, project: str | None, slugs: Collection[str], write: bool) -> Target:
    """The file a command means. Raises Refusal when it cannot be one of memory."""
    named, section = split_section(raw)
    text = tidy(named)
    full = expand(text, project)
    if full is None:
        return Target("", section)
    parts = full.split("/")
    if ".." in parts or "" in parts:
        raise Refusal("R-BADNAME", path=text or '""')
    parts[-1] = _EXTENSION.sub("", parts[-1])
    plain = [clean_name(p, MAX_SLUG if n == 1 and len(parts) > 2 else MAX_NAME)
             for n, p in enumerate(parts)]
    if "" in plain:
        raise Refusal("R-BADNAME", path=text)
    top, last = plain[0], plain[-1]
    if len(plain) == 1:
        if top == "inbox":
            return Target(INBOX, section)
        if top in FOLDERS:
            raise Refusal("R-BADNAME", path=text)
        hint = {"project": "project/project.md", "profile": PROFILE, "rules": RULES}.get(top, "")
        raise Refusal("R-NOFOLDER", x=top, more=f"; did you mean {hint}" if hint else "")
    if top not in FOLDERS:
        raise Refusal("R-NOFOLDER", x=top)
    depth = 3 if top == "projects" else 2
    if len(plain) > depth:
        below = "/".join(plain[: depth - 1])
        raise Refusal("R-FLAT", top=below, name=f"{below}/{'-'.join(plain[depth - 1 :])}.md")
    if len(plain) < depth:
        raise Refusal("R-BADNAME", path=text)
    if top == "core" and last not in ("profile", "rules"):
        raise Refusal("R-CORE")
    if write and top == "projects":
        if plain[1] not in slugs:
            raise Refusal("R-NOPROJECTSLUG", slug=plain[1])
        if plain[1] != project:
            raise Refusal("R-OTHERPROJECT", slug=plain[1])
    rel = "/".join(plain) + ".md"
    written = named.strip().strip("`'\"\u201c\u201d\u2018\u2019").strip()
    expected = expand(written, project) or written
    return Target(rel, section, renamed=rel not in (expected, f"{expected}.md"))


def check_place(root: Path, rel: str) -> Path:
    """The file below the memory folder; Refusal when a part of its path is a link."""
    path = root
    for part in rel.split("/"):
        path = path / part
        try:
            found = os.lstat(path)
        except FileNotFoundError:
            break
        except OSError as error:
            raise Refusal("R-BADNAME", path=rel) from error
        junction = getattr(os.path, "isjunction", lambda _: False)(path)
        if stat.S_ISLNK(found.st_mode) or junction:
            raise Refusal("R-LINK", path=rel)
    return root / rel

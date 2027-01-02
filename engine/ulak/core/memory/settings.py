"""The settings of a project in memory: `project-settings/<slug>.toml`.

    [project]                      what belongs to the project
    name = "Ulak Bar"
    paths = ["/Users/u/projects/ulak-bar"]
    remotes = ["github.com/u/ulak-bar"]
    created = "2027-01-02"
    ulak_toml_sha = "..."          the ulak.toml that was taken over

    [core] ...                     settings, as in config.toml

The file is the user's and ulak's; the model cannot reach it by a command.
ulak keeps the hash of what it wrote: a file that somebody else changed is
asked about when it would run code or weaken a safety default. ulak's own
write keeps such a file open to the question: it only vouches for a file that
it vouched for before.
"""

from __future__ import annotations

import hashlib
import re
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from ulak.core.config import (
    GLOBAL_ONLY_KEYS,
    SETTINGS_TABLE,
    format_toml_value,
    settings_hashes,
    store_settings_hash,
)
from ulak.core.home import read_json
from ulak.core.memory.paths import slug as as_slug
from ulak.core.types import UlakError
from ulak.platform import fileops

FOLDER = "project-settings"
_HEADER = re.compile(r"\s*\[")
_FIELDS = ("name", "paths", "remotes", "created", "ulak_toml_sha")


@dataclass(frozen=True)
class Settings:
    """What belongs to a project: the table `[project]`."""

    slug: str
    name: str
    paths: tuple[str, ...] = ()
    remotes: tuple[str, ...] = ()
    created: str = ""
    ulak_toml_sha: str = ""


def settings_path(home: Path, slug: str) -> Path:
    return home / FOLDER / f"{slug}.toml"


def read(home: Path, slug: str) -> Settings:
    """One project; UlakError when its file cannot be read."""
    path = settings_path(home, slug)
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise UlakError(f"ignored {path}: {error}") from None
    table = data.get(SETTINGS_TABLE)
    table = table if isinstance(table, dict) else {}

    def text(key: str) -> str:
        value = table.get(key, "")
        return value if isinstance(value, str) else str(value)

    def texts(key: str) -> tuple[str, ...]:
        value = table.get(key)
        return tuple(v for v in value if isinstance(v, str)) if isinstance(value, list) else ()

    return Settings(
        slug, " ".join(text("name").split()) or slug, texts("paths"), texts("remotes"),
        text("created"), text("ulak_toml_sha"),
    )  # fmt: skip


def read_all(home: Path) -> tuple[list[Settings], list[str]]:
    """The projects in the order of their names, and what is wrong with a file."""
    found: list[Settings] = []
    warnings: list[str] = []
    try:
        paths = sorted((home / FOLDER).glob("*.toml"))
    except OSError:
        paths = []
    for path in paths:
        if as_slug(path.stem) != path.stem:
            warnings.append(f"ignored {path}: its name is not one of a project")
            continue
        try:
            found.append(read(home, path.stem))
        except UlakError as error:
            warnings.append(str(error))
    return found, warnings


def write(home: Path, project: Settings) -> None:
    """Write the table `[project]`; everything else in the file stays as it is."""
    path = settings_path(home, project.slug)
    try:
        old = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        old = ""
    before = _parsed(old, path)
    table = before.pop(SETTINGS_TABLE, {})
    extra = {k: v for k, v in table.items() if k not in _FIELDS} if isinstance(table, dict) else {}
    fields: dict[str, Any] = {
        "name": project.name,
        "paths": list(project.paths),
        "remotes": list(project.remotes),
        "created": project.created,
        "ulak_toml_sha": project.ulak_toml_sha,
    }
    lines = [f"[{SETTINGS_TABLE}]"]
    lines += [f"{k} = {format_toml_value(v)}" for k, v in {**fields, **extra}.items() if v]
    rest = _without_table(old).strip("\n")
    new = "\n".join(lines) + "\n" + (f"\n{rest}\n" if rest else "")
    after = _parsed(new, path)
    after.pop(SETTINGS_TABLE, None)
    if after != before:
        raise UlakError(f"{path} cannot be changed without losing something; edit it by hand")
    write_text(home, project.slug, new)


def _parsed(text: str, path: Path) -> dict[str, Any]:
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise UlakError(f"{path} cannot be read ({error}); mend it by hand") from None


def _without_table(text: str) -> str:
    """The file without its table `[project]`."""
    kept: list[str] = []
    for item in items(text):
        if item.table != SETTINGS_TABLE:
            kept += item.lines
    return "\n".join(kept)


def write_text(home: Path, slug: str, text: str) -> None:
    """Write a whole settings file, and keep its hash when the one before was known."""
    path = settings_path(home, slug)
    try:
        was: str | None = hashlib.sha256(path.read_bytes()).hexdigest()
    except FileNotFoundError:
        was = None
    known = read_json(settings_hashes(home)).get(slug)
    known = known if isinstance(known, dict) else {}
    data = text.encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    fileops.atomic_write_bytes(path, data)
    if was is None or known.get("sha256") == was:
        weakened = known.get("weakened") if was is not None else None
        shown = weakened if isinstance(weakened, list) else None
        store_settings_hash(home, slug, hashlib.sha256(data).hexdigest(), shown)


# What ulak.toml brings


@dataclass
class Item:
    """A statement of a TOML file with the comments and blank lines above it."""

    table: str  # the table it is in, "" above the first one
    key: str  # its key as written; "" for a header or what stands at the end
    lines: list[str]
    header: str = ""  # of `[x]` and `[[x]]`: the line


def items(text: str) -> list[Item]:
    """A valid TOML file, statement by statement; the lines together are the file."""
    found: list[Item] = []
    table = ""
    above: list[str] = []
    statement: list[str] = []
    for line in text.replace("\r\n", "\n").split("\n"):
        if not statement:
            if not line.strip() or line.lstrip().startswith("#"):
                above.append(line)
                continue
            if _HEADER.match(line):
                name = next(iter(_flat(tomllib.loads(line))))
                table = name
                found.append(Item(table, "", [*above, line], header=line.strip()))
                above = []
                continue
        statement.append(line)
        try:
            parsed = tomllib.loads("\n".join(statement))
        except tomllib.TOMLDecodeError:
            continue  # a value of several lines
        found.append(Item(table, next(iter(_flat(parsed)), ""), [*above, *statement]))
        above, statement = [], []
    if above or statement:
        found.append(Item(table, "", [*above, *statement]))
    return found


def _flat(data: dict[str, Any], prefix: str = "") -> Iterable[str]:
    """The dotted name of the first thing in `data`."""
    for key, value in data.items():
        name = f"{prefix}{key}"
        if isinstance(value, list) and value and isinstance(value[0], dict):
            value = value[0]
        if isinstance(value, dict) and value and not prefix.count("."):
            yield from _flat(value, f"{name}.")
        yield name


def take_over(
    home: Path, project: Settings, text: str, digest: str, dropped: Iterable[str]
) -> list[str]:
    """Put what ulak.toml says into the project's settings; the keys both have.

    The settings win. `dropped`: keys (or `checks`) that were not approved.
    """
    path = settings_path(home, project.slug)
    old = path.read_text(encoding="utf-8-sig")
    here = _parsed(old, path)
    leave = {*dropped, *GLOBAL_ONLY_KEYS}
    taken: dict[str, list[str]] = {}
    both: list[str] = []
    for item in items(text):
        top = item.table.split(".")[0]
        if top == "checks":
            if "checks" in leave:
                continue
            if "checks" in here:
                both.append("checks")
                continue
            # Each check is a table of its own, so all their lines follow each other.
            taken.setdefault("checks", []).extend(item.lines)
            continue
        if not item.key:
            if item.header:
                taken.setdefault(item.table, item.lines[:-1])
            continue
        dotted = f"{item.table}.{item.key}" if item.table else item.key
        if dotted in leave:
            continue
        if _has(here, dotted):
            both.append(dotted)
            continue
        taken.setdefault(item.table, []).extend(item.lines)
    new = old.rstrip("\n").split("\n")
    for table, lines in taken.items():
        if not any(line.strip() for line in lines):
            continue
        if table == "checks":
            new += ["", *lines]
        elif table and _has(here, table):
            new = _into_table(new, table, lines)
        else:
            new += ["", *([f"[{table}]"] if table else []), *lines]
    result = "\n".join(new).rstrip("\n") + "\n"
    _parsed(result, path)
    write_text(home, project.slug, result)
    write(home, replace(project, ulak_toml_sha=digest))
    return list(dict.fromkeys(both))


def _has(data: dict[str, Any], dotted: str) -> bool:
    value: Any = data
    for part in dotted.split("."):
        if not isinstance(value, dict) or part not in value:
            return False
        value = value[part]
    return True


def _into_table(text: list[str], table: str, lines: list[str]) -> list[str]:
    out: list[str] = []
    done = False
    here = False
    for item in items("\n".join(text)):
        if item.header:
            if here and not done:
                out += lines
                done = True
            here = item.table == table
        out += item.lines
    if here and not done:
        out += lines
    elif not done:
        out += ["", f"[{table}]", *lines]
    return out



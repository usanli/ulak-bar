"""The dense map of the first text: every file, and the names the code files define.

    engine/ulak/core/
     loop.py 520 StepMachine, make_machine, load_session
    docs/: guide.md, faq.md, setup.md and 9 more

Code files have a line each; the others are listed per folder in one line.
Names go to the code files that changed most lately first, tests last, until
the room is used up. When the lines alone do not fit, the map drops to
folders with a few names, and then to the folders that fit.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from ulak.core.context.repo_map import MapEntry, clean

# At most this many names per file, and files of a folder that are only named.
MAX_NAMES = 25
MAX_LISTED = 6
SHOWN_OF_MANY = 3
_DOCUMENTS = frozenset({"markdown", "yaml", "toml"})


def dense_map(
    entries: Sequence[MapEntry], recent: Mapping[str, int], room: int, truncated: bool = False
) -> str:
    """The map in at most `room` characters; "" when there is nothing to show or no room."""
    if not entries:
        return ""
    end = "(the project has more files than ulak lists)\n" if truncated else ""
    room -= len(end)
    code = [e for e in entries if e.language is not None and e.language not in _DOCUMENTS]
    named = {e.path for e in code}
    others = _listed([e for e in entries if e.path not in named])
    names = _spread(code, recent, room - len(others) - len(_code(code, {})))
    shown = others + _code(code, names) if names is not None else _listed(entries)
    if len(shown) > room:
        lines = shown.splitlines()
        size, keep = 0, 0
        while keep < len(lines) and size + len(lines[keep]) + 1 <= room - 40:
            size += len(lines[keep]) + 1
            keep += 1
        shown = "\n".join(lines[:keep]) + f"\n(and {len(lines) - keep} more folders)\n"
        if keep == 0:
            return ""
    return (shown + end).rstrip("\n")


def _split(path: str) -> tuple[str, str]:
    folder, _, name = path.rpartition("/")
    return (folder or ".") + "/", name


def _by_folder(entries: Sequence[MapEntry]) -> dict[str, list[MapEntry]]:
    folders: dict[str, list[MapEntry]] = {}
    for entry in entries:
        folders.setdefault(_split(entry.path)[0], []).append(entry)
    return dict(sorted(folders.items()))


def _listed(entries: Sequence[MapEntry]) -> str:
    lines = []
    for folder, found in _by_folder(entries).items():
        names = [clean(_split(entry.path)[1]) for entry in found]
        if len(names) > MAX_LISTED:
            names[SHOWN_OF_MANY:] = [f"and {len(names) - SHOWN_OF_MANY} more"]
        shown = ", ".join(names).replace(", and ", " and ")
        lines.append(f"{clean(folder)}: {shown}\n")
    return "".join(lines)


def _code(entries: Sequence[MapEntry], names: Mapping[str, str]) -> str:
    out = []
    for folder, found in _by_folder(entries).items():
        out.append(f"{clean(folder)}\n")
        for entry in found:
            what = str(entry.lines) if entry.lines is not None else entry.status
            if entry.status not in ("text", what):
                what += f" {entry.status.replace('_', ' ')}"
            out.append(f" {clean(_split(entry.path)[1])} {what}{names.get(entry.path, '')}\n")
    return "".join(out)


def _spread(
    entries: Sequence[MapEntry], recent: Mapping[str, int], room: int
) -> dict[str, str] | None:
    """The names per file, with a leading blank; None when not even the files fit."""
    if room < 0:
        return None

    def rank(entry: MapEntry) -> tuple[bool, int, str]:
        return "test" in entry.path.lower(), -recent.get(entry.path, 0), entry.path

    found: dict[str, str] = {}
    for entry in sorted(entries, key=rank):
        names = list(
            dict.fromkeys(
                name
                for item in entry.outline
                if (name := clean(item.partition(" ")[2].strip() or item))
                and not name.startswith("__")
            )
        )
        shown = ""
        taken = 0
        for name in names[:MAX_NAMES]:
            piece = f", {name}" if shown else f" {name}"
            if len(piece) + 4 > room:
                break
            shown += piece
            room -= len(piece)
            taken += 1
        if shown and taken < len(names):
            shown += " ..."
            room -= 4
        if shown:
            found[entry.path] = shown
    return found

"""The project's files: one entry each for the map, and the listing of TREE.

`RepoMap.entries` lists the files `IgnoreRules.walk` returns, minus the paths
`PathPolicy` refuses (protected names such as `ulak.toml`, and secret files),
because a READ of them is refused anyway. Each file is read through
`TextFileStore`; its entry has the number of lines, the language and the
outline, or a word that says why not:

- `binary`, `unsupported`: the store's classification;
- `too_large`: more than `max_file_chars` characters;
- `generated`: average line length over 500 characters, or a line over
  5000 characters;
- `unreadable`: the file could not be read (in use, access denied, gone).

`RepoMap.tree` lists a folder with one blank of indentation per level, the
number of files behind a folder and the number of lines behind a file.

Results per file are cached in `.ulak/cache/outlines.json`, keyed by path,
size and modification time, and written through `ulak.platform.fileops`.

A file the walk found as a plain regular file (no link, junction or other
reparse point, below directories that are no link either) whose listed
size and modification time equal its cache entry takes its entry from the
cache after the policy's name rules (`PathPolicy.check_listed`), without
being resolved or stat-ed again. Every other file is resolved by the policy,
stat-ed and, when its entry is missing or stale, read.
"""

from __future__ import annotations

import errno
import json
import os
import sys
import time
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ulak.core.context.ignore import IgnoreRules, _is_link
from ulak.core.context.outlines import language_of, outline
from ulak.core.documents import is_document
from ulak.core.session import ensure_ulak_dir, ulak_dir
from ulak.core.textfile import TextFileError, TextFileStore
from ulak.core.types import PolicyRefusal, UlakError
from ulak.platform import fileops
from ulak.platform.paths import long_path

# Version of the cache file layout and of the classification rules; a cache
# with another version is discarded.
CACHE_VERSION = 1

# When a file counts as generated.
GENERATED_AVERAGE_LINE = 500
GENERATED_LONGEST_LINE = 5000

# A file whose modification time is this close to the time it was read is
# not cached: a second change within the file system's timestamp
# resolution could keep the same size and mtime.
# FAT keeps modification times at two-second resolution (Microsoft FAT32
# specification 1.03, Time Format; measured on macOS),
# the coarsest of the file systems ulak runs on.
RACY_NS = 2_000_000_000

_CASE_INSENSITIVE = sys.platform in ("win32", "darwin")

# Bidirectional controls, escaped like control characters so that a file
# name or an outline cannot reorder the text around it.
_BIDI = frozenset(
    map(chr, (0x061C, 0x200E, 0x200F, *range(0x202A, 0x202F), *range(0x2066, 0x206A)))
)


@dataclass(frozen=True)
class MapEntry:
    """One mapped file.

    `status` is `text` or the word shown instead of an outline (`document`, `binary`,
    `unsupported`, `too_large`, `generated`, `unreadable`). `lines` and
    `language` are None when the text was not decoded. `outline` is filled
    for `text` and for `too_large` files whose lines were read, so the
    text builder can send it in place of a large file.
    """

    path: str  # relative, "/" separated, as on disk
    status: str
    lines: int | None
    language: str | None
    outline: tuple[str, ...]


# Statuses a cache entry may hold; `unreadable` is never cached.
_CACHED_STATUS = frozenset({"text", "document", "binary", "unsupported", "too_large", "generated"})


@dataclass(frozen=True)
class _Cached:
    size: int
    mtime_ns: int
    status: str
    lines: int | None
    language: str | None
    outline: tuple[str, ...]

    def to_json(self) -> dict[str, Any]:
        return {
            "size": self.size,
            "mtime_ns": self.mtime_ns,
            "status": self.status,
            "lines": self.lines,
            "language": self.language,
            "outline": list(self.outline),
        }

    @classmethod
    def from_json(cls, data: Any) -> _Cached | None:
        """The entry, or None when `data` is not a valid one."""
        if not isinstance(data, dict):
            return None
        size = data.get("size")
        mtime_ns = data.get("mtime_ns")
        status = data.get("status")
        lines = data.get("lines")
        language = data.get("language")
        items = data.get("outline")
        if not (isinstance(size, int) and isinstance(mtime_ns, int) and status in _CACHED_STATUS):
            return None
        # binary and unsupported files have no line count, text and generated
        # files always have one, too_large files have one unless only classified.
        opaque = status in ("document", "binary", "unsupported")
        if status != "too_large" and (lines is None) != opaque:
            return None
        if isinstance(size, bool) or isinstance(mtime_ns, bool):
            return None
        if lines is not None and not _is_int(lines):
            return None
        if language is not None and not isinstance(language, str):
            return None
        if not isinstance(items, list) or not all(isinstance(i, str) for i in items):
            return None
        return cls(size, mtime_ns, status, lines, language, tuple(items))


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _key(rel: str) -> str:
    """`rel` as the file system compares names (case and, on macOS, NFC)."""
    if sys.platform == "darwin":
        rel = unicodedata.normalize("NFC", rel)
    return rel.lower() if _CASE_INSENSITIVE else rel


def clean(text: str) -> str:
    """`text` with control, line separator, bidi and surrogate characters escaped.

    A lone surrogate comes from a file name that is not valid Unicode (a
    non-UTF-8 name on Linux, an unpaired UTF-16 unit on Windows); it would
    make every later UTF-8 encode of the map fail.
    """
    if text.isprintable() and not _BIDI.intersection(text):
        return text
    out: list[str] = []
    for char in text:
        if char in _BIDI or unicodedata.category(char) in ("Cc", "Cs", "Zl", "Zp"):
            code = ord(char)
            out.append(f"\\x{code:02x}" if code < 0x100 else f"\\u{code:04x}")
        else:
            out.append(char)
    return "".join(out)


def _files(count: int) -> str:
    return f"({count} file{'' if count == 1 else 's'})"


# TREE lists at most this many entries of a folder.
MAX_PER_DIR = 100


class _Dir:
    """A directory of the rendered tree."""

    __slots__ = ("count", "dirs", "files", "name", "path")

    def __init__(self, name: str, path: str) -> None:
        self.name = name
        self.path = path  # relative to the map root, "" for the root
        self.dirs: dict[str, _Dir] = {}
        self.files: list[tuple[str, MapEntry]] = []
        self.count = 0

    @classmethod
    def of(cls, entries: Iterable[MapEntry], prefix: str) -> _Dir:
        """The tree of `entries`, whose paths start with `prefix` (empty or ending in `/`)."""
        top = cls("", "")
        for entry in entries:
            parts = entry.path[len(prefix) :].split("/")
            node = top
            node.count += 1
            for part in parts[:-1]:
                child = node.dirs.get(part)
                if child is None:
                    child = node.dirs[part] = cls(part, f"{node.path}{part}/")
                node = child
                node.count += 1
            node.files.append((parts[-1], entry))
        return top


class RepoMap:
    """Builds the repository map and the TREE listing for one root."""

    def __init__(
        self,
        root: Path,
        rules: IgnoreRules,
        files: TextFileStore,
        cache_path: Path,
        max_files: int,
    ) -> None:
        self.root = Path(root)
        self.rules = rules
        self.files = files
        self.cache_path = Path(cache_path)
        self.max_files = max_files
        self._cache: dict[str, _Cached] | None = None
        self._saved: dict[str, _Cached] = {}

    # Public interface

    def entries(self) -> tuple[tuple[MapEntry, ...], bool]:
        """Every listable file, at most `max_files`, and whether there are more."""
        listing: dict[str, os.stat_result] = {}
        walked, truncated = self.rules.walk(self.root, self.max_files, stats=listing)
        if not self._same_root():
            listing.clear()
        listed: list[tuple[str, Path | _Cached]] = []
        for rel in walked:
            found = self._listed(rel, listing.get(rel))
            if found is not None:
                listed.append((rel, found))
        entries = tuple(self._row(rel, found) for rel, found in listed)
        self._save(prune_to={rel for rel, _found in listed})
        return entries, truncated

    def tree(self, rel: str, depth: int) -> str:
        """The tree below directory `rel` for TREE: line counts, no outlines.

        The path goes through the policy (PolicyRefusal). A missing path
        raises FileNotFoundError, a file NotADirectoryError, a depth below 1
        ValueError. An ignored directory gives one line naming the rule, a
        link to a directory one line saying that it is not followed, and a
        directory that cannot be listed one line saying so. Only the files
        below `rel` are walked, so `max_files` caps the listing itself.
        """
        if depth < 1:
            raise ValueError(f"tree depth must be at least 1, got {depth}")
        resolved = self.files.policy.resolve(rel)
        if not os.path.exists(resolved.abs):
            raise FileNotFoundError(errno.ENOENT, "no such directory", resolved.rel)
        if not os.path.isdir(resolved.abs):
            raise NotADirectoryError(errno.ENOTDIR, "not a directory", resolved.rel)
        target = "" if resolved.rel == "." else resolved.rel
        parts: list[str] = []
        if target:
            found = self._on_disk(target.split("/"))
            if found is None:
                raise FileNotFoundError(errno.ENOENT, "no such directory", resolved.rel)
            parts, link = found
            if link:
                return (
                    f"{clean(target)}/  (a link to a directory; TREE and the map"
                    " do not follow directory links)"
                )
            decision = self.rules.is_ignored("/".join(parts), True)
            if decision.ignored:
                return (
                    f"{clean('/'.join(parts))}/  (ignored for context by rule"
                    f" {clean(decision.rule)}; READ a file in it by name)"
                )
        label = clean("".join(f"{part}/" for part in parts) or "./")
        try:
            walked, truncated = self.rules.walk(self.root, self.max_files, start=parts)
        except OSError as error:
            return f"{label}  (cannot be listed: {clean(error.strerror or type(error).__name__)})"
        entries: list[MapEntry] = []
        for path in walked:
            allowed = self._allowed(path)
            if allowed is not None:
                entries.append(self._entry(path, allowed))
        self._save(prune_to=None)
        top = _Dir.of(entries, "".join(f"{part}/" for part in parts))
        lines = [f"{label} {_files(top.count)}"]
        self._render_dir(top, 1, depth, " ", lines)
        if truncated:
            lines.append(f"(listing limited to {self.max_files} files; the directory has more)")
        return "\n".join(lines)

    def _on_disk(self, segments: Sequence[str]) -> tuple[list[str], bool] | None:
        """The on-disk names of the directory `segments`, and whether one is a link.

        A segment is matched exactly, else as the file system compares names
        (`_key`). The names stop at the first link or junction, which the
        walk never enters. None when a segment is missing or not a directory.
        """
        parts: list[str] = []
        for segment in segments:
            try:
                with os.scandir(long_path(self.root.joinpath(*parts))) as it:
                    found = sorted(it, key=lambda entry: entry.name)
                match = next((e for e in found if e.name == segment), None)
                if match is None:
                    key = _key(segment)
                    match = next((e for e in found if _key(e.name) == key), None)
                if match is None:
                    return None
                parts.append(match.name)
                if _is_link(match):
                    return parts, True
                if not match.is_dir(follow_symlinks=False):
                    return None
            except OSError:
                return None
        return parts, False

    # Files

    def _same_root(self) -> bool:
        """True when the policy's root is the root the walk lists.

        The walk's evidence that a file lies inside the root holds only for
        the root it listed.
        """
        try:
            return os.path.abspath(self.root) == os.path.abspath(self.files.policy.root)
        except (OSError, ValueError):
            return False

    def _listed(self, rel: str, listed: os.stat_result | None) -> Path | _Cached | None:
        """A walked file's cached result, its absolute path, or None when refused.

        `listed` is the walk's lstat of a plain regular file reached through
        plain directories (`IgnoreRules.walk`, `stats`). Such a file lies
        inside the real root under the names listed, so the policy's name
        rules decide it (`PathPolicy.check_listed`, which refuses exactly
        when `resolve` would). When its size and modification time equal
        the file's cache entry, the entry is the result and the file is
        neither resolved nor stat-ed again. Otherwise its path is returned
        unresolved: the read that follows (`TextFileStore.read`) resolves
        it, so a cold build resolves each file once, not twice (on Windows
        each resolution asks the file system for the final path). A file
        without `listed` (a link, or one the walk did not stat) is
        resolved here.
        """
        if listed is not None:
            try:
                if self.files.policy.check_listed(rel) != rel:
                    return None
            except PolicyRefusal:
                return None
            cached = self._load().get(rel)
            if (
                cached is not None
                and cached.size == listed.st_size
                and cached.mtime_ns == listed.st_mtime_ns
            ):
                return cached
            return self.root / rel
        return self._allowed(rel)

    def _row(self, rel: str, found: Path | _Cached) -> MapEntry:
        if isinstance(found, _Cached):
            return MapEntry(rel, found.status, found.lines, found.language, found.outline)
        return self._entry(rel, found)

    def _allowed(self, rel: str) -> Path | None:
        """The absolute path of `rel`, or None when the policy refuses it.

        A name the policy normalises to another path (surrounding quotes,
        backticks or spaces, a backslash on POSIX) is left out too: READ of
        that name would reach a different file, so its row would describe
        a file the model cannot open by the name shown.
        """
        try:
            resolved = self.files.policy.resolve(rel)
        except PolicyRefusal:
            return None
        return resolved.abs if resolved.rel == rel else None

    def _entry(self, rel: str, path: Path) -> MapEntry:
        try:
            st = os.stat(path)
        except OSError:
            return MapEntry(rel, "unreadable", None, None, ())
        cache = self._load()
        cached = cache.get(rel)
        stale = cached is None or (cached.status == "document") != is_document(rel)
        if (
            cached is None
            or stale
            or cached.size != st.st_size
            or cached.mtime_ns != st.st_mtime_ns
        ):
            cached = self._describe(rel, st.st_size, st.st_mtime_ns)
            if cached is None:
                return MapEntry(rel, "unreadable", None, None, ())
            if time.time_ns() - st.st_mtime_ns > RACY_NS:
                cache[rel] = cached
            else:
                cache.pop(rel, None)
        return MapEntry(rel, cached.status, cached.lines, cached.language, cached.outline)

    def _describe(self, rel: str, size: int, mtime_ns: int) -> _Cached | None:
        """Read and classify one file; None when it cannot be read."""
        if is_document(rel):
            return _Cached(size, mtime_ns, "document", None, None, ())
        try:
            # Above this size the text cannot fit in max_chars characters
            # (four bytes per character at most, plus a BOM), so the file is
            # classified in chunks instead of being read whole.
            if size > 4 * self.files.max_chars + 4:
                kind = self.files.classify(rel)
                if kind != "text":
                    return _Cached(size, mtime_ns, kind, None, None, ())
            text_file = self.files.read(rel)
        except (TextFileError, PolicyRefusal, OSError):
            return None
        if text_file.kind in ("binary", "unsupported"):
            return _Cached(size, mtime_ns, text_file.kind, None, None, ())
        lines = text_file.lines
        language = language_of(rel, lines[0] if lines else "")
        if lines and (
            sum(len(line) for line in lines) > GENERATED_AVERAGE_LINE * len(lines)
            or max(len(line) for line in lines) > GENERATED_LONGEST_LINE
        ):
            return _Cached(size, mtime_ns, "generated", len(lines), language, ())
        status = "too_large" if text_file.kind == "too_large" else "text"
        return _Cached(size, mtime_ns, status, len(lines), language, outline(rel, lines))

    # Cache

    def _settings(self) -> dict[str, Any]:
        return {"max_chars": self.files.max_chars, "fallback": self.files.fallback_encoding}

    def _load(self) -> dict[str, _Cached]:
        if self._cache is not None:
            return self._cache
        loaded: dict[str, _Cached] = {}
        try:
            with open(self.cache_path, "rb") as handle:
                data = json.loads(handle.read().decode("utf-8"))
        except (OSError, ValueError, RecursionError):
            data = None
        if (
            isinstance(data, dict)
            and data.get("version") == CACHE_VERSION
            and data.get("settings") == self._settings()
            and isinstance(data.get("files"), dict)
        ):
            for rel, item in data["files"].items():
                cached = _Cached.from_json(item)
                if isinstance(rel, str) and cached is not None:
                    loaded[rel] = cached
        self._saved = dict(loaded)
        self._cache = loaded
        return loaded

    def _save(self, prune_to: set[str] | None) -> None:
        """Write the cache when it changed; failures leave the map unaffected."""
        cache = self._load()
        if prune_to is not None:
            for rel in [rel for rel in cache if rel not in prune_to]:
                del cache[rel]
        if cache == self._saved:
            return
        data = {
            "version": CACHE_VERSION,
            "settings": self._settings(),
            "files": {rel: cache[rel].to_json() for rel in sorted(cache)},
        }
        try:
            # ASCII escapes keep names that are not valid Unicode (lone
            # surrogates) encodable; json.loads restores them.
            payload = json.dumps(data, separators=(",", ":")).encode("ascii")
            try:
                self.cache_path.relative_to(ulak_dir(self.root))
            except ValueError:
                pass
            else:
                ensure_ulak_dir(self.root)
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            fileops.atomic_write_bytes(self.cache_path, payload)
        except (OSError, UlakError, ValueError):
            return
        self._saved = dict(cache)

    # Rendering

    def _render_dir(
        self, node: _Dir, level: int, max_level: int, indent: str, out: list[str]
    ) -> None:
        children: list[_Dir | tuple[str, MapEntry]] = [
            *(node.dirs[name] for name in sorted(node.dirs)),
            *sorted(node.files, key=lambda file: file[0]),
        ]
        for child in children[: MAX_PER_DIR]:
            if isinstance(child, _Dir):
                out.append(f"{indent}{clean(child.name)}/ {_files(child.count)}")
                if level < max_level:
                    self._render_dir(child, level + 1, max_level, indent + " ", out)
                continue
            name, entry = child
            what = [str(entry.lines)] if entry.lines is not None else []
            if entry.status != "text":
                what.append(entry.status.replace("_", " "))
            out.append(f"{indent}{clean(name)} {' '.join(what)}")
        if len(children) > MAX_PER_DIR:
            out.append(f"{indent}(... and {len(children) - MAX_PER_DIR} more)")

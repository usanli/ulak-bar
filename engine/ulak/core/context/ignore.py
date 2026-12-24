"""Ignore rules and the repository walk (DESIGN.md section 9.2).

A path is judged against, in this order: the built-in exclusions, every
`.gitignore` from the root down to the path's parent directory, the
`.ulakignore` file in the root, and the `[context] exclude` globs. As in git,
the last pattern that matches decides, and a path inside an excluded
directory stays excluded whatever a later `!` pattern says. The never-send
file patterns of section 11.5 are applied on top and cannot be re-included,
and neither can the directories `.git`, `.ulak`, `.hg` and `.svn`. On macOS
names and patterns are compared in NFC, as git does there by default
(`core.precomposeunicode`).

Patterns follow gitignore(5) and are translated here to regular expressions,
or to a small state machine when a pattern has more than one wildcard run
(a backtracking regex would take exponential time on such a pattern);
`fnmatch` gets `**` and anchoring wrong. Matching is case-insensitive
on Windows and macOS, as git does there by default (`core.ignorecase`).

Speed (PLAN.md task M4.4): most paths match no pattern, so each source
(an ignore file, the built-in list, the configured excludes) first screens
a path with one regular expression that joins its translated patterns as
alternatives; only a path that passes is judged pattern by pattern, last
pattern first. A state machine pattern first checks that the text holds
each run of plain characters the pattern requires.
"""

from __future__ import annotations

import os
import re
import stat
import sys
import unicodedata
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TypeAlias

from ulak.core.policy import PathPolicy, _real, _Unresolvable, _within, match_secret_pattern
from ulak.core.types import ConfigError, PolicyRefusal
from ulak.platform.paths import long_path

# DESIGN.md section 9.2, list 1.
BUILTIN_EXCLUDES: tuple[str, ...] = (
    ".git/",
    ".ulak/",
    ".hg/",
    ".svn/",
    "node_modules/",
    "__pycache__/",
    ".venv/",
    "venv/",
    ".tox/",
    ".mypy_cache/",
    ".pytest_cache/",
    ".ruff_cache/",
    "dist/",
    "build/",
    "target/",
    "bin/",
    "obj/",
    ".idea/",
    ".vs/",
    ".vscode/",
    "coverage/",
    "*.min.js",
    "*.min.css",
    "*.map",
    "*.lock",
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "poetry.lock",
    "Cargo.lock",
    "go.sum",
    "*.pyc",
    "*.class",
    "*.o",
    "*.so",
    "*.dll",
    "*.exe",
    "*.pdf",
    "*.png",
    "*.jpg",
    "*.jpeg",
    "*.gif",
    "*.ico",
    "*.zip",
    "*.gz",
    "*.tar",
    "*.7z",
    "*.woff*",
    "*.ttf",
)

GITIGNORE = ".gitignore"

# git compares ignore patterns case-insensitively where core.ignorecase is
# true by default: Windows and macOS (case-insensitive file systems).
_IGNORE_CASE = sys.platform in ("win32", "darwin")

# git on macOS stores and compares names precomposed (core.precomposeunicode
# defaults to true), while the file system may return decomposed names.
_PRECOMPOSE = sys.platform == "darwin"

# Directories that are never listed, whatever a `!` pattern says: version
# control internals (git never looks inside `.git`) and ulak's own state,
# which holds the session secret store. `.git` and `.ulak` are also
# protected paths by default (DESIGN 11.1), so READ refuses them anyway.
_HARD_DIRS: dict[str, str] = {
    ".git": "builtin:.git/",
    ".ulak": "builtin:.ulak/",
    ".hg": "builtin:.hg/",
    ".svn": "builtin:.svn/",
}

# Reparse tags with this bit are name surrogates: symlinks and junctions
# (mount points). Other reparse points, such as OneDrive placeholders, are
# ordinary files and directories.
_NAME_SURROGATE = 0x20000000

_POSIX_CLASSES = {
    "alnum": "0-9A-Za-z",
    "alpha": "A-Za-z",
    "blank": " \\t",
    "cntrl": "\\x00-\\x1f\\x7f",
    "digit": "0-9",
    "graph": "!-~",
    "lower": "a-z",
    "print": " -~",
    "punct": re.escape("!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~"),
    "space": " \\t\\n\\r\\f\\v",
    "upper": "A-Z",
    "xdigit": "0-9A-Fa-f",
}


@dataclass(frozen=True)
class IgnoreDecision:
    """Whether a path is ignored for context, and the rule that decided.

    `rule` is empty when no pattern matched. When a `!` pattern was the last
    match, `ignored` is False and `rule` names that pattern.
    """

    ignored: bool
    rule: str


_NOT_IGNORED = IgnoreDecision(False, "")


@dataclass(frozen=True)
class _Pattern:
    match: Callable[[str], object]
    negated: bool
    dir_only: bool
    anchored: bool  # matched against the path below the base, else the name
    rule: str
    # The regular expression `match` runs, or None when `match` is a state
    # machine or never matches.
    regex: str | None = None


def _no_screen(_name: str, _below: str) -> bool:
    return True


@dataclass(frozen=True)
class _Source:
    depth: int  # number of leading path segments that form the base directory
    patterns: tuple[_Pattern, ...]
    anchored: bool = False  # some pattern needs the path below the base
    # False when no pattern can match the name or the path below the base,
    # whatever the type of the entry; True when one may.
    screen: Callable[[str, str], bool] = _no_screen

    @classmethod
    def of(cls, depth: int, patterns: tuple[_Pattern, ...], ignore_case: bool) -> _Source:
        return cls(
            depth,
            patterns,
            any(p.anchored for p in patterns),
            _screen(patterns, _flags(ignore_case)),
        )


def _flags(ignore_case: bool) -> int:
    return re.DOTALL | (re.IGNORECASE if ignore_case else 0)


def _joined(regexes: Sequence[str], flags: int) -> Callable[[str], object] | None:
    """A full match for any of `regexes`, or None when there are none."""
    if not regexes:
        return None
    try:
        return re.compile("|".join(f"(?:{rx})" for rx in regexes), flags).fullmatch
    except (re.error, RecursionError, OverflowError):
        return None


def _screen(patterns: Sequence[_Pattern], flags: int) -> Callable[[str, str], bool]:
    """A test that is False only when no pattern of `patterns` matches.

    Patterns with a regular expression are joined into one for names and
    one for anchored paths; the others (state machines) are asked one by
    one. Directory-only patterns are included, so the screen never depends
    on the entry type. When a joined expression cannot be compiled, every
    path passes.
    """
    names = [p.regex for p in patterns if p.regex is not None and not p.anchored]
    paths = [p.regex for p in patterns if p.regex is not None and p.anchored]
    others = tuple((p.match, p.anchored) for p in patterns if p.regex is None)
    name_match = _joined(names, flags)
    path_match = _joined(paths, flags)
    if (names and name_match is None) or (paths and path_match is None):
        return _no_screen

    def screen(name: str, below: str) -> bool:
        if name_match is not None and name_match(name):
            return True
        if path_match is not None and path_match(below):
            return True
        return any(match(below if anchored else name) for match, anchored in others)

    return screen


def _trim_trailing_spaces(line: str) -> str:
    """Remove trailing spaces that are not escaped with a backslash."""
    cut: int | None = None
    i = 0
    while i < len(line):
        c = line[i]
        if c == " ":
            if cut is None:
                cut = i
        else:
            cut = None
            if c == "\\":
                i += 1
        i += 1
    return line if cut is None else line[:cut]


def _class(pattern: str, start: int) -> tuple[str, int] | None:
    """Translate the class that opens at `pattern[start]` (a `[`).

    Returns the regex and the index after the closing `]`, or None when the
    class is unclosed or malformed, in which case git never matches the
    pattern. The class never matches `/`.
    """
    n = len(pattern)
    i = start + 1
    negated = i < n and pattern[i] in "!^"
    if negated:
        i += 1
    items: list[str] = []
    prev: str | None = None
    first = True
    while True:
        if i >= n:
            return None
        c = pattern[i]
        if c == "]" and not first:
            break
        first = False
        if c == "\\":
            i += 1
            if i >= n:
                return None
            c = pattern[i]
            items.append(re.escape(c))
            prev = c
        elif c == "-" and prev is not None and i + 1 < n and pattern[i + 1] != "]":
            i += 1
            hi = pattern[i]
            if hi == "\\":
                i += 1
                if i >= n:
                    return None
                hi = pattern[i]
            if prev <= hi:
                items.append(re.escape(prev) + "-" + re.escape(hi))
            prev = None
        elif c == "[" and i + 1 < n and pattern[i + 1] == ":":
            end = pattern.find(":]", i + 2)
            if end == -1:
                items.append(re.escape(c))
                prev = c
            else:
                posix = _POSIX_CLASSES.get(pattern[i + 2 : end])
                if posix is None:
                    return None
                items.append(posix)
                prev = None
                i = end + 1
        else:
            items.append(re.escape(c))
            prev = c
        i += 1
    body = "".join(items)
    if negated:
        return "[^/" + body + "]", i + 1
    return "(?!/)[" + body + "]", i + 1


# Token kinds of a translated pattern. ONE consumes one character that its
# single-character regex accepts; the others consume a run of characters.
_ONE = 0
_STAR = 1  # "*": any run without "/"
_DIRS = 2  # "**/" at a segment start: nothing, or any run that ends with "/"
_REST = 3  # "**" at the end of the pattern: any run

_Token = tuple[int, str]

_RUN_REGEX = {_STAR: "[^/]*", _DIRS: "(?:.*/)?", _REST: ".*"}


def _tokens(pattern: str) -> list[_Token] | None:
    """The tokens of one gitignore pattern (no `!`, no trailing `/`).

    Returns None for a pattern git can never match.
    """
    out: list[_Token] = []
    n = len(pattern)
    i = 0
    while i < n:
        c = pattern[i]
        if c == "\\":
            if i + 1 >= n:
                return None  # a trailing backslash never matches in git
            out.append((_ONE, re.escape(pattern[i + 1])))
            i += 2
            continue
        if c == "*":
            j = i
            while j < n and pattern[j] == "*":
                j += 1
            run = j - i
            at_start = i == 0 or pattern[i - 1] == "/"
            at_end = j == n or pattern[j] == "/"
            if run >= 2 and at_start and at_end:
                if j == n:
                    out.append((_REST, ""))  # "/**" at the end: everything below
                    i = j
                else:
                    out.append((_DIRS, ""))  # "**/": zero or more directories
                    i = j + 1
                continue
            out.append((_STAR, ""))
            i = j
            continue
        if c == "?":
            out.append((_ONE, "[^/]"))
        elif c == "[":
            klass = _class(pattern, i)
            if klass is None:
                return None
            out.append((_ONE, klass[0]))
            i = klass[1]
            continue
        else:
            out.append((_ONE, re.escape(c)))
        i += 1
    return out


def _never(_text: str) -> bool:
    return False


class _Automaton:
    """A non-backtracking matcher for patterns with several wildcard runs.

    A backtracking regex takes time exponential in the number of `*` runs
    (`*a*a*a*a*b` against a long name), and a committed `.gitignore` is
    untrusted input. This simulates the pattern as a set of states over the
    text, so a match costs at most (tokens + 1) * len(text) steps. Single
    characters are tested with the same regexes the plain translation uses,
    so both matchers agree on classes and case folding.
    """

    def __init__(self, tokens: Sequence[_Token], flags: int) -> None:
        any_char = re.compile(".", flags).fullmatch
        not_slash = re.compile("[^/]", flags).fullmatch
        slash = re.compile("/", flags).fullmatch
        # State k is "before token k"; state len(tokens) accepts. Each
        # state has epsilon moves and (test, next state) moves. A "**/"
        # token adds a second state, inside the run, at index len + k.
        n = len(tokens)
        # Each run of single characters must occur in the text as a whole;
        # searching for it first rejects most texts at C speed.
        required: list[Callable[[str], object]] = []
        run: list[str] = []
        for kind, rx in (*tokens, (_STAR, "")):
            if kind == _ONE:
                run.append(rx)
            elif run:
                required.append(re.compile("".join(run), flags).search)
                run = []
        self._required: tuple[Callable[[str], object], ...] = tuple(required)
        self._accept = n
        self._eps: dict[int, tuple[int, ...]] = {}
        self._moves: dict[int, tuple[tuple[Callable[[str], object], int], ...]] = {}
        for k, (kind, rx) in enumerate(tokens):
            if kind == _ONE:
                self._moves[k] = ((re.compile(rx, flags).fullmatch, k + 1),)
            elif kind == _STAR:
                self._eps[k] = (k + 1,)
                self._moves[k] = ((not_slash, k),)
            elif kind == _REST:
                self._eps[k] = (k + 1,)
                self._moves[k] = ((any_char, k),)
            else:  # _DIRS
                inside = n + 1 + k
                self._eps[k] = (k + 1,)
                self._moves[k] = ((any_char, inside), (slash, k + 1))
                self._moves[inside] = ((any_char, inside), (slash, k + 1))
        self._start = self._closure({0})

    def _closure(self, states: set[int]) -> frozenset[int]:
        todo = list(states)
        seen = set(states)
        while todo:
            for nxt in self._eps.get(todo.pop(), ()):
                if nxt not in seen:
                    seen.add(nxt)
                    todo.append(nxt)
        return frozenset(seen)

    def __call__(self, text: str) -> bool:
        for search in self._required:
            if not search(text):
                return False
        current = self._start
        for ch in text:
            reached: set[int] = set()
            for state in current:
                for test, nxt in self._moves.get(state, ()):
                    if test(ch):
                        reached.add(nxt)
            if not reached:
                return False
            current = self._closure(reached)
        return self._accept in current


def _matcher(
    tokens: Sequence[_Token] | None, flags: int
) -> tuple[Callable[[str], object], str | None]:
    """A full-match function for the tokens, and its regex when it has one.

    A pattern with at most one wildcard run uses a compiled regex, which
    cannot backtrack more than once per position; others use `_Automaton`.
    """
    if tokens is None:
        return _never, None
    if sum(1 for kind, _ in tokens if kind != _ONE) > 1:
        return _Automaton(tokens, flags), None
    text = "".join(rx if kind == _ONE else _RUN_REGEX[kind] for kind, rx in tokens)
    try:
        return re.compile(text, flags).fullmatch, text
    except re.error:
        return _never, None


def _compile(line: str, rule: str, ignore_case: bool) -> _Pattern | None:
    """One line of an ignore file as a pattern, or None for blanks and comments."""
    line = _trim_trailing_spaces(_nfc(line))
    if not line or line.startswith("#"):
        return None
    negated = line.startswith("!")
    if negated:
        line = line[1:]
    dir_only = line.endswith("/")
    if dir_only:
        line = line[:-1]
    if not line:
        return None
    anchored = "/" in line
    line = line.removeprefix("/")
    match, regex = _matcher(_tokens(line), _flags(ignore_case))
    return _Pattern(match, negated, dir_only, anchored, rule, regex)


def _parse(text: str, label: str, ignore_case: bool) -> tuple[_Pattern, ...]:
    """The patterns of an ignore file; rules are `label:line` (1-based)."""
    patterns: list[_Pattern] = []
    for number, line in enumerate(text.split("\n"), start=1):
        pattern = _compile(line.removesuffix("\r"), f"{label}:{number}", ignore_case)
        if pattern is not None:
            patterns.append(pattern)
    return tuple(patterns)


def _read_text(path: Path) -> str | None:
    """The text of a regular file, or None when it is missing or not a file.

    Undecodable bytes are kept as surrogates, so a pattern still matches
    the same bytes in a POSIX file name.
    """
    try:
        st = os.stat(long_path(path))
        if not stat.S_ISREG(st.st_mode):
            return None
        with open(long_path(path), "rb") as fh:
            data = fh.read()
    except (OSError, ValueError):
        return None
    return data.decode("utf-8-sig", errors="surrogateescape")


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text) if _PRECOMPOSE else text


def _split(rel: str) -> list[str]:
    return [s for s in rel.replace("\\", "/").split("/") if s not in ("", ".")]


# One kept entry of a directory listing: sort key, parts, is_dir, and the
# DirEntry of a file that is no link (None for directories and links).
_Listed: TypeAlias = tuple[str, list[str], bool, os.DirEntry[str] | None]


def _plain_file_stat(entry: os.DirEntry[str]) -> os.stat_result | None:
    """The listing's lstat of `entry` when it is a plain regular file, else None.

    A file with any reparse point attribute (Windows) gets None, also one
    whose tag is not a name surrogate (cloud placeholders, deduplicated
    files): the caller then resolves it as any other path.

    Assumption (Windows; checked on the CI runners by
    tests/test_performance.py WalkStatsTests, not against the NTFS
    documentation): the size and last write time in the directory listing
    equal what `os.stat` reports once the file is closed. A file still
    open for writing, or written through another hard link, can show
    older values in the listing of this name until a handle opened
    through it is closed; the repository map can then show the previous
    outline of that file. Reads go through the policy and the file itself.
    """
    try:
        st = entry.stat(follow_symlinks=False)
    except OSError:
        return None
    attributes: int = getattr(st, "st_file_attributes", 0)
    if not stat.S_ISREG(st.st_mode) or attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return None
    return st


def _is_link(entry: os.DirEntry[str]) -> bool:
    """True for a symlink, and on Windows also for a junction.

    `os.path.isjunction` is 3.12+; a junction is a reparse point whose tag
    is a name surrogate. An unknown tag counts as a link (the target is
    then resolved, which costs only time).
    """
    if entry.is_symlink():
        return True
    if sys.platform != "win32":
        return False
    st = entry.stat(follow_symlinks=False)
    attributes: int = getattr(st, "st_file_attributes", 0)
    if not attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return False
    tag: int = getattr(st, "st_reparse_tag", 0)
    return tag == 0 or bool(tag & _NAME_SURROGATE)


class IgnoreRules:
    """The ignore rules of one repository root (DESIGN 9.2).

    Nested `.gitignore` files are read when a path below them is first
    judged, and decisions for directories are cached; build a new instance
    after an ignore file changes. A `.gitignore` that is a symlink is not
    read (git does not follow it either), nor one that resolves outside the
    root.
    """

    def __init__(
        self,
        root: Path,
        *,
        ulak_patterns: tuple[_Pattern, ...],
        config_patterns: tuple[_Pattern, ...],
        secret_patterns: Sequence[str],
        ignore_case: bool,
    ) -> None:
        self.root = Path(root)
        self.secret_patterns = tuple(secret_patterns)
        self._ignore_case = ignore_case
        self._builtin = _Source.of(
            0,
            tuple(
                p
                for p in (_compile(b, f"builtin:{b}", ignore_case) for b in BUILTIN_EXCLUDES)
                if p is not None
            ),
            ignore_case,
        )
        self._ulak = _Source.of(0, ulak_patterns, ignore_case)
        self._config = _Source.of(0, config_patterns, ignore_case)
        self._real_root = _real_or_abs(self.root)
        # For a directory: the non-empty `.gitignore` sources from the root
        # down to it, which apply to the entries directly inside it.
        self._chains: dict[tuple[str, ...], tuple[_Source, ...]] = {}
        self._dirs: dict[tuple[str, ...], IgnoreDecision] = {}

    @classmethod
    def load(
        cls,
        root: Path,
        *,
        extra_excludes: Sequence[str],
        ignore_file: str,
        secret_patterns: Sequence[str],
    ) -> IgnoreRules:
        """Read the root ignore file and compile the configured excludes.

        `ignore_file` is `[core] ignore_file`, relative to the root; an empty
        value means none. A name that leaves the root raises ConfigError.
        `extra_excludes` (`[context] exclude`) use the same syntax, relative
        to the root.
        """
        root = Path(root)
        ignore_case = _IGNORE_CASE
        ulak_patterns: tuple[_Pattern, ...] = ()
        if ignore_file.strip():
            try:
                resolved = PathPolicy(root, (), ()).resolve(ignore_file)
            except PolicyRefusal as exc:
                raise ConfigError(f"[core] ignore_file cannot be used: {exc}") from None
            text = _read_text(resolved.abs)
            if text is not None:
                ulak_patterns = _parse(text, resolved.rel, ignore_case)
        config_patterns = tuple(
            p
            for p in (_compile(glob, "config:exclude", ignore_case) for glob in extra_excludes)
            if p is not None
        )
        return cls(
            root,
            ulak_patterns=ulak_patterns,
            config_patterns=config_patterns,
            secret_patterns=secret_patterns,
            ignore_case=ignore_case,
        )

    def is_ignored(self, rel: str, is_dir: bool) -> IgnoreDecision:
        """Judge a path relative to the root (`/` or `\\` separated)."""
        return self._judge(_split(rel), is_dir)

    def is_secret_file(self, rel: str) -> bool:
        """True when `rel` matches the never-send list (DESIGN 11.5)."""
        return match_secret_pattern(rel, self.secret_patterns) is not None

    def walk(
        self,
        root: Path,
        max_files: int,
        *,
        start: Sequence[str] = (),
        stats: dict[str, os.stat_result] | None = None,
    ) -> tuple[list[str], bool]:
        """Files under `root` that are not ignored, sorted, at most `max_files`.

        Returns the relative `/` paths in code point order and whether the
        cap cut the list short. Entries are examined with lstat semantics.
        Ignored directories are not entered. A symlink or junction is kept
        only when its own target resolves inside the root to a regular file
        that is not a secret file and not inside `.git`, `.ulak`, `.hg` or
        `.svn`; a link to a directory is never followed, which rules out
        cycles and duplicate trees. Directories that cannot be listed are
        skipped.

        `start`, the on-disk names of a directory below `root`, limits the
        walk to that directory: the cap counts only files below it, and the
        paths stay relative to `root`. The caller checks that the directory
        is neither ignored nor a link; an OSError listing it propagates.

        `stats`, when given, receives for each returned file that is a plain
        regular file (no symbolic link, junction or other reparse point) the
        listing's `DirEntry.stat(follow_symlinks=False)`, keyed by its
        relative path. The walk enters no link, so such a file lies below
        the real root under the names listed, provided `start` holds no
        link either. On Windows the result comes from the directory listing
        without opening the file; on POSIX it is one lstat. Links to files,
        and files whose lstat fails, get no entry.
        """
        base = Path(root)
        real_base = _real_or_abs(base)
        files: list[str] = []
        stack: list[Iterator[_Listed]] = [
            iter(self._listing(base, real_base, list(start), top=True))
        ]
        while stack:
            item = next(stack[-1], None)
            if item is None:
                stack.pop()
                continue
            _key, parts, is_dir, entry = item
            if is_dir:
                stack.append(iter(self._listing(base, real_base, parts)))
                continue
            if len(files) >= max_files:
                return files, True
            rel = "/".join(parts)
            files.append(rel)
            if stats is not None and entry is not None:
                listed = _plain_file_stat(entry)
                if listed is not None:
                    stats[rel] = listed
        return files, False

    def children(self, parts: Sequence[str]) -> list[tuple[str, bool]]:
        """The kept entries of one directory below the root as (name, is_dir).

        `parts` are the on-disk names of the directory, empty for the root.
        The entries are those `walk` would visit there, in its order:
        ignored ones and links to directories are left out, a link is kept
        only when it resolves to a usable file inside the root. The caller
        checks that the directory itself is neither ignored nor a link; an
        OSError listing it propagates.
        """
        listed = self._listing(self.root, self._real_root, list(parts), top=True)
        return [(item[1][-1], item[2]) for item in listed]

    def _listing(
        self, base: Path, real_base: Path, prefix: list[str], *, top: bool = False
    ) -> list[_Listed]:
        """The kept entries of one directory as (sort key, parts, is_dir, entry).

        The key of a directory is its name plus `/`, so a depth-first walk
        in key order yields paths in sorted order (`a.txt` before `a/b`).
        `entry` is the DirEntry of a file that is no link, None otherwise.
        """
        try:
            with os.scandir(long_path(base.joinpath(*prefix))) as it:
                entries = list(it)
        except OSError:
            if top:
                raise
            return []
        kept: list[_Listed] = []
        for entry in entries:
            parts = [*prefix, entry.name]
            plain: os.DirEntry[str] | None = None
            try:
                if _is_link(entry):
                    is_dir = False
                    usable = self._link_to_file(base.joinpath(*parts), real_base)
                else:
                    is_dir = entry.is_dir(follow_symlinks=False)
                    usable = is_dir or entry.is_file(follow_symlinks=False)
                    if not is_dir:
                        plain = entry
            except OSError:
                continue
            if usable and not self._judge(parts, is_dir).ignored:
                kept.append((entry.name + "/" if is_dir else entry.name, parts, is_dir, plain))
        kept.sort(key=lambda k: k[0])
        return kept

    def _link_to_file(self, link: Path, real_base: Path) -> bool:
        """True when the link at `link` resolves to a usable file in the root.

        The link's own path is resolved; its name is never reinterpreted, so
        a link called `"a"` or `x\\y` is judged by its own target.
        """
        try:
            target = _real(link)
            if not _within(target, real_base):
                return False
            st = os.stat(long_path(target))
        except (_Unresolvable, OSError, ValueError):
            return False
        if not stat.S_ISREG(st.st_mode):
            return False
        inside = target.parts[len(real_base.parts) :]
        if any(self._hard_dir(segment) for segment in inside[:-1]):
            return False
        return match_secret_pattern("/".join(inside), self.secret_patterns) is None

    def _hard_dir(self, name: str) -> str | None:
        """The rule of a directory that can never be re-included, or None."""
        return _HARD_DIRS.get(name.lower() if self._ignore_case else name)

    def _judge(self, parts: list[str], is_dir: bool) -> IgnoreDecision:
        if not parts:
            return _NOT_IGNORED
        if not is_dir:
            pattern = match_secret_pattern("/".join(parts), self.secret_patterns)
            if pattern is not None:
                return IgnoreDecision(True, f"secret:{pattern}")
        if len(parts) > 1:
            parent = self._directory(tuple(parts[:-1]))
            if parent.ignored:
                return parent
        if is_dir:
            return self._directory(tuple(parts))
        return self._match(parts, False)

    def _directory(self, parts: tuple[str, ...]) -> IgnoreDecision:
        """The decision for a directory, its ancestors included (cached).

        Computed from the shortest uncached prefix down, without recursion,
        so a path of any depth is judged.
        """
        cached = self._dirs.get(parts)
        if cached is not None:
            return cached
        known = len(parts) - 1
        while known > 0 and parts[:known] not in self._dirs:
            known -= 1
        decision = self._dirs[parts[:known]] if known else _NOT_IGNORED
        for end in range(known + 1, len(parts) + 1):
            if not decision.ignored:
                hard = self._hard_dir(parts[end - 1])
                if hard is not None:
                    decision = IgnoreDecision(True, hard)
                else:
                    decision = self._match(list(parts[:end]), True)
            self._dirs[parts[:end]] = decision
        return decision

    def _match(self, parts: list[str], is_dir: bool) -> IgnoreDecision:
        """The last matching pattern for `parts`, its ancestors assumed kept."""
        sources = [self._config, self._ulak]
        sources.extend(reversed(self._chain(tuple(parts[:-1]))))
        sources.append(self._builtin)
        name = _nfc(parts[-1])
        for source in sources:
            below = _nfc("/".join(parts[source.depth :])) if source.anchored else name
            if not source.screen(name, below):
                continue
            for pattern in reversed(source.patterns):
                if pattern.dir_only and not is_dir:
                    continue
                if pattern.match(below if pattern.anchored else name):
                    return IgnoreDecision(not pattern.negated, pattern.rule)
        return _NOT_IGNORED

    def _chain(self, directory: tuple[str, ...]) -> tuple[_Source, ...]:
        """The `.gitignore` sources that apply inside `directory`, root first."""
        cached = self._chains.get(directory)
        if cached is not None:
            return cached
        known = len(directory)
        while known >= 0 and directory[:known] not in self._chains:
            known -= 1
        chain = self._chains[directory[:known]] if known >= 0 else ()
        for end in range(known + 1, len(directory) + 1):
            source = self._gitignore(directory[:end])
            if source.patterns:
                chain = (*chain, source)
            self._chains[directory[:end]] = chain
        return chain

    def _gitignore(self, base: tuple[str, ...]) -> _Source:
        """The patterns of `<base>/.gitignore`; empty when absent or unusable.

        The file is found by joining the on-disk names, never through the
        model-input normaliser, so any directory name works. It is not read
        when it is a symlink or when the real path leaves the root (a
        directory link on the way).
        """
        path = self.root.joinpath(*base, GITIGNORE)
        patterns: tuple[_Pattern, ...] = ()
        try:
            st = os.lstat(long_path(path))
            if stat.S_ISREG(st.st_mode) and _within(_real(path), self._real_root):
                text = _read_text(path)
                if text is not None:
                    rel = "/".join((*base, GITIGNORE))
                    patterns = _parse(text, rel, self._ignore_case)
        except (_Unresolvable, OSError, ValueError):
            pass
        return _Source.of(len(base), patterns, self._ignore_case)


def _real_or_abs(path: Path) -> Path:
    """The real path of `path`, or its absolute path when it cannot be resolved."""
    try:
        return _real(path)
    except _Unresolvable:
        return Path(os.path.abspath(path))

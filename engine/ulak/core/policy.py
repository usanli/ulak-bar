"""Path policy, command policy (10.2),
mode policy (6.4) and the Policies bundle (5.4).

Every path a model names, and every path the text builder reads, goes
through `PathPolicy.resolve`, which applies the rules of section 11.1 in
order and raises `PolicyRefusal` with the rule name on the first failure.
`match_secret_pattern` is the one matcher for the never-send file list of
section 11.5; the redactor and the ignore rules use it as well.

Every command the model asks to run goes through `CommandPolicy.decide`
(decisions 0012 and 0026), which answers "allow", "confirm" or "deny". The
policy never answers a confirmation: the step machine asks the user, or,
with `[commands] approval = "auto"`, answers yes itself.

Every action of a reply goes through `ModePolicy.allowed` before its
handler runs; the verb's `ToolSpec.modes` decide.
"""

from __future__ import annotations

import bisect
import errno
import functools
import os
import re
import stat
import sys
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, TypeAlias

from ulak.core.remote_commands import hosted_change, remote_change
from ulak.core.types import ActionBase, ConfigError, Mode, PolicyRefusal
from ulak.platform.paths import is_reserved_segment, long_path, strip_decoration

if TYPE_CHECKING:
    # Annotation only: ulak.tools imports ulak.core, so a runtime import here
    # would make the import order matter.
    from ulak.tools import ToolRegistry

# Longest absolute path ulak reads or writes (the Windows limit with \\?\).
MAX_PATH_CHARS = 32000

# The `strict` value of os.path.realpath that allows missing components but
# not symlink loops; None on interpreters older than the June 2025 releases.
_ALLOW_MISSING: Any = getattr(os.path, "ALLOW_MISSING", None)

# `X:` alone or followed by a separator. `a:b` is not a drive path here; it
# is refused by no_streams.
_DRIVE = re.compile(r"[A-Za-z]:(?:/|$)")

# The `:12` or `:10-20` a model writes after a path for a line range.
_LINE_SUFFIX = re.compile(r"([0-9]+)(?:-([0-9]+))?")

# Code points HFS+ ignores in file names, so ".g\u200cit" names ".git" there
# (the same set git checks, CVE-2014-9390).
_IGNORABLE = dict.fromkeys(
    [*range(0x200C, 0x2010), *range(0x202A, 0x202F), *range(0x206A, 0x2070), 0xFEFF]
)


@dataclass(frozen=True)
class ResolvedPath:
    rel: str  # normalised relative path with "/"
    abs: Path  # absolute, long-path prefixed on Windows when needed
    warning: str | None


@dataclass(frozen=True)
class Policies:
    path: PathPolicy
    command: CommandPolicy
    mode: ModePolicy


def _range_hint(text: str) -> str:
    """For `path:10-20` or `path:12`, how READ takes a line range."""
    path, _, lines = text.rpartition(":")
    found = _LINE_SUFFIX.fullmatch(lines)
    if not path or found is None:
        return ""
    start = found.group(1)
    end = found.group(2) or start
    return f"; to read lines, put the range after a space: `READ {path} {start}-{end}`"


def _fold(segment: str) -> str:
    """The form protected names are compared in: NFC, no ignorables, case folded."""
    return unicodedata.normalize("NFC", segment).translate(_IGNORABLE).casefold()


def _shown(text: str) -> str:
    """A path for a message: quoted, escaped and cut to a readable length."""
    if len(text) > 120:
        text = text[:117] + "..."
    return repr(text)


def _class_regex(content: str) -> str | None:
    """The regex for the glob class `[content]`, or None when it is invalid."""
    negate = content[:1] in ("!", "^")
    if negate:
        content = content[1:]
    content = re.sub(r"([\\\[&~|])", r"\\\1", content)
    regex = "(?!/)[" + ("^" if negate else "") + content + "]"
    try:
        re.compile(regex)
    except re.error:
        return None
    return regex


def _glob_to_regex(glob: str) -> str:
    """Translate a glob: `*` and `?` stay within a segment, `**` crosses `/`."""
    out: list[str] = []
    i = 0
    n = len(glob)
    while i < n:
        c = glob[i]
        if c == "*":
            if glob.startswith("**", i):
                i += 2
                if glob.startswith("/", i):
                    i += 1
                    out.append("(?:.*/)?")
                else:
                    out.append(".*")
                continue
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        elif c == "[":
            j = i + 1
            if j < n and glob[j] in "!^":
                j += 1
            if j < n and glob[j] == "]":
                j += 1
            end = glob.find("]", j)
            klass = None if end == -1 else _class_regex(glob[i + 1 : end])
            if klass is None:
                # An unclosed or invalid class (`[`, `[z-a]`) is literal
                # text, so a user's pattern still matches the name as written.
                out.append(re.escape(c))
            else:
                out.append(klass)
                i = end
        else:
            out.append(re.escape(c))
        i += 1
    return "".join(out)


@functools.lru_cache(maxsize=1024)
def _secret_regex(pattern: str) -> re.Pattern[str] | None:
    text = unicodedata.normalize("NFC", pattern.strip().replace("\\", "/"))
    anchored = text.startswith("/")
    directory = text.endswith("/")
    text = text.strip("/")
    if not text:
        return None
    prefix = "" if anchored else "(?:.*/)?"
    suffix = "/.*" if directory else ""
    # Every part of the translation is escaped or a class checked by
    # _class_regex, so this compiles; an error would raise, not fail open.
    return re.compile(prefix + _glob_to_regex(text) + suffix, re.IGNORECASE | re.DOTALL)


def match_secret_pattern(rel: str, patterns: Sequence[str]) -> str | None:
    """The first never-send pattern that matches `rel`, or None.

    Matching is case-insensitive throughout. A
    pattern without `/` is matched against the final segment (`.env`,
    `*.pem`). A pattern with `/` is matched against the whole path or a
    suffix that starts at a segment boundary, so `.kube/config` matches
    `home/.kube/config` but not `x.kube/config`. `*` and `?` do not cross
    `/`; `**` does, and `[...]` is a character class. A leading `/` anchors
    the pattern to the root; a trailing `/` matches everything below a
    directory of that name. `rel` may use `\\` as the separator.
    """
    path = unicodedata.normalize("NFC", rel.replace("\\", "/")).strip("/")
    while path.startswith("./"):
        path = path[2:]
    screen = _secret_screen(patterns if isinstance(patterns, tuple) else tuple(patterns))
    if screen is not None and not screen(path):
        return None
    for pattern in patterns:
        regex = _secret_regex(pattern)
        if regex is not None and regex.fullmatch(path):
            return pattern
    return None


@functools.lru_cache(maxsize=64)
def _secret_screen(patterns: tuple[str, ...]) -> Callable[[str], object] | None:
    """One full match for all of `patterns`, or None to test them one by one.

    Most paths match no never-send pattern; joining the patterns as
    alternatives answers that in one call. A path the
    joined expression matches is tested pattern by pattern, so the first
    matching pattern is still the one returned. Any failure to build the
    joined expression leaves the loop to decide, as before.
    """
    try:
        regexes = [rx.pattern for rx in map(_secret_regex, patterns) if rx is not None]
        if not regexes:
            return None
        return re.compile(
            "|".join(f"(?:{rx})" for rx in regexes), re.IGNORECASE | re.DOTALL
        ).fullmatch
    except (re.error, RecursionError, OverflowError, ValueError):
        return None


def _strip_long_prefix(text: str) -> str:
    if text.startswith("\\\\?\\UNC\\"):
        return "\\\\" + text[8:]
    if text.startswith("\\\\?\\"):
        return text[4:]
    return text


class _Unresolvable(Exception):
    """The operating system could not resolve a path; the text says why."""


def _real(p: Path, *, strict: bool = False) -> Path:
    """Absolute `p` with every symlink and junction followed.

    Missing components are allowed (a file about to be created). Any other
    failure raises `_Unresolvable` with a reason for the refusal message.
    `os.path.ALLOW_MISSING` (in the security releases from June 2025 on:
    3.11.13, 3.12.11, 3.13.4, 3.14) reports loops as OSError. Without it,
    `Path.resolve(strict=False)` raises RuntimeError for a loop on 3.11 and
    3.12; on 3.13 a loop then resolves to a path that cannot be opened,
    which still cannot leave the root.

    On Windows a path longer than 240 characters is resolved in its long
    path (prefixed) form, the form the I/O uses. Without the prefix, and
    with long paths disabled (the Windows default), the OS cannot open the
    path, and `ntpath.realpath` joins the part it cannot open without
    following the junctions or symlinks in it, while the prefixed I/O
    would follow them. The prefix is removed from the result so that it
    compares with the root.
    """
    text = os.path.abspath(p)
    if sys.platform == "win32":
        # An already-prefixed input makes ntpath.realpath retain the prefix
        # instead of opening a second handle just to verify its removal.
        # We remove it ourselves below, after canonicalization, as before.
        if not text.startswith("\\\\?\\"):
            text = "\\\\?\\UNC\\" + text[2:] if text.startswith("\\\\") else "\\\\?\\" + text
    else:
        text = str(long_path(Path(text)))
    try:
        if strict:
            resolved = os.path.realpath(text, strict=True)
        elif _ALLOW_MISSING is not None:
            resolved = os.path.realpath(text, strict=_ALLOW_MISSING)
        else:
            resolved = str(Path(text).resolve(strict=False))
    except RuntimeError:
        raise _Unresolvable("a symlink loop") from None
    except ValueError:
        raise _Unresolvable("an invalid name") from None
    except OSError as exc:
        raise _Unresolvable(_os_reason(exc)) from None
    if sys.platform == "win32":
        resolved = _strip_long_prefix(resolved)
    return Path(resolved)


def _os_reason(exc: OSError) -> str:
    # 1921 is ERROR_CANT_RESOLVE_FILENAME, the Windows error for a link loop.
    if exc.errno == errno.ELOOP or getattr(exc, "winerror", None) == 1921:
        return "a symlink loop"
    if exc.errno == errno.ENOTDIR:
        return "a segment is a file, not a directory"
    if exc.errno == errno.ENAMETOOLONG:
        return "a name is too long"
    if exc.strerror:
        return exc.strerror
    return type(exc).__name__


# Folds only A to Z. NTFS treats these as equal; non-ASCII letters it may
# not, so they are compared exactly.
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def _within(child: Path, parent: Path) -> bool:
    """True when `child` is `parent` or a path below it.

    Both sides come from realpath, which on Windows returns the case stored
    on disk for every existing component, so the comparison is exact apart
    from ASCII letters on Windows. `os.path.normcase` and `str.lower` are
    not used: they map letters such as U+212A KELVIN SIGN to `k`, while NTFS
    keeps `wor` + U+212A and `work` apart, so a link to a sibling directory
    could pass as inside the root.
    """
    c = str(child)
    p = str(parent)
    if sys.platform == "win32":
        c = c.translate(_ASCII_LOWER)
        p = p.translate(_ASCII_LOWER)
    if c == p:
        return True
    return c.startswith(p if p.endswith(os.sep) else p + os.sep)


def _exists_is_file(path: Path) -> tuple[bool, bool]:
    """`os.path.lexists(path)` and `os.path.isfile(path)`, with one lstat when it can.

    The second call is made only for a link or another reparse point,
    whose target decides whether it is a file.
    """
    try:
        st = os.lstat(path)
    except (OSError, ValueError):
        return False, False
    attributes: int = getattr(st, "st_file_attributes", 0)
    if stat.S_ISLNK(st.st_mode) or attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return True, os.path.isfile(path)
    return True, stat.S_ISREG(st.st_mode)


class PathPolicy:
    """The path sandbox for one repository root."""

    def __init__(
        self, root: Path, protected: Sequence[str], secret_patterns: Sequence[str]
    ) -> None:
        self.root = Path(root)
        self.protected = tuple(protected)
        self.secret_patterns = tuple(secret_patterns)
        try:
            self._root = _real(Path(os.path.abspath(self.root)))
        except _Unresolvable:
            self._root = Path(os.path.abspath(self.root))
        keys: list[tuple[str, tuple[str, ...]]] = []
        for entry in self.protected:
            segments = tuple(
                _fold(s) for s in entry.replace("\\", "/").split("/") if s not in ("", ".")
            )
            if segments:
                keys.append((entry, segments))
        self._protected_keys = tuple(keys)

    def resolve(self, raw: str, *, for_write: bool = False) -> ResolvedPath:
        """Apply the rules in order; raise PolicyRefusal on the first failure."""
        rel, segments, shown = self._lexical(raw)
        # 9. inside_root
        target = self._inside_root(segments, shown, for_write)
        real_segments = target.parts[len(self._root.parts) :]
        # 10. protected and 11. secret_file
        self._names(shown, rel, segments, "/".join(real_segments), real_segments)
        # 12. length
        if len(str(target)) > MAX_PATH_CHARS:
            raise PolicyRefusal(self._too_long(shown), rule="length")
        absolute = long_path(target)
        warning = None
        if absolute != target:
            warning = (
                f"path {shown} is longer than 240 characters; using the \\\\?\\ prefix for I/O"
            )
        return ResolvedPath(rel=rel, abs=absolute, warning=warning)

    def check_listed(self, raw: str) -> str:
        """The normalised path of a listed file, or PolicyRefusal as `resolve` raises it.

        For a path found by listing directories from the root without
        following links: no directory on the way is a symbolic link or a
        junction, and the entry is a regular file with no reparse point, as
        `IgnoreRules.walk` reports with its `stats`. Such a path resolves to
        itself below the real root, so `inside_root` holds and the resolved
        segments equal the given ones; every other rule of `resolve` is
        applied as there, in the same order, and the same refusal is
        raised. The file system is not asked: the caller vouches for the
        listing, and anything it reads must still go through `resolve`.
        """
        rel, segments, shown = self._lexical(raw)
        # Rule 12 needs no second check: the resolved path is the real root
        # joined with `rel`, no longer than the early check in _lexical counts.
        self._names(shown, rel, segments, rel, segments)
        return rel

    def _lexical(self, raw: str) -> tuple[str, list[str], str]:
        """Rules 1 to 8 and the early length check: (rel, segments, shown)."""
        # 1. strip_decoration
        text = strip_decoration(raw)
        if not text:
            raise PolicyRefusal("the path is empty", rule="strip_decoration")
        shown = _shown(text)
        # 2. no_nul
        if "\x00" in text:
            raise PolicyRefusal(f"path {shown} contains a NUL character", rule="no_nul")
        # 3. forward_slashes (a conversion, never a refusal)
        text = text.replace("\\", "/")
        # 4. relative_only: "/", "//" and "\\" (UNC, converted above), "X:", "~"
        if text.startswith(("/", "~")) or _DRIVE.match(text):
            raise PolicyRefusal(
                f"path {shown} is not relative to the repository root", rule="relative_only"
            )
        # 5. no_parent, before any normalisation
        segments = text.split("/")
        if ".." in segments:
            raise PolicyRefusal(f"path {shown} contains a '..' segment{OTHER_FOLDER}", rule="no_parent")
        # 6. normalise: drop "." and empty segments, then check ".." again
        segments = [s for s in segments if s not in ("", ".")]
        if ".." in segments:
            raise PolicyRefusal(f"path {shown} contains a '..' segment{OTHER_FOLDER}", rule="normalise")
        rel = "/".join(segments) or "."
        # 7. reserved_names
        for segment in segments:
            if is_reserved_segment(segment):
                raise PolicyRefusal(
                    f"path {shown} has the segment {segment!r}, which is a reserved"
                    " device name or ends with a space or a dot",
                    rule="reserved_names",
                )
        # 8. no_streams
        if any(":" in segment for segment in segments):
            raise PolicyRefusal(
                f"path {shown} contains ':' (an alternate data stream on Windows)"
                + _range_hint(text),
                rule="no_streams",
            )
        # 12, early: a path this long cannot be resolved on every platform,
        # so it is refused with its own rule before the file system is asked.
        if len(str(self._root)) + 1 + len(rel) > MAX_PATH_CHARS:
            raise PolicyRefusal(self._too_long(shown), rule="length")
        return rel, segments, shown

    def _names(
        self,
        shown: str,
        rel: str,
        segments: Sequence[str],
        real_rel: str,
        real_segments: Sequence[str],
    ) -> None:
        """Rules 10 (protected) and 11 (secret_file) on the given and the resolved path."""
        # 10. protected
        for parts in (segments, real_segments):
            entry = self._protected_entry(parts)
            if entry is not None:
                raise PolicyRefusal(
                    f"path {shown} is protected ({entry}); ulak does not read or write it",
                    rule="protected",
                )
            if real_segments is segments:
                break
        # 11. secret_file
        for candidate in (rel, real_rel):
            pattern = match_secret_pattern(candidate, self.secret_patterns)
            if pattern is not None:
                raise PolicyRefusal(
                    f"path {shown} matches the never-send pattern {pattern!r}",
                    rule="secret_file",
                )
            if real_rel is rel:
                break

    def is_secret(self, rel: str) -> bool:
        """True when `rel` matches the never-send list the policy was built with."""
        return match_secret_pattern(rel, self.secret_patterns) is not None

    @staticmethod
    def _too_long(shown: str) -> str:
        return f"path {shown} is longer than {MAX_PATH_CHARS} characters as an absolute path"

    def _inside_root(self, segments: Sequence[str], shown: str, for_write: bool) -> Path:
        outside = f"path {shown} resolves outside the repository root{OTHER_FOLDER}"
        candidate = self._root.joinpath(*segments)
        target = None
        if sys.platform == "win32":
            # Strict OS canonicalization follows every junction/symlink and
            # proves all parents are directories. No ancestor metadata cache:
            # a retargeted junction must be checked again on every read.
            try:
                target = _real(candidate, strict=True)
            except _Unresolvable:
                pass  # Missing/error paths retain the original checks and diagnostics.
        if target is None:
            # A regular file used as a directory is reported as such on every
            # platform (Windows and older interpreters resolve it without error).
            current = self._root
            for segment in segments[:-1]:
                current = current / segment
                io = long_path(current)
                exists, is_file = _exists_is_file(io)
                if not exists:
                    break
                if is_file:
                    raise PolicyRefusal(
                        f"path {shown} cannot be resolved: {segment!r} is a file, not a directory",
                        rule="inside_root",
                    )
            target = self._resolved(candidate, shown)
        if not _within(target, self._root):
            raise PolicyRefusal(outside, rule="inside_root")
        if for_write:
            # Every existing ancestor (and the entry itself) must stay inside
            # once its links are followed, even when the full path comes
            # back in through a link outside the root.
            current = self._root
            for segment in segments:
                current = current / segment
                if not os.path.lexists(long_path(current)):
                    break
                if not _within(self._resolved(current, shown), self._root):
                    raise PolicyRefusal(outside, rule="inside_root")
        return target

    @staticmethod
    def _resolved(p: Path, shown: str) -> Path:
        try:
            return _real(p)
        except _Unresolvable as exc:
            raise PolicyRefusal(
                f"path {shown} cannot be resolved ({exc})", rule="inside_root"
            ) from None

    def _protected_entry(self, parts: Sequence[str]) -> str | None:
        folded = tuple(_fold(p) for p in parts)
        for entry, key in self._protected_keys:
            width = len(key)
            for start in range(len(folded) - width + 1):
                if folded[start : start + width] == key:
                    return entry
        return None


# Command policy

CommandDecision: TypeAlias = Literal["allow", "confirm", "deny"]

# The start of `CommandPolicy.explain` for a command that asks every time:
# the always-confirm list or the git rule, which come before the commands
# allowed for the session.
ALWAYS_ASKS = "always asks"
# After a refusal of a path outside the root, a git worktree next to it for example.
OTHER_FOLDER = "; to work in another folder, ask me to open it in Ulak"

# Entries of the always-confirm list that approval "most" does not ask about:
# installing packages and running the project's own scripts,
# which is everyday work. A command with the word `publish` still asks.
EVERYDAY = frozenset(
    {
        "npx",
        "yarn",
        "pnpm",
        "pip install",
        "pip download",
        "python -c",
        "py -c",
        "npm install",
        "npm i",
        "npm in",
        "npm ins",
        "npm isntall",
        "npm add",
        "npm ci",
        "npm clean-install",
        "npm it",
        "npm install-test",
        "npm cit",
        "npm install-ci-test",
        "npm update",
        "npm u",
        "npm rebuild",
        "npm exec",
        "npm x",
        "npm run",
        "npm run-script",
        "npm rum",
        "npm init",
        "npm create",
        "npm innit",
    }
)

# The always-confirm list: (entry, reason). An entry of one
# word is matched against the command name of every token; an entry of
# several words is a phrase (see `_CommandIndex.phrase_in`). `[commands] always_confirm`
# adds entries; nothing removes one.
BUILTIN_ALWAYS_CONFIRM: tuple[tuple[str, str], ...] = (
    ("rm", "deletes files"),
    ("rmdir", "deletes directories"),
    ("rd", "deletes directories (cmd.exe)"),
    ("del", "deletes files (cmd.exe)"),
    ("erase", "deletes files (cmd.exe)"),
    ("Remove-Item", "deletes files (PowerShell)"),
    ("ri", "deletes files (PowerShell alias of Remove-Item)"),
    ("format", "formats a disk"),
    ("mkfs", "creates a file system on a device"),
    ("dd", "writes raw data to files and devices"),
    ("shutdown", "shuts the machine down"),
    ("reboot", "restarts the machine"),
    ("sudo", "runs a command with elevated rights"),
    ("runas", "runs a command as another user (Windows)"),
    ("curl", "transfers data over the network"),
    ("wget", "downloads over the network"),
    ("Invoke-WebRequest", "transfers data over the network (PowerShell)"),
    ("iwr", "transfers data over the network (PowerShell alias of Invoke-WebRequest)"),
    ("Invoke-RestMethod", "transfers data over the network (PowerShell)"),
    ("irm", "transfers data over the network (PowerShell alias of Invoke-RestMethod)"),
    ("Invoke-Expression", "runs a string as PowerShell code"),
    ("iex", "runs a string as PowerShell code (alias of Invoke-Expression)"),
    ("certutil", "can download and decode files (Windows)"),
    ("bitsadmin", "downloads files (Windows)"),
    ("Start-BitsTransfer", "downloads files (PowerShell)"),
    ("ssh", "opens a remote shell"),
    ("scp", "copies files to or from another machine"),
    ("rsync", "copies files to or from another machine and can delete files"),
    ("nc", "opens raw network connections"),
    ("npx", "downloads and runs a package"),
    ("yarn", "installs packages and runs package scripts"),
    ("pnpm", "installs packages and runs package scripts"),
    ("python -c", "runs code given on the command line"),
    ("sh -c", "runs a shell command string"),
    ("bash -c", "runs a shell command string"),
    ("pwsh -Command", "runs a PowerShell command string"),
    ("powershell -Command", "runs a PowerShell command string"),
    ("pip install", "installs packages, which runs their build code"),
    ("pip download", "downloads packages, which can run their build code"),
    ("npm install", "installs packages, which runs their install scripts"),
    ("npm i", "installs packages (alias of npm install)"),
    ("npm ci", "installs packages, which runs their install scripts"),
    ("npm exec", "downloads and runs a package"),
    ("npm run", "runs a package.json script"),
    ("npm publish", "publishes a package"),
    ("git push", "sends commits to a remote"),
    ("git reset", "can discard commits and uncommitted changes"),
    ("git clean", "deletes untracked files"),
    ("git checkout --", "discards uncommitted changes"),
    ("git checkout .", "discards uncommitted changes"),
    ("git restore", "discards uncommitted changes"),
    ("git switch --discard-changes", "discards uncommitted changes"),
    ("git branch -D", "deletes a branch even when it is not merged"),
    ("git stash drop", "deletes a stash entry"),
    ("git worktree remove", "deletes a worktree"),
    # Decision 0026: forms with the effect of an entry above, and git
    # commands that print or write file contents, including history the
    # never-send list does not cover. npm words are also matched the way
    # npm reads them (aliases, unique abbreviations, camelCase).
    ("npm x", "downloads and runs a package (alias of npm exec)"),
    ("npm run-script", "runs a package.json script (alias of npm run)"),
    ("npm rum", "runs a package.json script (alias of npm run)"),
    ("npm add", "installs packages (alias of npm install)"),
    ("npm in", "installs packages (alias of npm install)"),
    ("npm ins", "installs packages (alias of npm install)"),
    ("npm isntall", "installs packages (alias of npm install)"),
    ("npm it", "installs packages and runs the test script (alias of npm install-test)"),
    ("npm install-test", "installs packages and runs the test script"),
    ("npm cit", "installs packages and runs the test script (alias of npm install-ci-test)"),
    ("npm install-ci-test", "installs packages and runs the test script"),
    ("npm clean-install", "installs packages (alias of npm ci)"),
    ("npm update", "installs newer packages, which runs their install scripts"),
    ("npm rebuild", "runs the install scripts of installed packages"),
    ("npm explore", "runs a shell command in a package directory"),
    ("py -c", "runs code given on the command line (Windows launcher)"),
    ("cmd /c", "runs a cmd.exe command string"),
    ("cmd /k", "runs a cmd.exe command string"),
    ("cmd /r", "runs a cmd.exe command string"),
    ("pwsh -EncodedCommand", "runs an encoded PowerShell command string"),
    ("pwsh -ec", "runs an encoded PowerShell command string"),
    ("pwsh -CommandWithArgs", "runs a PowerShell command string"),
    ("pwsh -cwa", "runs a PowerShell command string"),
    ("powershell -EncodedCommand", "runs an encoded PowerShell command string"),
    ("powershell -ec", "runs an encoded PowerShell command string"),
    ("powershell", "Windows PowerShell runs its first operand as a command string"),
    ("git branch -f", "moves a branch, or with -d deletes one that is not merged"),
    ("git branch --force", "moves a branch, or with --delete deletes one that is not merged"),
    ("git branch -M", "renames a branch over an existing one"),
    ("git switch -f", "discards uncommitted changes"),
    ("git switch --force", "discards uncommitted changes"),
    ("git checkout", "can discard uncommitted changes (a revision and a path, or -f)"),
    ("git stash clear", "deletes every stash entry"),
    ("git show", "prints commit patches and file contents (a revision can name a file)"),
    ("git cat-file", "prints the contents of any object in the repository"),
    ("git grep", "prints matching lines of files, secret files included"),
    ("git blame", "prints the lines of a file"),
    ("git annotate", "prints the lines of a file"),
    ("git format-patch", "writes the patches of commits to files"),
    ("git archive", "writes repository files into an archive"),
    ("git bundle", "writes repository history into a file"),
    ("git fast-export", "prints the history with every file's contents"),
    ("git unpack-file", "writes the contents of an object to a file"),
    ("git range-diff", "prints the patches of two commit ranges"),
    ("git difftool", "runs a configured external program on file contents"),
    # More forms with the effect of an
    # entry above, and git commands that run a program the model can write.
    # `npm start`, `restart` and `stop` run one fixed script each, like
    # `npm test`, and are not listed.
    ("npm init", "with an initializer, downloads and runs create-<name> (as npx does)"),
    ("npm create", "downloads and runs create-<name> (alias of npm init)"),
    ("npm innit", "downloads and runs create-<name> (alias of npm init)"),
    ("git switch -C", "creates a branch or resets an existing one"),
    ("git switch --force-create", "creates a branch or resets an existing one"),
    ("git update-ref", "moves or deletes any branch or ref"),
    ("git checkout-index", "writes index contents over working tree files"),
    ("git merge-tree", "prints the file contents of merged commits"),
    ("git rebase -x", "runs a shell command after each rebased commit"),
    ("git rebase --exec", "runs a shell command after each rebased commit"),
    ("git bisect run", "runs a command on each tested commit"),
    ("git filter-branch", "rewrites history and runs shell filters"),
    ("git submodule foreach", "runs a shell command in each submodule"),
    ("git config", "can set programs that later git commands run (core.fsmonitor, alias.*)"),
    ("git mergetool", "runs a configured external program on file contents"),
    ("git send-email", "sends commits as patches by mail"),
    # Measured against npm 10.0.0 to 11.21.1 on 2026-10-26:
    # the alias `u` of update (npm 11.13.0), `stage` (11.15.0: its publish
    # and approve subcommands publish a package) and the commands that write
    # package.json allowScripts, which decides whose install scripts later
    # installs run (approve-scripts and deny-scripts 11.16.0, install-scripts
    # 11.18.0; deny-scripts is the deny subcommand of install-scripts).
    ("npm u", "installs newer packages (alias of npm update)"),
    ("npm stage", "stages a package for publishing; stage approve publishes it"),
    ("npm approve-scripts", "lets later installs run a dependency's install scripts"),
    ("npm deny-scripts", "changes which install scripts later installs run"),
    ("npm install-scripts", "changes which install scripts later installs run"),
    # Measured against npm 12.0.0 to 12.2.1 on 2026-10-26:
    # `patch` (npm 12), and the commands that change state on the registry
    # or in the registry account. Each entry is the whole command, so its
    # read-only subcommands (`dist-tag ls`, `token list`, `profile get`)
    # ask as well, as for `npm stage`.
    ("npm patch", "commit and rm install the dependency tree, which runs install scripts"),
    ("npm unpublish", "deletes a published package or version from the registry"),
    ("npm deprecate", "sets a deprecation message on published versions"),
    ("npm undeprecate", "removes the deprecation message of published versions"),
    ("npm dist-tag", "adds or removes the registry tags (latest, next) of a package"),
    ("npm owner", "adds or removes the owners of a package on the registry"),
    ("npm access", "changes who may install or publish a package on the registry"),
    ("npm team", "creates or deletes organisation teams and changes their members"),
    ("npm org", "adds or removes organisation members and sets their roles"),
    ("npm token", "creates or revokes registry access tokens"),
    ("npm profile", "changes the registry account (email, password, two-factor login)"),
    ("npm hook", "adds, changes or removes registry webhooks (npm 10)"),
    ("npm trust", "sets or revokes which CI workflows may publish a package"),
    ("npm star", "marks a package as a favourite in the registry account (npm 10, 11)"),
    ("npm unstar", "removes a favourite from the registry account (npm 10, 11)"),
    ("npm adduser", "creates a registry account and stores its token (npm 10, 11)"),
    ("npm login", "creates a registry token and stores it in the npm user config"),
    ("npm logout", "revokes the registry token and removes it from the npm user config"),
    # The npm commands that install or remove packages outside `npm
    # install` (Arborist reify, npm 12.2.1 sources) or write the npm config,
    # which can set programs later npm commands run (`script-shell`) or turn
    # `ignore-scripts` off. `npm audit` and `audit signatures`, `npm config
    # get` and `list`, `npm get` and `npm find-dupes` (dedupe with dry-run
    # forced on) only read and stay allowed; `npm config rm` and `del` ask
    # through the `rm` and `del` entries above. `npm uninstall` covers its
    # aliases rm, r, un, remove and unlink and their prefixes.
    ("npm audit fix", "installs fixed versions of packages, which runs their install scripts"),
    ("npm link", "installs a package or the project into the global npm prefix"),
    ("npm edit", "opens an editor on a package, then rebuilds it (runs its install scripts)"),
    ("npm dedupe", "moves and reinstalls packages in node_modules"),
    ("npm prune", "removes packages from node_modules and reinstalls the tree"),
    ("npm uninstall", "removes packages and reinstalls the tree (also npm rm, r, un, remove)"),
    ("npm config set", "writes the npm config, which can change what npm runs (script-shell)"),
    ("npm config delete", "removes a setting from the npm config"),
    ("npm config edit", "opens the npm config in an editor"),
    ("npm config fix", "repairs credential settings and saves the npm config"),
    ("npm set", "writes the npm config, as npm config set does"),
)

# Arguments that make any git command "confirm" even when it is allowlisted:
# they print or write file contents, including history the
# never-send list does not cover, or run configured external programs.
GIT_CONFIRM_ARGS: tuple[str, ...] = (
    "--output",
    "--ext-diff",
    "--textconv",
    "-p",
    "--patch",
    "--all",
)

# The same rule for arguments with the same effect that the list does not
# name: other spellings that print patches (git 2.50 prints a patch for each
# of them from `git log`), `--check` (prints every added line with a
# whitespace error), `--diff-merges` (prints the patch of merge commits),
# `--no-index` (diffs files outside the repository)
# and global options that change the repository or the configuration, which
# can run programs (`-c core.fsmonitor=...`). A token also matches when it is
# an abbreviation of one of these names (see `_git_arg_confirms`).
_GIT_CONFIRM_LONG = frozenset(
    [a for a in GIT_CONFIRM_ARGS if a.startswith("--")]
    + [
        "--unified",
        "--patch-with-stat",
        "--patch-with-raw",
        "--cc",
        "--dd",
        "--remerge-diff",
        "--binary",
        "--check",
        "--diff-merges",
        "--no-index",
        "--git-dir",
        "--work-tree",
        "--exec-path",
        "--config-env",
        # the program git runs for the other end of a local or ssh transport
        "--upload-pack",
        "--receive-pack",
        # The pickaxe options and --find-object list the commits
        # whose changes contain a string or an object, which tells the model
        # whether a guessed value occurs anywhere in the history.
        "--pickaxe-regex",
        "--pickaxe-all",
        "--find-object",
        # The same oracle through the counts that --stat, --shortstat and
        # --numstat print: a changed line that matches the
        # regex of -I is not counted, and --anchored aligns the diff at a
        # line equal to its text.
        "--ignore-matching-lines",
        "--anchored",
    ]
)
# `git diff` prints the changed lines of files (the never-send list does
# not cover them) unless one of these options limits it to names or counts
# (checked with git 2.50.1). It counts only as the word
# right after `diff`: there git always reads it as an option, while later
# it can be a pathspec (after `--`) or the value of the option before it
# (`-I --stat`, `--src-prefix --stat`), and git then prints the patch.
# Matched exactly: an abbreviation or a spelling with a backslash asks.
GIT_DIFF_SUMMARY_ARGS: tuple[str, ...] = (
    "--stat",
    "--shortstat",
    "--numstat",
    "--dirstat",
    "--compact-summary",
    "--summary",
    "--name-only",
    "--name-status",
    "--raw",
    "--quiet",
    "--no-patch",
    "-s",
)
# Options of the list above that take an attached value (`--stat=80`).
_GIT_SUMMARY_VALUE = ("--stat=", "--dirstat=")
# Negations that undo a summary option, so that git prints the patch again
# (`--stat --no-no-patch`, `--quiet --no-quiet`). A token that is one of
# these or a prefix of one (`--no-n`) asks.
_GIT_DIFF_NEGATIONS = ("--no-no-patch",) + tuple(
    "--no-" + a[2:] for a in GIT_DIFF_SUMMARY_ARGS if a.startswith("--") and a != "--no-patch"
)

# Single-letter options, also inside a cluster such as `-1p`: -p and its
# synonyms -u and -U<n>, -c (combined diff, or configuration before the
# subcommand), -C (another directory before the subcommand), -L (a line
# range of a file, printed as a patch), the pickaxe options -G and -S
# (commits whose changes match a guessed string) and -I (lines
# that match a guessed regex are left out of the counts of --stat
# review).
_GIT_CONFIRM_SHORT = frozenset(
    [a[1] for a in GIT_CONFIRM_ARGS if len(a) == 2] + ["u", "U", "c", "C", "L", "G", "S", "I"]
)

# Every character `str.splitlines` treats as a line boundary, but the line feed:
# a command may have several lines, each checked as a command of its own.
_LINE_BREAKS = frozenset("\r\v\f\x1c\x1d\x1e\x85\u2028\u2029")

# Only spaces and tabs are collapsed: other white space (a no-break space)
# is not a separator for the shell, so it must not make two strings equal.
_SPACE_RUN = re.compile(r"[ \t]+")

# Decision 0012: a glob entry never matches a command with one of these.
# `(` and `)` are added because PowerShell (`[commands] shell`) evaluates a
# parenthesised argument and `@(...)`; a trailing backslash continues a line.
# `$` is unsafe anywhere, not only before `(` and `{`: a POSIX shell expands
# `$1`, `$@`, `$*` and an unset `$NAME` to nothing, so `r$1m` runs `rm` and
# `$1-p` passes `-p`, and PowerShell expands `$name` as well.
_GLOB_UNSAFE = re.compile(r"[;&|<>()`$]|\\$")

# cmd.exe expands `%NAME%` (`%CD:~0,0%` is always empty) even inside double
# quotes, and `!NAME!` when delayed expansion is on, so a pair of either is
# unsafe as well. A single `%` (`--pretty=format:%h`) is left as it is.
_CMD_EXPANSION = re.compile(r"%[^%]*%|![^!]*!")

# Characters a POSIX shell expands when they are not quoted: pathname
# expansion (`-?` becomes `-p` once a file of that name exists, and the
# model can create one) and brace expansion (bash, which is /bin/sh on
# macOS, turns `-{p,p}` into `-p -p`). Assumption: on Windows neither
# cmd.exe nor the programs it starts expand these in arguments.
_SH_PATTERN = frozenset("*?[{}")

# The one wildcard of an allow entry: `?` and `[` are
# literal text. The same rule as the configuration check in
# ulak/core/config.py.
_ENTRY_WILDCARD = "*"

# Tokenising for the always-confirm and git rules. Operators split a command
# into simple commands; white space, redirections and brace-expansion
# punctuation split words; quotes and the cmd.exe escape `^` are dropped, so
# `"rm"` and `r^m` count as `rm`. Splitting more than a shell would only
# finds more matches, which can only turn "allow" into "confirm".
_SEGMENT_BREAK = re.compile(r"[;&|()`]")
_WORD_BREAK = re.compile(r"[\s<>{},]+")
_DROPPED = str.maketrans("", "", "\"'^")
_SEPARATORS = re.compile(r"[\\/]")
_EXECUTABLE_SUFFIXES = (".exe", ".cmd", ".bat", ".com")
_VERSION_SUFFIX = re.compile(r"(?<=[a-z])[0-9][0-9.]*$")
# A drive-relative program name (`C:curl.exe`), run by cmd.exe.
_DRIVE_PREFIX = re.compile(r"^[a-z]:")
# cmd.exe switch syntax without a space: `del/q`, `rd/s/q`, `del/a:h/f`.
_CMD_SWITCHES = re.compile(r"([^/\\]+)(?:/-?[A-Za-z?](?::[^/\\]*)?)+")
# The command glued to cmd.exe's own switch: `cmd /cdel x`.
_CMD_INLINE = re.compile(r"/[ckrCKR](.+)")
# The letters of a short option cluster, before an attached value (`-Ic1`).
_SHORT_LETTERS = re.compile(r"-([A-Za-z]+)")
# Python options that take a value; inside a cluster the rest of the token is
# that value (`-Xm` sets the X option "m", `-Im` names the module).
_PYTHON_VALUE_LETTERS = "cmWXQ"
# Program names that read python's options: python and the Windows launcher.
_PYTHON_PROGRAMS = ("python", "py")
# A cmd.exe switch as a phrase word (`cmd /c`).
_CMD_SWITCH_WORD = re.compile(r"/[A-Za-z]")
# A word no rule of `_command_names` or `_form_keys` changes: lower case
# ASCII, digits, `_` and `-`, not an option. Most words of a long command
# are such words, so they take a short path (C1).
_PLAIN_TOKEN = re.compile(r"[a-z0-9_][a-z0-9_-]*")

# npm's commands and aliases (npm 11.18.0 to 11.21.1, lib/utils/cmd-list.js,
# read on 2026-10-26). npm turns camelCase into kebab-case, takes a command
# or an alias as written, and otherwise any prefix that only one of them
# has. That algorithm (`deref` and the `abbrev` package) is the same in
# every npm release from 10.0.0 to 12.2.1; only the tables differ, and a
# prefix one release rejects as ambiguous can be a command in another
# (npm 12 drops `adduser`, so it reads `ad` as install). ulak keeps every
# distinct table of those releases (this one and `_NPM_TABLE_CHANGES`)
# and reads a word with each of them: a phrase word of the always-confirm
# list matches a token when any npm release reads the token as the
# command the word names, so where releases disagree, the command asks.
# tests/fixtures/npm holds the tables as npm has them and
# tests/test_policy_npm.py checks these copies against them.
_NPM_COMMANDS = frozenset(
    {
        "access",
        "adduser",
        "approve-scripts",
        "audit",
        "bugs",
        "cache",
        "ci",
        "completion",
        "config",
        "dedupe",
        "deny-scripts",
        "deprecate",
        "diff",
        "dist-tag",
        "docs",
        "doctor",
        "edit",
        "exec",
        "explain",
        "explore",
        "find-dupes",
        "fund",
        "get",
        "help",
        "help-search",
        "init",
        "install",
        "install-ci-test",
        "install-scripts",
        "install-test",
        "link",
        "ll",
        "login",
        "logout",
        "ls",
        "org",
        "outdated",
        "owner",
        "pack",
        "ping",
        "pkg",
        "prefix",
        "profile",
        "prune",
        "publish",
        "query",
        "rebuild",
        "repo",
        "restart",
        "root",
        "run",
        "sbom",
        "search",
        "set",
        "shrinkwrap",
        "stage",
        "star",
        "stars",
        "start",
        "stop",
        "team",
        "test",
        "token",
        "trust",
        "undeprecate",
        "uninstall",
        "unpublish",
        "unstar",
        "update",
        "version",
        "view",
        "whoami",
    }
)
_NPM_ALIASES = {
    "author": "owner",
    "home": "docs",
    "issues": "bugs",
    "info": "view",
    "show": "view",
    "find": "search",
    "add": "install",
    "unlink": "uninstall",
    "remove": "uninstall",
    "rm": "uninstall",
    "r": "uninstall",
    "un": "uninstall",
    "rb": "rebuild",
    "list": "ls",
    "ln": "link",
    "create": "init",
    "i": "install",
    "it": "install-test",
    "cit": "install-ci-test",
    "u": "update",
    "up": "update",
    "c": "config",
    "s": "search",
    "se": "search",
    "tst": "test",
    "t": "test",
    "ddp": "dedupe",
    "v": "view",
    "run-script": "run",
    "clean-install": "ci",
    "clean-install-test": "install-ci-test",
    "x": "exec",
    "why": "explain",
    "la": "ll",
    "verison": "version",
    "ic": "ci",
    "innit": "init",
    "in": "install",
    "ins": "install",
    "inst": "install",
    "insta": "install",
    "instal": "install",
    "isnt": "install",
    "isnta": "install",
    "isntal": "install",
    "isntall": "install",
    "install-clean": "ci",
    "isntall-clean": "ci",
    "hlep": "help",
    "dist-tags": "dist-tag",
    "upgrade": "update",
    "udpate": "update",
    "rum": "run",
    "sit": "install-ci-test",
    "urn": "run",
    "ogr": "org",
    "add-user": "adduser",
}


@dataclass(frozen=True, eq=False)
class _NpmTable:
    """The commands and aliases of the npm releases `first` to `last`."""

    first: str
    last: str
    commands: frozenset[str]
    aliases: dict[str, str]


# The other npm tables as changes to the one above, in release order:
# (first release, last release, commands added, commands dropped, aliases
# added or changed, aliases dropped). npm 10.x and 11.0 to 11.3 name the
# run command `run-script` with `run`, `rum` and `urn` as its aliases
# (11.4.0 swapped them); the always-confirm list names both.
_NpmChange: TypeAlias = tuple[
    str, str, frozenset[str], frozenset[str], dict[str, str], frozenset[str]
]
_NPM_RUN_SCRIPT_ALIASES = {"run": "run-script", "rum": "run-script", "urn": "run-script"}
_NPM_TABLE_CHANGES: tuple[_NpmChange, ...] = (
    (
        "10.0.0",
        "10.1.0",
        frozenset({"hook", "run-script"}),
        frozenset(
            {
                "approve-scripts",
                "deny-scripts",
                "install-scripts",
                "run",
                "sbom",
                "stage",
                "trust",
                "undeprecate",
            }
        ),
        _NPM_RUN_SCRIPT_ALIASES,
        frozenset({"run-script", "u"}),
    ),
    (
        "10.2.0",
        "10.9.9",
        frozenset({"hook", "run-script"}),
        frozenset(
            {
                "approve-scripts",
                "deny-scripts",
                "install-scripts",
                "run",
                "stage",
                "trust",
                "undeprecate",
            }
        ),
        _NPM_RUN_SCRIPT_ALIASES,
        frozenset({"run-script", "u"}),
    ),
    (
        "11.0.0",
        "11.0.0",
        frozenset({"run-script"}),
        frozenset(
            {
                "approve-scripts",
                "deny-scripts",
                "install-scripts",
                "run",
                "stage",
                "trust",
                "undeprecate",
            }
        ),
        _NPM_RUN_SCRIPT_ALIASES,
        frozenset({"run-script", "u"}),
    ),
    (
        "11.1.0",
        "11.3.0",
        frozenset({"run-script"}),
        frozenset({"approve-scripts", "deny-scripts", "install-scripts", "run", "stage", "trust"}),
        _NPM_RUN_SCRIPT_ALIASES,
        frozenset({"run-script", "u"}),
    ),
    (
        "11.4.0",
        "11.9.0",
        frozenset(),
        frozenset({"approve-scripts", "deny-scripts", "install-scripts", "stage", "trust"}),
        {},
        frozenset({"u"}),
    ),
    (
        "11.10.0",
        "11.12.1",
        frozenset(),
        frozenset({"approve-scripts", "deny-scripts", "install-scripts", "stage"}),
        {},
        frozenset({"u"}),
    ),
    (
        "11.13.0",
        "11.14.1",
        frozenset(),
        frozenset({"approve-scripts", "deny-scripts", "install-scripts", "stage"}),
        {},
        frozenset(),
    ),
    (
        "11.15.0",
        "11.15.0",
        frozenset(),
        frozenset({"approve-scripts", "deny-scripts", "install-scripts"}),
        {},
        frozenset(),
    ),
    ("11.16.0", "11.17.0", frozenset(), frozenset({"install-scripts"}), {}, frozenset()),
    ("11.18.0", "11.21.1", frozenset(), frozenset(), {}, frozenset()),
    # npm 12.0.0 to 12.2.1 (read on 2026-10-26).
    (
        "12.0.0",
        "12.2.1",
        frozenset({"patch"}),
        frozenset({"adduser", "shrinkwrap", "star", "stars", "unstar"}),
        {},
        frozenset({"add-user"}),
    ),
)
_UPPER = re.compile(r"[A-Z]")


def _has_line_break(command: str) -> bool:
    return any(c in _LINE_BREAKS for c in command)


def _normalise_command(command: str) -> str:
    if "\n" in command:
        # Blanks count in a here-document and in a quoted program.
        return command.strip()
    return _SPACE_RUN.sub(" ", command).strip(" \t")


def _shell_may_rewrite(text: str) -> bool:
    """True when a shell could run `text` with words other than the ones written.

    A glob allow entry never matches such a command: its
    match is made on the written text, but the shell would run the result
    of its expansions, which the always-confirm and git rules never saw.
    """
    if _GLOB_UNSAFE.search(text) or _CMD_EXPANSION.search(text):
        return True
    # POSIX quoting: nothing inside single quotes is special; a backslash
    # outside single quotes takes the next character literally.
    quote = ""
    escaped = False
    for ch in text:
        if escaped:
            escaped = False
        elif quote == "'":
            if ch == "'":
                quote = ""
        elif ch == "\\":
            escaped = True
        elif quote == '"':
            if ch == '"':
                quote = ""
        elif ch in "'\"":
            quote = ch
        elif ch in _SH_PATTERN:
            return True
    # An unterminated quote: the shell refuses it, the user can decide.
    return bool(quote)


def _lines_segments(text: str) -> list[list[str]]:
    """`_segments` of every line, and of the lines a backslash joins.

    Both, because the shell joins them in some places and not in others (a
    comment). The words of a here-document or of a quoted program count too:
    that asks once too often rather than once too little.
    """
    found = [segment for line in text.split("\n") for segment in _segments(line)]
    if "\\\n" in text:
        for line in text.replace("\\\n", "").split("\n"):
            found.extend(_segments(line))
    return found


def _without_git_folder(segment: list[str]) -> list[str]:
    """The words of a simple command without the `-C <folder>` that follows `git`."""
    for at, token in enumerate(segment):
        if token == "-C" and at and "git" in _command_names(segment[at - 1]):
            return _without_git_folder(segment[:at] + segment[at + 2 :])
    return segment


def _segments(text: str) -> list[list[str]]:
    """The simple commands of `text`, each a list of words without quotes."""
    result: list[list[str]] = []
    for part in _SEGMENT_BREAK.split(text):
        words = [w for w in (raw.translate(_DROPPED) for raw in _WORD_BREAK.split(part)) if w]
        if words:
            result.append(words)
    return result


def _forms(token: str) -> tuple[str, ...]:
    """`token` as cmd.exe passes it and, when it has backslashes, as sh does.

    A POSIX shell drops the backslash of an escape (`--pa\\tch` is
    `--patch`), cmd.exe keeps it (`src\\pkg`), so both forms are checked.
    """
    if "\\" in token:
        return (token, token.replace("\\", ""))
    return (token,)


def _program_name(text: str) -> str:
    """`text` as a program name: last path segment, case folded, no .exe/.cmd/.bat/.com.

    A leading `@` (cmd.exe echo suppression) and a drive prefix (`C:curl.exe`)
    are removed as well.
    """
    name = _SEPARATORS.split(text)[-1].casefold().lstrip("@")
    name = _DRIVE_PREFIX.sub("", name).lstrip("@")
    for suffix in _EXECUTABLE_SUFFIXES:
        if name.endswith(suffix) and len(name) > len(suffix):
            return name[: -len(suffix)]
    return name


def _command_names(token: str) -> set[str]:
    """Every program name `token` could stand for.

    `/bin/rm`, `C:\\tools\\rm.exe`, `RM.EXE`, `@rm` and `\\rm` give `rm`;
    `r\\m` gives `rm` as well (a POSIX shell drops the backslash);
    `--exec=rm` gives `rm`; `del/q` and `/cdel` give `del` (cmd.exe);
    `python3.11` gives `python3.11` and `python`; `mkfs.ext4` gives
    `mkfs.ext4` and `mkfs` (the text before the first dot), so a dotted
    variant of a listed program asks as well.
    """
    if _PLAIN_TOKEN.fullmatch(token):
        return {token, _VERSION_SUFFIX.sub("", token)}
    forms = set(_forms(token))
    forms |= {f.rsplit("=", 1)[-1] for f in forms}
    forms |= {module for module in map(_glued_module, list(forms)) if module}
    for form in list(forms):
        for pattern in (_CMD_SWITCHES, _CMD_INLINE):
            found = pattern.fullmatch(form)
            if found is not None:
                forms.add(found.group(1))
    names: set[str] = set()
    for form in forms:
        name = _program_name(form)
        if name:
            names.add(name)
            names.add(_VERSION_SUFFIX.sub("", name))
            stem = name.split(".", 1)[0]
            if stem:
                names.add(stem)
    return names


def _glued_module(token: str) -> str:
    """The module of python's `-m` glued to it (`-mpip`, `-Impip`), or "".

    In a cluster the first option letter that takes a value decides, as
    `_ends_python_options` reads it: `-Impip` names the module `pip`, `-Xm`
    does not. Read for every token, not only after python: another program
    can only gain a name, which can only turn "allow" into "confirm".
    """
    if not token.startswith("-") or token.startswith("--"):
        return ""
    letters = token[1:]
    for index, letter in enumerate(letters):
        if letter in _PYTHON_VALUE_LETTERS:
            return letters[index + 1 :] if letter == "m" else ""
    return ""


@functools.lru_cache(maxsize=1)
def _npm_tables() -> tuple[_NpmTable, ...]:
    """Every npm table ulak knows, in release order (`_NPM_TABLE_CHANGES`)."""
    tables: list[_NpmTable] = []
    for first, last, added, dropped, set_aliases, dropped_aliases in _NPM_TABLE_CHANGES:
        aliases = {k: v for k, v in _NPM_ALIASES.items() if k not in dropped_aliases}
        aliases.update(set_aliases)
        tables.append(_NpmTable(first, last, (_NPM_COMMANDS - dropped) | added, aliases))
    return tuple(tables)


@functools.cache
def _npm_abbreviations(table: _NpmTable) -> dict[str, str]:
    """Every name npm accepts for a command or alias of `table`, mapped to it.

    A name is a command or alias as written, or a prefix of exactly one of
    them (the `abbrev` package npm uses). In sorted order the names that
    start with a prefix are neighbours, so a prefix belongs to one name
    only when it is longer than what that name shares with either
    neighbour.
    """
    names = sorted(table.commands | set(table.aliases))
    result: dict[str, str] = {}
    for index, name in enumerate(names):
        shared = 0
        for other in names[max(index - 1, 0) : index + 2]:
            if other != name:
                # These are command names, not paths: compare their letters.
                prefix = 0
                for left, right in zip(name, other):
                    if left != right:
                        break
                    prefix += 1
                shared = max(shared, prefix)
        for end in range(shared + 1, len(name) + 1):
            result[name[:end]] = name
    for name in names:
        result[name] = name
    return result


def _npm_deref(text: str, table: _NpmTable) -> str | None:
    """The command npm reads `text` as with `table`, or None (npm's `deref`)."""
    if _UPPER.search(text):
        text = _UPPER.sub(lambda found: "-" + found.group(0).lower(), text)
    if text in table.commands:
        return text
    name = table.aliases.get(text) or _npm_abbreviations(table).get(text)
    while name is not None and name in table.aliases:
        name = table.aliases[name]
    return name


@functools.lru_cache(maxsize=4096)
def _npm_commands(text: str) -> frozenset[str]:
    """Every command an npm release from 10.0.0 to 12.2.1 reads `text` as."""
    found = {_npm_deref(text, table) for table in _npm_tables()}
    return frozenset(name for name in found if name is not None)


@functools.lru_cache(maxsize=1024)
def _npm_entry_commands(word: str) -> frozenset[str]:
    """The commands the phrase word `word` names.

    A word that is a command or an alias in some npm table names what
    those tables make of it, and nothing that the other tables read as its
    abbreviation: npm 12 lacks `star` and reads it as start, but the entry
    `npm star` is not meant to cover `npm start`. Any other word names
    every command it abbreviates in some table.
    """
    tables = [t for t in _npm_tables() if word in t.commands or word in t.aliases]
    if not tables:
        return _npm_commands(word)
    found = {_npm_deref(word, table) for table in tables}
    return frozenset(name for name in found if name is not None)


def _glued_cmd_switch(token: str, program: str, letter: str) -> bool:
    """True when `token` is `program` with the switch `/<letter>` glued to it (`cmd/c`)."""
    for form in _forms(token):
        head, sep, tail = form.partition("/")
        if (
            sep
            and head
            and _program_name(head) == program
            and any(part[:1].casefold() == letter.casefold() for part in tail.split("/"))
        ):
            return True
    return False


def _is_powershell_parameter(word: str) -> bool:
    return len(word) > 2 and word.startswith("-") and not word.startswith("--")


def _word_matches(word: str, token: str) -> bool:
    """Whether `token`, as cmd.exe or sh passes it, stands for `word`, a later word of a phrase."""
    return any(_form_matches(word, form) for form in _forms(token))


def _form_matches(word: str, token: str) -> bool:
    if word == "--":
        return token == "--"
    if _CMD_SWITCH_WORD.fullmatch(word):
        # A cmd.exe switch, case-insensitive, alone (`/C`), among others
        # written together (`/d/c`) or with the command glued to it (`/cdir`).
        return token.startswith("/") and any(
            part[:1].casefold() == word[1].casefold() for part in token[1:].split("/")
        )
    if word.startswith("--"):
        # A long option or an abbreviation of it (`git switch --discard`).
        name = token.split("=", 1)[0].casefold()
        return len(name) > 2 and name.startswith("--") and word.casefold().startswith(name)
    if word.startswith("-") and len(word) == 2:
        # A single-letter option, case-sensitive (`-D` is not `-d`), alone,
        # in a cluster (`python -Ic`, `bash -lc`, `git branch -fD`) or with
        # its value attached (`python -c'1+1'`).
        if token == word:
            return True
        letters = _SHORT_LETTERS.match(token)
        return letters is not None and word[1] in letters.group(1)
    if word.startswith("-"):
        # A PowerShell parameter: case-insensitive, any prefix (`-c`, `-com`),
        # written with `-` or `/`.
        folded = token.casefold()
        return (
            len(folded) >= 2
            and folded[0] in "-/"
            and not folded.startswith("--")
            and word[1:].casefold().startswith(folded[1:])
        )
    # A plain word: case-insensitive; `./` and `.\` count as `.`.
    folded = token.casefold()
    return (folded.rstrip("/\\") or folded) == word.casefold()


def _is_option(token: str, powershell: bool) -> bool:
    # `+o` and `+O` are sh and bash options; PowerShell also accepts `/Name`.
    return token[:1] in ("-", "+") or (powershell and token.startswith("/"))


def _ends_python_options(token: str) -> bool:
    """True when `token` ends python's own options: `-m`.

    Everything after `python -m <module>` belongs to the module, so
    `python -m pytest -c x` is not `python -c`. In a cluster the first
    python option that takes a value decides (`-Im` names a module, `-Xm`
    does not).
    """
    if not token.startswith("-") or token.startswith("--"):
        return False
    for letter in token[1:]:
        if letter in _PYTHON_VALUE_LETTERS:
            return letter == "m"
    return False


# Lookup keys for the phrase words (C1). `_form_matches(word, form)` is true
# exactly when one of `_word_keys(word)` is among `_form_keys(form)`, so a
# command is indexed once and every phrase word is found by lookup instead of
# a scan of every token. tests/test_policy_commands.py checks the two agree.
_Key: TypeAlias = tuple[str, str]


def _form_keys(form: str) -> list[_Key]:
    """The keys of one form of a token, one rule of `_form_matches` each."""
    if _PLAIN_TOKEN.fullmatch(form):
        return [("raw", form), ("plain", form)]
    folded = form.casefold()
    keys: list[_Key] = [("raw", form), ("plain", folded.rstrip("/\\") or folded)]
    if form.startswith("/"):
        # A cmd.exe switch: `/c`, `/d/c`, `/cdir`.
        keys.extend(("switch", part[:1].casefold()) for part in form[1:].split("/") if part)
    name = form.split("=", 1)[0].casefold()
    if len(name) > 2 and name.startswith("--"):
        # A long option, matched by any word it abbreviates.
        keys.append(("long", name))
    letters = _SHORT_LETTERS.match(form)
    if letters is not None:
        # A single-letter option alone, in a cluster or with its value.
        keys.extend(("short", letter) for letter in set(letters.group(1)))
    if len(folded) >= 2 and folded[0] in "-/" and not folded.startswith("--"):
        # A PowerShell parameter, matched by any word it abbreviates.
        keys.append(("param", folded[1:]))
    return keys


def _token_keys(token: str, npm: bool = False) -> set[_Key]:
    """The keys of `token` as cmd.exe or sh passes it, with npm's reading when `npm`.

    npm runs the same command for an alias, a unique abbreviation and a
    camelCase spelling of a command (npm's `deref`); a token gets a key
    for each command some npm release reads it as.
    """
    keys: set[_Key] = set()
    for form in _forms(token):
        keys.update(_form_keys(form))
        if npm:
            for text in (form, form.casefold()):
                keys.update(("npm", command) for command in _npm_commands(text))
    return keys


@functools.lru_cache(maxsize=1024)
def _word_keys(word: str, npm: bool = False) -> tuple[_Key, ...]:
    """The keys a token matching the phrase word `word` has (see `_form_matches`).

    With `npm`, a token that some npm release reads as a command `word`
    names (`_npm_entry_commands`) matches as well (a later word of an npm
    phrase).
    """
    keys: tuple[_Key, ...]
    if word == "--":
        keys = (("raw", "--"),)
    elif _CMD_SWITCH_WORD.fullmatch(word):
        keys = (("switch", word[1].casefold()),)
    elif word.startswith("--"):
        folded = word.casefold()
        keys = tuple(("long", folded[:end]) for end in range(3, len(folded) + 1))
    elif word.startswith("-") and len(word) == 2:
        keys = (("raw", word), ("short", word[1]))
    elif word.startswith("-"):
        folded = word[1:].casefold()
        keys = tuple(("param", folded[:end]) for end in range(1, len(folded) + 1))
    else:
        keys = (("plain", word.casefold()),)
    if npm and not word.startswith("-"):
        keys += tuple(("npm", command) for command in sorted(_npm_entry_commands(word)))
    return keys


class _CommandIndex:
    """The words of a command's simple commands, indexed once for the phrase rules.

    A position is the index of a token in all simple commands taken in
    order; `ends[p]` is the end (exclusive) of the simple command of
    position `p` and `begins[p]` its start, so no phrase crosses from one
    simple command into the next. Each phrase is decided by dictionary
    lookups and binary searches over these positions instead of a scan of
    every token, which keeps a long command fast (C1: CI took 5 to 7
    seconds for one 20000-word command, as 140 phrases scanned every token).
    """

    def __init__(self, segments: Sequence[Sequence[str]]) -> None:
        self.tokens: list[str] = []
        self.begins: list[int] = []
        self.ends: list[int] = []
        for segment in segments:
            begin = len(self.tokens)
            self.tokens.extend(segment)
            self.begins.extend([begin] * len(segment))
            self.ends.extend([len(self.tokens)] * len(segment))
        # The same token text appears many times in a long command.
        known: dict[str, set[str]] = {}
        self.names: list[set[str]] = []
        self.by_name: dict[str, list[int]] = {}
        for position, token in enumerate(self.tokens):
            names = known.get(token)
            if names is None:
                names = known[token] = _command_names(token)
            self.names.append(names)
            for name in names:
                self.by_name.setdefault(name, []).append(position)
        # Built when a phrase of several words first needs them.
        self._keys: dict[bool, dict[_Key, list[int]]] = {}
        self._heads: dict[str, list[int]] = {}

    def each(self, rule: Callable[[list[set[str]], list[str]], str | None]) -> str | None:
        """The first answer `rule` gives for a simple command: its tokens' names, its tokens."""
        begin = 0
        while begin < len(self.tokens):
            end = self.ends[begin]
            answer = rule(self.names[begin:end], self.tokens[begin:end])
            if answer is not None:
                return answer
            begin = end
        return None

    def _positions(self, npm: bool) -> dict[_Key, list[int]]:
        """Key to the sorted positions of the tokens that have it."""
        index = self._keys.get(npm)
        if index is None:
            index = self._keys[npm] = {}
            known: dict[str, set[_Key]] = {}
            for position, token in enumerate(self.tokens):
                keys = known.get(token)
                if keys is None:
                    keys = known[token] = _token_keys(token, npm)
                for key in keys:
                    index.setdefault(key, []).append(position)
        return index

    def next_match(self, word: str, position: int, npm: bool = False) -> int:
        """The first position from `position` on whose token matches `word`, or -1."""
        index = self._positions(npm)
        best = -1
        for key in _word_keys(word, npm):
            found = index.get(key)
            if found:
                at = bisect.bisect_left(found, position)
                if at < len(found) and (best < 0 or found[at] < best):
                    best = found[at]
        return best

    def phrase_in(self, words: tuple[str, ...]) -> bool:
        """True when the phrase `words` occurs in one simple command.

        The first word is matched like a single entry (any token whose
        program name it is). The later words must follow in order, not
        necessarily next to each other, so `git -C . push` and `npm
        --silent run x` match; a later word of an npm phrase also matches a
        word npm reads as the same command. An option right after the
        program in the phrase (`python -c`, `sh -c`) is the program's own
        option and is looked for as `_own_option_scan` describes; a cmd.exe
        switch (`cmd /c`) may also be glued to the program (`cmd/c`).
        """
        first, rest = words[0], words[1:]
        starts = self.by_name.get(first)
        if not starts:
            return False
        if not rest:
            return True
        if _CMD_SWITCH_WORD.fullmatch(rest[0]):
            heads = self._cmd_switch_heads(first, rest[0], starts)
            rest = rest[1:]
        elif rest[0].startswith("-"):
            heads = self._own_option_heads(first, rest[0], starts)
            rest = rest[1:]
        else:
            # The earliest start of each simple command leaves the most
            # words for the rest of the phrase.
            heads = self._first_starts(first, starts)
        return self._rest_follows(rest, heads, first == "npm")

    def _first_starts(self, first: str, starts: list[int]) -> list[int]:
        """The earliest of `starts` in each simple command, computed once per name."""
        heads = self._heads.get(first)
        if heads is None:
            heads = self._heads[first] = [
                p
                for i, p in enumerate(starts)
                if i == 0 or self.begins[p] != self.begins[starts[i - 1]]
            ]
        return heads

    def _rest_follows(self, rest: tuple[str, ...], heads: list[int], npm: bool) -> bool:
        """True when `rest` follows, in order, one of `heads` in its simple command.

        `heads` is sorted, at most one per simple command. When a word is
        next found in a later simple command, no simple command in between
        has it, so the search goes on from the head of that one.
        """
        at = 0
        while at < len(heads):
            head = heads[at]
            position = head + 1
            for word in rest:
                found = self.next_match(word, position, npm)
                if found < 0:
                    return False
                if found >= self.ends[head]:
                    at = bisect.bisect_left(heads, self.begins[found])
                    break
                position = found + 1
            else:
                return True
        return False

    def _cmd_switch_heads(self, first: str, switch: str, starts: list[int]) -> list[int]:
        """Per simple command, the earliest position of `first` with `switch`, glued or after it."""
        best: dict[int, int] = {}
        for i, start in enumerate(starts):
            begin = self.begins[start]
            if i == 0 or begin != self.begins[starts[i - 1]]:
                # The switch as a word after the earliest start of the simple command.
                found = self.next_match(switch, start + 1)
                if 0 <= found < self.ends[start]:
                    best[begin] = found
            if start < best.get(begin, start + 1) and _glued_cmd_switch(
                self.tokens[start], first, switch[1]
            ):
                best[begin] = start
        return sorted(best.values())

    def _own_option_heads(self, first: str, option: str, starts: list[int]) -> list[int]:
        """Per simple command, the earliest place `first`'s own option `option` is found."""
        scan = self._own_option_scan(option, first)
        best: dict[int, int] = {}
        for start in starts:
            found = scan[start + 1] if start + 1 < self.ends[start] else -1
            begin = self.begins[start]
            if found >= 0 and found < best.get(begin, found + 1):
                best[begin] = found
        return sorted(best.values())

    def _own_option_scan(self, word: str, program: str) -> list[int]:
        """For each position j, the position where `program`'s own option `word` is found, or -1.

        Read from j on, as the interpreter would: `word` is found; an
        option (`-X`, `+o`, `-ExecutionPolicy`) may be followed by one word
        that is taken as its value (`-X dev`, `-o pipefail`, `-ep Bypass`);
        any other word is the first operand (a script), which ends the
        interpreter's own options; python's `-m` ends them as well, unless
        it is the value of the option before it (`python -W -m -c x` runs
        the code). Taking an operand as a value can only find the option
        later, which gives "confirm" (`python -u tool.py -c x` asks).
        Computed right to left within each simple command, so it is linear.
        """
        count = len(self.tokens)
        powershell = _is_powershell_parameter(word)
        python = _VERSION_SUFFIX.sub("", program) in _PYTHON_PROGRAMS
        index = self._positions(False)
        matches: set[int] = set()
        for key in _word_keys(word):
            matches.update(index.get(key, ()))
        # expecting[j]: the scan reaches j expecting an option, so an operand ends it.
        # after_option[j]: the token before j was an option, so j may be its value.
        expecting = [-1] * (count + 1)
        after_option = [-1] * (count + 1)
        for j in range(count - 1, -1, -1):
            last = j + 1 == self.ends[j]
            next_expecting = -1 if last else expecting[j + 1]
            next_after_option = -1 if last else after_option[j + 1]
            token = self.tokens[j]
            if j in matches:
                expecting[j] = after_option[j] = j
            elif _is_option(token, powershell) and not (python and _ends_python_options(token)):
                expecting[j] = after_option[j] = next_after_option
            else:
                # An operand, or python's `-m`: read as an option it ends the
                # search, but as the value of the option before it (`-W -m`,
                # `-X -Im`) it is skipped like any other value.
                after_option[j] = next_expecting
        return expecting


def _git_arg_confirms(token: str) -> bool:
    return any(_git_form_confirms(form) for form in _forms(token))


def _git_form_confirms(token: str) -> bool:
    if token.startswith("--"):
        # The option or an abbreviation of it: git commands built on
        # parse-options (archive, format-patch) accept `--outp` for `--output`.
        name = token.split("=", 1)[0]
        return len(name) > 2 and any(option.startswith(name) for option in _GIT_CONFIRM_LONG)
    if ":" in token:
        # `<rev>:<path>` (also `:<path>` for the index): prints a file.
        return True
    if len(token) > 1 and token.startswith("-"):
        return any(c in _GIT_CONFIRM_SHORT for c in token[1:])
    return False


def _git_diff_shows_patch(token: str, following: str) -> bool:
    """True when `token` is a `diff` word not followed by the summary option `following`.

    `following` is "" when `token` ends its simple command.
    """
    if not _word_matches("diff", token):
        return False
    return not (following in GIT_DIFF_SUMMARY_ARGS or following.startswith(_GIT_SUMMARY_VALUE))


def _git_diff_negation(token: str) -> bool:
    """True when `token` (or a prefix of it git may accept) undoes a summary option."""
    for form in _forms(token):
        name = form.split("=", 1)[0]
        if len(name) > len("--no-") and any(n.startswith(name) for n in _GIT_DIFF_NEGATIONS):
            return True
    return False


class CommandPolicy:
    """Decides whether a model-requested command runs.

    `decide` answers "deny" for a command with a line break (or an empty
    one), "confirm" when an always-confirm entry, a git confirm argument or
    a `git diff` without a summary option right after `diff` matches, "allow" when an
    allowlist entry matches or the command is in `session_allow`, and
    "confirm" otherwise. Only `*` is a wildcard in an allowlist entry. The
    policy bounds which launcher runs, not what code runs.

    `session_allow` is kept by reference: `allow_for_session` adds to the
    caller's set, so the session can persist it.
    """

    def __init__(
        self, allow: Sequence[str], always_confirm: Sequence[str], session_allow: set[str]
    ) -> None:
        for entry in allow:
            # Decision 0012: `allow = ["*"]` must not turn confirmation off.
            if _ENTRY_WILDCARD in entry and not entry.split(_ENTRY_WILDCARD, 1)[0].strip():
                raise ConfigError(
                    f"invalid entry {entry!r} for key commands.allow: the text before the"
                    " first '*' must not be empty"
                )
        self.allow = tuple(allow)
        self.always_confirm = tuple(always_confirm)
        self.session_allow = session_allow
        self._exact = frozenset(_normalise_command(e) for e in self.allow)
        self._globs = tuple(
            (glob, tuple(glob.split(_ENTRY_WILDCARD)))
            for glob in (_normalise_command(e) for e in self.allow if _ENTRY_WILDCARD in e)
        )
        reasons = dict(BUILTIN_ALWAYS_CONFIRM)
        phrases: list[tuple[str, str, tuple[str, ...]]] = []
        for entry in [e for e, _ in BUILTIN_ALWAYS_CONFIRM] + list(self.always_confirm):
            words = entry.split()
            if words:
                first = _program_name(words[0])
                phrases.append((entry, reasons.get(entry, ""), (first, *words[1:])))
        self._phrases = tuple(phrases)

    def decide(self, command: str) -> CommandDecision:
        """Return "allow", "confirm" or "deny" for `command`, as the model sent it."""
        return self._evaluate(command)[0]

    def explain(self, command: str) -> str:
        """One line saying why `decide` gives its answer, for prompts and results."""
        return self._evaluate(command)[1]

    def always_asks(self, command: str) -> str | None:
        """Why `command` asks whatever the allowlist says, or None when it need not.

        The always-confirm list (built in plus `[commands] always_confirm`)
        or the git rule, matched exactly as `decide` matches them, on the
        text as written. `allow_entry_note` builds the mark of an allow
        entry on it. None also for a command `decide` denies.
        """
        index = self._index(command)
        if index is None:
            return None
        found = self._phrase_reason(index)
        if found is not None:
            return found
        git_reason = self._git_needs_confirm(index)
        if git_reason is not None:
            return git_reason.removeprefix(f"{ALWAYS_ASKS}: ")
        return index.each(hosted_change)

    def asks_in_most(self, command: str) -> bool:
        """Whether `command` asks under approval "most".

        Every entry of the always-confirm list the command hits counts, not
        only the first: `npm install && rm -rf x` asks because of `rm`.
        `git -C <folder>` counts as git there: `cd <folder> && git` does too,
        and a worktree next to the project needs it for every command.
        """
        index = self._index(command, any_folder=True)
        if index is None:
            return True
        hits = [entry for entry, _, words in self._phrases if index.phrase_in(words)]
        if any(entry not in EVERYDAY for entry in hits):
            return True
        if hits and any(token.lower() == "publish" for token in index.tokens):
            return True
        return (
            self._git_needs_confirm(index) is not None
            or index.each(hosted_change) is not None
            or index.each(remote_change) is not None
        )

    def allow_entry_note(self, entry: str) -> str | None:
        """The mark for an allow entry that the list or the git rule overrides, or None.

        `still asks: <reason>` when every command the entry matches asks:
        an entry without `*` that `always_asks`, or one whose words before
        the first `*` already hit the list or a git argument (more words
        never undo either). `some commands it matches still ask: <reason>`
        when only the entry text itself asks: `git diff *` also allows
        `git diff --stat`. The trust question shows it.
        """
        reason = self.always_asks(entry)
        if reason is None:
            return None
        if _ENTRY_WILDCARD not in entry:
            return f"still asks: {reason}"
        head = entry.split(_ENTRY_WILDCARD, 1)[0]
        # Only a head that ends between words: its words are then words of
        # every command the entry matches (the summary rule of `git diff`
        # looks at the word after `diff`, so it is not used here).
        index = self._index(head) if head[-1:].isspace() else None
        if index is not None:
            fixed = self._phrase_reason(index) or self._git_arg_reason(index)
            if fixed is not None:
                return f"still asks: {fixed}"
        return f"some commands it matches still ask: {reason}"

    @staticmethod
    def _index(command: str, *, any_folder: bool = False) -> _CommandIndex | None:
        if _has_line_break(command):
            return None
        text = _normalise_command(command)
        if not text:
            return None
        segments = _lines_segments(text)
        if any_folder:
            segments = [_without_git_folder(segment) for segment in segments]
        return _CommandIndex(segments)

    def _phrase_reason(self, index: _CommandIndex) -> str | None:
        """The always-confirm entry `index` holds, as the marks name it."""
        for entry, reason, words in self._phrases:
            if index.phrase_in(words):
                if reason:
                    return f'on the always-confirm list, "{entry}": {reason}'
                return f'on the [commands] always_confirm list, "{entry}"'
        return None

    def allow_for_session(self, command: str) -> None:
        """Allow this exact command (after whitespace normalisation) for the session.

        The always-confirm list and the git confirm arguments still apply. A
        command with a carriage return is not stored; `decide` denies it anyway.
        """
        if _has_line_break(command):
            return
        text = _normalise_command(command)
        if text:
            self.session_allow.add(text)

    def _evaluate(self, command: str) -> tuple[CommandDecision, str]:
        if _has_line_break(command):
            return "deny", "the command contains a line break that is not a line feed"
        text = _normalise_command(command)
        if not text:
            return "deny", "the command is empty"
        index = _CommandIndex(_lines_segments(text))
        for entry, reason, words in self._phrases:
            if index.phrase_in(words):
                label = reason or "on the [commands] always_confirm list"
                return "confirm", f"{ALWAYS_ASKS}: {entry} ({label})"
        git_reason = self._git_needs_confirm(index)
        if git_reason is not None:
            return "confirm", git_reason
        hosted = index.each(hosted_change)
        if hosted is not None:
            return "confirm", f"{ALWAYS_ASKS}: {hosted}"
        if text in self._exact:
            return "allow", "on the allowlist"
        if "\n" not in text and not _shell_may_rewrite(text):
            for glob, pieces in self._globs:
                if _glob_matches(pieces, text):
                    return "allow", f"matches the allowlist entry {glob!r}"
        if text in {_normalise_command(s) for s in self.session_allow}:
            return "allow", "allowed for this session"
        return "confirm", index.each(remote_change) or "not on the allowlist"

    @staticmethod
    def _git_arg_reason(index: _CommandIndex) -> str | None:
        """The git argument rule: any token after the first git one that confirms."""
        found = index.by_name.get("git")
        if not found:
            return None
        if any(_git_arg_confirms(t) for t in index.tokens[found[0] + 1 :]):
            return (
                "a git argument that prints, writes or searches file contents (the"
                " history included) or changes the repository or configuration git uses"
            )
        return None

    @staticmethod
    def _git_needs_confirm(index: _CommandIndex) -> str | None:
        """Why the git rule asks for this command, or None when it does not.

        Read from the first token whose program name is git: every later
        token counts, in any simple command, but "the token after `diff`"
        never crosses into the next simple command.
        """
        found = index.by_name.get("git")
        if not found:
            return None
        arg_reason = CommandPolicy._git_arg_reason(index)
        if arg_reason is not None:
            return f"{ALWAYS_ASKS}: {arg_reason}"
        start = found[0] + 1
        tokens = index.tokens[start:]
        followers = [
            index.tokens[p + 1] if p + 1 < index.ends[p] else ""
            for p in range(start, len(index.tokens))
        ]
        if any(_git_diff_shows_patch(t, f) for t, f in zip(tokens, followers)) or (
            any(_word_matches("diff", t) for t in tokens)
            and any(_git_diff_negation(t) for t in tokens)
        ):
            return (
                f"{ALWAYS_ASKS}: git diff prints file contents; --stat, --name-only or"
                " --name-status right after diff print a summary"
            )
        return None


def _glob_matches(pieces: Sequence[str], text: str) -> bool:
    """True when `text` matches an allow entry split at its `*`s into `pieces`.

    A `*` matches any text and everything else is literal. A backtracking
    regex (`.*` between the pieces) was quadratic in the length of the
    command for an entry with two `*`s and cubic for three (C1 review).
    With `*` as the only wildcard, taking each middle piece at its leftmost
    place after the previous one is exact: a later place never leaves more
    room for the pieces after it. So the text must start with the first
    piece, end with the last one without overlapping it, and hold the
    middle pieces in order in between; each `str.find` is linear.
    """
    first, last = pieces[0], pieces[-1]
    if len(pieces) == 1:
        return text == first
    end = len(text) - len(last)
    if end < len(first) or not text.startswith(first) or not text.endswith(last):
        return False
    position = len(first)
    for piece in pieces[1:-1]:
        found = text.find(piece, position, end)
        if found < 0:
            return False
        position = found + len(piece)
    return True


# Mode policy


class ModePolicy:
    """Decides whether an action may run in a mode.

    The verb of an action is the registry spec whose `action_type` is the
    action's exact type (a subclass is a different verb, as in the context
    builder); the action is allowed when the mode is in that spec's
    `modes`. Built-in verbs and plugin tools follow the same rule, so the
    table lives in the `modes` of the built-in specs. An
    action whose type no spec in the registry has, or an unknown mode, is
    not allowed.
    """

    def allowed(self, action: ActionBase, mode: Mode, registry: ToolRegistry) -> bool:
        """True when `mode` is in the `modes` of the spec for `action`'s type."""
        for spec in registry.all():
            if type(action) is spec.action_type:
                return mode in spec.modes
        return False

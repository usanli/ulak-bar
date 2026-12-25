"""Read-only git information through the git command line (DESIGN.md 9.6, 12.4).

`GitInfo(root)` answers these questions about the ulak root `root`: a
short status summary, the diff of some paths against HEAD, the last
commit subjects, and, for the session baseline (decision 0028), which
paths differ from HEAD and what a file holds in HEAD. Everything goes through `subprocess` with the argument
list form (no shell), stdin closed, a timeout, the root as the working
directory, and the environment of `child_environment` plus `GIT_PAGER=cat`,
`GIT_TERMINAL_PROMPT=0` and `GIT_OPTIONAL_LOCKS=0` (status must not take
the index lock while the user's own git is running).

Every method returns an empty result when git is not installed, when
`root` is not inside a work tree, when git fails, or when it takes longer
than `GIT_TIMEOUT_S`: `status_summary`, `changed_paths` and `head_file`
return None, `diff` returns "", `log` returns []. No method raises for
those reasons.

Scope. The root may be a directory below the top level of the work tree
(the nearest directory holding ulak.toml, or `--root`). Every call is
limited to the root's subtree: status and log get the pathspec `.`, diff
gets `--relative`, and the paths in the output are relative to the root,
as the model and the path policy use them. Nothing outside the root is
listed or shown (DESIGN.md 9.2, 11.1). Paths on the never-send list
(`secret_patterns`, by default `SECRET_FILE_PATTERNS`) are left out of
the status summary and of every diff: `diff` lists the changed files
below the requested paths first and diffs only the files that are not
secret, so a directory path (`.` included) cannot bring a secret file in.
`diff` also drops absolute paths and paths with a `..` segment.

Finding git. `find_git` walks PATH itself and accepts only absolute
directories outside the root; `shutil.which` is not used, because on
Windows it looks in the current directory (the repository root) first and
accepts `.bat` and `.cmd` files, so a cloned repository could make ulak
run its own `git.exe`. On Windows only `git.exe` is accepted.

Safety switches on every call: `--literal-pathspecs` (a path from the model
is never pathspec magic), `-c core.quotepath=off` (non-ASCII names come out
as UTF-8), `-c core.fsmonitor=false` (a repository config cannot start a
helper), and `--no-ext-diff --no-textconv --no-color --no-renames` on
diffs. Paths are passed after `--`, so a path starting with a dash is
still a path.

The text is returned as git printed it, decoded as UTF-8 with
errors="replace" and with CRLF turned into LF. Redaction is the caller's
job (the context builder redacts every item).
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path

from ulak.core.exec.runner import child_environment
from ulak.core.policy import match_secret_pattern
from ulak.core.redact.rules import SECRET_FILE_PATTERNS

GIT_TIMEOUT_S = 15.0
MAX_STATUS_ENTRIES = 30
MAX_LOG_COUNT = 1000
MAX_OUTPUT_BYTES = 4 * 1024 * 1024

# Paths per git diff call are limited so that the command line stays far
# below the 32767 characters of a Windows command line.
MAX_PATH_CHARS_PER_CALL = 12000

_GIT_ENV = {
    "GIT_PAGER": "cat",
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_OPTIONAL_LOCKS": "0",
}
_BASE_ARGS = ("--literal-pathspecs", "-c", "core.quotepath=off", "-c", "core.fsmonitor=false")
# `--no-renames`: a renamed or copied file is listed and diffed as a
# deletion plus an addition, so a secret file renamed to an ordinary name
# appears under its own name in `--name-only` and is dropped, instead of
# showing its content as the "from" side of a rename.
_DIFF_ARGS = (
    "diff",
    "--no-color",
    "--no-ext-diff",
    "--no-textconv",
    "--no-renames",
    "--relative",
)


def _decode(data: bytes) -> str:
    if len(data) > MAX_OUTPUT_BYTES:
        data = data[:MAX_OUTPUT_BYTES]
    return data.decode("utf-8", errors="replace").replace("\r\n", "\n")


def _inside(path: str, root: str) -> bool:
    """True when `path` is `root` or below it (both real, absolute paths)."""
    a = os.path.normcase(path)
    b = os.path.normcase(root)
    try:
        return os.path.commonpath([a, b]) == b
    except ValueError:
        # Different drives on Windows.
        return False


def find_git(
    root: Path | None, *, path: str | None = None, windows: bool | None = None
) -> str | None:
    """The absolute path of the git program, or None.

    Looks in the directories of `path` (default: the PATH variable) in
    order. Empty, `.` and other relative entries are skipped, so the
    current directory is never searched, and a program inside `root` is
    refused. On Windows (`windows`, default: the running platform) only
    `git.exe` is accepted, never a `.bat` or `.cmd` file.
    """
    if windows is None:
        windows = sys.platform == "win32"
    search = os.environ.get("PATH", "") if path is None else path
    name = "git.exe" if windows else "git"
    root_real = os.path.realpath(root) if root is not None else None
    for entry in search.split(os.pathsep):
        entry = entry.strip()
        if windows:
            entry = entry.strip('"')
        if not entry or not os.path.isabs(entry):
            continue
        candidate = os.path.join(entry, name)
        try:
            if not os.path.isfile(candidate):
                continue
            if not windows and not os.access(candidate, os.X_OK):
                continue
            real = os.path.realpath(candidate)
        except (OSError, ValueError):
            continue
        if root_real is not None and (_inside(real, root_real) or _inside(candidate, root_real)):
            continue
        return candidate
    return None


def _usable(rel: str) -> bool:
    """False for a path that is absolute or climbs out with `..`."""
    if not rel or os.path.isabs(rel) or rel.startswith(("/", "\\")):
        return False
    if len(rel) >= 2 and rel[1] == ":":
        return False
    return ".." not in rel.replace("\\", "/").split("/")


def _chunks(paths: Sequence[str]) -> Iterator[list[str]]:
    chunk: list[str] = []
    size = 0
    for rel in paths:
        if chunk and size + len(rel) + 3 > MAX_PATH_CHARS_PER_CALL:
            yield chunk
            chunk, size = [], 0
        chunk.append(rel)
        size += len(rel) + 3
    if chunk:
        yield chunk


class GitInfo:
    """Status, diff and log of the ulak root `root`; see the module docstring."""

    def __init__(
        self, root: Path, *, secret_patterns: Sequence[str] = SECRET_FILE_PATTERNS
    ) -> None:
        self._root = root
        self._secret_patterns = tuple(secret_patterns)

    def _secret(self, rel: str) -> bool:
        return match_secret_pattern(rel, self._secret_patterns) is not None

    def _git(self, *args: str) -> tuple[int, bytes] | None:
        """Run git; (exit code, stdout bytes), or None when git cannot run."""
        exe = find_git(self._root)
        if exe is None:
            return None
        env = child_environment(os.environ, overrides=_GIT_ENV, passthrough=(), drop=None)
        try:
            done = subprocess.run(
                [exe, *_BASE_ARGS, *args],
                cwd=str(self._root),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=GIT_TIMEOUT_S,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        return done.returncode, done.stdout

    def _ok(self, *args: str) -> bytes | None:
        result = self._git(*args)
        if result is None or result[0] != 0:
            return None
        return result[1]

    def available(self) -> bool:
        """True when git runs and `root` is inside a work tree."""
        out = self._ok("rev-parse", "--is-inside-work-tree")
        return out is not None and out.strip() == b"true"

    def is_secret(self, rel: str) -> bool:
        """Whether `rel` is one of the files whose content never leaves the computer."""
        return self._secret(rel)

    def ignored(self, rel: str) -> bool | None:
        """Whether git ignores `rel`; None when git cannot tell."""
        if not _usable(rel):
            return None
        # Not check-ignore, which refuses the literal pathspecs of _BASE_ARGS.
        out = self._ok("ls-files", "--others", "--ignored", "--exclude-standard", "-z", "--", rel)
        return None if out is None else bool(out)

    def head(self) -> tuple[str, bool] | None:
        """(branch, merging); the branch is "" for a detached HEAD, None outside a work tree."""
        if not self.available():
            return None
        out = self._ok("symbolic-ref", "--quiet", "--short", "HEAD")
        branch = "" if out is None else out.decode("utf-8", errors="replace").strip()
        return branch, self._ok("rev-parse", "--verify", "--quiet", "MERGE_HEAD") is not None

    def _prefix(self) -> str | None:
        """The root relative to the top level of the work tree (`sub/` or ""), or None."""
        out = self._ok("rev-parse", "--show-prefix")
        if out is None:
            return None
        return out.decode("utf-8", errors="replace").strip("\r\n")

    def status_summary(self, excluded: Callable[[str], bool] | None = None) -> str | None:
        """Branch line plus one `XY path` line per change below the root; None outside a repository.

        Paths are relative to the root; the root itself, when it is a new
        directory, is `./`. A rename from outside the root shows only the
        new path. Secret files are left out. At most `MAX_STATUS_ENTRIES`
        entries are listed, then "... and N more". A clean tree says
        "working tree clean". With `excluded`, the paths (the new one of a
        rename; a directory ends in "/") for which it returns True come
        after the others (M1.T16), as in the baseline section, so build
        output cannot push the other paths past the cap; the "more" line
        then says how many of the paths it counts are excluded.
        """
        prefix = self._prefix()
        if prefix is None:
            return None
        out = self._ok("status", "--porcelain=v1", "-b", "-z", "--", ".")
        if out is None:
            return None

        def relative(path: str) -> str | None:
            if not path.startswith(prefix):
                return None
            rest = path[len(prefix) :]
            return rest or "./"

        tokens = out.decode("utf-8", errors="replace").split("\0")
        branch = ""
        entries: list[str] = []
        # Paths `excluded` judges excluded, listed after the others.
        last: list[str] = []
        i = 0
        while i < len(tokens):
            token = tokens[i]
            i += 1
            if not token:
                continue
            if token.startswith("## "):
                branch = token[3:]
                continue
            code, path = token[:2], token[3:]
            origin: str | None = None
            if "R" in code or "C" in code:
                # In -z output the original path follows the new one.
                origin = tokens[i] if i < len(tokens) else ""
                i += 1
            shown = relative(path)
            if shown is None or self._secret(shown):
                continue
            target = last if excluded is not None and excluded(shown) else entries
            source = relative(origin) if origin is not None else None
            if source is not None and not self._secret(source):
                shown = f"{source} -> {shown}"
            target.append(f"{code} {shown}")
        lines = [f"branch: {branch}" if branch else "branch: (unknown)"]
        everything = entries + last
        if not everything:
            lines.append("working tree clean")
        else:
            lines.extend(everything[:MAX_STATUS_ENTRIES])
            extra = len(everything) - MAX_STATUS_ENTRIES
            if extra > 0:
                # The excluded paths are last, so the counted ones hold as
                # many of them as fit.
                folded = min(extra, len(last))
                note = f" ({folded} excluded by ulak's ignore rules)" if folded else ""
                lines.append(f"... and {extra} more{note}")
        return "\n".join(lines)

    def diff(self, paths: Sequence[str]) -> str:
        """Unified diff of the working tree against HEAD for `paths` (relative to the root).

        An empty `paths` means every changed file below the root. Paths in
        the output are relative to the root. Absolute paths and paths with
        a `..` segment are dropped. A path may name a directory (`.`
        included); the changed files are listed first (`--name-only`) and
        every secret file among them is left out, so no secret file is
        diffed, whether it is named or lies below a named directory.
        Renames are shown as a deletion and an addition. Before the first
        commit the staged changes are shown instead. Untracked files are not
        part of a git diff and do not appear.
        """
        spec = [p.replace("\\", "/") if sys.platform == "win32" else p for p in paths]
        has_head = self._ok("rev-parse", "--verify", "--quiet", "HEAD") is not None
        against = ["HEAD"] if has_head else ["--cached"]
        if spec:
            requested = [p for p in spec if _usable(p) and not self._secret(p)]
            if not requested:
                return ""
        else:
            requested = ["."]
        listed: list[str] = []
        for chunk in _chunks(requested):
            names = self._ok(*_DIFF_ARGS, "--name-only", "-z", *against, "--", *chunk)
            if names is None:
                return ""
            listed.extend(n for n in names.decode("utf-8", errors="replace").split("\0") if n)
        changed = list(dict.fromkeys(listed))
        chosen = [n for n in changed if not self._secret(n)]
        if not chosen:
            return ""
        if len(chosen) == len(changed):
            # Nothing was dropped: diff the requested pathspecs as given.
            chosen = list(dict.fromkeys(requested))
        parts: list[str] = []
        for chunk in _chunks(chosen):
            out = self._ok(*_DIFF_ARGS, *against, "--", *chunk)
            if out is None:
                return ""
            parts.append(_decode(out))
        return "".join(parts)

    def changed_paths(self) -> list[tuple[str, bool]] | None:
        """Every path below the root that differs from HEAD, as (path, in HEAD); None outside a repository.

        Decision 0028 (session baseline). Modified, staged, deleted,
        unmerged and untracked files count (`git status --porcelain
        --untracked-files=all`; ignored files do not). `in HEAD` is False
        for an untracked or newly added file. A rename is a deletion of the
        old path plus an addition of the new one. Paths are relative to the
        root; secret files are left out. The order is git's, by path.
        """
        prefix = self._prefix()
        if prefix is None:
            return None
        out = self._ok("status", "--porcelain=v1", "-z", "--untracked-files=all", "--", ".")
        if out is None:
            return None
        tokens = out.decode("utf-8", errors="replace").split("\0")
        found: dict[str, bool] = {}

        def add(path: str, in_head: bool) -> None:
            if not path.startswith(prefix):
                return
            rel = path[len(prefix) :]
            if not rel or rel.endswith("/") or not _usable(rel) or self._secret(rel):
                return
            # A path listed twice (deleted from the index, present again as
            # untracked) is in HEAD when either entry says so.
            found[rel] = found.get(rel, False) or in_head

        i = 0
        while i < len(tokens):
            token = tokens[i]
            i += 1
            if len(token) < 4:
                continue
            code, path = token[:2], token[3:]
            if "R" in code or "C" in code:
                # In -z output the original path follows the new one.
                origin = tokens[i] if i < len(tokens) else ""
                i += 1
                add(path, False)
                if "R" in code and origin:
                    add(origin, True)
                continue
            add(path, not (code == "??" or code[0] == "A"))
        return list(found.items())

    def head_file(self, rel: str, *, max_bytes: int) -> bytes | None:
        """The bytes of `rel` (relative to the root) as HEAD stores them; None when unknown.

        None when HEAD has no such file, when the blob is larger than
        `max_bytes`, for a secret or unusable path, and when git cannot
        run. The bytes are the blob without checkout conversion (no CRLF
        from `core.autocrlf`).
        """
        if not _usable(rel) or self._secret(rel):
            return None
        spec = "HEAD:./" + rel.replace("\\", "/")
        size = self._ok("cat-file", "-s", spec)
        if size is None:
            return None
        try:
            count = int(size.strip())
        except ValueError:
            return None
        if count > max_bytes:
            return None
        return self._ok("cat-file", "blob", spec)

    def log(self, count: int) -> list[str]:
        """The last `count` commits that touch the root, as `<short hash> <subject>`, newest first."""
        if count <= 0:
            return []
        n = min(count, MAX_LOG_COUNT)
        out = self._ok("log", "--oneline", "--no-color", "--no-decorate", "-n", str(n), "--", ".")
        if out is None:
            return []
        return [line for line in _decode(out).split("\n") if line]

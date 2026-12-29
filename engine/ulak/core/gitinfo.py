"""Read-only git information through the git command line.

`GitInfo(root)` answers these questions about the ulak root `root`: a
short status summary, the diff of some paths against HEAD, the last
commit subjects, which paths differ from HEAD and what a file holds in
HEAD. Everything goes through `subprocess` with the argument list form
(no shell), stdin closed, a timeout, the root as the working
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
listed or shown. Paths on the never-send list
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
job (the text builder redacts every item).
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from ulak.core.exec.runner import child_environment
from ulak.core.policy import match_secret_pattern
from ulak.core.redact.rules import SECRET_FILE_PATTERNS

GIT_TIMEOUT_S = 15.0
_GIT_ENV = {
    "GIT_PAGER": "cat",
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_OPTIONAL_LOCKS": "0",
}
_BASE_ARGS = ("--literal-pathspecs", "-c", "core.quotepath=off", "-c", "core.fsmonitor=false")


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


# How many commits `recent_files` looks at.
RECENT_COMMITS = 30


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
        env = child_environment(os.environ, overrides=_GIT_ENV, passthrough=())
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

    def commit(self) -> str:
        """The commit HEAD names; "" when there is none yet."""
        out = self._ok("rev-parse", "--verify", "--quiet", "HEAD")
        return "" if out is None else out.decode("ascii", errors="replace").strip()

    def _prefix(self) -> str | None:
        """The root relative to the top level of the work tree (`sub/` or ""), or None."""
        out = self._ok("rev-parse", "--show-prefix")
        if out is None:
            return None
        return out.decode("utf-8", errors="replace").strip("\r\n")

    def changed_paths(self) -> list[tuple[str, bool]] | None:
        """Every path below the root that differs from HEAD, as (path, in HEAD).

        None outside a repository. Modified, staged, deleted,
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

    def recent_files(self) -> dict[str, int]:
        """The files of the last commits below the root, with how many of them changed each."""
        out = self._ok(
            "log", "--name-only", "--format=", "--relative", "--no-renames", "-z",
            "-n", str(RECENT_COMMITS), "--", ".",
        )  # fmt: skip
        found: dict[str, int] = {}
        for raw in (out or b"").decode("utf-8", errors="replace").split("\0"):
            rel = raw.strip("\n")
            if rel and _usable(rel) and not self._secret(rel):
                found[rel] = found.get(rel, 0) + 1
        return found

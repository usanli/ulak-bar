"""One git commit of chosen files, at the user's click (ADR 0051).

`commit_files` commits the working tree content of the given files and
nothing else: files the user staged before stay staged and out of the
commit (`git commit --only`). It never pushes, never changes the branch
and never runs without a call from the user's own button. The project's
hooks and signing settings apply as in a terminal, so the environment is
the user's, without variables that look like secrets.

New files are first made known to git (`git add --intent-to-add`), which
`--only` needs. When the commit fails, that is taken back, so the index is
as it was.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from ulak.core.exec.runner import child_environment
from ulak.core.gitinfo import find_git
from ulak.core.types import UlakError
from ulak.platform import procs

# Hooks may run a test suite; without an end the app would wait for ever.
COMMIT_TIMEOUT_S = 300.0
_QUICK_TIMEOUT_S = 30.0
_ENV = {"GIT_TERMINAL_PROMPT": "0", "GIT_EDITOR": "true", "GIT_PAGER": "cat"}


@dataclass(frozen=True)
class CommitResult:
    """`commit` is the short hash, None when git refused; `said` is what git and the hooks wrote."""

    commit: str | None
    said: str


def commit_files(
    root: Path, paths: Sequence[str], message: str, *, timeout: float = COMMIT_TIMEOUT_S
) -> CommitResult:
    """Commit `paths` (relative to `root`, forward slashes) with `message`."""
    exe = find_git(root)
    if exe is None:
        raise UlakError("git was not found")
    if not paths or not message.strip():
        raise UlakError("a commit needs files and a message")
    git = _Git(exe, root)
    known = set(git.names("ls-files", "-z", "--", *_literal(paths)))
    new = [path for path in paths if path not in known]
    if new:
        code, said = git.run(["add", "--intent-to-add", "--", *_literal(new)], _QUICK_TIMEOUT_S)
        if code != 0:
            git.forget(new)
            return CommitResult(None, said)
    # The files go through standard input: their names may be too long for a command line.
    code, said = git.run(
        [
            "commit",
            "--only",
            f"--message={message.strip()}",
            "--pathspec-from-file=-",
            "--pathspec-file-nul",
        ],
        timeout,
        stdin="\0".join(_literal(paths)),
    )
    if code != 0:
        if new:
            git.forget(new)
        return CommitResult(None, said)
    code, head = git.run(["rev-parse", "--short", "HEAD"], _QUICK_TIMEOUT_S)
    return CommitResult(head.strip() if code == 0 else "", said)


def _literal(paths: Sequence[str]) -> list[str]:
    """Each path as itself, not as a pattern.

    Not `--literal-pathspecs`: git would hand that setting on to the hooks.
    """
    return [f":(literal){path}" for path in paths]


class _Git:
    def __init__(self, exe: str, root: Path) -> None:
        self._exe = exe
        self._root = root
        self._env = child_environment(os.environ, overrides=_ENV, passthrough=(), drop=None)

    def run(self, args: Sequence[str], timeout: float, stdin: str = "") -> tuple[int, str]:
        """(exit code, standard output and error together); a run past `timeout` is ended."""
        try:
            process = subprocess.Popen(
                [self._exe, "-c", "core.quotepath=off", *args],
                cwd=str(self._root),
                env=self._env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        except OSError as error:
            return 1, f"git could not be started: {error}"
        try:
            out, _ = process.communicate(stdin.encode("utf-8"), timeout=timeout)
        except subprocess.TimeoutExpired:
            procs.kill_tree(process.pid, poll=process.poll)
            out, _ = process.communicate()
            text = out.decode("utf-8", errors="replace")
            return 1, f"{text}\nstopped after {timeout:.0f} seconds".strip()
        return process.returncode, out.decode("utf-8", errors="replace").replace("\r\n", "\n")

    def names(self, *args: str) -> list[str]:
        code, out = self.run(args, _QUICK_TIMEOUT_S)
        return [name for name in out.split("\0") if name] if code == 0 else []

    def forget(self, new: Sequence[str]) -> None:
        """Take the new files out of the index again; the files themselves stay."""
        self.run(
            ["rm", "--cached", "--quiet", "--ignore-unmatch", "--force", "--", *_literal(new)],
            _QUICK_TIMEOUT_S,
        )

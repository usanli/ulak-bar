"""The history of the memory folder: commits in its own git repository, and taking them back.

Git runs without the user's settings, hooks and remotes. Everything that
changes the folder is called with the memory lock held.
"""

from __future__ import annotations

import difflib
import os
import re
import subprocess
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from ulak.core import home as homes
from ulak.core.exec.runner import child_environment
from ulak.core.gitinfo import find_git
from ulak.core.memory import fmt, messages
from ulak.core.memory.paths import FOLDERS, INBOX, PROFILE, RULES
from ulak.core.types import UlakError
from ulak.platform import fileops, procs

TIMEOUT_S = 30.0
STALE_LOCK_S = 60.0
LOG_LENGTH = 400
MAX_SUBJECT = 72
MAX_NOTE_LINES = 6
MAX_SHOWN = 80
_ENV = {
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_EDITOR": "true",
    "LC_ALL": "C",
}
_BUSY = ("REVERT_HEAD", "MERGE_HEAD", "CHERRY_PICK_HEAD")
_TRAILER = re.compile(r"(Ulak-[A-Za-z]+): (.*)")
_WHOLE_FILE = re.compile(r"^(?:undo of )?MEM (?:NEW|REWRITE) ", re.MULTILINE)


@dataclass(frozen=True)
class Entry:
    """One change of a file by a command, as the history and the user are told."""

    sub: str
    rel: str
    sign: str  # + ~ - or "" for a whole file
    text: str
    marks: tuple[str, ...] = ()

    def line(self) -> str:
        return f"{self.rel}: {self.sign + ' ' if self.sign else ''}{fmt.short(self.text, 80)}"


@dataclass(frozen=True)
class Commit:
    sha: str
    time: int
    message: str
    trailers: Mapping[str, str] = field(default_factory=dict)

    @property
    def subject(self) -> str:
        return self.message.split("\n", 1)[0]

    @property
    def by(self) -> str:
        return self.trailers.get("Ulak-By", "unknown")

    @property
    def reverts(self) -> tuple[str, ...]:
        return tuple(self.trailers.get("Ulak-Reverts", "").split())

    @property
    def key(self) -> tuple[str, str]:
        """What is taken back together: a turn of a chat, or this commit alone."""
        session, turn = self.trailers.get("Ulak-Session", ""), self.trailers.get("Ulak-Turn", "")
        return (session, turn) if self.by == "model" and session and turn else ("", self.sha)

    @property
    def lines(self) -> list[str]:
        """What it changed, a line per command."""
        found = [
            re.sub(r"^(?:undo of )?MEM [A-Z]+ ", "", line)
            for line in self.message.split("\n")[1:]
            if re.match(r"(?:undo of )?MEM [A-Z]+ ", line)
        ]
        return found or [self.subject.removeprefix("mem: ")]


@dataclass
class Change:
    """The commits of one turn, for the user's list."""

    session: str
    turn: str
    time: int
    commits: list[Commit]
    undone_by: str = ""  # the commit that took it back

    def to_json(self) -> dict[str, object]:
        lines = [line for commit in self.commits[::-1] for line in commit.lines]
        return {
            "session": self.session,
            "turn": self.turn,
            "time": self.time,
            "shas": [commit.sha for commit in self.commits],
            "lines": lines,
            "core": any(line.startswith("core/") for line in lines),
            "undone": bool(self.undone_by),
            "redo": self.undone_by,
            "by": self.commits[0].by,
            "undoable": undoable(self.commits[0]),
        }


def undoable(commit: Commit) -> bool:
    return commit.by in ("model", "unknown") or bool(commit.reverts)


class History:
    def __init__(self, home: Path, *, git: str | None = None) -> None:
        self.home = home
        self.root = home / "memory"
        self.git = find_git(None) if git is None else git or None
        env = child_environment(os.environ, overrides={}, passthrough=())
        self._env = {k: v for k, v in env.items() if not k.upper().startswith("GIT_")} | _ENV

    def run(
        self, *args: str, stdin: str = "", where: Path | None = None
    ) -> tuple[int, str, str]:
        """(exit code, output, what it said about errors)."""
        if self.git is None:
            return 1, "", "git was not found"
        hooks = f"core.hooksPath={homes.no_hooks(self.home)}"
        try:
            process = subprocess.Popen(
                [self.git, "-c", hooks, "-c", "status.renames=false", *args],
                cwd=where or self.root, env=self._env, stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
            )  # fmt: skip
        except OSError as error:
            return 1, "", f"git could not be started: {error.strerror or error}"
        try:
            out, err = process.communicate(
                stdin.encode("utf-8", "surrogateescape"), timeout=TIMEOUT_S
            )
        except subprocess.TimeoutExpired:
            procs.kill_tree(process.pid, poll=process.poll)
            process.communicate()
            return 1, "", f"git took more than {TIMEOUT_S:.0f} seconds"
        said = err.decode("utf-8", "replace").strip()
        return process.returncode, out.decode("utf-8", "surrogateescape"), said

    # Setting up

    @property
    def exists(self) -> bool:
        return (self.root / ".git").exists()

    def set_up(self) -> list[str]:
        """Make the memory folder and its repository; what the user should be told."""
        told: list[str] = []
        fresh = not self.root.exists()
        for name in FOLDERS:
            (self.root / name).mkdir(parents=True, exist_ok=True)
        if fresh:
            self._templates()
        if self.git is None:
            return told if self._told("no_git") else [*told, messages.NO_GIT]
        if not self.exists:
            told += self._init("mem: start" if fresh else "mem: history restarted")
            if not fresh:
                told.append(messages.RESTARTED)
        if self._outer() and not self._told("outer_repo"):
            told.append(messages.OUTER_REPO.format(home=self.home))
        return told

    def _templates(self) -> None:
        for rel, about, sections in (
            (PROFILE, "Who I am and how I like to work", fmt.PROFILE_SECTIONS),
            (RULES, "What to always or never do, as I stated it", ()),
            (INBOX, "Facts not sorted yet", ()),
        ):
            fileops.atomic_write_bytes(self.root / rel, fmt.template(about, sections))

    def _init(self, subject: str) -> list[str]:
        hooks = homes.no_hooks(self.home)
        hooks.mkdir(parents=True, exist_ok=True)
        code, _, said = self.run("init", "-q", f"--template={hooks}", str(self.root))
        if code != 0:
            return [messages.BROKEN_GIT.format(why=said or "git init failed")]
        self.run("symbolic-ref", "HEAD", "refs/heads/main")
        config = self.root / ".git" / "config"
        with open(config, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(
                "[core]\n\tautocrlf = false\n\tquotepath = false\n[commit]\n\tgpgsign = false\n"
                "[user]\n\tname = Ulak\n\temail = ulak@localhost\n"
            )
        info = self.root / ".git" / "info"
        info.mkdir(exist_ok=True)
        fileops.atomic_write_bytes(info / "exclude", f"*{fileops.TMP_SUFFIX}\n".encode())
        why = self._commit(self.dirty(), subject, by="ulak")
        return [messages.BROKEN_GIT.format(why=why)] if why else []

    def _outer(self) -> bool:
        code, out, _ = self.run("rev-parse", "--show-toplevel", where=self.home)
        top = out.strip()
        return code == 0 and bool(top) and homes.fold_path(top) != homes.fold_path(self.home)

    def _told(self, what: str) -> bool:
        """Whether the user was told before; now they are."""
        path = self.home / "state" / "migrations.json"
        data = homes.read_json(path)
        told = data.get("told")
        known = list(told) if isinstance(told, list) else []
        if what in known:
            return True
        homes.write_json(path, {**data, "told": [*known, what]})
        return False

    # State

    def health(self) -> str:
        """Why nothing can be committed; "" when it can. No git process is started."""
        folder = self.root / ".git"
        if self.git is None:
            return "git was not found"
        try:
            head = (folder / "HEAD").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return "its HEAD cannot be read"
        if not head.startswith("ref: refs/heads/"):
            return "no branch is checked out"
        busy = next((name for name in _BUSY if (folder / name).exists()), None)
        if busy is not None:
            return f"a {busy.removesuffix('_HEAD').lower().replace('_', '-')} is not finished"
        lock = folder / "index.lock"
        try:
            if time.time() - lock.stat().st_mtime > STALE_LOCK_S:
                lock.unlink()
        except OSError:
            pass
        return ""

    def state(self) -> str:
        """`ok`, `missing` or `broken: <why>`."""
        if self.git is None:
            return "missing"
        why = self.health()
        return f"broken: {why}" if why else "ok"

    def dirty(self) -> list[str]:
        code, out, _ = self.run("status", "--porcelain", "-z", "--untracked-files=all")
        return [item[3:] for item in out.split("\0") if len(item) > 3] if code == 0 else []

    # Commits

    def _commit(
        self, paths: Sequence[str], message: str, *, by: str, trailers: Mapping[str, str] | None = None
    ) -> str:
        """Commit `paths`; why it failed, or ""."""
        if not paths:
            return ""
        listed = "\0".join(f":(literal){path}" for path in paths)
        names = ("--pathspec-from-file=-", "--pathspec-file-nul")
        code, _, said = self.run("add", "-A", *names, stdin=listed)
        if code == 0:
            every = {"Ulak-By": by, **(trailers or {})}
            ends = "\n".join(f"{name}: {value}" for name, value in every.items() if value)
            text = f"{message.rstrip()}\n\n{ends}\n"
            code, _, said = self.run(
                "commit", "-q", "--no-verify", "--cleanup=verbatim", f"--message={text}", *names,
                stdin=listed,
            )  # fmt: skip
        return "" if code == 0 else (said.splitlines() or ["git commit failed"])[0]

    def commit_foreign(self, mine: Sequence[str] = ()) -> tuple[list[str], str]:
        """Commit what ulak did not write; the dirty paths that are `mine`, and a failure."""
        dirty = self.dirty()
        kept = set(mine)
        others = [path for path in dirty if path not in kept]
        why = self._commit(others, "mem: changes made outside ulak", by="unknown")
        return [path for path in dirty if path in kept], why

    def commit_own(
        self, subject: str, *, by: str, trailers: Mapping[str, str] | None = None, body: str = ""
    ) -> str:
        """Commit everything that is dirty as one change of ulak or the user."""
        text = f"{subject}\n\n{body}" if body else subject
        return self._commit(self.dirty(), text, by=by, trailers=trailers)

    def commit_group(
        self, entries: Sequence[Entry], *, session: str, turn: str, project: str
    ) -> str:
        """Commit what a reply wrote in a row; why it failed, or ""."""
        paths = list(dict.fromkeys(entry.rel for entry in entries))
        mine, _ = self.commit_foreign(paths)
        if not mine:
            return ""
        head = f"mem: {turn}: "
        names = list(dict.fromkeys(f"{entry.sub} {entry.rel}" for entry in entries))
        body = "\n".join(
            f"MEM {e.sub} {e.rel}: {e.sign + ' ' if e.sign else ''}{fmt.short(e.text, MAX_SHOWN)}"
            for e in entries
        )
        return self._commit(
            mine,
            f"{_subject(head, names)}\n\n{body}",
            by="model",
            trailers={"Ulak-Session": session, "Ulak-Turn": turn, "Ulak-Project": project},
        )

    # The list

    def log(self, count: int = LOG_LENGTH) -> list[Commit]:
        """The last commits, newest first."""
        code, out, _ = self.run("log", f"-n{count}", "--format=%H%x1f%ct%x1f%B%x1e")
        commits: list[Commit] = []
        for item in out.split("\x1e") if code == 0 else ():
            fields = item.strip("\n").split("\x1f")
            if len(fields) != 3:
                continue
            message = fields[2].strip("\n")
            last = message.rsplit("\n\n", 1)[-1].split("\n")
            trailers = dict(m.groups() for line in last if (m := _TRAILER.fullmatch(line)))
            commits.append(Commit(fields[0], int(fields[1]), message, trailers))
        return commits

    def changes(self, commits: Sequence[Commit] | None = None) -> list[Change]:
        """The commits by turn, newest first, with what was taken back."""
        every = self.log() if commits is None else commits
        undone = taken_back(every)
        found: dict[tuple[str, str], Change] = {}
        for commit in every:
            change = found.setdefault(commit.key, Change(*commit.key, commit.time, []))
            change.commits.append(commit)
        for change in found.values():
            by = [undone.get(commit.sha, "") for commit in change.commits]
            change.undone_by = by[0] if all(by) else ""
        return list(found.values())

    # Taking back

    def undo(self, session: str, turn: str) -> list[str]:
        """Take a turn back (or, with session "", one commit by its hash); the lines of the note.

        Raises UlakError when that is not possible.
        """
        why = self.health()
        if why:
            raise UlakError(messages.BROKEN_GIT.format(why=why))
        _, failed = self.commit_foreign()
        if failed:
            raise UlakError(messages.BROKEN_GIT.format(why=failed))
        every = self.log()
        undone = taken_back(every)
        picked = [c for c in every if c.key == (session, turn) and c.sha not in undone]
        if not picked or not all(undoable(commit) for commit in picked):
            raise UlakError("There is no such change to undo.")
        code, _, _ = self.run("revert", "--no-commit", *(commit.sha for commit in picked))
        if code != 0:
            self._clean()
            if not self._invert(picked):
                self._clean()
                raise UlakError(messages.UNDO_CLASH)
        self.run("revert", "--quit")
        # What was reverted leaves the index, so that a file that is gone can still be added.
        self.run("reset", "-q")
        subjects = ", ".join(c.subject.removeprefix("mem: ") for c in picked)
        body = "\n".join(
            line if line.startswith("undo of ") else f"undo of {line}"
            for commit in picked
            for line in commit.message.split("\n")[1:]
            if re.match(r"(?:undo of )?MEM [A-Z]+ ", line)
        )
        before = every[0].sha
        failed = self.commit_own(
            fmt.short(f"mem: undo {subjects}", MAX_SUBJECT),
            by="user",
            body=body,
            trailers={"Ulak-Reverts": " ".join(commit.sha for commit in picked)},
        )
        if failed:
            self._clean()
            raise UlakError(messages.BROKEN_GIT.format(why=failed))
        return self.effect(before)

    def chat_of(self, session: str, turn: str) -> str:
        """The chat that made a change, also when it is the undo of one (`turn`: its hash)."""
        by_sha = {commit.sha: commit for commit in self.log()}
        while not session and turn in by_sha and by_sha[turn].reverts:
            session, turn = by_sha.get(by_sha[turn].reverts[0], by_sha[turn]).key
        return session

    def _clean(self) -> None:
        self.run("revert", "--abort")
        self.run("reset", "-q", "--hard", "HEAD")

    def _file(self, commit: str, rel: str) -> fmt.Doc | None:
        code, out, _ = self.run("show", f"{commit}:{rel}")
        return fmt.Doc.parse(out.encode("utf-8", "surrogateescape")) if code == 0 else None

    def _touched(self, old: str, new: str) -> list[str]:
        code, out, _ = self.run("diff", "--name-only", "--no-renames", "-z", old, new)
        return [name for name in out.split("\0") if name] if code == 0 else []

    def _invert(self, commits: Sequence[Commit]) -> bool:
        """Undo line by line what later changes around it keep git from undoing."""
        if any(_WHOLE_FILE.search(c.message) or c.by == "unknown" for c in commits):
            return False
        changed = False
        for commit in commits:
            for rel in self._touched(f"{commit.sha}^", commit.sha):
                old, new = self._file(f"{commit.sha}^", rel), self._file(commit.sha, rel)
                path = self.root / rel
                now = fmt.Doc.parse(path.read_bytes()) if path.is_file() else None
                if new is None or now is None or now.broken:
                    return False
                if not _invert_lines(old or fmt.Doc(), new, now):
                    continue
                changed = True
                if old is None and not any(line.strip() for line in now.body):
                    path.unlink()
                    continue
                now.touch()
                fileops.atomic_write_bytes(path, now.encode())
        return changed

    def effect(self, before: str) -> list[str]:
        """What is different now from commit `before`, as the model is told."""
        lines: list[str] = []
        for rel in self._touched(before, "HEAD"):
            old, new = self._file(before, rel), self._file("HEAD", rel)
            if old is None or new is None:
                lines.append(f"- file {'gone' if new is None else 'back'}: {rel}")
                continue
            was, now = ([fmt.split_fact(d.body[n])[1] for n in d.lines()] for d in (old, new))
            for what, ours, others in (("gone from", was, now), ("back in", now, was)):
                lines += [
                    f"- {what} {rel}: {fmt.short(text, MAX_SHOWN)}"
                    for text in ours
                    if text not in others
                ]
        return lines


def taken_back(commits: Sequence[Commit]) -> dict[str, str]:
    """The commits that are undone now -> the commit that did it. `commits`: newest first."""
    undone: dict[str, str] = {}
    for commit in commits:
        if commit.sha not in undone:
            undone.update(dict.fromkeys(commit.reverts, commit.sha))
    return undone


def note(lines: Sequence[str]) -> str:
    """The text that tells the model what the user took back."""
    if not lines:
        return ""
    shown = list(lines[:MAX_NOTE_LINES])
    if len(lines) > MAX_NOTE_LINES:
        shown.append(f"- and {len(lines) - MAX_NOTE_LINES} more")
    return "\n".join(
        [
            "I changed memory myself:",
            *shown,
            "Memory reads like this now; do not change these lines back unless I ask.",
        ]
    )


def _subject(head: str, names: Sequence[str]) -> str:
    """`mem: t12: ADD a.md, CHANGE b.md`, cut with `+N more`."""
    for count in range(len(names), 0, -1):
        more = f", +{len(names) - count} more" if count < len(names) else ""
        text = head + ", ".join(names[:count]) + more
        if len(text) <= MAX_SUBJECT or count == 1:
            return text
    return head


def _invert_lines(old: fmt.Doc, new: fmt.Doc, now: fmt.Doc) -> bool:
    """Undo in `now` what led from `old` to `new`, by the lines themselves."""
    changed = False
    matcher = difflib.SequenceMatcher(None, old.body, new.body, autojunk=False)
    for tag, a1, a2, b1, b2 in reversed(matcher.get_opcodes()):
        if tag == "equal":
            continue
        was, became = old.body[a1:a2], new.body[b1:b2]
        if len(was) == len(became):
            for one, other in zip(was, became, strict=True):
                if other.strip() and other in now.body:
                    now.body[now.body.index(other)] = one
                    changed = True
            continue
        for line in became:
            if line.strip() and not fmt.is_heading(line) and line in now.body:
                now.body.remove(line)
                changed = True
        for at in range(a1, a2):
            line = old.body[at]
            if not line.strip() or fmt.is_heading(line) or line in now.body:
                continue
            section = next((s for s in old.sections() if s.start <= at < s.end), None)
            now.add(line, (section.heading or "") if section else "")
            changed = True
    return changed

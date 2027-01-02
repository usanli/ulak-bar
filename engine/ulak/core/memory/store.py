"""Reading and changing memory for one chat.

The writes of a reply that follow each other are one group: the first takes
the lock, `close_group` commits and lets go of it. So nothing else runs under
the lock, and no other process sees a write that is not committed.
"""

from __future__ import annotations

import contextlib
import difflib
import os
import re
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

from ulak.core import home as homes
from ulak.core.memory import fmt, guard, messages, paths, search
from ulak.core.memory.history import Entry, History
from ulak.core.memory.messages import Refusal
from ulak.core.redact.redactor import Redactor
from ulak.core.types import (
    Action,
    ActionResult,
    MemoryCommand,
    ParseProblem,
    SaveNote,
    UlakError,
    is_memory_write,
)
from ulak.platform import fileops

MAX_FILES = 1_000
MAX_BYTES = 5_000_000
MAX_WRITES = 12
MAX_REFUSALS = 3
RULES_CHARS = 500
INBOX_CHARS = 1_000
SHOWN_LINES = 10
LISTED_FILES = 80
LISTED_CHARS = 3_000
SUMMARY_LINES = 6
OLD_NOTES_FOLDS = 400  # a file this long that shrinks to a quarter is pointed out


@dataclass(frozen=True)
class Limits:
    """`[memory]` of the configuration, and the size of a reply."""

    enabled: bool = True
    line_chars: int = 300
    profile_chars: int = 800
    project_chars: int = 1_400
    file_chars: int = 3_700
    reply_chars: int = 7_000


@dataclass(frozen=True)
class Project:
    slug: str
    name: str


@dataclass(frozen=True)
class File:
    """A file of memory as it was found."""

    rel: str
    doc: fmt.Doc
    bytes: int

    @property
    def updated(self) -> str:
        return self.doc.get("updated")


class MemoryStore:
    def __init__(
        self,
        home: Path,
        redactor: Redactor,
        limits: Limits,
        *,
        project: Project | None = None,
        heading: str = "",
        session: str = "",
        history: History | None = None,
        notify: Callable[[str], None] = lambda _: None,
    ) -> None:
        self.home = home
        self.root = home / "memory"
        self.redactor = redactor
        self.limits = limits
        self.project = project
        # The heading of inbox.md whose lines are this chat's.
        self.heading = project.slug if project is not None else heading or "folder-project"
        self.session = session
        self.history = history if history is not None else History(home)
        self.notify = notify
        self.refusals: dict[str, int] = {}
        self._lock = homes.memory_lock(home)
        self._warned = False
        self.begin_reply("t0", ())

    @property
    def enabled(self) -> bool:
        return self.limits.enabled

    @property
    def slug(self) -> str | None:
        return self.project.slug if self.project is not None else None

    def slugs(self) -> set[str]:
        """The projects in memory."""
        try:
            return {path.stem for path in (self.home / "project-settings").glob("*.toml")}
        except OSError:
            return set()

    def shown(self, rel: str) -> str:
        """A path as the model writes it: `project/` for this chat's project."""
        mine = f"projects/{self.slug}/"
        return f"project/{rel[len(mine) :]}" if self.slug and rel.startswith(mine) else rel

    # Files

    def files(self) -> list[File]:
        """Every file of memory, by path; the longest unchanged go when there are too many."""
        found: list[File] = []
        for folder, names, files in os.walk(self.root):
            names[:] = sorted(
                n for n in names if not n.startswith(".") and not Path(folder, n).is_symlink()
            )
            for name in sorted(files):
                path = Path(folder, name)
                if name.startswith(".") or not name.endswith(".md") or path.is_symlink():
                    continue
                try:
                    data = path.read_bytes()
                except OSError:
                    continue
                rel = path.relative_to(self.root).as_posix()
                found.append(File(rel, fmt.Doc.parse(data), len(data)))
        total = sum(file.bytes for file in found)
        if len(found) > MAX_FILES or total > MAX_BYTES:
            found.sort(key=lambda file: (_always(file.rel), file.updated), reverse=True)
            kept: list[File] = []
            size = 0
            for file in found:
                size += file.bytes
                if len(kept) < MAX_FILES and size <= MAX_BYTES:
                    kept.append(file)
            found = kept
        return sorted(found, key=lambda file: file.rel)

    def is_full(self, more: int = 0) -> bool:
        count = size = 0
        for path in self.root.rglob("*.md"):
            try:
                size += path.stat().st_size
                count += 1
            except OSError:
                continue
        return count + (1 if more else 0) > MAX_FILES or size + more > MAX_BYTES

    def load(self, rel: str) -> fmt.Doc | None:
        """A file, None when there is none; Refusal for a link or one that cannot be read."""
        path = paths.check_place(self.root, rel)
        try:
            return fmt.Doc.parse(path.read_bytes())
        except FileNotFoundError:
            return None
        except OSError as error:
            raise Refusal("R-LINK", path=self.shown(rel)) from error

    def inbox_lines(self, doc: fmt.Doc) -> list[int]:
        """This chat's lines of inbox.md."""
        section = doc.section(self.heading)
        return doc.lines(section) if section is not None else []

    def size(self, rel: str, doc: fmt.Doc, heading: str = "") -> int:
        """The size that the limits are about."""
        if rel == paths.INBOX:
            section = doc.section(heading or self.heading)
            return len("\n".join(doc.body[n] for n in doc.lines(section))) if section else 0
        if _always(rel):
            return len("\n".join(fmt.view(doc)))
        return len("\n".join(doc.body).strip())

    def limit(self, rel: str) -> tuple[int, int] | None:
        """(when it should be tidied, how much it can hold)."""
        limits = self.limits
        name = rel.rsplit("/", 1)[-1]
        if rel.startswith("projects/") and name == paths.OLD_NOTES:
            return None
        if rel == paths.PROFILE:
            soft = limits.profile_chars
        elif rel == paths.RULES:
            soft = RULES_CHARS
        elif rel == paths.INBOX:
            soft = INBOX_CHARS
        elif _always(rel):
            soft = limits.project_chars
        else:
            soft = limits.file_chars
            return soft, min(soft * 3 // 2, limits.reply_chars * 4 // 5)
        return soft, soft * 3 // 2

    # The lock and the history

    @contextlib.contextmanager
    def locked(self) -> Iterator[None]:
        """The lock for something the user does; UlakError when another process keeps it."""
        if not self._lock.acquire(homes.LOCK_TIMEOUT_S):
            raise UlakError("Memory is busy; try again.")
        try:
            yield
        finally:
            self._lock.release()

    def close_group(self) -> None:
        """Commit what the reply wrote since the last call, and let go of the lock."""
        if not self._lock.held:
            return
        entries, self._group = self._group, []
        try:
            if entries and self.history.git is not None:
                self._commit(entries)
        finally:
            self._lock.release()

    def _commit(self, entries: list[Entry]) -> None:
        if not self.history.exists:
            for text in self.history.set_up():
                self.notify(text)
            return
        why = self.history.health() or self.history.commit_group(
            entries, session=self.session, turn=self.turn, project=self.slug or ""
        )
        if why:
            self._marks.append(f"not saved in history: {why}")
            if not self._warned:
                self._warned = True
                self.notify(messages.BROKEN_GIT.format(why=why))

    # One reply

    def begin_reply(
        self,
        turn: str,
        actions: Sequence[Action],
        problems: Sequence[ParseProblem] = (),
        *,
        unfenced: bool = False,
    ) -> None:
        self.turn = turn
        self.entries: list[Entry] = []
        self._group: list[Entry] = []
        self._writes = 0
        self._marks: list[str] = []
        self._stays: set[tuple[str, str]] = set()
        self._moves = any(self._takes_from_store(action) for action in actions)
        # Where a write was not done: a DROP of moved lines after it would lose them.
        broken = [
            p.block_index
            for p in problems
            if p.block_index and re.match(r"block \d+ \((?:MEM|NOTE)\b", p.message)
        ]
        self._failed_at = min(broken, default=None)
        if unfenced:
            self._marks.append("from a reply without its block fence; check it")

    def _takes_from_store(self, action: Action) -> bool:
        if not isinstance(action, MemoryCommand) or action.sub != "DROP":
            return False
        try:
            return _is_store(self._target(action.mem_path, write=True).rel)
        except Refusal:
            return False

    def end_reply(self) -> str:
        """What the reply changed, for the user; "" when it was nothing."""
        self.close_group()
        entries = sorted(self.entries, key=lambda e: not e.rel.startswith("core/"))
        notes = list(dict.fromkeys(self._marks))
        if not entries:
            notes = [n for n in notes if n.startswith(("skipped", "kept in"))]
            return "\n".join(["memory: nothing changed", *notes]) if notes else ""
        names = ", ".join(dict.fromkeys(self.shown(e.rel) for e in entries))
        count = len(entries)
        lines = [f"memory: {count} change{'' if count == 1 else 's'} ({names})"]
        for entry in entries[:SUMMARY_LINES]:
            marks = f" ({'; '.join(entry.marks)})" if entry.marks else ""
            shown = Entry(entry.sub, self.shown(entry.rel), entry.sign, entry.text)
            lines.append(shown.line() + marks)
        if count > SUMMARY_LINES:
            lines.append(f"+{count - SUMMARY_LINES} more")
        return "\n".join([*lines, *notes])

    # Commands

    def run(self, action: MemoryCommand) -> ActionResult:
        """Carry out a command. What a READ of a file brings is put in by the text builder."""
        if action.sub == "FIND":
            return self._guarded(action, lambda: self._find(action.words))
        if action.sub == "READ":
            return self._read(action)
        return self._write(action, action.sub, action.mem_path, lambda: self._change(action))

    def note(self, action: SaveNote) -> ActionResult:
        """NOTE, the older command: a line of the project's notes."""
        where = f"project/{paths.PROJECT_FILE}"
        if not action.forget:
            as_add = MemoryCommand(
                sub="ADD", mem_path=where, section="notes", words=action.text,
                unescaped=action.unescaped,
            )  # fmt: skip
            return self._write(action, "ADD", where, lambda: self._change(as_add))

        def forget() -> str:
            drop = MemoryCommand(sub="DROP", mem_path=where, words=action.text)
            try:
                return self._change(drop)
            except Refusal as error:
                old = f"projects/{self.slug}/{paths.OLD_NOTES}"
                if error.code != "R-NOLINE" or not self.slug or self.load(old) is None:
                    raise
                return self._change(MemoryCommand(sub="DROP", mem_path=old, words=action.text))

        return self._write(action, "DROP", where, forget)

    def refuse(self, action: Action, error: Refusal) -> ActionResult:
        """A command that does not get here because of what it holds."""
        if is_memory_write(action):
            at = action.block_index
            self._failed_at = at if self._failed_at is None else min(self._failed_at, at)
        return refused(action, error)

    def _guarded(self, action: Action, work: Callable[[], tuple[str, str]]) -> ActionResult:
        try:
            if not self.enabled:
                raise Refusal("R-OFF")
            summary, detail = work()
        except Refusal as error:
            return refused(action, error)
        return ActionResult(action, "ok", summary, detail)

    def _write(
        self, action: Action, sub: str, raw: str, work: Callable[[], str]
    ) -> ActionResult:
        self._writes += 1
        before = len(self.entries)
        try:
            if not self.enabled:
                raise Refusal("R-OFF")
            if self._writes > MAX_WRITES:
                raise Refusal("S-TOOMANY")
            return ActionResult(action, "ok", work())
        except Refusal as error:
            at = action.block_index
            self._failed_at = at if self._failed_at is None else min(self._failed_at, at)
            if error.code == "S-MOVEKEPT":
                self._marks.append("kept in inbox.md: a line moved from it was refused")
            if error.status == "refused" and len(self.entries) == before:
                key = f"{sub} {self._named(raw)} {error.code}"
                times = self.refusals[key] = self.refusals.get(key, 0) + 1
                if times > MAX_REFUSALS:
                    self._marks.append("skipped: refused 3 times")
                    return ActionResult(action, "ok", messages.NOT_DONE)
            return refused(action, error)
        except (OSError, fileops.FileOpError) as error:
            self._failed_at = action.block_index if self._failed_at is None else self._failed_at
            why = getattr(error, "strerror", None) or str(error)
            return refused(action, Refusal("F-DISK", path=raw, why=why))

    def _named(self, raw: str) -> str:
        try:
            return self._target(raw, write=False).rel or raw
        except Refusal:
            return search.fold(raw)

    def _target(self, raw: str, *, write: bool) -> paths.Target:
        return paths.resolve(raw, project=self.slug, slugs=self.slugs(), write=write)

    def _change(self, cmd: MemoryCommand) -> str:
        """Carry out a write; what came of it. Raises Refusal."""
        target = self._target(f"{cmd.mem_path}#{cmd.section}", write=True)
        if cmd.sub == "CHANGE" and not any(map(guard.clean_line, cmd.lines)):
            raise Refusal("R-CHANGENEEDS")
        rel, section, also = target.rel, target.section, ""
        if not rel:  # project/ in a folder that has none
            if cmd.sub == "NEW" or (cmd.sub == "ADD" and fmt.heading_key(section) == "status"):
                self._failed_at = cmd.block_index if self._failed_at is None else self._failed_at
                return messages.NOT_KEPT_HERE
            rel, section, also = paths.INBOX, "", "no project"
        if not self._lock.acquire(homes.LOCK_TIMEOUT_S):
            raise Refusal("F-BUSY")
        doc = self.load(rel)
        if doc is not None and doc.broken:
            raise Refusal("R-BROKEN", path=self.shown(rel))
        if rel.startswith("core/") and self._moves and cmd.sub in ("ADD", "CHANGE"):
            raise Refusal("R-COREMOVE")
        if cmd.sub == "ADD":
            said = self._add(cmd, rel, section, doc, no_project=bool(also))
        elif cmd.sub == "NEW":
            said = self._new(cmd, rel, doc)
        else:
            if doc is None:
                raise self._no_file(rel)
            work = {"CHANGE": self._change_line, "DROP": self._drop, "REWRITE": self._rewrite}
            said = work[cmd.sub](cmd, rel, doc)
        return f"{said} (named it {self.shown(rel)})" if target.renamed else said

    def _no_file(self, rel: str) -> Refusal:
        names = [self.shown(file.rel) for file in self.files() if self.visible(file.rel)]
        close = difflib.get_close_matches(self.shown(rel), names, n=3)
        return Refusal("R-NOFILE", more=f"; close names: {', '.join(close)}" if close else "")

    def _save(
        self, cmd: MemoryCommand, rel: str, doc: fmt.Doc, sign: str, texts: Sequence[str],
        marks: Sequence[str] = (),
    ) -> None:  # fmt: skip
        doc.touch()
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        fileops.atomic_write_bytes(path, doc.encode())
        every = [cmd.mem_path, cmd.section, cmd.words, *cmd.lines]
        if cmd.unescaped:
            marks = (*marks, "entities decoded")
        elif any(guard.ENTITY.search(text) for text in every):
            marks = (*marks, "entity kept as written")
        made = [Entry(cmd.sub, rel, sign, text, tuple(marks)) for text in texts]
        self._group += made
        self.entries += made

    def _check_size(
        self, rel: str, old: fmt.Doc | None, new: fmt.Doc, heading: str = ""
    ) -> str:
        """Refusal when a file grows beyond what it can hold; a remark when it is long."""
        limit = self.limit(rel)
        if limit is None:
            return ""
        before = self.size(rel, old, heading) if old is not None else 0
        after = self.size(rel, new, heading)
        if after <= before:
            return ""
        if after > limit[1]:
            raise Refusal("R-HARD", path=self.shown(rel), n=after, m=limit[1])
        if after > limit[0]:
            return f" (over its size of {limit[0]:,}; tidy it when the task allows)"
        return ""

    def _fact(self, text: str) -> str:
        """A line as it is kept, checked; "" for nothing."""
        text = guard.clean_line(text)
        if text:
            guard.check_form(text)
            guard.check_length(text, self.limits.line_chars)
            guard.check_secret(text, self.redactor)
        return text

    def _add(
        self, cmd: MemoryCommand, rel: str, section: str, doc: fmt.Doc | None, *, no_project: bool
    ) -> str:
        made = doc is None
        doc = doc.copy() if doc is not None else fmt.Doc([], [])
        other = ""
        heading = self.heading if rel == paths.INBOX else ""
        if rel == paths.INBOX and section:
            key = fmt.heading_key(section)
            if key != fmt.heading_key(self.heading):
                if key not in self.slugs():
                    raise Refusal("R-NOHEADING", x=key)
                heading = other = key
        if rel == paths.INBOX:
            section = heading
            if doc.section(heading) is None:
                if doc.body and doc.body[-1].strip():
                    doc.body.append("")
                doc.body.append(f"## {heading}")
        kept: list[str] = []
        there = ""
        remark = ""
        refusal: tuple[int, Refusal] | None = None
        given = [text for text in (cmd.words, *cmd.lines) if text.strip()]
        for number, raw in enumerate(given, 1):
            try:
                text = self._fact(raw)
                if not text:
                    continue
                mine = doc.section(heading) if rel == paths.INBOX else None
                old = guard.texts(doc, doc.lines(mine))
                same = next((o for o in old if guard.same_key(o) == guard.same_key(text)), None)
                if same is not None:
                    self._stays.add((rel, guard.same_key(same)))
                    there = there or messages.THERE
                    continue
                like = guard.like_it(text, old)
                if like is not None:
                    self._stays.add((rel, guard.same_key(like)))
                    there = f'ok, not kept: a line like it is there already: "{fmt.short(like, 60)}"'
                    continue
                grown = doc.copy()
                sorted_later = rel == paths.INBOX
                grown.add(fmt.fact(text, self._day(text, rel)), section, as_is=sorted_later)
                if not sorted_later:  # a project may be named `status`
                    grown.trim_status()
                remark = self._check_size(rel, doc, grown, heading) or remark
                doc = grown
                kept.append(text)
            except Refusal as error:
                refusal = refusal or (number, error)
        if kept:
            if made and self.is_full(len(doc.encode())):
                raise Refusal("R-FULL")
            self._save(cmd, rel, doc, "+", kept)
        if refusal is not None:
            number, error = refusal
            if len(given) > 1:
                error.args = (f"line {number}: {error}; kept {len(kept)} lines",)
            raise error
        if not kept:
            return there or messages.THERE
        if other:
            return f"ok, kept in inbox.md#{other} for that project"
        if no_project:
            return f"ok, kept in inbox.md#{self.heading}; this folder has no project"
        name = self.shown(rel)
        if made:
            return f"ok, made {name} and kept it{remark}"
        lines = f"{len(kept)} lines " if len(kept) > 1 else ""
        return f"ok, kept {lines}in {name}{remark}"

    def _day(self, text: str, rel: str) -> str:
        """Today, or the date the same line has where it is moved from."""
        key = search.fold(text)
        sources = [paths.INBOX]
        if self.slug:
            base = f"projects/{self.slug}/"
            sources += [base + paths.OLD_NOTES, base + paths.PROJECT_FILE]
        for source in sources:
            doc = self.load(source) if source != rel else None
            if doc is None:
                continue
            for n in self.inbox_lines(doc) if source == paths.INBOX else doc.lines():
                day, old = fmt.split_fact(doc.body[n])
                if day and search.fold(old) == key:
                    return day
        return fmt.today()

    def _candidates(self, rel: str, doc: fmt.Doc) -> list[int]:
        return self.inbox_lines(doc) if rel == paths.INBOX else doc.lines()

    def _locate(self, rel: str, doc: fmt.Doc, words: str) -> int:
        """The one line that has `words`."""
        wanted = search.fold(guard.clean_line(words))
        if len(wanted) < 3:
            raise Refusal("R-FEWWORDS")
        at = self._candidates(rel, doc)
        found = _having(doc, at, wanted)
        if len(found) == 1:
            return found[0]
        if found:
            raise Refusal("R-MANYLINES", n=len(found), more=_shown_lines(doc, found))
        if rel == paths.INBOX and _having(doc, doc.lines(), wanted):
            raise Refusal("R-OTHERHEADING", heading=self.heading)
        raise Refusal("R-NOLINE", more=_shown_lines(doc, at))

    def _change_line(self, cmd: MemoryCommand, rel: str, doc: fmt.Doc) -> str:
        new = [line for line in cmd.lines if guard.clean_line(line)]
        if len(new) > 1:
            raise Refusal("R-CHANGEONE")
        at = self._locate(rel, doc, cmd.words)
        text = self._fact(new[0])
        old = fmt.split_fact(doc.body[at])[1]
        others = [n for n in self._candidates(rel, doc) if n != at]
        if guard.same_key(text) in map(guard.same_key, guard.texts(doc, others)):
            raise Refusal("R-SAMEOTHER")
        changed = doc.copy()
        changed.body[at] = fmt.fact(text, fmt.today())
        remark = self._check_size(rel, doc, changed)
        self._save(cmd, rel, changed, "~", [text])
        return f'ok, changed "{fmt.short(old, 60)}"{remark}'

    def _drop(self, cmd: MemoryCommand, rel: str, doc: fmt.Doc) -> str:
        if _is_store(rel) and self._failed_at is not None:
            if self._failed_at <= cmd.block_index:
                raise Refusal("S-MOVEKEPT")
        doc = doc.copy()
        gone: list[str] = []
        stays = 0
        refusal: tuple[str, Refusal] | None = None
        groups = [words for words in (cmd.words, *cmd.lines) if words.strip()]
        for words in groups:
            try:
                at = self._locate(rel, doc, words)
            except Refusal as error:
                refusal = refusal or (words, error)
                continue
            text = fmt.split_fact(doc.body[at])[1]
            if (rel, guard.same_key(text)) in self._stays:
                stays += 1
                continue
            del doc.body[at]
            gone.append(text)
        if gone:
            self._save(cmd, rel, doc, "-", gone)
        if refusal is not None:
            words, error = refusal
            if len(groups) > 1:
                first, _, rest = str(error).partition("\n")
                said = f"{fmt.short(words.strip(), 60)}: {first}; dropped {len(gone)} lines"
                error.args = (f"{said}\n{rest}" if rest else said,)
            raise error
        if not gone:
            if not stays:
                raise Refusal("R-FEWWORDS")
            return messages.STAYS
        if len(gone) > 1:
            return f"ok, dropped {len(gone)} lines"
        return f'ok, dropped "{fmt.short(gone[0], 60)}"'

    def _new(self, cmd: MemoryCommand, rel: str, doc: fmt.Doc | None) -> str:
        about = guard.clean_line(" ".join((cmd.words, *cmd.lines)))
        if not 3 <= len(about) <= fmt.MAX_DESCRIPTION:
            raise Refusal("R-DESC")
        guard.check_secret(about, self.redactor)
        made = doc is None
        doc = doc.copy() if doc is not None else fmt.Doc([], [])
        doc.set("description", about)
        if made and self.is_full(len(doc.encode())):
            raise Refusal("R-FULL")
        self._save(cmd, rel, doc, "", [f"{'made' if made else 'description'}: {about}"])
        return f"ok, made {self.shown(rel)}" if made else "ok, its description changed"

    def _rewrite(self, cmd: MemoryCommand, rel: str, doc: fmt.Doc) -> str:
        if rel in (paths.RULES, paths.INBOX):
            raise Refusal("R-NOREWRITE", path=rel)
        lines = [line.rstrip() for line in cmd.lines]
        while lines and not lines[0].strip():
            del lines[0]
        new = doc.copy()
        if lines and lines[0] == "---" and "---" in lines[1:]:
            end = lines.index("---", 1)
            about = fmt.Doc(lines[1:end]).get("description")
            if 3 <= len(about) <= fmt.MAX_DESCRIPTION:
                guard.check_secret(about, self.redactor)
                new.set("description", about)
            lines = lines[end + 1 :]
        days: dict[str, str] = {}
        for n in doc.lines():
            day, text = fmt.split_fact(doc.body[n])
            days.setdefault(search.fold(text), day)
        had_heads = any(fmt.is_heading(line) for line in doc.body)
        had_facts = any(fmt.is_fact(line) for line in doc.body)
        heads = facts = bullets = 0
        new.body = []
        for number, line in enumerate(lines, 1):
            marks = len(line) - len(line.lstrip("#"))
            if 2 <= marks <= 4 and line[marks : marks + 1] == " ":
                heads += 1
                if new.body:
                    new.body.append("")
                new.body.append(f"## {line[marks:].strip()}")
                continue
            try:
                text = self._fact(line)
            except Refusal as error:
                raise Refusal("R-REWRITELINE", n=number, why=error) from error
            if text:
                facts += 1
                bullets += line.lstrip().startswith("- ")
                day = days.get(search.fold(text)) or fmt.today()
                new.body.append(fmt.fact(text, day))
        if (had_heads and not heads) or (had_facts and not bullets):
            raise Refusal("R-REWRITEHEADS")
        remark = self._check_size(rel, doc, new)
        was, size = self.size(rel, doc), self.size(rel, new)
        count = f"{facts} lines (was {len(doc.lines())})"
        marks_ = ("much shorter",) if was > OLD_NOTES_FOLDS and size * 4 < was else ()
        self._save(cmd, rel, new, "", [f"rewritten, {count}"], marks_)
        return f"ok, {count}{remark}"

    # Reading

    def visible(self, rel: str) -> bool:
        """Whether a file shows without being asked for by its project."""
        return not rel.startswith("projects/") or (
            self.slug is not None and rel.startswith(f"projects/{self.slug}/")
        )

    def _folder(self, raw: str) -> str | None:
        """The folder a READ or FIND names, "" for all of memory; None when it is a file."""
        text = paths.tidy(paths.split_section(raw)[0])
        if not text:
            return ""
        full = paths.expand(text, self.slug)
        if full is None:
            if text.rstrip("/") == "project" or text.endswith("/"):
                raise Refusal("R-NOPROJECT")
            return None
        full = full.rstrip("/")
        is_named = text.endswith("/") or full in paths.FOLDERS or full == f"projects/{self.slug}"
        if not is_named:
            return None
        if ".." in full.split("/"):
            raise Refusal("R-BADNAME", path=text)
        folder = full
        if not paths.check_place(self.root, folder).is_dir():
            folder = "/".join(paths.clean_name(part) for part in full.split("/"))
        if folder.split("/")[0] not in paths.FOLDERS:
            raise Refusal("R-NOFOLDER", x=folder.split("/")[0])
        if folder.startswith("projects/") and folder.split("/")[1] not in self.slugs():
            raise Refusal("R-NOPROJECTSLUG", slug=folder.split("/")[1])
        return folder + "/"

    def _read(self, action: MemoryCommand) -> ActionResult:
        found = action

        def work() -> tuple[str, str]:
            nonlocal found
            folder = self._folder(action.mem_path)
            if folder is not None:
                return self._list(folder)
            rel = self.readable(action.mem_path)
            part = action.words.split()[0] if action.words.split() else ""
            number = int(part) if part.isdigit() and len(part) < 6 else 0
            found = MemoryCommand(
                action.block_index, sub="READ", mem_path=self.shown(rel),
                words=str(number) if number else "",
            )  # fmt: skip
            return "", ""

        result = self._guarded(action, work)
        if result.status != "ok" or result.summary:
            return result
        return ActionResult(found, "ok", "")

    def readable(self, raw: str) -> str:
        """The existing file a READ names, also one whose name breaks the rules."""
        text = paths.tidy(paths.split_section(raw)[0])
        full = paths.expand(text, self.slug)
        if full is None:
            raise Refusal("R-NOPROJECT")
        if full and ".." not in full.split("/"):
            for rel in (full, f"{full}.md"):
                if rel.endswith(".md") and paths.check_place(self.root, rel).is_file():
                    return rel
        rel = self._target(raw, write=False).rel
        if not paths.check_place(self.root, rel).is_file():
            raise self._no_file(rel)
        return rel

    def read_lines(self, rel: str) -> list[str]:
        """What a READ of a file shows."""
        doc = self.load(rel)
        if doc is None:
            raise Refusal("R-NOFILE")
        if rel == paths.INBOX:
            lines = [doc.body[n] for n in self.inbox_lines(doc)]
            hidden = len(doc.lines()) - len(lines)
            out = [f"## {self.heading}", *lines] if lines else ["(no lines for this chat)"]
            return out + ([f"({hidden} lines for other projects not shown)"] if hidden else [])
        head = [f"description: {doc.described()}"]
        if doc.get("updated"):
            head.append(f"updated: {doc.get('updated')}")
        return head + [line.rstrip() for line in doc.body if line.strip()]

    def updated(self, rel: str) -> str:
        doc = self.load(rel)
        return doc.get("updated") if doc is not None else ""

    def _list(self, folder: str) -> tuple[str, str]:
        files = self.files()
        if folder == "":
            return "memory", "\n".join(self._top(files))
        if folder == "projects/":
            others = len(self.slugs() - {self.slug})
            mine = [f"projects/{self.slug}/ is project/"] if self.slug else []
            return "projects", "\n".join([*mine, f"{others} others"])
        below = [file for file in files if file.rel.startswith(folder)]
        below.sort(key=lambda file: (file.updated, file.rel), reverse=True)
        out: list[str] = []
        size = 0
        for file in below:
            line = (
                f"{file.rel[len(folder) :]}  {len(file.doc.lines())} lines  "
                f"{file.updated or '-'}  {file.doc.described()}"
            )
            size += len(line) + 1
            if len(out) >= LISTED_FILES or size > LISTED_CHARS:
                out.append(f"(and {len(below) - len(out)} more; MEM FIND {folder} <words>)")
                break
            out.append(line)
        count = f"{len(below)} file{'' if len(below) == 1 else 's'}"
        return count, "\n".join(out)

    def _top(self, files: Sequence[File]) -> list[str]:
        out: list[str] = []
        for folder in paths.FOLDERS:
            if folder == "projects":
                continue
            below = [file for file in files if file.rel.startswith(f"{folder}/")]
            last = max((file.updated for file in below), default="") or "-"
            count = f"{len(below)} file{'' if len(below) == 1 else 's'}"
            out.append(f"{folder}/ {count}, last change {last}")
        if self.slug:
            base = f"projects/{self.slug}/"
            names = [file.rel[len(base) :] for file in files if file.rel.startswith(base)]
            out.append(f"project/ (= {base}): {', '.join(names) or 'no files'}")
        others = len(self.slugs() - {self.slug})
        if others:
            out.append(f"projects: {others} others")
        inbox = next((file.doc for file in files if file.rel == paths.INBOX), None)
        if inbox is not None:
            out.append(f"inbox.md: {len(self.inbox_lines(inbox))} lines to sort")
        return out

    def _find(self, query: str) -> tuple[str, str]:
        first, _, rest = query.strip().partition(" ")
        folder = self._folder(first) if first.endswith("/") else None
        words = rest if folder is not None else query
        every: list[search.Line] = []
        scope: list[search.Line] = []
        hidden: list[search.Line] = []
        heads: dict[str, tuple[str, ...]] = {}
        for file in self.files():
            head = heads[file.rel] = self._header_words(file)
            mine = set(self.inbox_lines(file.doc)) if file.rel == paths.INBOX else None
            for section in file.doc.sections():
                about = search.tokens(section.heading or "")
                for n in file.doc.lines(section):
                    text = file.doc.body[n].rstrip()
                    line = search.Line(
                        file.rel, text, (*search.tokens(text), *about, *head)
                    )
                    every.append(line)
                    if folder:
                        if file.rel.startswith(folder):
                            scope.append(line)
                    elif self.visible(file.rel) and (mine is None or n in mine):
                        scope.append(line)
                    else:
                        hidden.append(line)
        hits, wanted = search.rank(words, every, scope)
        if not wanted:
            raise Refusal("R-NOWORDS")
        unseen = len(search.rank(words, every, hidden)[0]) if hidden else 0
        other = f" ({unseen} lines in other projects not shown)" if unseen else ""
        by_file: dict[str, list[str]] = {}
        for hit in hits[: search.MAX_LINES]:
            by_file.setdefault(hit.line.path, []).append(hit.line.text)
        named = [
            rel
            for rel, head in heads.items()
            if rel not in by_file
            and (rel.startswith(folder) if folder else self.visible(rel))
            and any(search.same_word(word, h) for word in wanted for h in head)
            and not any(hit.line.path == rel for hit in hits)
        ][: search.MAX_NAMED_FILES]
        if not by_file and not named:
            where = folder or "<folder>/"
            return f"nothing matches; try other words, or MEM READ {where}{other}", ""
        out: list[str] = []
        size = count = 0
        more = len(hits) > search.MAX_LINES
        for rel, texts in by_file.items():
            head_line = f"`{self.shown(rel)}`"
            for at, text in enumerate(texts):
                new = [head_line, text] if at == 0 else [text]
                size += sum(len(line) + 1 for line in new)
                if size > search.MAX_CHARS:
                    more = True
                    break
                out += new
                count += 1
        out += [f"`{self.shown(rel)}` by its name" for rel in named]
        if more:
            out.append("(more lines match; give more words)")
        files = len(by_file) + len(named)
        said = f"{count} line{'' if count == 1 else 's'} in {files} file{'' if files == 1 else 's'}"
        return said + other, "\n".join(out)

    def _header_words(self, file: File) -> tuple[str, ...]:
        """The words of a file's name, twice, and of its description."""
        stem = file.rel.rsplit("/", 1)[-1].removesuffix(".md")
        words = search.tokens(stem) * 2 + search.tokens(file.doc.get("description"))
        if self.project is not None and file.rel == f"projects/{self.slug}/{paths.PROJECT_FILE}":
            words += search.tokens(self.project.name) * 2
        return tuple(words)


def refused(action: Action, error: Refusal) -> ActionResult:
    status = error.status
    assert status in ("refused", "skipped", "failed")
    return ActionResult(action, status, "", str(error), code=error.code)  # type: ignore[arg-type]


def _always(rel: str) -> bool:
    """Whether a file goes along with every chat (of its project)."""
    parts = rel.split("/")
    return rel in (paths.PROFILE, paths.RULES) or (
        len(parts) == 3 and parts[0] == "projects" and parts[2] == paths.PROJECT_FILE
    )


def _is_store(rel: str) -> bool:
    """Whether lines only wait in this file to be moved."""
    return rel == paths.INBOX or (
        rel.startswith("projects/") and rel.endswith(f"/{paths.OLD_NOTES}")
    )


def _having(doc: fmt.Doc, at: Sequence[int], wanted: str) -> list[int]:
    """The lines that are `wanted`, else those that hold it, else those with all its words."""
    texts = {n: search.fold(fmt.split_fact(doc.body[n])[1]) for n in at}
    found = [n for n, text in texts.items() if text == wanted]
    found = found or [n for n, text in texts.items() if wanted in text]
    if found:
        return found
    words = search.tokens(wanted)
    if not words:
        return []
    return [
        n
        for n, text in texts.items()
        if all(any(search.same_word(w, t) for t in search.tokens(text)) for w in words)
    ]


def _shown_lines(doc: fmt.Doc, at: Sequence[int]) -> str:
    return "".join(
        f"\n- {fmt.short(fmt.split_fact(doc.body[n])[1], 80)}" for n in at[:SHOWN_LINES]
    )

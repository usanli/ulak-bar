"""The texts ulak writes for the model.

The chat keeps the context, so ulak says things once. The first text of a
chat (`first`) introduces ulak, lists the commands and describes the project
with a dense map. Every later text (`following`) holds what the last reply
asked for: one line per command, with the content or output below it, a
short list of the commands, and the user's message last. The rules come
again in full when the model broke one, and every `RULES_EVERY` texts.

A text is a list of sections, because one that is too long for a message is
cut into parts, between sections where that is possible (`split_parts`).
Everything from the folder is redacted, and gets the `@@` escape, before it
enters a section.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from ulak.core import prompts
from ulak.core.config import Config
from ulak.core.context.dense import dense_map
from ulak.core.context.ledger import Ledger
from ulak.core.context.outlines import language_of
from ulak.core.context.parts import Part, is_code, parts
from ulak.core.context.repo_map import MapEntry, RepoMap, clean
from ulak.core.documents import is_document
from ulak.core.edit.matcher import escape_at_line
from ulak.core.gitinfo import GitInfo
from ulak.core.memory import messages as memory_messages
from ulak.core.memory import render
from ulak.core.memory.history import note as undo_note
from ulak.core.memory.store import MemoryStore
from ulak.core.project import test_commands
from ulak.core.redact.redactor import PLACEHOLDER_RE, Redactor
from ulak.core.session import SessionState
from ulak.core.textfile import MAX_WHOLE_READ_BYTES, TextFile, TextFileStore
from ulak.core.types import (
    WRITE_ACTIONS,
    Action,
    ActionResult,
    CheckProject,
    EditFile,
    FindInFiles,
    Finish,
    ListTree,
    MemoryCommand,
    Mode,
    PolicyRefusal,
    ReadFile,
    ReportProgress,
    RunCommand,
    SaveNote,
    ToolSpec,
    UlakError,
)
from ulak.tools import ToolRegistry

# The commands and rules come again in full with every so many texts of a chat.
RULES_EVERY = 20
# The dense map takes at most this much of the first text.
MAX_MAP_CHARS = 30_000
# With memory the map gets at least this much; the text takes more messages then.
MAP_FLOOR = 2_000
# As much is enough when that keeps the text in one message.
MAP_ONE = 600
# The header of a part, and what cutting between sections leaves empty in one.
PART_HEADER = 100
PART_LOSS = 300
# Project instructions (AGENTS.md) in the first text; the rest is one READ away.
MAX_INSTRUCTIONS_CHARS = 12_000
INSTRUCTIONS_FALLBACKS = (".github/copilot-instructions.md",)
# Characters of a message that READs leave free for what comes after them.
READ_RESERVE = 2_000
# The list of what a long file holds takes at most this part of the room.
CONTENTS_SHARE = 3
# The beginning sent with such a list is at most this part of a message.
BEGINNING_SHARE = 5
# The beginning of a memory command that names it in a result.
MAX_NOTE_SHOWN = 60
# How many files a line about changed files names.
MAX_NAMED = 12
MAX_OUTLINE_ENTRIES = 300
# After a failed command: this many places of project files named in its
# output, with this many lines around each.
MAX_ERROR_PLACES = 3
ERROR_LINES_AROUND = 8
# The ledger's mark for a file of which the model has no line as it is now: it
# got the outline, or was told that the file changed.
OUTLINE_PARTIAL = (0, 0)
MESSAGE_HEADING = "## My message"

# A parser problem of a memory command.
_MEMORY_PROBLEM = re.compile(r"block \d+ \((?:MEM|NOTE)\b")
_BACKTICKS = re.compile(r"`+")
# "src/a.py:12", "src/a.py(12", and Python's 'File "src/a.py", line 12'.
_PLACE = re.compile(
    r'File "(?P<quoted>[^"\n]+)", line (?P<line>\d{1,7})'
    r"|(?P<path>[\w@.+~/\\-]*[\w-]\.[A-Za-z]\w{0,9})[:(](?P<at>\d{1,7})"
)
_LEVEL_LINE = re.compile(r"hunk (?P<number>\d+): level \d(?:, (?P<note>.*))?")
_COUNT_LEAD = re.compile(r"\d+ (?:hunk|line|new line)s?\b(?: \(\d+ already applied\))?(?:; )?")
_STATUS: Mapping[str, str] = {
    "already_applied": "nothing to do, the file already reads like that",
    "needs_confirmation": "not run",
}


@dataclass
class Text:
    """One text for the model, and what has to be remembered about it."""

    sections: list[str] = field(default_factory=list)
    # What the model gets to see of files: path -> (sha256, range or None for all of it).
    files: dict[str, tuple[str, tuple[int, int] | None]] = field(default_factory=dict)
    # Files named as changed since the model saw them, with their hash now
    # ("" for a deleted one). They are named once per change.
    stale: dict[str, str] = field(default_factory=dict)
    # label -> redaction rule -> count
    redacted: dict[str, dict[str, int]] = field(default_factory=dict)
    # Labels that hold a secret while `[redact] mode` is block: the text must not go out.
    blocked: list[str] = field(default_factory=list)
    # For the user: something of the project that could not go along.
    warnings: list[str] = field(default_factory=list)
    # Whether the model is told to ask about the user for the memory.
    asks_profile: bool = False

    @property
    def size(self) -> int:
        return sum(len(section) + 2 for section in self.sections)

    def redactions(self) -> list[str]:
        """One line per place that values were redacted in."""
        lines = []
        for label, rules in self.redacted.items():
            total = sum(rules.values())
            names = ", ".join(f"rule {rule}" for rule in rules)
            lines.append(f"redacted {total} value{'' if total == 1 else 's'} in {label} ({names})")
        return lines


def fenced(body: str, info: str = "") -> str:
    """`body` in a backtick fence longer than any run of backticks in it, at least four."""
    fence = "`" * max(4, 1 + max((len(run) for run in _BACKTICKS.findall(body)), default=0))
    return f"{fence}{info}\n{body}\n{fence}" if body else f"{fence}{info}\n{fence}"


def escape_content(text: str) -> str:
    """The `@@` escape on every line of `text`."""
    return "\n".join(escape_at_line(line) for line in text.split("\n"))


def argument(action: Action) -> str:
    """What a command names after its verb."""
    if isinstance(action, ReadFile):
        lines = action.line_range
        if action.part:
            return f"{action.path} {action.part}"
        return action.path if lines is None else f"{action.path} {lines[0]}-{lines[1]}"
    if isinstance(action, FindInFiles):
        return f"{action.scope} {action.pattern}"
    if isinstance(action, ListTree):
        return action.path if action.depth is None else f"{action.path} {action.depth}"
    if isinstance(action, RunCommand):
        first, *more = action.command.splitlines() or [""]
        first = " ".join(first.split())
        return f"{first} ... ({len(more) + 1} lines)" if more else first
    if isinstance(action, SaveNote):
        text = _beginning(action.text)
        return f"forget {text}" if action.forget else text
    if isinstance(action, MemoryCommand):
        return _beginning(" ".join(f"{action.sub} {action.mem_path} {action.words}".split()))
    return "" if isinstance(action, (Finish, CheckProject, ReportProgress)) else action.path


def _beginning(text: str) -> str:
    return text if len(text) <= MAX_NOTE_SHOWN else text[:MAX_NOTE_SHOWN] + "..."


class TextBuilder:
    """Writes the texts of one session; reads files through the policy and the redactor."""

    def __init__(
        self,
        root: Path,
        config: Config,
        ledger: Ledger,
        redactor: Redactor,
        files: TextFileStore,
        repo_map: RepoMap,
        registry: ToolRegistry,
        *,
        reply_chars: int,
        max_chars: int,
        git: GitInfo | None = None,
        memory: MemoryStore | None = None,
    ) -> None:
        self.root = Path(root)
        self.config = config
        self.ledger = ledger
        self.redactor = redactor
        self.files = files
        self.repo_map = repo_map
        self.registry = registry
        self.reply_chars = reply_chars
        self.max_chars = max_chars
        self.git = git
        self.memory = memory if memory is not None and memory.enabled else None

    # The two kinds of text

    def first(
        self,
        state: SessionState,
        turn_id: str,
        *,
        message: str,
        changed: Sequence[str] = (),
    ) -> Text:
        """The first text of a chat. `changed`: what earlier chats of the session changed."""
        text = Text()
        mode = state.mode
        project = self._safe(text, self.root.name or str(self.root), "the folder name")
        text.sections = [
            prompts.render(
                "first",
                turn_id=turn_id,
                session_id=state.session_id,
                mode=mode,
                project=project,
                example=self._example(mode, turn_id),
            ),
            f"## Commands\n{self._rules(mode, turn_id)}",
        ]
        if self.memory is not None:
            text.sections.append(render.guide(self.memory.limits.line_chars, turn_id))
        text.sections.append(f"## Mode\n{self._mode(mode)}")
        if self.memory is not None:
            render.take_note(self.memory)  # about the chat before; this one starts from the files
            text.sections.append(self._held(text, self.memory))
        entries, truncated = self.repo_map.entries()
        recent = self._recent()
        text.sections.append(
            "## Project\n" + self._safe(text, self._project(state, entries, recent), "the project")
        )
        instructions = self._instructions(text)
        if instructions:
            text.sections.append(instructions)
        earlier = self._earlier(text, state, changed)
        last = f"{MESSAGE_HEADING}\n{message}"

        def whole(room: int) -> list[str]:
            """All sections, with a map of at most `room` characters."""
            shown = dense_map(entries, recent, max(min(MAX_MAP_CHARS, room), 0), truncated)
            if not shown:
                return [*text.sections, *earlier, last]
            shown = escape_content(self._safe(text, shown, "the file list"))
            files = (
                "## Files\nA folder per block, a file per line: name, number of lines, what it "
                f"defines (... when there is more).\n\n{shown}"
            )
            return [*text.sections, files, *earlier, last]

        if self.memory is None:
            room = self.max_chars - text.size - sum(len(s) + 2 for s in earlier) - len(last) - 200
            text.sections = whole(room)
        else:
            text.sections = self._fitted(whole, len(join([*text.sections, *earlier, last])))
        return text

    def _fitted(self, whole: Callable[[int], list[str]], size: int) -> list[str]:
        """The sections with the map that fills the messages the rest needs anyway.

        `size` is the length of the text without the map. Memory is never cut,
        so with it a text may take more than one message.
        """
        each = max(self.max_chars - PART_HEADER, 1)
        count = 1
        while True:
            floor = MAP_ONE if count == 1 else MAP_FLOOR
            spare = count * (each - PART_LOSS) - size
            if spare >= floor or each <= PART_LOSS:
                break
            count += 1
        budget = min(MAX_MAP_CHARS, max(spare, floor))
        sections = whole(budget)
        for _ in range(3):
            try:
                made = split_parts(sections, self.max_chars, "t1")
            except ValueError:
                break  # the relay says what is wrong
            if len(made) <= count or budget <= floor:
                break
            budget = max(budget - sum(map(len, made[count:])) - PART_LOSS, floor)
            sections = whole(budget)
        return sections

    def _held(self, text: Text, memory: MemoryStore) -> str:
        """What memory holds, and what should be tidied there."""
        held = render.holds(memory)
        for label, rules in held.redacted.items():
            text.redacted[label] = dict(rules)
        text.warnings += held.warnings
        text.asks_profile = held.asks_profile
        return escape_content(held.text)

    def following(
        self,
        state: SessionState,
        turn_id: str,
        *,
        problems: Sequence[str] = (),
        message: str | None = None,
    ) -> Text:
        """A later text of a chat: the results of the last reply, or the user's next message."""
        text = Text()
        mode = state.mode
        changed_mode = state.chat_mode is not None and state.chat_mode != mode
        title = f"# ulak {turn_id}"
        if changed_mode:
            title += f" (session {state.session_id}, mode {mode})"
        other = [p for p in problems if not _MEMORY_PROBLEM.match(p)]
        broken = bool(other) or any(
            isinstance(r.action, WRITE_ACTIONS) and r.status == "refused"
            for r in state.pending_results
        )
        end = [escape_content(self._redact(problem)) for problem in problems]
        if changed_mode:
            end.append(self._mode(mode))
        reads_memory = any(
            isinstance(r.action, MemoryCommand) and r.action.sub == "READ" and r.status == "ok"
            for r in state.pending_results
        )
        end += self._about_memory(
            state,
            wrong=len(other) < len(problems),
            later=message is not None or reads_memory or changed_mode,
        )
        due = state.rules_repeat_pending or state.chat_turns % RULES_EVERY == 0
        # Put off when what was read needs the room.
        state.rules_repeat_pending = due and reads_memory and not (changed_mode or broken)
        if changed_mode or broken or (due and not reads_memory):
            end.append(f"## Commands\n{self._rules(mode, turn_id)}")
        else:
            name = "short_change" if self._changes(mode) else "short_look"
            name += "" if self.memory is not None else "_nomem"
            end.append(prompts.render(name, turn_id=turn_id, reply_chars=f"{self.reply_chars:,}"))
        if message is not None:
            end.append(f"{MESSAGE_HEADING}\n{message}")
        # What is read has to fit into this one message, together with its end.
        reserve = min(READ_RESERVE, self.max_chars // 5) + sum(len(s) + 2 for s in end)
        room = max(self.max_chars - reserve, self.max_chars // 3)
        text.sections = self._results(text, state.pending_results, mode, room)
        changed = self._changed_since_seen(text)
        if changed:
            text.sections.append(changed)
        text.sections.extend(end)
        text.sections[0] = f"{title}\n\n{text.sections[0]}"
        return text

    def _about_memory(self, state: SessionState, *, wrong: bool, later: bool) -> list[str]:
        """What a later text says about memory itself.

        `wrong`: a memory command could not be read. `later`: this text has no
        room for the guide, or may not be seen by the user.
        """
        memory = self.memory
        if memory is None:
            return []
        out: list[str] = []
        undone = undo_note(render.take_note(memory))
        if undone:
            out.append(escape_content(self._redact(undone)))
        wrong = wrong or any(r.code in memory_messages.FORM_CODES for r in state.pending_results)
        if wrong:
            out.append("The memory commands:\n" + render.commands(memory.limits.line_chars))
        due = state.chat_turns % RULES_EVERY == RULES_EVERY // 2
        if due or state.memory_repeat_pending:
            state.memory_repeat_pending = later
            if not later:
                out.append(render.again(memory.limits.line_chars))
        return out

    def record(self, text: Text, turn_id: str) -> None:
        """Remember which files the model has now seen, and how much of them."""
        for path, sha in text.stale.items():
            self.ledger.record(path, sha, turn_id, OUTLINE_PARTIAL)
        for path, (sha, part) in text.files.items():
            seen = self.ledger.seen(path)
            if part is not None and seen is not None and seen.sha256 == sha:
                if seen.partial is None:
                    continue  # it has the whole file already
            self.ledger.record(path, sha, turn_id, part)

    def results_text(self, results: Sequence[ActionResult], mode: Mode) -> str:
        """The results as a text holds them, for the log."""
        return "\n\n".join(self._results(Text(), results, mode, self.max_chars))

    # Rules

    def _changes(self, mode: Mode) -> bool:
        return any(spec.action_type in WRITE_ACTIONS for spec in self.registry.for_mode(mode))

    def _example(self, mode: Mode, turn_id: str) -> str:
        name = "example_change" if self._changes(mode) else "example_look"
        return prompts.render(name, turn_id=turn_id)

    def _listed(self, mode: Mode) -> list[ToolSpec]:
        """The commands named to the model. DONE says what changed, so it is not
        for a mode that changes nothing, where ulak still accepts it."""
        specs = [
            spec
            for spec in self.registry.for_mode(mode)
            if spec.listed and (self.memory is not None or spec.action_type is not MemoryCommand)
        ]
        return [s for s in specs if self._changes(mode) or s.action_type is not Finish]

    def _rules(self, mode: Mode, turn_id: str) -> str:
        parts = [
            prompts.render(
                "rules", verbs=prompts.verb_list(self._listed(mode)), turn_id=turn_id
            )
        ]
        if self._changes(mode):
            parts.append(prompts.render("rules_change"))
        parts.append(prompts.render("rules_end", reply_chars=f"{self.reply_chars:,}"))
        return "\n".join(parts)

    def _mode(self, mode: Mode) -> str:
        text = prompts.render(f"mode_{mode}")
        if self.memory is None:
            text = text.replace(", except MEM.", ".")
        if not self._changes(mode):
            return text
        checks = self.config.checks
        if checks:
            named = _ticked([check.cmd for check in checks])
            text += (
                f" After a reply that changes files ulak runs {self._redact(named)} by itself "
                "and I paste the outcome, so leave out RUN and CHECK for that."
            )
            return text
        tests = test_commands(self.root)
        if tests:
            text += (
                f" CHECK runs the project's tests ({self._redact(_ticked(tests))}): put it after your "
                "changes, before DONE."
            )
        return text

    # The project

    def _project(
        self, state: SessionState, entries: Sequence[MapEntry], recent: Mapping[str, int]
    ) -> str:
        languages: dict[str, int] = {}
        for entry in entries:
            if entry.language is not None and entry.language not in ("markdown", "yaml", "toml"):
                languages[entry.language] = languages.get(entry.language, 0) + 1
        lines = []
        if languages:
            most = sorted(languages.items(), key=lambda item: (-item[1], item[0]))[:5]
            lines.append(
                "- Languages: "
                + ", ".join(f"{name} ({n} file{'' if n == 1 else 's'})" for name, n in most)
            )
        shell = (self.config.commands.shell or "").strip()
        if shell in ("", "auto"):
            windows = "cmd.exe on Windows (dir, type, findstr; no ls, cat or grep)"
            shell = windows if sys.platform == "win32" else "/bin/sh"
            system = {"darwin": " on macOS", "linux": " on Linux"}.get(sys.platform, "")
            shell += system
        lines.append(f"- Commands run in the project folder with {shell}")
        tests = test_commands(self.root)
        if tests:
            lines.append("- Tests, as far as ulak can tell: " + _ticked(tests))
        folders = sorted(
            {
                entry.path[: match.end() - 1]
                for entry in entries
                if (match := re.match(r"(?:[^/]+/)*?(?:tests?|Tests|spec|__tests__)/", entry.path))
            }
        )
        if folders:
            lines.append("- Test folders: " + _named(folders, "folder", limit=5))
        known = {entry.path for entry in entries}
        hot = [path for path in sorted(recent, key=lambda p: -recent[p]) if path in known]
        if hot:
            lines.append("- Changed most in the last commits: " + ", ".join(hot[:8]))
        baseline = state.baseline
        if baseline is not None and baseline.files:
            names = [clean(entry.path) for entry in baseline.files]
            lines.append(
                "- I had uncommitted changes here before this chat; they are mine, keep them: "
                + _named(names, "file", more=baseline.more)
            )
        return "\n".join(lines)

    def _recent(self) -> dict[str, int]:
        return self.git.recent_files() if self.git is not None else {}

    def _instructions(self, text: Text) -> str:
        """The project's own instructions for assistants, cut to `MAX_INSTRUCTIONS_CHARS`."""
        for name in dict.fromkeys((self.config.core.instructions_file, *INSTRUCTIONS_FALLBACKS)):
            if not name:
                continue
            try:
                found = self.files.read(name)
            except FileNotFoundError:
                continue
            except (UlakError, OSError) as error:
                text.warnings.append(f"{name} could not be sent along: {error}")
                continue
            if found.kind in ("binary", "unsupported") or not any(found.lines):
                continue
            # Redacted whole before the cut, which could split a secret.
            body = escape_content(self._note(text, "\n".join(found.lines), found.path)).strip("\n")
            head = f"## The project's instructions ({found.path})\nHow this project does things:"
            if len(body) > MAX_INSTRUCTIONS_CHARS:
                body = body[: body.rfind("\n", 0, MAX_INSTRUCTIONS_CHARS) + 1].rstrip("\n")
                head = f"{head[:-1]}; this is the beginning, READ the file for the rest:"
            return f"{head}\n\n{body}"
        return ""

    def _earlier(self, text: Text, state: SessionState, changed: Sequence[str]) -> list[str]:
        """What a new chat has to know about the ones before it in this session."""
        if state.turns_total == 0:
            return []
        lines = ["## So far", "We worked on this in an earlier chat, which you cannot see."]
        if changed:
            named = _named(changed, "file")
            lines.append(self._safe(text, f"Changed there: {named}.", "the file list"))
        sections = ["\n".join(lines)]
        results = self._results(text, state.pending_results, state.mode, self.max_chars // 2)
        if results:
            sections[0] += "\nIts last commands, and what came of them:"
            sections.extend(results)
        return sections

    # Results

    def _results(
        self, text: Text, results: Sequence[ActionResult], mode: Mode, room: int
    ) -> list[str]:
        """One section per command; those without content share one."""
        sections: list[str] = []
        joined = False
        for result in results:
            if isinstance(result.action, Finish):
                continue
            section = self._result(text, result, mode, room - sum(len(s) + 2 for s in sections))
            alone = "\n" in section
            if joined and not alone:
                sections[-1] += f"\n{section}"
            else:
                sections.append(section)
            joined = not alone
        return sections

    def _result(self, text: Text, result: ActionResult, mode: Mode, room: int) -> str:
        action = result.action
        spec = next((s for s in self.registry.all() if s.action_type is type(action)), None)
        verb = spec.verb if spec is not None else type(action).__name__.upper()
        head = f"{verb} {argument(action)}".rstrip()
        if isinstance(action, ReadFile) and result.status == "ok":
            return f"{head}: {self._file(text, action, result.detail, room - len(head))}"
        if (
            isinstance(action, MemoryCommand)
            and action.sub == "READ"
            and result.status == "ok"
            and not result.summary
        ):
            return f"{head}: {self._memory_file(text, action, room - len(head))}"
        summary = " ".join(result.summary.split())
        detail = result.detail.strip("\n")
        if result.status == "applied":
            status = "ok"
            rest = _COUNT_LEAD.sub("", summary, count=1)
            if rest:
                status += f"; {rest}"
            detail = _without_levels(detail)
        elif result.status == "ok":
            status = summary or "ok"
        elif result.status == "not_allowed_in_mode":
            status, detail = f"not allowed in {mode} mode", ""
        else:
            status = _STATUS.get(result.status, result.status.replace("_", " "))
            if summary:
                # "refused by user", "refused, not_found"
                status += f" {summary}" if summary.startswith("by user") else f", {summary}"
            if detail and "\n" not in detail and len(detail) <= 300:
                status, detail = f"{status}: {detail}", ""
            elif isinstance(action, (MemoryCommand, SaveNote)):
                why, _, detail = detail.partition("\n")
                status += f": {why}"
        line = f"{head}: {escape_content(status)}"
        if not detail:
            return line
        # The matcher has escaped the file lines in what it says about an EDIT.
        body = detail if isinstance(action, EditFile) else escape_content(detail)
        section = f"{line}\n{fenced(body)}"
        if isinstance(action, (RunCommand, CheckProject)) and result.exit_code not in (None, 0):
            section += self._error_places(text, result.detail)
        return section

    def _memory_file(self, text: Text, action: MemoryCommand, room: int) -> str:
        """The rest of a MEM READ's line, and the file, or the part of it asked for."""
        memory = self.memory
        if memory is None:
            return "memory is off in the settings"
        try:
            rel = memory.readable(action.mem_path)
            lines = memory.read_lines(rel)
            updated = memory.updated(rel)
        except (UlakError, OSError) as error:
            return f"cannot be read: {self._redact(str(error))}"
        content = self._note(text, "\n".join(lines), f"/<memory>/{rel}")
        count = sum(1 for line in lines if line.startswith("- "))
        said = f"{count} line{'' if count == 1 else 's'}"
        if updated:
            said += f", updated {updated}"
        body = escape_content(content)
        number = int(action.words or 0)
        if not number and len(body) + 200 <= room:
            return f"{said}\n{fenced(body)}"
        # Parts of one size whatever the room is, so that their numbers stay.
        every = _memory_parts(body, self.max_chars - self.max_chars // 5 - 1_500)
        number = number or 1
        if number > len(every):
            return f"refused: {memory_messages.TEXTS['R-NOPART'].format(n=len(every))}"
        part = every[number - 1]
        if len(part) + 200 > room:
            return "not sent, there is no room left in this text; MEM READ it again"
        if len(every) > 1:
            said += f", part {number} of {len(every)}"
        found = f"{said}\n{fenced(part)}"
        if number < len(every):
            found += f"\nGo on with `@@ MEM READ {action.mem_path} {number + 1}`."
        return found

    def _file(self, text: Text, action: ReadFile, note: str, room: int) -> str:
        """The rest of a READ's line, and the file or the lines asked for."""
        try:
            found = self._read(text, action, room)
        except FileNotFoundError:
            return "it is gone now"
        except (UlakError, OSError, ValueError) as error:
            return f"cannot be read: {self._redact(str(error))}"
        return f"{found}\n{self._redact(note)}" if note else found

    def _read(self, text: Text, action: ReadFile, room: int) -> str:
        """What a READ brings, in at most about `room` characters.

        What does not fit is not cut off silently: the text says which lines
        it holds, what the file consists of, and the command that goes on.
        """
        resolved = self.files.policy.resolve(action.path)
        path = resolved.rel
        whole = action.line_range is None
        document = is_document(path)
        if whole and not document and resolved.abs.stat().st_size > max(
            4 * self.files.max_chars + 4, MAX_WHOLE_READ_BYTES
        ):
            return "far too long to send; READ the lines you need, or FIND in it"
        file = self.files.read_shown(path)
        if file.kind in ("binary", "unsupported"):
            return f"not a text file ({file.kind})"
        path, lines, total = file.path, file.lines, len(file.lines)
        count = f"{total:,} line{'' if total == 1 else 's'}{' of Markdown' if document else ''}"
        info = "" if document else language_of(path, lines[0] if lines else "") or ""
        if whole and path in text.files and text.files[path][1] is None:
            return "see above"
        if total == 0:
            self._saw(text, path, file.sha256, None)
            return "there is no text in it; scans and pictures are not read" if document else "empty file"
        start, end = action.line_range or (1, total)
        if start > total:
            return f"it has only {count} now"
        end = min(end, total)
        size = sum(len(line) + 1 for line in lines[start - 1 : end])
        fits = size + 200 <= room and not (whole and file.kind == "too_large")
        if fits and whole:
            self._saw(text, path, file.sha256, None)
            body = escape_content(self._note(text, "\n".join(lines), path))
            return f"{count}\n{fenced(body, info)}"
        if fits:
            return self._lines(text, file, start, end, info)
        alone = self.max_chars - min(READ_RESERVE, self.max_chars // 5) - 800
        if text.files and size <= min(alone, self.files.max_chars):
            return "not sent, there is no room left in this text; READ it again"
        if room < min(3000, self.max_chars // 3):
            return "not sent, there is no room left in this text; READ it again"
        found = f"{count}, too long to send whole" if whole else f"{end - start + 1:,} lines"
        if whole:
            listed = self._contents(text, path, lines, room // CONTENTS_SHARE)
            if listed:
                found += f". It holds:\n{listed}"
                # Who has the list picks a part; the beginning is only a taste then.
                room = min(room - len(listed), max(self.max_chars // BEGINNING_SHARE, 3000))
            if listed and is_code(path, lines):
                self._saw(text, path, file.sha256, OUTLINE_PARTIAL)
                return f"{found}\nREAD the parts you need, by name or by lines."
        last, used = start - 1, 300
        while last < end and used + len(lines[last]) + 1 <= room:
            used += len(lines[last]) + 1
            last += 1
        if last < start:
            body = escape_content(self._note(text, lines[start - 1], path)[: room - 300])
            return f"line {start} alone is too long; its beginning:\n{fenced(body)}"
        rest = f"`@@ READ {_quoted(path)} {last + 1}-{end}`"
        by = "READ the part you need by its title" if whole and listed else "FIND what you need in it"
        return (
            f"{found}{'' if whole else ', too long for one text'}\n"
            f"The beginning, {self._lines(text, file, start, last, info)}\n"
            f"The rest did not fit. Go on with {rest}, or {by}."
        )

    def _lines(self, text: Text, file: TextFile, start: int, end: int, info: str) -> str:
        body, start, end = self._range(text, file.lines, start, end, file.path)
        self._saw(text, file.path, file.sha256, (start, end))
        shown = f"lines {start} to {end} of {len(file.lines):,}"
        return f"{shown}\n{fenced(escape_content(body), info)}"

    def _contents(self, text: Text, path: str, lines: Sequence[str], room: int) -> str:
        """What a long file holds, a line per part; only some of them when all are too many."""
        every = parts(path, lines)
        if len(every) < 2 and not is_code(path, lines):
            return ""
        shown = every
        most = min(MAX_OUTLINE_ENTRIES, room // 30)
        if len(every) > most > 0:
            outer: list[Part] = []
            for part in every:
                if not outer or part.start > outer[-1].end:
                    outer.append(part)
            if len(outer) < 2:
                outer = every
            shown = outer[:: -(-len(outer) // most)]
        out: list[str] = []
        size = 0
        for part in shown:
            line = f"{part.start}-{part.end} {part.entry[:120]}"
            size += len(line) + 1
            if size > room:
                break
            out.append(line)
        if len(out) < len(every) and out:
            out.append(f"(and {len(every) - len(out)} more in between)")
        return fenced(escape_content(self._note(text, "\n".join(out), path))) if out else ""

    def _saw(self, text: Text, path: str, sha: str, part: tuple[int, int] | None) -> None:
        if path not in text.files or text.files[path][1] is not None:
            text.files[path] = (sha, part)

    def _range(
        self, text: Text, lines: Sequence[str], start: int, end: int, path: str
    ) -> tuple[str, int, int]:
        """Lines `start` to `end`, redacted as part of the whole file; the lines really sent.

        Redacting only the cut-out lines would miss a value the range cuts
        through (a private key whose BEGIN line is outside). So the whole
        file is redacted first, the range is widened to whole values, and the
        widened lines are redacted again, which gives the same placeholders.
        """
        whole = self.redactor.redact("\n".join(lines), path).text
        first, last, number = start, end, 1
        for line in whole.split("\n"):
            extra = 0
            if "__REDACTED_" in line:
                for match in PLACEHOLDER_RE.finditer(line):
                    extra += self.redactor.restore(match.group()).text.count("\n")
            if number + extra >= start and number <= end:
                first, last = min(first, number), max(last, number + extra)
            number += extra + 1
        if number - 1 != len(lines):
            # The file itself holds a placeholder of a multi-line value: the
            # line numbers are off, so the whole file goes rather than a cut value.
            first, last = 1, len(lines)
        return self._note(text, "\n".join(lines[first - 1 : last]), path), first, last

    def _error_places(self, text: Text, output: str) -> str:
        """The lines of project files a failed command's output names, unless already seen."""
        shown = ""
        places: dict[str, tuple[int, int]] = {}
        # The last places are the nearest to the error.
        for match in reversed(list(_PLACE.finditer(output))):
            raw, number = match["quoted"] or match["path"], int(match["line"] or match["at"])
            if raw.startswith(str(self.root)):
                raw = raw[len(str(self.root)) :].lstrip("/\\")
            try:
                rel = self.files.policy.resolve(raw).rel
                if rel in places or self.repo_map.rules.is_ignored(rel, False).ignored:
                    continue
                seen = self.ledger.seen(rel)
                sha = self.files.sha256_of(rel)
                known = seen is not None and seen.partial is None and seen.sha256 == sha
                if sha is None or known or (rel in text.files and text.files[rel][1] is None):
                    continue
            except (PolicyRefusal, UlakError, OSError, ValueError):
                continue
            places[rel] = (max(number - ERROR_LINES_AROUND, 1), number + ERROR_LINES_AROUND)
            if len(places) == MAX_ERROR_PLACES:
                break
        for rel, lines in places.items():
            action = ReadFile(path=rel, line_range=lines)
            try:
                found = self._read(text, action, self.max_chars)
            except (UlakError, OSError, ValueError):
                continue
            if "\n" in found:
                shown += f"\n{rel}, named in that output, {found}"
        return shown

    def _changed_since_seen(self, text: Text) -> str:
        """A line about files that changed on the computer after the model saw them."""
        for path in self.ledger.paths():
            if path in text.files:
                continue
            try:
                sha = self.files.sha256_of(path) or ""
            except (UlakError, OSError):
                continue
            if self.ledger.changed_since_seen(path, sha):
                text.stale[path] = sha
        if not text.stale:
            return ""
        named = self._redact(_named(text.stale, "file"))
        return f"Not as you last saw them any more, READ before you EDIT: {named}"

    # Redaction

    def _note(self, text: Text, content: str, label: str) -> str:
        """`content` of the file `label` redacted, with what was found noted in `text`."""
        result = self.redactor.redact(content, label)
        rules = text.redacted.setdefault(label, {}) if result.hits else {}
        for rule, count in result.hits:
            rules[rule] = rules.get(rule, 0) + count
        if result.blocked and label not in text.blocked:
            text.blocked.append(label)
        return result.text

    def _safe(self, text: Text, content: str, label: str) -> str:
        """As `_note`, for something ulak wrote about the folder (names of files, for example)."""
        result = self.redactor.redact(content, f"/<{label}>")
        if result.blocked and label not in text.blocked:
            text.blocked.append(label)
        return result.text

    def _redact(self, content: str) -> str:
        return self.redactor.redact(content, "/<ulak>").text


def _ticked(commands: Iterable[str]) -> str:
    return ", ".join(f"`{' '.join(command.split())}`" for command in commands)


def _quoted(path: str) -> str:
    return f'"{path}"' if " " in path else path


def _named(names: Iterable[str], noun: str, *, limit: int = MAX_NAMED, more: int = 0) -> str:
    """`a, b and 3 more files`."""
    listed = list(names)
    more += max(len(listed) - limit, 0)
    shown = ", ".join(listed[:limit])
    return f"{shown} and {more} more {noun}{'' if more == 1 else 's'}" if more else shown


def _without_levels(detail: str) -> str:
    """What an applied EDIT has to say besides how each hunk matched."""
    kept = []
    for line in detail.split("\n"):
        match = _LEVEL_LINE.fullmatch(line)
        if match is None:
            kept.append(line)
        elif match["note"]:
            kept.append(f"change {match['number']}: {match['note']}")
    return "\n".join(kept).strip("\n")


def _memory_parts(body: str, size: int) -> list[str]:
    """`body` in parts of at most about `size`, cut at line ends, before a heading if one is near."""
    out: list[str] = []
    lines: list[str] = []
    used = 0
    for line in body.split("\n"):
        if lines and used + len(line) + 1 > max(size, 500):
            heads = [n for n, one in enumerate(lines) if one.startswith("## ")]
            cut = heads[-1] if heads and heads[-1] > len(lines) // 2 else len(lines)
            out.append("\n".join(lines[:cut]))
            lines = lines[cut:]
            used = sum(len(one) + 1 for one in lines)
        lines.append(line)
        used += len(line) + 1
    return [*out, "\n".join(lines)]


# Parts


def join(sections: Sequence[str]) -> str:
    return "\n\n".join(sections) + "\n"


def split_parts(sections: Sequence[str], max_chars: int, turn_id: str) -> list[str]:
    """The text in messages of at most `max_chars`; one that fits stays as it is.

    Each part starts with a header that says how many there are, and only
    the last asks for a reply. A section that is longer than a part is cut at
    line ends, with its code fence closed and opened again; a single line
    that is longer than a part is cut too. ValueError when `max_chars` leaves
    no room below the header.
    """
    text = join(sections)
    if len(text) <= max_chars:
        return [text]
    header = max(
        len(prompts.render(name, turn_id=turn_id, index="9999", count="9999"))
        for name in ("part", "last_part")
    )
    room = max_chars - header - 3
    if room < 100:
        raise ValueError(f"{max_chars:,} characters leave no room for a text")
    bodies: list[str] = []
    for section in sections:
        for piece in _pieces(section, room):
            if bodies and len(bodies[-1]) + 2 + len(piece) <= room:
                bodies[-1] += f"\n\n{piece}"
            else:
                bodies.append(piece)
    count = len(bodies)
    parts = []
    for index, body in enumerate(bodies, 1):
        name = "last_part" if index == count else "part"
        head = prompts.render(name, turn_id=turn_id, index=str(index), count=str(count))
        parts.append(f"{head}\n\n{body}\n")
    return parts


def _pieces(section: str, room: int) -> list[str]:
    if len(section) <= room:
        return [section]
    pieces: list[str] = []
    lines: list[str] = []
    size = 0
    fence = ""  # the opening line of the fence the current line is in

    def close() -> None:
        nonlocal lines, size
        end = [fence.rstrip(_INFO)] if fence else []
        pieces.append("\n".join([*lines, *end]))
        lines = [fence] if fence else []
        size = len(fence) + 1 if fence else 0

    for whole in section.split("\n"):
        limit = room - 2 * (len(fence) + 1)
        for start in range(0, max(len(whole), 1), max(limit, 1)):
            line = whole[start : start + max(limit, 1)]
            if lines and size + len(line) + 1 + (len(fence) + 1) > room:
                close()
            lines.append(line)
            size += len(line) + 1
        if fence:
            if whole == fence.rstrip(_INFO):
                fence = ""
        elif re.fullmatch(r"`{4,}[\w+-]*", whole):
            fence = whole
    if lines:
        pieces.append("\n".join(lines))
    return pieces


_INFO = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_+-"

__all__ = [
    "OUTLINE_PARTIAL",
    "Text",
    "TextBuilder",
    "argument",
    "escape_content",
    "fenced",
    "join",
    "split_parts",
]

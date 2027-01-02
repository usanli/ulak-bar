"""ToolContext: everything a verb handler may use.

Handlers never print. This module defines no SPEC, so tool discovery skips it.

The command runner writes `run-<k>.txt` into the directory of the turn whose
reply is being applied, and that directory changes every
turn. The context therefore keeps one runner per turn: the composition root
builds a context once with `make_runner`, and the step machine calls
`for_turn(turn_id)` before it applies a reply, which returns a copy whose
runner writes into `turns/<turn_id>/` and keeps every other setting.

Helpers shared by the handlers: `redact` (every summary and detail goes
through it), `result` (an ActionResult with summary and detail redacted),
`withhold_blocked`, `repository_files` (the file list for close-path
suggestions) and `with_close_paths`.

Block mode (`[redact] mode = "block"`) forbids even placeholders
in what is sent. A handler's text that held a detected secret would reach
the builder as placeholders only, which the builder's own redaction no
longer counts as hits, so the builder could not block it. `redact` and
`withhold_blocked` therefore replace such a text with `WITHHELD` here: a
text that holds a placeholder the session map knows (one this redaction
made, or one the runner or the Applier made earlier) is never returned in
block mode.
"""

from __future__ import annotations

import dataclasses
import difflib
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from ulak.core.exec.runner import CommandRunner
from ulak.core.memory.paths import FOLDERS, INBOX
from ulak.core.session import TURNS_DIR
from ulak.core.types import Action, ActionResult, PolicyRefusal, Status, UlakError

if TYPE_CHECKING:
    from ulak.core.config import Config
    from ulak.core.context.ledger import Ledger
    from ulak.core.context.repo_map import RepoMap
    from ulak.core.gitinfo import GitInfo
    from ulak.core.memory.store import MemoryStore
    from ulak.core.policy import Policies
    from ulak.core.redact.redactor import Redactor
    from ulak.core.session import Session
    from ulak.core.textfile import TextFileStore

__all__ = [
    "CLOSE_PATHS",
    "RESULT_ORIGIN",
    "WITHHELD",
    "ToolContext",
    "make_runner",
    "memory_hint",
    "with_close_paths",
]

# The redaction origin of handler output. The leading `/` makes it absolute,
# so `[redact] allow_paths` never exempts a result (as runner.OUTPUT_ORIGIN).
RESULT_ORIGIN = "/<tool result>"

# How many close paths a refusal lists.
CLOSE_PATHS = 3

# What a summary or detail becomes in block mode when it holds a secret.
WITHHELD = "withheld: it contains a detected secret and [redact] mode is block"

_TURN_ID = re.compile(r"t[0-9]+")


@dataclass(frozen=True)
class ToolContext:
    root: Path
    config: Config
    policies: Policies  # path, command, mode
    session: Session
    redactor: Redactor
    files: TextFileStore
    runner: CommandRunner
    repo_map: RepoMap
    ledger: Ledger
    git: GitInfo | None
    confirm: Callable[[str], bool | None]  # None = non-interactive (cannot ask)
    memory: MemoryStore
    # Runs the project's checks, or its tests where it has none; set for CHECK.
    checks: Callable[[], Sequence[ActionResult]] = tuple

    def for_turn(self, turn_id: str) -> ToolContext:
        """A copy whose runner writes its output files into `turns/<turn_id>/`.

        Every other runner setting and every other field is kept. Raises
        ValueError for a turn id that is not `t<N>`.
        """
        if not _TURN_ID.fullmatch(turn_id):
            raise ValueError(f"not a turn id: {turn_id!r}")
        old = self.runner
        runner = CommandRunner(
            old.root,
            old.shell,
            old.timeout_s,
            old.env_overrides,
            old.env_passthrough,
            self.session.dir / TURNS_DIR / turn_id,
            old.redactor,
            output_max_chars=old.output_max_chars,
            output_filter=old.output_filter,
        )
        return dataclasses.replace(self, runner=runner)

    def redact(self, text: str) -> str:
        """`text` redacted for a result; `[redact] allow_paths` never exempts it.

        In block mode a text that holds a detected secret becomes WITHHELD.
        """
        return self.withhold_blocked(self.redactor.redact(text, RESULT_ORIGIN).text)

    def withhold_blocked(self, text: str) -> str:
        """`text`, or WITHHELD in block mode when it holds a known placeholder.

        A known placeholder is one the redactor's session map can restore:
        it stands for a detected secret, which block mode must not send even
        as a placeholder. Outside block mode `text` is returned
        unchanged.
        """
        redactor = self.redactor
        if not redactor.enabled or redactor.mode != "block" or "__REDACTED_" not in text:
            return text
        if redactor.restore(text).text == text:
            return text
        return WITHHELD

    def result(
        self,
        action: Action,
        status: Status,
        summary: str = "",
        detail: str = "",
        *,
        detail_ref: str | None = None,
        exit_code: int | None = None,
        duration_s: float | None = None,
    ) -> ActionResult:
        """An ActionResult whose summary and detail are redacted."""
        return ActionResult(
            action=action,
            status=status,
            summary=self.redact(summary),
            detail=self.redact(detail),
            detail_ref=detail_ref,
            exit_code=exit_code,
            duration_s=duration_s,
        )

    def repository_files(self) -> list[str]:
        """Files of the repository the model may name, for close-path suggestions.

        The walk of the repository map's ignore rules (`[context] max_files`
        at most), without the paths the path policy refuses (protected and
        secret files, reserved names) or rewrites. A root that cannot be
        listed gives no paths.
        """
        try:
            walked, _truncated = self.repo_map.rules.walk(self.root, self.config.context.max_files)
        except (OSError, UlakError):
            return []
        kept: list[str] = []
        for rel in walked:
            try:
                if self.policies.path.resolve(rel).rel == rel:
                    kept.append(rel)
            except PolicyRefusal:
                continue
        return kept


def make_runner(
    root: Path,
    config: Config,
    redactor: Redactor,
    output_dir: Path,
) -> CommandRunner:
    """The command runner from `[commands]`.
    """
    commands = config.commands
    return CommandRunner(
        root,
        commands.shell,
        float(commands.timeout),
        commands.env,
        commands.env_passthrough,
        output_dir,
        redactor,
        output_max_chars=commands.output_max_chars,
        output_filter=commands.output_filter,
    )


def with_close_paths(message: str, wanted: str, paths: Sequence[str]) -> str:
    """`message` plus the three paths closest to `wanted`.

    The same wording as the applier's refusals.
    """
    close = difflib.get_close_matches(wanted, list(paths), n=CLOSE_PATHS)
    if not close:
        return f"{message}; no similar path exists"
    return f"{message}; closest existing paths: {', '.join(close)}"


def memory_hint(path: str, verb: str, enabled: bool) -> str:
    """What to add when a file command names a path of memory that is not in the project."""
    if not enabled or path.replace("\\", "/").split("/")[0] not in (
        *FOLDERS, "project", INBOX
    ):  # fmt: skip
        return ""
    return f"; for memory, use @@ MEM {verb} {path}"

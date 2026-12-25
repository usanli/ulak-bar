"""The step machine: from a reply to the next text, one step at a time.

`StepMachine.tick()` looks at the state stored in the session's `state.json`,
does one step and writes the state (and its events) before it returns, so
the machine can be destroyed and rebuilt from disk between any two ticks:

- NEW: make the first text of the chat, AWAITING_REPLY.
- AWAITING_REPLY: take the reply (step_collect.py). One that must not be
  taken is a `WaitingForReply`. With parts left, the next part goes.
  Otherwise the reply is carried out (step_apply.py), the state is saved as
  APPLIED before anything else can go wrong, and step_decide.py says what
  follows: the next text, or the end of the user's message (IDLE).
- APPLIED: only what follows, after an interruption.
- IDLE: with a message of the user waiting, the text that carries it.
  Otherwise nothing.

`make_machine` builds the machine and everything it uses.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from ulak.core.context.ignore import IgnoreRules
from ulak.core.context.ledger import Ledger
from ulak.core.context.repo_map import RepoMap
from ulak.core.gitinfo import GitInfo
from ulak.core.policy import CommandPolicy, ModePolicy, PathPolicy, Policies
from ulak.core.protocol import Protocol
from ulak.core.redact.redactor import Redactor
from ulak.core.redact.rules import SECRET_FILE_PATTERNS
from ulak.core.relay import Relay, limit
from ulak.core.session import FINISHED_STATES, Session, StateName, ulak_dir
from ulak.core.step_apply import ApplyMixin
from ulak.core.step_collect import CollectMixin
from ulak.core.step_conversation import ConversationMixin
from ulak.core.step_decide import DecideMixin
from ulak.core.step_request import RequestMixin
from ulak.core.step_types import (
    REFUSALS_TO_STOP,
    REFUSALS_TO_WARN,
    REPEATED_REFUSAL,
    Applied,
    Finished,
    Prepared,
    Stopped,
    TickOutcome,
    UserIO,
    WaitingForReply,
)
from ulak.core.text import TextBuilder
from ulak.core.textfile import TextFileStore
from ulak.core.types import UlakError
from ulak.tools import ToolRegistry
from ulak.tools.context import ToolContext, make_runner

if TYPE_CHECKING:
    from ulak.core.config import ApprovalMode, Config
    from ulak.core.textfile import Eol

__all__ = [
    "REFUSALS_TO_STOP",
    "REFUSALS_TO_WARN",
    "REPEATED_REFUSAL",
    "Applied",
    "Finished",
    "Prepared",
    "StepMachine",
    "Stopped",
    "TickOutcome",
    "UserIO",
    "WaitingForReply",
    "make_machine",
]


class StepMachine(ConversationMixin, RequestMixin, CollectMixin, ApplyMixin, DecideMixin):
    """The persisted step machine; see the module docstring.

    `applied` holds the results of the reply the last tick carried out (None
    when it took none). `foreign_replies` maps the hash of a reply another
    session of the folder took to a label naming that session; such a reply
    is carried out only when the user says yes. The app fills it.
    """

    def __init__(
        self,
        session: Session,
        relay: Relay,
        tools: ToolRegistry,
        policies: Policies,
        texts: TextBuilder,
        redactor: Redactor,
        io: UserIO,
        context: ToolContext,
        approval: ApprovalMode,
    ) -> None:
        self.session = session
        self.relay = relay
        self.tools = tools
        self.policies = policies
        self.texts = texts
        self.redactor = redactor
        self.io = io
        self.context = context
        self.approval: ApprovalMode = approval
        self.applied: Applied | None = None
        self.foreign_replies: dict[str, str] = {}
        # Commands approved with "a" in an earlier process. They are stored
        # redacted (state.json never holds a secret in the clear) and
        # restored through the session map.
        policies.command.session_allow.update(
            redactor.restore(command).text for command in session.state.session_allow
        )
        self._persisted: StateName = session.state.state
        self._newline: Eol | None = None

    def tick(self) -> TickOutcome:
        """Advance the machine by one step; see the module docstring."""
        self.applied = None
        state = self.state
        if state.state in FINISHED_STATES:
            raise UlakError("that chat has ended")
        if state.state == "AWAITING_REPLY":
            return self._collect()
        if state.state == "APPLIED":
            return self._decide()
        if state.state == "IDLE" and not state.message_pending:
            return self._idle_outcome()
        return self._prepare()


def make_machine(root: Path, session: Session, config: Config, io: UserIO) -> StepMachine:
    """Build a StepMachine and everything it uses for `session` in `root`.

    The path policy, the ignore rules and the git helper use the never-send
    list plus `[redact] extra_secret_files`; the redactor keeps its map in
    the session (loaded here); the command policy gets the commands the
    session allowed earlier (restored through the map by the machine).
    """
    root = Path(root)
    secret_patterns = (*SECRET_FILE_PATTERNS, *config.redact.extra_secret_files)
    path_policy = PathPolicy(root, config.core.protected_paths, secret_patterns)
    files = TextFileStore(
        root, path_policy, config.files.fallback_encoding, config.context.max_file_chars
    )
    policies = Policies(
        path=path_policy,
        command=CommandPolicy(config.commands.allow, config.commands.always_confirm, set()),
        mode=ModePolicy(),
    )
    redactor = Redactor(
        enabled=config.redact.enabled,
        mode=config.redact.mode,
        disabled=config.redact.disable,
        allow_paths=config.redact.allow_paths,
        entropy=config.redact.entropy,
        map_path=session.redaction_map_path,
    )
    try:
        redactor.load()
    except ValueError as error:
        raise UlakError(
            f"session {session.id}: the redaction map cannot be read: {error}"
        ) from None
    rules = IgnoreRules.load(
        root,
        extra_excludes=config.context.exclude,
        ignore_file=config.core.ignore_file,
        secret_patterns=secret_patterns,
    )
    repo_map = RepoMap(
        root, rules, files, ulak_dir(root) / "cache" / "outlines.json", config.context.max_files
    )
    git = (
        GitInfo(root, secret_patterns=secret_patterns)
        if config.context.include_git_status
        else None
    )
    registry = ToolRegistry.discover()
    ledger = Ledger(session.state.ledger)
    max_chars = limit(config, "max_message_chars")
    texts = TextBuilder(
        root,
        config,
        ledger,
        redactor,
        files,
        repo_map,
        registry,
        reply_chars=limit(config, "max_reply_chars"),
        max_chars=max_chars,
        git=git,
    )
    context = ToolContext(
        root=root,
        config=config,
        policies=policies,
        session=session,
        redactor=redactor,
        files=files,
        runner=make_runner(root, config, redactor, session.dir),
        repo_map=repo_map,
        ledger=ledger,
        git=git,
        confirm=io.confirm,
    )
    return StepMachine(
        session,
        Relay(Protocol(registry.all()), max_chars),
        registry,
        policies,
        texts,
        redactor,
        io,
        context,
        config.commands.approval,
    )

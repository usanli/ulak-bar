"""The loop: a persisted step machine (DESIGN.md section 6, ADR 0003).

There is no blocking loop here. `StepMachine.tick()` looks at the state
stored in the session's `state.json`, does one step and writes the state
(and its events) before it returns, so the machine can be destroyed and
rebuilt from disk between any two ticks. The states are those of DESIGN.md
6.1; preparing, applying and checking are phases inside a tick and are never
persisted.

One tick, by state (DESIGN.md 6.2):

1. NEW: build the bootstrap request, send it, AWAITING_REPLY, `Prepared`.
2. AWAITING_REPLY: collect. Nothing new: `WaitingForReply`. A lost
   conversation: reset the chat and send a bootstrap in the same tick
   (with `prepare_next=False`: send nothing, return `BackendFailed`). Any
   other BackendError: state unchanged, `BackendFailed`. Parts left: place
   the next part (relay text with no sentinel line only after the user
   says yes; otherwise it is rejected as `no_sentinels`). WAITING, a
   reply for another turn, a duplicate and text without blocks are not
   consumed (the last two may be accepted by the user); content that is
   not consumed is never persisted, the `reply_rejected` event carries
   only the reason, the turn and a SHA-256.
   Otherwise the reply is logged (redacted) and applied; the state is
   saved as consumed (APPLIED) before anything in step 5 asks the user:
3. Apply: placeholders are restored in edit bodies only (DESIGN.md 11.5);
   a placeholder-shaped token anywhere else, known to the session map or
   not, refuses that action with `placeholder_outside_edit`. The mode policy, then the handler, decides
   each action in reply order; the write actions of the reply go to one
   Applier at the position of the first of them (per-file atomicity,
   DESIGN.md 7.4). A RUN that needs confirmation is asked at once or
   skipped with `needs_confirmation`; only ASK pauses the machine. With
   `[commands] approval = "auto"` (decision 0026) the machine answers yes
   itself to a RUN that needs confirmation, a DELETE under
   `confirm_delete` and a REWRITE above `confirm_rewrite_over`, and the
   result's detail says so; nothing else changes (a denied command, the
   path sandbox, the preview, the duplicate and blockless questions).
4. Checks run after a successful write in edit and auto mode.
5. Decide: dry run keeps AWAITING_REPLY for the same turn and records no
   reply hash; `prepare_next=False` stops in APPLIED; DONE finishes (auto
   mode overrules it while checks fail); a pending ASK is asked or ends the
   tick in NEEDS_USER; a block refused for the same reason in
   REFUSALS_TO_STOP (4) consumed replies in a row stops the session
   (decision 0031, R1), and the iteration and turn limits ask whether to
   go on (R1) and stop without an answer; in edit mode failing checks ask whether to
   go on; otherwise the next request is prepared and sent.
6. APPLIED: the decisions of step 5 from DONE on (without the edit-mode
   question, which `ulak next` answers), then the next request.
7. NEEDS_USER: ask the question; with an answer, the decisions of step 5
   after the question (the limits hold however late the answer comes).
8. DONE and STOPPED: return `Finished` or `Stopped` without side effects.
9. IDLE (conversation sessions, ADR 0029): with a user message waiting
   (`add_user_message`), prepare and send the request that carries it;
   otherwise return the `Finished` or `Stopped` that ended the last
   message, without side effects.

Repeated refusals (decision 0031). Each consumed reply records its refused
blocks in `SessionState.refused_blocks`: verb, path and reason (the parse
problem kind, or the reason of a refused write; paths compared by the file
they name), with the number of consumed replies in a row that refused a
block with that identity. From REFUSALS_TO_WARN (2) the next request
tells the model which block was refused how many times in a row and
that ulak stops at REFUSALS_TO_STOP; when a count reaches
REFUSALS_TO_STOP (4, fixed; owner decision R1), step 5 stops the session
instead of preparing another request: the reason starts with
REPEATED_REFUSAL, the results the next request would have carried are
written to `turns/<turn>/results.txt`, and a `refusal_repeated` event names
the blocks and the file. A reply in between that does not refuse the block
resets its count.

A conversation session (`SessionState.conversation`, created by the
interactive shell) does not end where step 5 ends a plain session: DONE,
`stop_when_checks_pass`, a repeated refusal and the iteration and turn
limits end the current user message instead. The state becomes IDLE, the
redaction map is kept, and the tick returns the same `Finished` or
`Stopped` as a plain session would. `add_user_message` records the next
message (redacted) and moves the limits so that they count per message;
the next request is an incremental one in the same chat whose task part
is the new message (`## Next request from the user`, turn.md), or the
bootstrap of a new chat with the message as its task when the chat was
reset. `end_conversation`
finishes the session (DONE from IDLE, STOPPED otherwise) and deletes the
redaction map through Session.finish.

`prepare_next=False` (`ulak apply`) never prepares or sends a new request:
from APPLIED it returns the pending `Applied`, from NEEDS_USER the
`NeedsUser` without asking, from NEW it raises UlakError (there is nothing
to consume), and a lost conversation only resets the chat. From
AWAITING_REPLY with parts left it still places the next part of the
current request (collection of the same turn, step 2).

`make_machine` is the composition root: it passes `[commands] approval` to
the machine (and logs an `approval_mode` event when it is "auto"), builds
the path, command and
mode policies (the never-send list plus `[redact] extra_secret_files`), the
redactor on the session's map, the ignore rules, the repository map, the
templates, the context builder, the tool registry with plugins and the
ToolContext. `drive` is the tick loop of `ulak go` (DESIGN.md 6.3).

The machine is split by step. This module keeps `StepMachine` with its
constructor and `tick`, the composition root and the driver, and
re-exports the public names of the modules that hold the rest:
step_types.py (outcomes, overrides, shared constants), step_core.py
(`MachineCore`: the shared attributes and persistence), step_conversation.py
(conversation sessions, rewind), step_request.py (step 1), step_collect.py
(step 2: collect), step_apply.py (steps 2 to 4: consume, apply, check),
step_decide.py (steps 5 to 7) and step_copy.py (`request_copy`).
`StepMachine` inherits one mixin from each step module.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Protocol, cast

from ulak.core.config import plain_replies
from ulak.core.context.builder import ContextBuilder
from ulak.core.context.ignore import IgnoreRules
from ulak.core.context.ledger import Ledger
from ulak.core.context.repo_map import RepoMap
from ulak.core.gitinfo import GitInfo
from ulak.core.policy import CommandPolicy, ModePolicy, PathPolicy, Policies
from ulak.core.prompts import Templates
from ulak.core.redact.redactor import Redactor
from ulak.core.redact.rules import SECRET_FILE_PATTERNS
from ulak.core.session import Session, StateName, ulak_dir
from ulak.core.step_apply import (
    AUTO_APPROVED,
    ApplyMixin,
)
from ulak.core.step_collect import CollectMixin, reply_hash
from ulak.core.step_conversation import (
    ConversationMixin,
    rewound_seqs,
)
from ulak.core.step_copy import request_copy
from ulak.core.step_decide import DecideMixin, turn_limits
from ulak.core.step_request import (
    RequestMixin,
    omitted_items,
    read_contents,
)
from ulak.core.step_types import (
    PLAN_FILE,
    REFUSALS_TO_STOP,
    REFUSALS_TO_WARN,
    REPEATED_REFUSAL,
    Applied,
    BackendFailed,
    Finished,
    NeedsUser,
    Prepared,
    Stopped,
    TickOutcome,
    TickOverrides,
    UserIO,
    WaitingForReply,
)
from ulak.core.textfile import TextFileStore
from ulak.core.types import UlakError
from ulak.tools import ToolRegistry
from ulak.tools.context import ToolContext, make_runner

if TYPE_CHECKING:
    from ulak.backends.base import Backend
    from ulak.core.config import ApprovalMode, Config
    from ulak.core.textfile import Eol

__all__ = [
    "AUTO_APPROVED",
    "PLAN_FILE",
    "REFUSALS_TO_STOP",
    "REFUSALS_TO_WARN",
    "REPEATED_REFUSAL",
    "Applied",
    "BackendFailed",
    "Finished",
    "NeedsUser",
    "Prepared",
    "StepMachine",
    "Stopped",
    "TickOutcome",
    "TickOverrides",
    "UserIO",
    "WaitingForReply",
    "action_types",
    "drive",
    "load_session",
    "make_machine",
    "omitted_items",
    "read_contents",
    "reply_hash",
    "request_copy",
    "rewound_seqs",
    "turn_limits",
]


class _UsesTemplates(Protocol):
    """A codec that renders requests from templates (the text codec)."""

    templates: Templates


class StepMachine(ConversationMixin, RequestMixin, CollectMixin, ApplyMixin, DecideMixin):
    """The persisted step machine; see the module docstring.

    `foreign_replies` (an addition after the milestone 1 audit) maps the
    hash of a reply another session of the repository consumed after this
    session placed its current request to a label naming that session and
    turn; such a reply is consumed only when the user says yes to the
    question (as a duplicate without a reply id). The CLI fills it.

    Additions to the DESIGN.md 6.2 constructor: the keyword-only `context`,
    the ToolContext the handlers run with (`make_machine` builds it; when
    None it is built from the builder's objects), and the keyword-only
    `approval` (`[commands] approval`; "auto" answers the confirmations of
    RUN, DELETE and large REWRITE with yes, decision 0026; `make_machine`
    passes the configured value, the default is "ask"). `applied` is the Applied
    of the reply the last tick consumed (None when it consumed none), so a
    driver can show the results also when the tick went on to prepare the
    next request or to finish.
    """

    def __init__(
        self,
        session: Session,
        backend: Backend,
        tools: ToolRegistry,
        policies: Policies,
        builder: ContextBuilder,
        redactor: Redactor,
        io: UserIO,
        overrides: TickOverrides,
        *,
        context: ToolContext | None = None,
        approval: ApprovalMode = "ask",
    ) -> None:
        if approval not in ("ask", "most", "auto"):
            raise ValueError(f"approval must be ask, most or auto, not {approval!r}")
        self.approval: ApprovalMode = approval
        self.session = session
        self.backend = backend
        self.tools = tools
        self.policies = policies
        self.builder = builder
        self.redactor = redactor
        self.io = io
        self.overrides = overrides
        self.applied: Applied | None = None
        # Reply hashes other sessions of the repository consumed, mapped to
        # "session <id> at t<N>" (set by the CLI, M1.F audit): such a reply is
        # never consumed here, even when its turn id fits this session.
        self.foreign_replies: dict[str, str] = {}
        # Commands approved with "a" in an earlier process. They are stored
        # redacted (state.json never holds a secret in the clear) and
        # restored through the session map, which lives as long as the
        # session is active.
        policies.command.session_allow.update(
            redactor.restore(command).text for command in session.state.session_allow
        )
        if context is None:
            context = ToolContext(
                root=builder.root,
                config=builder.config,
                policies=policies,
                session=session,
                redactor=redactor,
                files=builder.files,
                runner=make_runner(
                    builder.root,
                    builder.config,
                    redactor,
                    session.dir,
                    drop_env_var=_api_key_env(backend, builder.config),
                ),
                repo_map=builder.repo_map,
                ledger=builder.ledger,
                git=builder.git,
                confirm=io.confirm,
                dry_run=session.state.dry_run,
            )
        self.context = context
        self._persisted: StateName = session.state.state
        self._newline: Eol | None = None
        # (turn id, problem lines) of the reply consumed in this process.
        self._problems: tuple[str, list[str]] | None = None

    # The tick

    def tick(self, prepare_next: bool = True) -> TickOutcome:
        """Advance the machine by one step (DESIGN.md 6.2); see the module docstring."""
        self.applied = None
        name = self.state.state
        if name == "NEW":
            if not prepare_next:
                raise UlakError(
                    f"session {self.session.id} has not sent a request yet, so there is "
                    "no reply to apply; run `ulak next` or `ulak go`"
                )
            return self._prepare()
        if name == "AWAITING_REPLY":
            return self._collect(prepare_next)
        if name == "APPLIED":
            if not prepare_next:
                return self._pending_applied()
            return self._decide(ask_on_failed_checks=False)
        if name == "NEEDS_USER":
            if not prepare_next:
                return NeedsUser(self.state.pending_question or "")
            return self._answer_pending()
        if name == "IDLE":
            if self.state.message_pending:
                if not prepare_next:
                    raise UlakError(
                        f"session {self.session.id} has not sent the request for the new "
                        "message yet, so there is no reply to apply; run `ulak next` or `ulak go`"
                    )
                return self._prepare()
            return self._idle_outcome()
        if name == "DONE":
            return Finished(self._final_text("DONE"))
        return Stopped(self._final_text("STOPPED"))


# The composition root and the driver


def make_machine(
    root: Path,
    session: Session,
    config: Config,
    backend: Backend,
    io: UserIO,
    overrides: TickOverrides,
    *,
    global_dir: Path | None = None,
) -> StepMachine:
    """Build a StepMachine and everything it uses for `session` in `root`.

    The path policy, the ignore rules and the git status use the never-send
    list plus `[redact] extra_secret_files`; the redactor keeps its map in
    the session (loaded here); the command policy gets the commands the
    session allowed earlier (restored through the map by the machine); the
    templates look in the project, in
    `global_dir` (the global configuration directory; None: packaged
    templates and project ones only) and per backend, and the backend's
    codec gets the same templates; the tool registry includes the plugins
    of `[core] plugins`; the runner drops the backend's `api_key_env`.
    """
    root = Path(root)
    secret_patterns = (*SECRET_FILE_PATTERNS, *config.redact.extra_secret_files)
    path_policy = PathPolicy(root, config.core.protected_paths, secret_patterns)
    files = TextFileStore(
        root, path_policy, config.files.fallback_encoding, config.context.max_file_chars
    )
    policies = Policies(
        path=path_policy,
        # The commands the session allowed earlier are added, restored, by
        # the StepMachine constructor.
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
        root,
        rules,
        files,
        ulak_dir(root) / "cache" / "outlines.json",
        config.context.max_files,
        config.context.map_depth,
        config.context.map_entries_per_dir,
    )
    git = (
        GitInfo(root, secret_patterns=secret_patterns)
        if config.context.include_git_status
        else None
    )
    registry = ToolRegistry.discover(config.core.plugins)
    # state.json tags an action with its class name; two classes under one
    # name would come back as the wrong one in a later process.
    action_types(registry)
    templates = Templates(
        root, global_dir, backend.spec.name, plain=plain_replies(config)
    )
    if hasattr(backend.codec, "templates"):
        # The text codec takes its templates from the composition root (M1.7).
        cast(_UsesTemplates, backend.codec).templates = templates
    ledger = Ledger(session.state.ledger)
    builder = ContextBuilder(
        root, config, ledger, redactor, files, repo_map, templates, registry=registry, git=git
    )
    runner = make_runner(
        root, config, redactor, session.dir, drop_env_var=_api_key_env(backend, config)
    )
    context = ToolContext(
        root=root,
        config=config,
        policies=policies,
        session=session,
        redactor=redactor,
        files=files,
        runner=runner,
        repo_map=repo_map,
        ledger=ledger,
        git=git,
        confirm=io.confirm,
        dry_run=session.state.dry_run,
    )
    approval = config.commands.approval
    if approval != "ask":
        # One event per machine built: each invocation records the mode.
        session.append_event(
            "approval_mode",
            mode=approval,
            origin=config.origins.get("commands.approval", "default"),
        )
    return StepMachine(
        session,
        backend,
        registry,
        policies,
        builder,
        redactor,
        io,
        overrides,
        context=context,
        approval=approval,
    )


def action_types(tools: ToolRegistry) -> dict[str, type]:
    """The action types of every verb in `tools`, by class name, for Session.load.

    state.json tags each action with its class name; the results of a
    plugin verb can only be read back with the plugin's action type
    (DESIGN.md 17.2). Raises UlakError when two verbs use different
    classes of the same name.
    """
    types: dict[str, type] = {}
    for spec in tools.all():
        cls = spec.action_type
        name = cls.__name__
        if types.get(name, cls) is not cls:
            raise UlakError(
                f"tool {spec.verb}: action type name {name} is used by another class; "
                "results in state.json could not be read back"
            )
        types[name] = cls
    return types


def load_session(root: Path, session_id: str, tools: ToolRegistry) -> Session:
    """`Session.load` with the action types of the active tool registry.

    Every loader of a session that a machine will run on, or whose results
    are shown, goes through here (or passes `action_types(tools)` itself),
    so that a session in which a plugin verb ran can be continued in a new
    process. An action type in neither the registry nor the built-in set
    is still an error.
    """
    return Session.load(root, session_id, action_types=action_types(tools))


def drive(machine: StepMachine, *, max_turns: int | None = None) -> list[TickOutcome]:
    """The tick loop of `ulak go` (DESIGN.md 6.3); returns every outcome in order.

    For an asynchronous backend it returns after the first outcome. For a
    synchronous one it keeps ticking after `Prepared` (the next tick makes
    the call) until another outcome, bounded by the backend's
    `spec.turns_per_invocation` and by `max_turns`: a given `max_turns`
    (`ulak go --max-turns N`) counts the Prepared outcomes of this
    invocation. Without it the bound is the session's `max_turns` (from
    `[auto] max_turns` or the start command), which counts consumed
    replies (DESIGN.md 6.5): the machine stops after the last reply that
    limit allows, so the loop sends every request the limit allows and
    returns only after `max_turns` requests were sent in this invocation
    with another one prepared (a backend that keeps losing the
    conversation brings no reply that counts).
    """
    spec = machine.backend.spec
    outcomes: list[TickOutcome] = []
    prepared = 0
    sent = 0
    while True:
        if machine.state.state == "AWAITING_REPLY":
            sent += 1  # this tick collects, which sends a synchronous request
        outcome = machine.tick()
        outcomes.append(outcome)
        if not isinstance(outcome, Prepared) or spec.asynchronous:
            return outcomes
        prepared += 1
        if spec.turns_per_invocation is not None and prepared >= spec.turns_per_invocation:
            return outcomes
        if max_turns is not None and prepared >= max_turns:
            return outcomes
        if max_turns is None and sent >= machine.state.max_turns:
            return outcomes


def _api_key_env(backend: Backend, config: Config) -> str | None:
    """The environment variable holding the backend's key, removed from commands."""
    value = getattr(backend, "api_key_env", None)
    if isinstance(value, str) and value:
        return value
    table = config.backends.get(backend.spec.name) or {}
    found = table.get("api_key_env")
    return found if isinstance(found, str) and found else None

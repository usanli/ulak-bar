"""The conversation behind the web interface (decision 0038).

`WebSession` is the web counterpart of `ulak.cli.shell.Shell`: it keeps
one conversation session, records each user message with
`StepMachine.add_user_message` and ticks the machine until the model
finished, asked or the user is needed. It does not paint a terminal; what
happened is appended to a list of transcript blocks, and the page reads
the blocks after a sequence number together with a snapshot of the state.

Threads. The HTTP handlers never touch the machine. They put commands on
a queue (`submit`) that one worker thread takes in order, and they answer
a pending question (`answer`). A question of the step machine (RUN,
DELETE, a large REWRITE, a preview, the model's ASK while applying) blocks
the worker until the page answers it or the session is closed, which
answers "nobody can be asked" (None), the same as `--no-input`.

Relay backends (the clipboard). The step machine places each request on
the clipboard as `ulak go` does. While a request waits, the worker takes
the reply from either source: text the user pasted into the page
(`reply`), or the system clipboard when watching is on (the change rules
of `ulak watch`, DESIGN.md 8.1 and 8.2: text without an `@@` line is
ignored without a word and never stored). A pasted text goes through the
same checks as a copied one. `pause` stops waiting; the request stays open
on disk. `copy` places the current part again without moving the counter.

Connections (ADR 0033). The page lists the saved profiles of
`ulak.core.profiles` (names, kinds and summaries; never a key), and the
commands `backend`, `backend_setup` and `backend_remove` use one, set
one up or remove one, as the shell's `/backend` does. A key typed into
the page goes to `ProfileStore.save` and nowhere else. After a change the
caller's `rebuild` loads the configuration and the backend again; while a
request is open the user is asked first, and No changes nothing. When no
choice was ever stored, the state says so (`connection.ask`) and the page
asks the first-run question; `connection_skip` keeps the configured
backend for this run without storing anything.

Chats. Every stored conversation session is a chat the page lists
(`session_list`), with a title: the one the user gave (`chat_rename`,
kept in the session directory as `title.txt`, so `ulak sessions prune`
removes it with the session), else the first line of the first message.
`chat_new` leaves the open chat as it is, unfinished, so it can be
reopened and continued; `chat_delete` deletes a session directory.
Switching chats (`session`, `chat_new`, `chat_delete`, `new`) is refused
while a request is in flight. `cancel` is not queued: a request waiting
for its relay reply is paused, a running loop stops after the current
step, and an open question gets its default answer. Closing the page or
the server ends no chat.

Nothing here makes a network call, except the one test request the user
may agree to after setting up an API connection, which goes to that
backend. The approval rules are the configuration's: `auto` is only in
effect when ulak was started with it.

Modules. `WebSession` is put together from mixins that share one state
(`ulak.web.core.SessionCore`): `relay` (messages and the turn loop),
`connections` (profiles and backend switching), `sizes` (message sizes,
R2), `history` (reopening a session, rewind, undo) and `chats` (the chat
list and its folders, G4). This module keeps the constructor, the
threads, the state snapshot for the page and the command dispatch.
"""

from __future__ import annotations

import dataclasses
import queue
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from ulak import __version__, brand
from ulak.backends.base import Backend
from ulak.cli import i18n, limits
from ulak.cli.commands_session import ClipboardPoller, printable_error
from ulak.cli.commands_update import describe as describe_release
from ulak.cli.onboard import UiStore
from ulak.cli.shell import MODES, NO_IMAGE_BACKENDS, _error_text, _turn
from ulak.core import update
from ulak.core.config import GLOBAL_FILE, PROJECT_FILE, Config, describe, format_toml_value
from ulak.core.gitcommit import COMMIT_TIMEOUT_S
from ulak.core.loop import StepMachine
from ulak.core.types import Mode, ModelReply, UlakError
from ulak.platform.clipboard import Clipboard
from ulak.tools import ToolRegistry
from ulak.web import review, workspace
from ulak.web.chats import (
    FOLDERS_FILE,
    ChatsMixin,
    _title,
    _with_folder,
    read_folders,
)
from ulak.web.connections import ConnectionsMixin
from ulak.web.core import (
    BLOCK_KINDS,
    IN_FLIGHT,
    LIMIT_COMMANDS,
    NEEDS_FOLDER,
    POLL_SECONDS,
    SWITCHES,
    Block,
    Closed,
    Loaded,
    Prompt,
    Relay,
    WebIO,
)
from ulak.web.history import HistoryMixin
from ulak.web.relay import RelayMixin
from ulak.web.sizes import SizesMixin
from ulak.web.workspace import WorkspaceError

# BLOCK_KINDS, Loaded and WebSession, plus the names `ulak.web.server`
# and the tests take from this module that now live in the other modules.
__all__ = [
    "BLOCK_KINDS",
    "FOLDERS_FILE",
    "IN_FLIGHT",
    "LIMIT_COMMANDS",
    "NEEDS_FOLDER",
    "POLL_SECONDS",
    "SWITCHES",
    "Block",
    "Loaded",
    "Prompt",
    "Relay",
    "WebSession",
    "read_folders",
]

# The settings the page shows, read only (editing stays in the files).
SETTING_KEYS = frozenset(
    {
        "core.backend",
        "core.default_mode",
        "commands.approval",
        "commands.timeout",
        "apply.preview",
        "apply.confirm_delete",
        "redact.enabled",
        "redact.mode",
        "redact.entropy",
        "auto.max_turns",
        "session.keep",
    }
)


class _Call:
    """One `review_action`: the HTTP thread waits while the worker carries it out."""

    def __init__(self, payload: Mapping[str, Any]) -> None:
        self.payload = payload
        self.done = threading.Event()
        self.dropped = False
        self.result: dict[str, Any] = {}
        self.error: UlakError | None = None


class WebSession(ChatsMixin, HistoryMixin, RelayMixin, SizesMixin, ConnectionsMixin):
    """One conversation driven from the page; see the module docstring.

    `config` and `backend` are built by the caller (`ulak.web.server`
    loads them as the shell does). `clipboard` is the backend's clipboard
    for a relay backend, None otherwise. `poll_ms` is the clipboard poll
    interval. `watch_clipboard` turns on reading replies from the system
    clipboard; with it off, only pasted replies are taken. `rebuild`
    loads the configuration and the backend again after the active
    connection profile changed; without it (or without `global_dir`) the
    backend cannot be switched from the page. `load_root` loads the
    configuration and backend for another folder (G4); without it every
    chat stays in `root`. `needs_folder` makes the page ask for a folder
    before the first message (`ulak gui` outside a repository).
    """

    def __init__(
        self,
        root: Path,
        config: Config,
        backend: Backend,
        *,
        global_dir: Path | None = None,
        clipboard: Clipboard | None = None,
        poll_ms: int = 700,
        watch_clipboard: bool = True,
        notes: Sequence[str] = (),
        rebuild: Callable[[], Loaded] | None = None,
        load_root: Callable[[Path], Loaded] | None = None,
        needs_folder: bool = False,
        app_approval: bool = False,
    ) -> None:
        self.root = Path(root)
        # The app that started ulak sets the approval with each of its modes (ADR 0049).
        self.app_approval = app_approval
        self.load_root = load_root
        self.needs_folder = needs_folder
        self.config = config
        self.backend = backend
        self.global_dir = global_dir
        # The language of ulak's words (ADR 0042), shared with the shell.
        self._ui = UiStore.in_global_dir(global_dir)
        if global_dir is not None:
            i18n.set_language(self._ui.load().language or i18n.DEFAULT_LANGUAGE)
        self.rebuild = rebuild
        self._folders = read_folders(global_dir)
        if not needs_folder:
            self._folders = _with_folder(self._folders, self.root)
        self.registry = ToolRegistry.discover(config.core.plugins)
        self.io = WebIO(self)
        self.mode: Mode = config.core.default_mode
        self.machine: StepMachine | None = None
        self.clipboard = clipboard
        self.poll_ms = poll_ms
        # What the user wants; in effect only while the backend has a clipboard.
        self._watch_wanted = watch_clipboard
        self.watch_clipboard = watch_clipboard and clipboard is not None
        # The first-run question of ADR 0033: no choice was ever stored.
        self.first_run = self._no_stored_choice()
        self.profile = self._active_profile()
        self.read_error: str | None = None
        self.poller: ClipboardPoller | None = None
        if clipboard is not None:
            self.poller = ClipboardPoller(clipboard, self._read_failed)
        # Shared with the HTTP threads: everything below is guarded by `cond`.
        self.cond = threading.Condition()
        self.blocks: list[Block] = []
        self.seq = 0
        self.version = 0
        # Moves when the history is replaced (a stored session was opened).
        self.epoch = 0
        self.phase: str | None = None
        self.relay: Relay | None = None
        self.note: str | None = None
        self.prompt: Prompt | None = None
        self._prompt_ids = 0
        self.waiting = False
        # A `limit_set` interrupted the wait for a reply; it goes on afterwards.
        self._wait_again = False
        self.busy = False
        self.closed = False
        # Set by `cancel` while a command runs; cleared when the next starts.
        self.cancelling = False
        # Moves whenever the chat list may have changed.
        self.chats_version = 0
        # Per folder and session id: the stamp of its files, its backend and first line.
        self._listing: dict[str, tuple[tuple[int, ...], str, str]] = {}
        self._listing_lock = threading.Lock()
        self.last_session: str | None = None
        self.commands: queue.Queue[tuple[str, Mapping[str, Any]]] = queue.Queue()
        # Per user message (summary line), as in the shell.
        self._start_seq = 0
        self._start_turns = 0
        self._checks: bool | None = None
        self._tick_turn: str | None = None
        self._tick_seq = 0
        self._prose_shown: str | None = None
        self._shown_reply: ModelReply | None = None
        self._baseline_notes: list[str] = []
        # G4: folders whose no-starter-files note was shown in this run.
        self._no_init_noted: set[Path] = set()
        self._worker: threading.Thread | None = None
        # R2: the open size check (`measure`), and when the settings changed.
        self._measure: dict[str, Any] | None = None
        self.settings_version = 0
        # The session that got the new browser chat suggestion (DESIGN.md 8.5).
        self._suggested_for: str | None = None
        # G5: the message a rewind gave back, for the message box.
        self.draft: dict[str, Any] | None = None
        self._draft_id = 0
        # ADR 0045: the release the last check found installable, and one install at a time.
        self._release: update.Release | None = None
        self._update_lock = threading.Lock()
        for note in notes:
            self.add("warning" if note.startswith("warning:") else "notice", note)

    # Threads

    def start(self) -> None:
        """Start the worker thread."""
        if self._worker is not None:
            return
        self._worker = threading.Thread(target=self._work, name="ulak-web", daemon=True)
        self._worker.start()

    def close(self) -> None:
        """Stop the worker; a question waiting for the page gets None."""
        with self.cond:
            self.closed = True
            self.cond.notify_all()
        self.commands.put(("quit", {}))
        worker = self._worker
        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout=5)

    def submit(self, name: str, payload: Mapping[str, Any] | None = None) -> None:
        """Queue a command for the worker (see `_dispatch` for the names).

        `cancel` and `chat_rename` run at once and are not queued. A
        command that leaves the open chat (`SWITCHES`) raises UlakError
        while a request is in flight.
        """
        values = dict(payload or {})
        if name == "cancel":
            self.cancel()
            return
        with self.cond:
            if self.closed:
                raise UlakError("the session is closed")
            if name in SWITCHES and (self.busy or self.waiting):
                raise UlakError(IN_FLIGHT)
            if (
                name in LIMIT_COMMANDS
                and (self.busy or self.waiting)
                and not (name == "limit_set" and self.waiting)
            ):
                raise UlakError(
                    "a request is in progress in this chat; change message sizes after it finished"
                )
        if name == "approval" and self.app_approval:
            # At once, not after the reply that is being carried out: its next question
            # is answered under the new rule already.
            self._app_approval(str(values.get("approval", "")))
            return
        if name == "chat_rename":
            self.rename(str(values.get("id", "")), values.get("title"), values.get("root"))
            return
        self.commands.put((name, values))

    def cancel(self) -> None:
        """Stop what runs: pause a relay wait, stop the loop after this step, answer a question.

        Nothing happens when nothing is in flight. An open question gets
        its default answer (no), a text question None.
        """
        with self.cond:
            if self.closed or not (self.busy or self.waiting):
                return
            self.cancelling = True
            prompt = self.prompt
            if prompt is not None and not prompt.answered:
                prompt.answer = prompt.default if prompt.kind == "choice" else None
                prompt.answered = True
            waiting = self.waiting
            self._changed()
        if waiting:
            # Wakes the wait at once instead of after the next clipboard poll.
            self.commands.put(("cancel", {}))

    def answer(self, prompt_id: int, value: str | None) -> bool:
        """Answer the pending question `prompt_id`; False when it is not pending."""
        with self.cond:
            prompt = self.prompt
            if prompt is None or prompt.id != prompt_id or prompt.answered:
                return False
            prompt.answer = value
            prompt.answered = True
            self.cond.notify_all()
            return True

    def poll(self, after: int, version: int, wait: float = POLL_SECONDS) -> dict[str, Any]:
        """The blocks after `after` and the state, once the version moved past `version`."""
        deadline = time.monotonic() + max(wait, 0.0)
        with self.cond:
            while self.version <= version and not self.closed:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self.cond.wait(left)
            blocks = [block.to_json() for block in self.blocks if block.seq > after]
            return {"version": self.version, "blocks": blocks, "state": self._state()}

    # The page's language (ADR 0042)

    def language_json(self) -> dict[str, Any]:
        """The page's language (ADR 0042): the one in effect, the choices, the catalog.

        `ask` is true when no language is stored yet and one can be: the
        page then asks before anything else, as the shell's first run does.
        """
        return {
            "language": i18n.language(),
            "languages": [
                {"value": value, "label": label, "description": description}
                for value, label, description in i18n.LANGUAGES
            ],
            "catalog": i18n.catalog(),
            "ask": self._ui.persistent and self._ui.load().language is None,
        }

    def set_language(self, value: str) -> bool:
        """Use and store language `value`; False when it is not one of LANGUAGE_NAMES.

        A store that cannot be written keeps the language for this run.
        """
        if value not in i18n.LANGUAGE_NAMES:
            return False
        i18n.set_language(value)
        self._ui.save(language=value)
        return True

    # State for the page

    def _state(self) -> dict[str, Any]:
        # Called with `cond` held; reads the machine's state without changing it.
        machine = self.machine
        session: dict[str, Any] | None = None
        if machine is not None:
            state = machine.state
            session = {
                "id": machine.session.id,
                "state": state.state,
                "mode": state.mode,
                "turn": _turn(machine),
                "turns_total": state.turns_total,
                "title": _title(machine.session.dir, state.task),
            }
        request: str | None = None
        if machine is not None and self.relay is not None:
            submission = machine.state.submission
            if submission is not None and submission.parts:
                index = min(max(submission.part_index, 1), len(submission.parts)) - 1
                request = submission.parts[index]
        images = 0
        if machine is not None and self.relay is not None:
            try:
                images = len(machine.turn_images(self.relay.turn_id))
            except (OSError, UlakError):
                images = 0
        approval = machine.approval if machine is not None else self.config.commands.approval
        return {
            "version": __version__,
            "updates": brand.current().updates,
            "root": str(self.root),
            "root_name": self.root.name or str(self.root),
            "needs_folder": self.needs_folder,
            "folders": self.load_root is not None,
            "backend": {
                "name": self.backend.spec.name,
                "relay": bool(self.backend.spec.asynchronous),
                "clipboard": self.clipboard is not None,
                "profile": self.profile,
            },
            "connection": {
                "available": self.switchable,
                "ask": self.switchable and self.first_run,
            },
            "mode": self.mode,
            "modes": list(MODES),
            "approval": approval,
            "session": session,
            "phase": self._ui_phase(),
            "busy": self.busy,
            "waiting": self.waiting,
            "in_flight": self.busy or self.waiting,
            "cancelling": self.cancelling,
            "chats_version": self.chats_version,
            "settings_version": self.settings_version,
            "draft": self.draft,
            "measure": self._measure_json(),
            "watch_clipboard": self.watch_clipboard,
            "relay": dataclasses.asdict(self.relay) if self.relay is not None else None,
            "request": request,
            "request_images": images,
            "images": self.backend.spec.name not in NO_IMAGE_BACKENDS,
            "note": self.note,
            "read_error": self.read_error,
            "prompt": self.prompt.to_json() if self.prompt is not None else None,
            "seq": self.seq,
            "epoch": self.epoch,
            "closed": self.closed,
        }

    def _ui_phase(self) -> str:
        if self.prompt is not None:
            return "awaiting_approval"
        if self.phase is not None:
            return self.phase
        if self.waiting:
            return "waiting"
        machine = self.machine
        if machine is None:
            return "ready"
        name = machine.state.state
        if name == "AWAITING_REPLY":
            return "paused"
        if name == "APPLIED":
            return "results_pending"
        if name == "NEEDS_USER":
            return "awaiting_user"
        return "ready"

    # The worker

    def _work(self) -> None:
        while True:
            name, payload = self.commands.get()
            if name == "quit":
                return
            if name == "cancel":
                continue  # The wake-up of a wait that has ended already.
            if name == "review":
                self._run_review(payload)
                continue
            with self.cond:
                if self.closed:
                    return
                self.busy = True
                self.cancelling = False
                self._changed()
            try:
                self._dispatch(name, payload)
            except Closed:
                return
            except (UlakError, OSError) as error:
                self.phase = None
                self.io.flush_notes()
                self.add("error", printable_error(_error_text(error), self.config))
                self._reload()
            except Exception as error:  # noqa: BLE001 - the worker must survive
                self.phase = None
                self.add("error", f"internal error: {type(error).__name__}: {error}")
                self._reload()
            finally:
                with self.cond:
                    self.busy = False
                    self.phase = None
                    self.waiting = False
                    self.cancelling = False
                    self._changed()

    def _dispatch(self, name: str, payload: Mapping[str, Any]) -> None:
        if name == "message":
            text = str(payload.get("text", ""))
            images = self._decode_images(payload.get("images"))
            if images is None:
                return
            if text.strip() or images:
                self._message(text, images)
            else:
                self._resume()
        elif name == "continue":
            self._resume()
        elif name == "reply":
            # A reply pasted while nothing was waiting for it: take it now.
            self._resume(pasted=str(payload.get("text", "")))
        elif name == "copy":
            self._copy()
        elif name == "pause":
            pass  # Nothing is waiting; the command arrived late.
        elif name == "mode":
            wanted = str(payload.get("mode", "")).lower()
            if payload.get("now"):
                self._switch_mode(wanted)
            else:
                self._set_mode(wanted)
        elif name == "approval":
            self._set_approval(str(payload.get("approval", "")))
        elif name == "watch":
            self._set_watch(bool(payload.get("on")))
        elif name == "backend":
            self._use_profile(str(payload.get("name", "")))
        elif name == "backend_setup":
            self._setup_profile(payload)
        elif name == "backend_remove":
            self._remove_profile(str(payload.get("name", "")))
        elif name == "connection_skip":
            self._skip_connection()
        elif name == "new":
            self._new()
        elif name == "new_chat":
            self._new_chat()
        elif name == "session":
            self._open_chat(payload.get("root"), str(payload.get("id", "")))
        elif name == "chat_new":
            if self._open_folder(payload.get("root")):
                self._chat_new()
        elif name == "chat_delete":
            self._delete_chat(str(payload.get("id", "")), payload.get("root"))
        elif name == "rewind":
            self._rewind(payload)
        elif name == "limit_set":
            again, self._wait_again = self._wait_again, False
            try:
                self._limit_set(payload)
            finally:
                if again:
                    self._resume()
        elif name == "measure":
            self._measure_start(payload)
        elif name == "measure_check":
            self._measure_check(payload)
        elif name == "measure_cancel":
            self._measure = None
            self.touch()
        elif name == "undo":
            self._undo(str(payload.get("what", "step")))
        else:
            self.add("error", f"unknown command {name}")

    # Settings (read only)

    def settings(self) -> dict[str, Any]:
        """The settings the page shows, read only: key, value and origin, never a key or token."""
        model = f"backends.{self.backend.spec.name}.model"
        rows: list[dict[str, str]] = []
        for key, value, origin in describe(self.config):
            if key in SETTING_KEYS or key == model:
                rows.append({"key": key, "value": _setting_text(value), "origin": origin})
        files: list[str] = []
        project = self.root / PROJECT_FILE
        if project.is_file():
            files.append(str(project))
        if self.global_dir is not None and (self.global_dir / GLOBAL_FILE).is_file():
            files.append(str(self.global_dir / GLOBAL_FILE))
        return {
            "rows": rows,
            "config_files": files,
            "limits": {
                "values": limits.current(self.config),
                "presets": dict(limits.PRESETS),
                "other": limits.other(self.config),
                "measurable": self._measurable(),
            },
        }

    # The workspace panel (G7): read only, answered on the HTTP thread.

    def _workspace_root(self) -> tuple[Path, Config]:
        """The open folder and its configuration; WorkspaceError before a folder is chosen."""
        with self.cond:
            if self.needs_folder:
                raise workspace.WorkspaceError(NEEDS_FOLDER, 409)
            return self.root, self.config

    def tree(self, path: str) -> dict[str, Any]:
        """One directory of the open folder for the Files tab (`workspace.list_dir`)."""
        root, config = self._workspace_root()
        return workspace.list_dir(root, config, path)

    def read_file(self, path: str) -> dict[str, Any]:
        """One file of the open folder for the viewer (`workspace.read_file`)."""
        root, config = self._workspace_root()
        return workspace.read_file(root, config, path)

    def changes(self) -> dict[str, Any]:
        """The open chat's net changes with diffs for the Changes tab (`workspace.changes`)."""
        root, config = self._workspace_root()
        with self.cond:
            machine = self.machine
        session = machine.session if machine is not None else None
        return workspace.changes(session, root, config)

    # Review, undo and commit (ADR 0051)

    def review(self) -> dict[str, Any]:
        """What the open chat changed since the last commit (`review.Review.overview`)."""
        root, config = self._workspace_root()
        with self.cond:
            machine = self.machine
        if machine is None:
            return {"session": None, "git": None, "files": [], "others": [], "others_more": 0}
        return review.Review(machine.session, root, config).overview()

    def review_action(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Undo, bring back or commit on the worker, and wait for the result; or read one diff.

        UlakError while a reply is carried out: its writes and these must not mix.
        """
        if payload.get("action") == "diff":
            root, config = self._workspace_root()
            with self.cond:
                machine = self.machine
            if machine is None:
                raise WorkspaceError("no chat is open", 409)
            path = str(payload.get("path", ""))
            return review.Review(machine.session, root, config).diff(path)
        call = _Call(payload)
        with self.cond:
            if self.closed:
                raise UlakError("the session is closed")
            if self.busy and not self.waiting:
                raise UlakError("ulak is working on a reply; try again when it is done")
            self.commands.put(("review", {"call": call}))
        if not call.done.wait(COMMIT_TIMEOUT_S + 60):
            call.dropped = True
            raise UlakError("no answer in time")
        if call.error is not None:
            raise call.error
        return call.result

    def _run_review(self, payload: Mapping[str, Any]) -> None:
        call = payload["call"]
        if call.dropped:
            return
        try:
            call.result = self._review_now(call.payload)
        except (UlakError, OSError) as error:
            call.error = error if isinstance(error, UlakError) else UlakError(str(error))
        except Exception as error:  # noqa: BLE001 - the worker must survive
            call.error = UlakError(f"internal error: {type(error).__name__}: {error}")
        finally:
            call.done.set()

    def _review_now(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        machine = self.machine
        if machine is None:
            raise WorkspaceError("no chat is open", 409)
        root, config = self._workspace_root()
        found = review.Review(machine.session, root, config)
        action = payload.get("action")
        result: dict[str, Any]
        if action == "commit":
            stamps = payload.get("stamps")
            if not isinstance(stamps, dict):
                raise WorkspaceError("stamps must be an object", 400)
            result = found.commit(
                {str(path): str(stamp) for path, stamp in stamps.items()},
                str(payload.get("message", "")),
                machine._redact,
            )
        elif action in ("undo", "redo"):
            if action == "redo":
                files = found.redo(str(payload.get("step", "")))
            else:
                paths = payload.get("paths")
                files = found.undo(
                    str(payload.get("what", "")),
                    [str(path) for path in paths] if isinstance(paths, list) else [],
                    payload.get("force") is True,
                )
            result = {"files": files, "note": review.undo_note(machine.session, root)}
        else:
            raise WorkspaceError("action must be undo, redo, commit or diff", 400)
        result["review"] = review.Review(machine.session, root, config).overview()
        return result

    # Updates (ADR 0045): only when the user presses the buttons; answered on the HTTP thread.

    def update_check(self) -> dict[str, Any]:
        """Read the signed manifest at `[update] url`: the versions and what can be done.

        UpdateError when the manifest cannot be read or its signature is wrong.
        """
        with self.cond:
            url = self.config.update.url
        release = update.check(url)
        kind, _target = update.install_kind()
        newer = update.is_newer(release.version, __version__)
        wanted = "setup" if kind == "setup" else "pyz"
        installable = (
            newer and release.verified and kind != "source" and release.file(wanted) is not None
        )
        self._release = release if installable else None
        return {
            "current": __version__,
            "latest": release.version,
            "newer": newer,
            "verified": release.verified,
            "kind": kind,
            "installable": installable,
            "lines": describe_release(release, __version__),
        }

    def update_install(self) -> dict[str, Any]:
        """Download the release the last check offered, check it and install it."""
        release = self._release
        if release is None:
            raise update.UpdateError("check for updates first")
        if not self._update_lock.acquire(blocking=False):
            raise update.UpdateError("an update is being installed already")
        try:
            kind, target = update.install_kind()
            message = update.download_and_install(release, kind, target)
        finally:
            self._update_lock.release()
        self._release = None
        return {"message": message, "restart": kind == "pyz"}


def _setting_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    return format_toml_value(value)

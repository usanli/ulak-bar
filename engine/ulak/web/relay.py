"""The relay turn loop of the gui session (decision 0038).

`RelayMixin` takes a user message, ticks the step machine until the
model finished, asked or the user is needed, waits for a relay reply
(pasted into the page or read from the clipboard while watching is on)
and turns each outcome into transcript blocks. The small commands that
act on the open conversation (copy again, mode, approval, new
conversation, fresh browser chat, watching) are here too.
"""

from __future__ import annotations

import base64
import binascii
import dataclasses
import os
import queue
from collections.abc import Mapping, Sequence
from typing import Any, cast

from ulak.backends.base import RawReply
from ulak.cli import i18n
from ulak.cli.commands_session import (
    chat_damaged,
    foreign_replies,
    net_change_report,
    own_message,
    printable_error,
    reading_snapshot,
    record_placed,
    reply_candidate,
    reply_hints,
    start_baseline,
    unmarked_reply,
    unmarked_reply_question,
)
from ulak.cli.commands_setup import home_or_drive_root, write_starter_files
from ulak.cli.render import final_body
from ulak.cli.session_terminal import pasted_refusal_hint
from ulak.cli.shell import (
    _NO_NET_CHANGES,
    _OPEN_TURN,
    _SILENT_REJECTIONS,
    MODES,
    NO_IMAGE_BACKENDS,
    NOT_SENT_FIRST_GUI,
    NOT_SENT_GUI,
    REPEATED_REFUSAL_SHELL,
    REPEATED_REFUSAL_SHELL_PLAIN,
    _error_text,
    _has_plan,
    _last_seq,
    _other_turn,
    _recorded_message,
    _rejected_reason,
    _shell_text,
    _turn,
    _with_approval,
    _without_image_line,
    send_limit,
    send_question,
)
from ulak.core.config import PROJECT_FILE, ApprovalMode
from ulak.core.context.builder import is_check_result
from ulak.core.images import ImageError
from ulak.core.images import describe as describe_image
from ulak.core.images import from_bytes as image_from_bytes
from ulak.core.images import sniff as image_sniff
from ulak.core.loop import (
    PLAN_FILE,
    REPEATED_REFUSAL,
    Applied,
    BackendFailed,
    Finished,
    NeedsUser,
    Prepared,
    StepMachine,
    Stopped,
    TickOutcome,
    WaitingForReply,
    read_contents,
    turn_limits,
)
from ulak.core.session import FINISHED_STATES, Session
from ulak.core.types import ImageAttachment, Mode, ModelReply, UlakError
from ulak.web.core import (
    CANCELLED,
    IN_FLIGHT,
    LIMIT_COMMANDS,
    NEEDS_FOLDER,
    NO_STARTER_FILES,
    SWITCHES,
    Closed,
    Relay,
    SessionCore,
)

MAX_IMAGES = 8

# What the step machine's messages tell a subcommand user to run, and what
# the gui user does instead (before the shell's words, `_shell_text`). A
# pasted reply does not go through the clipboard poller, which sees no
# change when the same text is copied twice in a row.
_GUI_WORDS = (
    (
        "run `ulak go` in a terminal and answer y",
        "paste it into the reply box again and answer y",
    ),
)


class RelayMixin(SessionCore):
    """Messages, the turn loop and the relay wait, what a reply showed, chat commands."""

    # Messages

    def _decode_images(self, value: Any) -> list[ImageAttachment] | None:
        """The images of a message from the page; None (and an error block) when unusable."""
        if value is None or value == []:
            return []
        if not isinstance(value, list):
            self.add("error", "not sent: images must be a list")
            return None
        if len(value) > MAX_IMAGES:
            self.add("error", f"not sent: at most {MAX_IMAGES} images go with one message")
            return None
        name = self.backend.spec.name
        if name in NO_IMAGE_BACKENDS:
            self.add("error", f"not sent: the {name} backend does not take images")
            return None
        from ulak.core.licensing import get_license_gate

        get_license_gate().require_backend(name)
        images: list[ImageAttachment] = []
        for index, item in enumerate(value, start=1):
            if not isinstance(item, dict) or not isinstance(item.get("data"), str):
                self.add("error", "not sent: an image arrived without data")
                return None
            # The name goes into the request text and the event log: a
            # character that is not printable becomes "?".
            raw = str(item.get("name") or f"image-{index}.png")[:120]
            shown = "".join(char if char.isprintable() else "?" for char in raw)
            try:
                data = base64.b64decode(item["data"], validate=True)
                images.append(image_from_bytes(data, shown))
            except ImageError as error:
                self.add("error", f"not sent: {error}")
                return None
            except (binascii.Error, ValueError):
                self.add("error", f"not sent: {shown}: the image data is not base64")
                return None
        return images

    def request_image(self, index: int) -> tuple[bytes, str] | None:
        """The `index`-th image (from 0) of the open relay request, with its media type."""
        machine = self.machine
        relay = self.relay
        if machine is None or relay is None or index < 0:
            return None
        try:
            paths = machine.turn_images(relay.turn_id)
            if index >= len(paths):
                return None
            data = paths[index].read_bytes()
        except (OSError, UlakError):
            return None
        return data, image_sniff(data[:16]) or "application/octet-stream"

    def request_contents(self) -> dict[str, Any] | None:
        """What the open relay request carries (G10): its `contents.json`, or None.

        None when no request is open or its turn has no record (a session
        from before G10).
        """
        machine = self.machine
        relay = self.relay
        if machine is None or relay is None:
            return None
        return read_contents(machine.session, relay.turn_id)

    def _message(self, text: str, images: Sequence[ImageAttachment] = ()) -> None:
        if self.needs_folder:
            self.add("notice", NEEDS_FOLDER)
            return
        machine = self._active()
        if machine is None:
            machine = self._start_conversation()
        state = machine.state
        if images and state.state not in ("IDLE", "NEW"):
            self.add(
                "notice",
                "not sent: images go with a new message; answer the open request first",
            )
            return
        if state.state == "NEEDS_USER":
            self.add("user", text)
            self.io.answers = [text]
            self._begin_message()
            try:
                self._turn_loop()
            finally:
                self.io.answers = []
            return
        if state.state == "AWAITING_REPLY":
            if machine.backend.spec.asynchronous:
                self.add(
                    "notice",
                    f"not sent: request {_turn(machine)} is still open; paste the model's reply "
                    "or pause and start a new conversation",
                )
            else:
                # An API backend: the open request (one the user did not
                # send, OPEN_QUESTIONS 14, or one that failed) goes first.
                # The page cleared the box when it queued the message, and
                # the gui has no Up recall: the text goes back as a draft.
                self.add("notice", i18n.tr(NOT_SENT_FIRST_GUI, turn=_turn(machine)))
                self._give_back(text)
            self._turn_loop()
            return
        if state.state == "APPLIED":
            self.add(
                "notice",
                "not sent: the results of the last reply have not gone to the model yet; "
                "press Continue to send them, or Undo, or New conversation",
            )
            return
        mode = self.mode if self.mode != state.mode else None
        if mode is None and not images:
            machine.add_user_message(text)
        else:
            machine.add_user_message(text, mode=mode, images=tuple(images))
        shown = _without_image_line(_recorded_message(machine) or text)
        if images:
            listed = [f"{image.name} ({describe_image(image)})" for image in images]
            self.add("user", shown, images=listed, seq=_last_user_seq(machine.session))
        else:
            self.add("user", shown, seq=_last_user_seq(machine.session))
        notes, self._baseline_notes = self._baseline_notes, []
        for note in notes:
            self.add("notice", note)
        self.io.flush_notes()
        self._begin_message()
        self._turn_loop()

    def _resume(self, pasted: str | None = None) -> None:
        machine = self._active()
        if machine is None:
            if pasted is not None:
                self.add("notice", "no request is waiting for a reply")
            return
        name = machine.state.state
        if name in ("AWAITING_REPLY", "APPLIED", "NEW", "NEEDS_USER") or (
            name == "IDLE" and machine.state.message_pending
        ):
            if name == "NEEDS_USER" and pasted is None:
                self.add("notice", "the model asked a question: type your answer as a message")
                return
            self._turn_loop(pasted=pasted)

    def _begin_message(self) -> None:
        machine = self.machine
        assert machine is not None
        self._start_seq = _last_seq(machine.session)
        self._start_turns = machine.state.turns_total
        self._checks = None

    def _start_conversation(self) -> StepMachine:
        init_notes = self._starter_files()
        config = self.config
        max_iterations, max_turns = turn_limits(config, None, None)
        session = Session.create(
            self.root,
            mode=self.mode,
            backend=self.backend.spec.name,
            task="",
            max_iterations=max_iterations,
            max_turns=max_turns,
            dry_run=False,
            conversation=True,
        )
        self.relay = None
        self.machine = self._make_machine(session)
        self.last_session = session.id
        self._baseline_notes = init_notes
        start_baseline(self.root, config, session, self._baseline_notes.append)
        self._chats_changed()
        return self.machine

    def _starter_files(self) -> list[str]:
        """`ulak init` for a folder without `ulak.toml`, before its first chat (G4).

        Returns the notes shown after the first message: what was created,
        or that ulak init does not run in the home folder or at a drive
        root (R3); that note comes once per folder in a gui run.
        """
        if not os.path.lexists(self.root / PROJECT_FILE) and home_or_drive_root(self.root):
            if self.root in self._no_init_noted:
                return []
            self._no_init_noted.add(self.root)
            return [i18n.tr(NO_STARTER_FILES, folder=str(self.root))]
        try:
            created = write_starter_files(self.root, self.global_dir)
        except (UlakError, OSError) as error:
            self.add(
                "warning",
                "warning: ulak init did not run: "
                + printable_error(_error_text(error), self.config),
            )
            return []
        if not created:
            return []
        return [f"ulak init: created {', '.join(created)} in {self.root}"]

    # The turn loop

    def _turn_loop(self, pasted: str | None = None) -> None:
        """Tick until the model finished, asked or the user is needed.

        One call is one user action (a message, an answer, Continue). A
        backend that allows `turns_per_invocation` requests per action
        (m365copilot: 1, OPEN_QUESTIONS 14) sends that many without a
        question; each later request of the same action waits for Yes on
        the page's question card, as the shell's `_turn_loop` does.
        """
        machine = self.machine
        assert machine is not None
        relay = bool(machine.backend.spec.asynchronous)
        sent = 0
        while True:
            if self.cancelling:
                self.add("notice", CANCELLED)
                return
            state = machine.state
            name = state.state
            if name == "AWAITING_REPLY":
                if relay:
                    text: str | None
                    if pasted is not None:
                        given, pasted = pasted, None
                        if self._usable_paste(machine, given):
                            text = given
                        else:
                            text = self._wait_for_reply(machine)
                    else:
                        text = self._wait_for_reply(machine)
                    if text is None:
                        return
                    self.note = None
                    with reading_snapshot(machine.backend.transport, text):
                        if own_message(machine):
                            continue
                        outcome = self._tick(machine, "processing")
                else:
                    limit = send_limit(machine)
                    if limit is not None and sent >= limit:
                        if self.io.choose(send_question(machine)) != "y":
                            self.add("notice", i18n.tr(NOT_SENT_GUI, turn=_turn(machine)))
                            return
                        sent = 0
                    sent += 1
                    outcome = self._tick(machine, "sending")
            elif name in ("NEW", "APPLIED", "NEEDS_USER") or (
                name == "IDLE" and state.message_pending
            ):
                outcome = self._tick(machine, "preparing")
            else:
                return
            self._show(machine, outcome)
            if isinstance(outcome, Prepared):
                continue
            if isinstance(outcome, WaitingForReply) and relay:
                continue
            return

    def _usable_paste(self, machine: StepMachine, text: str) -> bool:
        """A pasted text that can be the reply; says why not otherwise."""
        if not reply_candidate(machine, text):
            self.add(
                "notice",
                "the pasted text is not a reply: it has no line starting with @@, or it is "
                "ulak's own request; copy the model's whole reply",
            )
            # ADR 0025: what `ulak go` says about the same clipboard text.
            hint = pasted_refusal_hint(text, "gui")
            if hint is not None:
                self.add("notice", hint)
            return False
        if _other_turn(machine, text, _turn(machine)):
            self.add(
                "notice",
                f"the pasted reply answers another request; request {_turn(machine)} is open",
            )
            return False
        return True

    def _wait_for_reply(self, machine: StepMachine) -> str | None:
        """Wait for a pasted reply or a clipboard change; None when paused or closed."""
        from ulak.core.licensing import get_license_gate

        get_license_gate().require("clipboard")
        turn = _turn(machine)
        self._suggest_new_chat(machine)
        machine.foreign_replies = foreign_replies(
            self.root, self.registry, machine.session, verbose=False
        )
        with self.cond:
            self.waiting = True
            self._changed()
        later: list[tuple[str, Mapping[str, Any]]] = []
        try:
            while True:
                try:
                    name, payload = self.commands.get(timeout=self.poll_ms / 1000)
                except queue.Empty:
                    name, payload = "", {}
                if name == "quit":
                    raise Closed()
                if name in ("pause", "cancel") or self.cancelling:
                    self.add("notice", f"paused; request {turn} stays open")
                    return None
                if name == "limit_set" or (name == "mode" and payload.get("now")):
                    # Runs outside this wait, and then waits again.
                    self._wait_again = name == "limit_set"
                    later.append((name, payload))
                    return None
                if name in SWITCHES or name in LIMIT_COMMANDS:
                    # Queued before the wait began, past the guard of `submit`.
                    self.add("notice", "not done: " + IN_FLIGHT)
                    continue
                if name == "reply":
                    text = str(payload.get("text", ""))
                    if self._usable_paste(machine, text):
                        return text
                    continue
                if name == "copy":
                    self._place_again(machine)
                    continue
                if name == "review":
                    self._run_review(payload)
                    continue
                if name == "watch":
                    self._set_watch(bool(payload.get("on")))
                    continue
                if name == "connection_skip":
                    self._skip_connection()
                    continue
                if name == "mode":
                    self._set_mode(str(payload.get("mode", "")))
                    continue
                if name == "approval":
                    # Only ask can be set from the page; neither ends the request.
                    self._set_approval(str(payload.get("approval", "")))
                    continue
                if name == "backend" and self._switch_in_place(str(payload.get("name", ""))):
                    continue
                if name in ("message", "continue"):
                    text = str(payload.get("text", ""))
                    if text.strip():
                        self.add(
                            "notice",
                            f"not sent: request {turn} is still open; paste the model's reply "
                            "first, or pause",
                        )
                    continue
                if name:
                    # Anything else stops waiting first, then runs.
                    later.append((name, payload))
                    self.add("notice", f"paused; request {turn} stays open")
                    return None
                if not self.watch_clipboard or self.poller is None:
                    continue
                polled = self.poller.poll()
                if not self.poller.read_failed and self.read_error is not None:
                    self.read_error = None
                    self.touch()
                if (
                    polled is not None
                    and reply_candidate(machine, polled)
                    and not _other_turn(machine, polled, turn)
                    and (
                        not unmarked_reply(machine, polled)
                        or self.io.choose(unmarked_reply_question(turn)) == "y"
                    )
                ):
                    return polled
        finally:
            with self.cond:
                self.waiting = False
                self._changed()
            for item in later:
                self.commands.put(item)

    def _tick(self, machine: StepMachine, phase: str) -> TickOutcome:
        self._tick_turn = _turn(machine) if machine.state.state == "AWAITING_REPLY" else None
        self._tick_seq = _last_seq(machine.session)
        self._prose_shown = None
        self._shown_reply = None
        self.phase = phase
        self.touch()
        self.io.hint_shown = False
        self.io.buffering = True
        try:
            outcome = machine.tick()
        finally:
            self.io.buffering = False
            self._tick_turn = None
            self.phase = None
            self._chats_changed()
        applied = machine.applied
        if applied is not None and not isinstance(outcome, Prepared):
            consumed = getattr(machine.backend, "consumed", None)
            if callable(consumed) and machine.backend.spec.asynchronous:
                consumed(None)
        return outcome

    # Showing what happened

    def show_prose_early(self) -> None:
        machine = self.machine
        turn = self._tick_turn
        if machine is None or turn is None or self._prose_shown == turn:
            return
        reply = self._model_reply(machine, turn, after=self._tick_seq)
        if not reply.raw:
            return
        self._prose_shown = turn
        if reply.prose.strip():
            self.add("prose", reply.prose.strip())

    def show_applied_early(self) -> bool:
        machine = self.machine
        turn = self._tick_turn
        if machine is None or turn is None:
            return False
        applied = machine.applied
        if applied is None or applied.turn_id != turn:
            return False
        if self._shown_reply is None:
            self._shown_reply = self._show_applied(machine)
        return True

    def _show_applied(self, machine: StepMachine) -> ModelReply | None:
        applied = machine.applied
        problems: list[str] = []
        reply: ModelReply | None = None
        if applied is not None:
            reply = self._model_reply(machine, applied.turn_id)
            if self._prose_shown != applied.turn_id and reply.prose.strip():
                body = _final_body(reply)
                if not (body is not None and reply.prose.strip() == body.strip()):
                    self.add("prose", reply.prose.strip())
            problems = [" ".join(problem.message.split()) for problem in reply.problems]
            shown = dataclasses.replace(reply, prose="")
            results = [*applied.results, *applied.checks]
            next_request, hint = reply_hints(machine, problems)
            lines = self.renderer().reply(
                shown,
                results,
                detail_root=machine.session.dir,
                next_request=next_request,
                relay_hint=hint,
            )
            text = "\n".join(lines).strip("\n")
            if text.strip():
                self.add("tools", text, turn=applied.turn_id)
            if any(is_check_result(result) for result in applied.checks):
                self._checks = machine.state.last_check_passed
            self._prose_shown = applied.turn_id
        prefix = f"{applied.turn_id}: " if applied is not None else ""

        def duplicate(note: str) -> bool:
            return bool(prefix) and note.startswith(prefix) and note[len(prefix) :] in problems

        self.io.flush_notes(duplicate)
        return reply

    def _show(self, machine: StepMachine, outcome: TickOutcome) -> None:
        reply = self._shown_reply
        if reply is None:
            reply = self._show_applied(machine)
        else:
            self.io.flush_notes()
        self._prose_shown = None
        self._shown_reply = None
        state = machine.state
        if isinstance(outcome, Prepared):
            if machine.backend.spec.asynchronous:
                self.relay = Relay(outcome.turn_id, max(outcome.parts, 1), max(outcome.part, 1))
        elif isinstance(outcome, WaitingForReply):
            reason = _rejected_reason(machine)
            if reason == "waiting":
                self.note = _gui_text(outcome.message)
            elif reason not in _SILENT_REJECTIONS:
                self.add("notice", _gui_text(outcome.message))
                self.io.show_hint(outcome.message)
        elif isinstance(outcome, Applied):
            pass
        elif isinstance(outcome, NeedsUser):
            self.relay = None
            self.add("question", outcome.question)
        elif isinstance(outcome, Finished):
            self.relay = None
            plan = machine.session.dir / PLAN_FILE
            if state.mode == "plan" and plan.is_file() and _has_plan(reply):
                self.add("plan", outcome.summary, saved_to=str(plan))
            else:
                self.add("answer", outcome.summary)
            self._summary(machine)
            self._net_changes(machine)
        elif isinstance(outcome, Stopped):
            self.relay = None
            self.add("error", f"stopped: {outcome.reason}")
            self._summary(machine, always=True)
            if outcome.reason.startswith(REPEATED_REFUSAL):
                chat = chat_damaged(machine.session, machine.backend.spec.asynchronous)
                text = REPEATED_REFUSAL_SHELL if chat else REPEATED_REFUSAL_SHELL_PLAIN
                self.add("notice", text.replace("/new-chat", "New chat"))
            if state.state in FINISHED_STATES:
                self.machine = None
                self.add("notice", "the conversation ended; the next message starts a new one")
        elif isinstance(outcome, BackendFailed):
            self.add("error", printable_error(str(outcome.error), self.config))
        self.touch()

    def _changed_paths(self, machine: StepMachine) -> set[str]:
        return {
            str(event.get("path"))
            for event in machine.session.events()
            if isinstance(event.get("seq"), int)
            and event["seq"] > self._start_seq
            and event.get("type") in ("file_written", "file_deleted")
        }

    def _net_changes(self, machine: StepMachine) -> None:
        if machine.state.mode not in ("edit", "auto"):
            return
        lines = net_change_report(self.root, self.config, machine.session)
        if lines == [_NO_NET_CHANGES] and not self._changed_paths(machine):
            return
        if lines:
            self.add("notice", "\n".join(lines))

    def _summary(self, machine: StepMachine, *, always: bool = False) -> None:
        changed = len(self._changed_paths(machine))
        turns = machine.state.turns_total - self._start_turns
        parts: list[str] = []
        if changed:
            parts.append(f"{changed} file{'s' if changed != 1 else ''} changed")
        if self._checks is not None:
            parts.append("checks passed" if self._checks else "checks failed")
        if parts or always or turns > 1:
            parts.append(f"{turns} model turn{'s' if turns != 1 else ''}")
        if parts:
            self.add("summary", " · ".join(parts))

    def _model_reply(self, machine: StepMachine, turn_id: str, *, after: int = 0) -> ModelReply:
        empty = ModelReply(
            raw="", prose="", actions=(), problems=(), reply_to=None, has_sentinels=True
        )
        if getattr(machine.backend.codec, "name", None) != "text":
            return empty
        ref: str | None = None
        for event in machine.session.events():
            if (
                event.get("type") == "reply_received"
                and event.get("turn") == turn_id
                and event.get("dry_run") is not True
                and isinstance(event.get("reply"), str)
                and (not after or (isinstance(event.get("seq"), int) and event["seq"] > after))
            ):
                ref = event["reply"]
        if ref is None:
            return empty
        try:
            text = (machine.session.dir / ref).read_bytes().decode("utf-8")
            return machine.backend.codec.parse(RawReply(text=text, message=None, usage=None), None)
        except (OSError, UnicodeDecodeError, UlakError):
            return empty

    # Commands

    def _copy(self) -> None:
        machine = self._active()
        if machine is None or machine.state.state != "AWAITING_REPLY":
            self.add("notice", "no request is waiting for its reply")
            return
        if self._place_again(machine):
            self._turn_loop()

    def _place_again(self, machine: StepMachine) -> bool:
        submission = machine.state.submission
        place_again = getattr(machine.backend.transport, "place_again", None)
        if submission is None or not callable(place_again):
            self.add("notice", "the backend has no clipboard to place the request on")
            return False
        placed = place_again(submission)
        record_placed(machine.session, placed)
        parts = max(len(placed.parts), 1)
        self.relay = Relay(placed.turn_id, parts, min(max(placed.part_index, 1), parts), True)
        self.touch()
        return True

    def _set_mode(self, wanted: str) -> None:
        wanted = wanted.lower()
        if wanted not in MODES:
            self.add("error", f"unknown mode {wanted}; one of {', '.join(MODES)}")
            return
        self.mode = wanted
        machine = self._active()
        result = f"Work mode: {self.mode}"
        if machine is not None and machine.state.state in _OPEN_TURN:
            if machine.state.mode != self.mode:
                result += f" from your next message; the open request stays in {machine.state.mode}"
        elif machine is not None:
            result += " from your next message"
        self.add("command", result, command=f"mode {self.mode}")

    def _switch_mode(self, wanted: str) -> None:
        """`mode` with `now`: the open request is replaced by one in the new mode."""
        machine = self._active()
        if wanted not in MODES or machine is None or machine.state.state != "AWAITING_REPLY":
            self._set_mode(wanted)
            return
        self.mode = wanted
        machine.switch_mode(cast(Mode, wanted))
        self.add("command", f"Work mode: {wanted}", command=f"mode {wanted}")
        self._turn_loop()

    def _app_approval(self, wanted: str) -> None:
        """`approval` from the app that started ulak with --app-approval (ADR 0049)."""
        if wanted not in ("ask", "most", "auto"):
            raise UlakError(f"unknown approval {wanted!r}; ask, most or auto")
        approval = cast(ApprovalMode, wanted)
        with self.cond:
            self.config = _with_approval(self.config, approval)
            if self.machine is not None:
                self.machine.approval = approval
            self._changed()

    def _set_approval(self, wanted: str) -> None:
        if wanted == "ask":
            machine = self.machine
            if machine is not None:
                machine.approval = "ask"
            self.config = _with_approval(self.config, "ask")
            self.add("command", "Approval: ask; every confirmation is asked from now on")
        elif wanted == "auto":
            self.add(
                "error",
                "approval auto is set only when ulak starts: run ulak gui --auto-approve, or set "
                '[commands] approval = "auto" in the global configuration file',
            )
        else:
            self.add("error", f"unknown approval mode {wanted}; ask or auto")

    def _new(self) -> None:
        machine = self._active()
        if machine is not None and machine.state.state in _OPEN_TURN:
            question = (
                f"request {_turn(machine)} is still open; a new conversation ends this one and "
                "leaves it unanswered; start a new conversation? [y/N]"
            )
            if self.io.choose(question) != "y":
                return
        self._end("ended with New conversation")
        text = "new conversation: your next message starts it"
        if self.backend.spec.asynchronous:
            text = "new conversation: open a new chat in the browser; your next message starts it"
        self.add("command", text, command="new")

    def _new_chat(self) -> None:
        machine = self._active()
        if machine is None:
            self.add("notice", "no conversation yet; the next message starts one in a new chat")
            return
        waiting = machine.state.state == "AWAITING_REPLY"
        machine.new_chat()
        self.add(
            "command",
            "same conversation, new chat: open a new chat in the browser; the next request is a "
            "bootstrap with the progress so far",
            command="new-chat",
        )
        if waiting:
            self._turn_loop()

    def _set_watch(self, on: bool) -> None:
        self._watch_wanted = on
        self.watch_clipboard = on and self.clipboard is not None
        self.touch()

    def _suggest_new_chat(self, machine: StepMachine) -> None:
        """DESIGN.md 8.5: after `turns_per_chat` requests, suggest a new browser chat once."""
        if self._suggested_for == machine.session.id:
            return
        options = getattr(self.backend, "options", None)
        limit = options.get("turns_per_chat") if isinstance(options, Mapping) else None
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
            return
        if machine.state.chat_turns < limit:
            return
        self._suggested_for = machine.session.id
        self.add(
            "notice",
            f"this browser chat has had {machine.state.chat_turns} requests "
            f"(turns_per_chat = {limit}); Fresh browser chat moves the conversation to a new "
            "browser chat if the chat gets slow or forgetful (optional)",
        )


def _last_user_seq(session: Session) -> int | None:
    """The event seq of the last `user_message` of `session` (G5)."""
    found: int | None = None
    for event in session.events():
        seq = event.get("seq")
        if event.get("type") == "user_message" and isinstance(seq, int):
            found = seq
    return found


def _gui_text(message: str) -> str:
    """A step machine message in the words of the gui."""
    for old, new in _GUI_WORDS:
        message = message.replace(old, new)
    return _shell_text(message).replace("/copy", "Copy again")


def _final_body(reply: ModelReply) -> str | None:
    return final_body(reply)

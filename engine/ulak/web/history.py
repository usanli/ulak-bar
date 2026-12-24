"""The history of the gui session: reopening a stored session, rewind, undo.

`HistoryMixin._select` makes a stored session the open one and replays
its events as transcript blocks. `_rewind` goes back to before a
message (G5) and `_undo` runs `ulak undo` for the open conversation.
"""

from __future__ import annotations

import contextlib
import dataclasses
import io
from collections.abc import Mapping
from typing import Any

from ulak.cli.shell import (
    _OPEN_TURN,
    _SHOWN_AS_TEXT,
    _history_line,
    _last_seq,
    _turn,
    _without_image_line,
)
from ulak.core.loop import StepMachine, load_session, rewound_seqs
from ulak.core.session import FINISHED_STATES
from ulak.core.types import AskUser, UlakError
from ulak.web.core import Relay, SessionCore

# Verbs whose result is the answer, plan or question block itself.


class HistoryMixin(SessionCore):
    """Opening a stored session into the transcript, rewind (G5) and undo."""

    def _select(self, session_id: str, *, again: bool = False) -> None:
        session = load_session(self.root, session_id, self.registry)
        if not again and session.state.backend != self.backend.spec.name:
            self.add("error", "that session used another backend; start ulak gui with it")
            return
        if not again and self.machine is not None and self.machine.session.id == session.id:
            self.add("notice", "already in this session; Continue resumes an open request")
            return
        machine = self._make_machine(session)
        previous = self._active()
        with self.cond:
            self.blocks.clear()
            self.epoch += 1
            self._changed()
        if previous is not None and previous.state.state in _OPEN_TURN:
            self.add(
                "notice",
                f"request {_turn(previous)} of session {previous.session.id} is saved, not "
                "abandoned",
            )
        self.machine = machine
        self.last_session = session.id
        self._chats_changed()
        self.mode = session.state.mode
        self.relay = None
        self.note = None
        self._start_seq = _last_seq(session)
        self._start_turns = session.state.turns_total
        if not again:
            self.add("notice", f"session {session.id}: {session.state.state}")
        events = list(session.events())
        hidden = rewound_seqs(events)
        for event in events:
            if event.get("seq") in hidden:
                continue
            kind = event.get("type")
            if kind == "rewound":
                self.add("notice", "the conversation was rewound to here")
            elif kind == "user_message":
                self.add(
                    "user",
                    _without_image_line(str(event.get("text", ""))),
                    seq=event.get("seq"),
                )
            elif kind == "reply_received" and not event.get("dry_run"):
                turn = event.get("turn")
                if isinstance(turn, str):
                    self._replay_reply(machine, turn)
            elif kind == "action_result" and event.get("verb") not in _SHOWN_AS_TEXT:
                self.add("tools", _history_line(event.get("verb", "Tool"), event))
            elif kind == "undo":
                self.add("tools", _history_line(f"UNDO {event.get('path', '')}", event))
            elif kind == "state_changed" and event.get("summary"):
                self.add("answer", str(event["summary"]))
            elif (
                kind == "state_changed"
                and event.get("to") in ("STOPPED", "IDLE")
                and event.get("reason")
            ):
                self.add("error", f"stopped: {event['reason']}")
            elif kind == "user_answer":
                self.add("user", str(event.get("answer", "")))
        if self.backend.spec.asynchronous and not again:
            self.add(
                "notice",
                "open the matching browser chat yourself before going on; switching does not "
                "copy, send or consume a reply",
            )
        if session.state.state in FINISHED_STATES:
            self.machine = None
            self.add("notice", "finished session: history only; the next message starts a new one")
        elif session.state.state in _OPEN_TURN:
            self.add("notice", "the saved request is paused; Continue resumes it")
            submission = session.state.submission
            if submission is not None and session.state.state == "AWAITING_REPLY":
                parts = max(len(submission.parts), 1)
                self.relay = Relay(
                    submission.turn_id,
                    parts,
                    min(max(submission.part_index, 1), parts),
                    restored=True,
                )

    def _replay_reply(self, machine: StepMachine, turn: str) -> None:
        """A stored reply in a reopened session: its prose, refused blocks and question."""
        reply = self._model_reply(machine, turn)
        if reply.prose.strip():
            self.add("prose", reply.prose.strip())
        if reply.problems:
            shown = dataclasses.replace(reply, prose="")
            lines = self.renderer().reply(shown, [], next_request=False)
            text = "\n".join(lines).strip("\n")
            if text.strip():
                self.add("tools", text, turn=turn)
        for action in reply.actions:
            if isinstance(action, AskUser):
                self.add("question", action.question)

    def _rewind(self, payload: Mapping[str, Any]) -> None:
        """`rewind`: go back to before a message of the open chat (G5)."""
        seq = payload.get("seq")
        if not isinstance(seq, int) or isinstance(seq, bool):
            raise UlakError("the message to rewind to is missing")
        machine = self.machine
        if machine is None:
            raise UlakError("rewind works on the open chat; open it first")
        result = machine.rewind(seq)
        self.relay = None
        self.note = None
        self._select(machine.session.id, again=True)
        restored = sum(1 for o in result.outcomes if o.status in ("restored", "deleted"))
        self.add(
            "notice",
            f"rewound to before your message: {restored} file{'' if restored == 1 else 's'} "
            "restored; the message is back in the box to edit and send again",
        )
        for outcome in result.outcomes:
            if outcome.status in ("conflict", "missing"):
                self.add("warning", f"warning: {outcome.path} not restored: {outcome.detail}")
        if self.backend.spec.asynchronous:
            self.add(
                "notice",
                "the next request starts a new browser chat: open a new chat in the browser "
                "before you paste it",
            )
        self._give_back(result.text)

    def _undo(self, what: str) -> None:
        from ulak.cli import build_parser

        machine = self.machine
        session_id = machine.session.id if machine is not None else self.last_session
        if session_id is None:
            self.add("notice", "nothing to undo: no conversation yet")
            return
        if self.io.choose("undo the last step of this conversation? [y/N]") != "y":
            return
        argv = ["--root", str(self.root), "--no-input", "undo"]
        if what == "session":
            argv.append("--session")
        captured = io.StringIO()
        with contextlib.redirect_stdout(captured), contextlib.redirect_stderr(captured):
            try:
                parsed = build_parser(self.config.core.plugins).parse_args(argv)
                parsed.only_session = session_id
                handler = getattr(parsed, "handler", None)
                if callable(handler):
                    handler(parsed)
            except SystemExit:
                pass
        self.add("command", captured.getvalue().strip() or "undo: nothing printed", command="undo")
        self._reload()

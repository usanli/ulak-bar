"""Conversation sessions of the step machine (ADR 0029).

The user's next message and its images (ADR 0034), the mode, the end of a
conversation, rewind (G5) and a new chat (DESIGN.md 8.5).
"""

from __future__ import annotations

import copy
import dataclasses
import json
import re
import typing
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from ulak.core.context.builder import LABEL_TASK, redaction_report
from ulak.core.images import describe as describe_image
from ulak.core.images import from_bytes as image_from_bytes
from ulak.core.session import FINISHED_STATES
from ulak.core.step_core import MachineCore
from ulak.core.step_types import TURN_IMAGES
from ulak.core.types import ContextItem, ImageAttachment, Mode, UlakError
from ulak.core.undo import UndoOutcome, UndoStore
from ulak.platform import fileops

# What the conversation's end is called when the caller names nothing.
CONVERSATION_ENDED = "the conversation ended"
# The states in which the user may add a message or change the mode.
_OPEN_FOR_USER: frozenset[str] = frozenset({"NEW", "IDLE"})

# Images of user messages (ADR 0034): kept under the session directory
# (per turn, step_types.TURN_IMAGES names those sent with its request).
IMAGES_FOLDER = "images"

_IMAGE_SUFFIX = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
}


@dataclasses.dataclass(frozen=True)
class RewindResult:
    """What `StepMachine.rewind` did (G5)."""

    text: str  # the message the conversation went back to before (as logged)
    turns: tuple[str, ...]  # the turns undone, oldest first
    outcomes: tuple[UndoOutcome, ...]  # one per file change reversed


def rewound_seqs(events: Iterable[Mapping[str, Any]]) -> set[int]:
    """The event seqs a replay hides: from each rewound message up to its `rewound` event."""
    hidden: set[int] = set()
    ranges: list[tuple[int, int]] = []
    listed = list(events)
    for event in listed:
        start = event.get("to_seq")
        end = event.get("seq")
        if event.get("type") == "rewound" and isinstance(start, int) and isinstance(end, int):
            ranges.append((start, end))
    for event in listed:
        seq = event.get("seq")
        if isinstance(seq, int) and any(start <= seq < end for start, end in ranges):
            hidden.add(seq)
    return hidden


class ConversationMixin(MachineCore):
    """User messages, the mode, rewind and a new chat; a part of StepMachine."""

    # Conversation sessions (ADR 0029)

    def add_user_message(
        self,
        text: str,
        *,
        mode: Mode | None = None,
        images: Sequence[ImageAttachment] = (),
    ) -> None:
        """Record the user's next message; the next tick sends it (ADR 0029).

        Only for a conversation session, in NEW or IDLE; raises UlakError
        otherwise, for an empty message, and for a message that holds a
        detected secret while `[redact] mode` is block (nothing is recorded
        then). Line ends become LF and blank lines around the text go.

        The message is stored and logged (`user_message` event) redacted,
        and the user is told what was redacted. In NEW it becomes the task
        of the bootstrap (added to a task given at creation). In IDLE it is
        the task part of the next request, and the iteration and turn
        limits move by what was used so far, so they count per message, and
        the count of blocks refused in a row starts again; a second message
        before the next tick is added to the first.
        `mode`, when given, changes the mode first (`set_mode`).

        `images` (ADR 0034) are kept in the session's `images/` folder and
        go with the next request: an API backend sends them as image parts
        of the user message, and for a relay backend the shell puts each
        on the clipboard after the request. The message says which images
        come with it; a message of images only gets a short text. Images
        are not redacted: redaction works on text.
        """
        state = self.state
        if not state.conversation:
            raise UlakError(
                f"session {self.session.id} is not a conversation; start a new session for "
                "another task"
            )
        if state.state not in _OPEN_FOR_USER:
            raise UlakError(
                f"session {self.session.id} is {state.state}: a new message can be added "
                "once the model has finished the current one"
            )
        message = text.replace("\r\n", "\n").replace("\r", "\n").strip("\n")
        if not message.strip() and images:
            message = "Look at the attached image" + ("s." if len(images) > 1 else ".")
        if not message.strip():
            raise UlakError("the message is empty")
        # A copy decides block mode, so a refused message leaves no trace
        # in the session map either.
        if copy.deepcopy(self.redactor).redact(message, LABEL_TASK).blocked:
            raise UlakError(
                "the message was not recorded: [redact] mode is block and it holds a "
                "detected secret"
            )
        if mode is not None:
            self.set_mode(mode)
        result = self.redactor.redact(message, LABEL_TASK)
        if result.hits:
            hits = ",".join(f"{rule}:{count}" for rule, count in result.hits)
            report = ContextItem(
                kind="task", label="your message", text="", priority=0, meta={"redacted": hits}
            )
            for line in redaction_report([report]):
                self.io.notify(line)
        redacted = result.text
        if images:
            redacted += "\n\n" + self._attach(images)
        if state.state == "NEW":
            state.task = f"{state.task.rstrip()}\n\n{redacted}" if state.task.strip() else redacted
        elif state.message_pending and state.user_message is not None:
            state.user_message = f"{state.user_message}\n\n{redacted}"
        else:
            # DESIGN.md 6.5: the limits count per user message, and so do
            # refusals in a row (decision 0031, change of 2026-10-26).
            state.refused_blocks = []
            iterations = state.max_iterations - state.iteration_base
            turns = state.max_turns - state.turns_base
            state.iteration_base = state.iteration
            state.turns_base = state.turns_total
            state.max_iterations = state.iteration + iterations
            state.max_turns = state.turns_total + turns
            state.user_message = redacted
            state.message_pending = True
        self.session.append_event("user_message", turn=f"t{state.turn + 1}", text=redacted)
        self._save()

    def _attach(self, images: Sequence[ImageAttachment]) -> str:
        """Keep `images` under `images/` as pending; the line the message gets about them."""
        folder = self.session.dir / IMAGES_FOLDER
        folder.mkdir(parents=True, exist_ok=True)
        state = self.state
        names: list[str] = []
        for image in images:
            number = len(list(folder.iterdir())) + 1
            suffix = _IMAGE_SUFFIX.get(image.media_type, ".img")
            name = f"image-{number:03d}{suffix}"
            fileops.atomic_write_bytes(folder / name, image.data)
            state.pending_images.append(name)
            names.append(f"{image.name} ({describe_image(image)})")
            self.session.append_event(
                "image_attached",
                name=name,
                shown=image.name,
                media_type=image.media_type,
                bytes=len(image.data),
            )
        listed = "; ".join(names)
        if self.backend.spec.asynchronous:
            if len(names) == 1:
                return f"[The user pastes 1 image into the chat right after this message: {listed}]"
            return (
                f"[The user pastes {len(names)} images into the chat right after this message, "
                f"in this order: {listed}]"
            )
        return f"[Attached {'image' if len(names) == 1 else 'images'}: {listed}]"

    def _images(self, names: Sequence[str]) -> tuple[ImageAttachment, ...]:
        """The images kept under `images/` with these names (an unreadable one is left out)."""
        folder = self.session.dir / IMAGES_FOLDER
        found: list[ImageAttachment] = []
        for name in names:
            try:
                found.append(image_from_bytes((folder / name).read_bytes(), name))
            except (OSError, UlakError):
                continue
        return tuple(found)

    def _turn_image_names(self, turn_id: str) -> list[str]:
        try:
            raw = (self.session.dir / "turns" / turn_id / TURN_IMAGES).read_bytes()
            data = json.loads(raw.decode("utf-8"))
        except (OSError, ValueError):
            return []
        return [name for name in data if isinstance(name, str)] if isinstance(data, list) else []

    def turn_images(self, turn_id: str) -> list[Path]:
        """The image files that go with turn `turn_id`'s request, in order (ADR 0034)."""
        folder = self.session.dir / IMAGES_FOLDER
        return [folder / name for name in self._turn_image_names(turn_id)]

    def switch_mode(self, mode: Mode) -> None:
        """Change the mode while a request waits for its reply.

        That request is dropped; the next one is a bootstrap, which carries
        the new mode's rules and the progress so far. Elsewhere `set_mode`.
        """
        if self.state.state in _OPEN_FOR_USER:
            self.set_mode(mode)
            return
        if mode not in typing.get_args(Mode):
            raise UlakError(f"unknown mode {mode!r}")
        self.new_chat()
        self._change_mode(mode)

    def set_mode(self, mode: Mode) -> None:
        """Change the session's mode in NEW or IDLE; logs `mode_changed` (ADR 0029).

        An incremental request in the same chat then tells the model the new
        mode and gives it the reply protocol of that mode; a bootstrap
        carries it anyway. Raises UlakError for an unknown mode or another
        state.
        """
        if mode not in typing.get_args(Mode):
            names = ", ".join(typing.get_args(Mode))
            raise UlakError(f"unknown mode {mode!r}; the modes are {names}")
        state = self.state
        if state.state not in _OPEN_FOR_USER:
            raise UlakError(
                f"session {self.session.id} is {state.state}: the mode can change before the "
                "first request or once the model has finished a message"
            )
        self._change_mode(mode)

    def _change_mode(self, mode: Mode) -> None:
        state = self.state
        if mode == state.mode:
            return
        before = state.mode
        state.mode = mode
        self.session.append_event(
            "mode_changed", **{"turn": f"t{state.turn}", "from": before, "to": mode}
        )
        self._save()

    def end_conversation(self, text: str = CONVERSATION_ENDED) -> None:
        """Finish the session: DONE from IDLE, STOPPED from any other open state.

        `text` is the summary or reason of the `state_changed` event.
        Session.finish deletes the redaction map. A finished session is left
        as it is.
        """
        state = self.state
        if state.state in FINISHED_STATES:
            return
        self._finish("DONE" if state.state == "IDLE" else "STOPPED", text)

    def rewind(self, message_seq: int, *, force: bool = False) -> RewindResult:
        """Go back to before the user message logged as event `message_seq` (G5).

        Every file change logged after that message is reversed as one undo
        step (a file changed since by someone else is a conflict and is
        left alone, unless `force`). The conversation goes back to IDLE: an
        open request is dropped, the pending results, question and images
        go, the limits start again with the same per-message allowance,
        and the outcome of the checks is forgotten, since no check has run
        on the restored files. The next request starts a new chat
        (as `new_chat`), so the model does not build on the turns that were
        undone, and it carries a note that says the conversation went back.
        A `rewound` event names the message and the turns; `rewound_seqs`
        hides the events in between from a replay. Raises UlakError for a
        session that is not a conversation, a finished one, and a seq that
        is not a user message of this session.
        """
        state = self.state
        if not state.conversation:
            raise UlakError(
                f"session {self.session.id} is not a conversation; it cannot be rewound"
            )
        if state.state in FINISHED_STATES:
            raise UlakError(
                f"session {self.session.id} is finished ({state.state}); start a new one"
            )
        events = list(self.session.events())
        message = next(
            (
                event
                for event in events
                if event.get("type") == "user_message" and event.get("seq") == message_seq
            ),
            None,
        )
        if message is None:
            raise UlakError("that message is not in this conversation")
        text = str(message.get("text", ""))
        numbers = sorted(
            {
                int(turn[1:])
                for event in events
                if event.get("type") == "turn_prepared"
                and isinstance(event.get("seq"), int)
                and event["seq"] > message_seq
                and isinstance(turn := event.get("turn"), str)
                and re.fullmatch(r"t\d+", turn)
            }
        )
        turns = tuple(f"t{number}" for number in numbers)
        files = self.context.for_turn(f"t{max(state.turn, 1)}").files
        outcomes = UndoStore(self.session, files).undo_since(message_seq, force=force)
        state.submission = None
        if state.state == "AWAITING_REPLY":
            state.state = "IDLE"
        self._reset_chat()
        state.state = "IDLE"
        state.pending_results = []
        state.pending_question = None
        state.pending_images = []
        state.user_message = None
        state.message_pending = False
        # The next message gets the full allowance again (DESIGN.md 6.5):
        # the bases move to now and the limits move with them.
        iteration_allowance = state.max_iterations - state.iteration_base
        turn_allowance = state.max_turns - state.turns_base
        state.iteration_base = state.iteration
        state.turns_base = state.turns_total
        state.max_iterations = state.iteration + iteration_allowance
        state.max_turns = state.turns_total + turn_allowance
        # No check has run on the files as the rewind left them, and the
        # change an earlier outcome was about may be undone: the new chat
        # must not be told that checks failed or passed (M1.T10).
        state.last_check_passed = None
        first = text.strip().splitlines()[0] if text.strip() else ""
        if len(first) > 120:
            first = first[:117].rstrip() + "..."
        state.rewind_note = (
            f'I went back to before my message "{first}". Every file change made after it was '
            "undone, so the files are as they were before that message, and the work after it "
            "is cancelled. My new message follows."
        )
        self.session.append_event(
            "rewound",
            to_seq=message_seq,
            turns=list(turns),
            files=sum(1 for outcome in outcomes if outcome.status in ("restored", "deleted")),
            conflicts=[outcome.path for outcome in outcomes if outcome.status == "conflict"],
        )
        self._save()
        return RewindResult(text, turns, tuple(outcomes))

    def new_chat(self) -> None:
        """Mark the next request as a bootstrap in a new chat (DESIGN.md 8.5).

        Resets the ledger, the chat turn counter and the count of blocks
        refused in a row (decision 0031) and tells the backend to start a
        new conversation. A submission that is waiting for a reply
        is discarded, so the next tick prepares the bootstrap with the
        progress section. In a conversation session whose current message
        has had no reply yet, the state goes back to IDLE with the message
        waiting, so the bootstrap carries it as its task. Raises UlakError
        for a finished session.
        """
        if self.state.state in FINISHED_STATES:
            raise UlakError(f"session {self.session.id} is finished ({self.state.state})")
        self._reset_chat()
        self._save()

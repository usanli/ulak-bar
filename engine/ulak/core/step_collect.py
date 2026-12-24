"""Step 2 of the tick: collect a reply (DESIGN.md 6.2).

A reply that must not be consumed (WAITING, another turn, a duplicate,
text without blocks, a copy of the request) is rejected; a lost
conversation resets the chat. Logging a reply redacts it, a native one
value by value.
"""

from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Callable, Mapping
from typing import Any

from ulak.core.redact.redactor import Redactor
from ulak.core.step_copy import RequestCopy, request_copy
from ulak.core.step_core import MachineCore
from ulak.core.step_types import REPLY_ORIGIN, BackendFailed, TickOutcome, WaitingForReply
from ulak.core.types import BackendError, ConversationLost, ModelReply, UlakError

# At most this many characters of reply text that is not consumed are shown
# (DESIGN.md 8.2).
EXCERPT_CHARS = 40


def reply_hash(text: str) -> str:
    """The duplicate hash of a reply: SHA-256 of its normalised, redacted text (DESIGN.md 7.6)."""
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


# Keys of a native assistant message whose string values are structure, not
# text the model wrote: never redacted (an entropy rule would otherwise take
# a server's call id for a token).
_MESSAGE_STRUCTURE_KEYS = frozenset({"role", "id", "type", "name", "tool_call_id"})


def _native_message(text: str) -> dict[str, Any] | None:
    """The assistant message a logged native reply holds, or None for other text.

    The `reply.txt` of a native reply (`ModelReply.message` set) is the
    redacted message as `json.dumps(message, sort_keys=True)`, the text of
    the D 7.6 hash (DESIGN.md 12.1).
    """
    if not text.startswith("{"):
        return None
    try:
        value = json.loads(text)
    except (ValueError, RecursionError):
        return None
    if not isinstance(value, dict) or value.get("role") != "assistant":
        return None
    return value


def _message_text(message: Mapping[str, Any]) -> str:
    """The content of an assistant message as text: a string, or its text parts joined."""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            part["text"]
            for part in content
            if isinstance(part, Mapping) and isinstance(part.get("text"), str)
        )
    return ""


def _redacted_json(value: Any, redact: Callable[[str], str], key: str = "") -> Any:
    """A decoded native message with every string the model wrote redacted.

    Strings under `_MESSAGE_STRUCTURE_KEYS` are kept. A tool call's
    `arguments` string is decoded and redacted value by value, so the rules
    see file text with its line breaks and quotes (DESIGN.md 11.5); it is
    encoded again only when a value changed.
    """
    if isinstance(value, str):
        if key in _MESSAGE_STRUCTURE_KEYS:
            return value
        if key == "arguments":
            try:
                decoded = json.loads(value)
            except (ValueError, RecursionError):
                decoded = None
            if isinstance(decoded, (dict, list)):
                done = _redacted_values(decoded, redact)
                return value if done == decoded else json.dumps(done, ensure_ascii=False)
        return redact(value)
    if isinstance(value, Mapping):
        if key == "arguments":
            return _redacted_values(value, redact)
        return {name: _redacted_json(item, redact, str(name)) for name, item in value.items()}
    if isinstance(value, list):
        return [_redacted_json(item, redact) for item in value]
    return value


def _redacted_values(value: Any, redact: Callable[[str], str]) -> Any:
    """Decoded tool call arguments with every string value redacted (keys kept)."""
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, Mapping):
        return {name: _redacted_values(item, redact) for name, item in value.items()}
    if isinstance(value, list):
        return [_redacted_values(item, redact) for item in value]
    return value


# The message for blank reply text (DESIGN.md 8.2): from the clipboard of a
# relay backend, and from a synchronous backend, which has no clipboard.
EMPTY_CLIPBOARD = "the clipboard is empty; nothing applied"
EMPTY_REPLY = "the reply has no text; nothing applied"

# The finishes of a reply that the event log names as a `warning` (D 12.2,
# M2-2): only the abnormal ones. "stop" ends every normal reply and
# "tool_calls" every normal tools-codec reply.
ABNORMAL_FINISHES: Mapping[str, str] = {
    "content_filter": "the backend's content filter stopped the reply",
    "length": "the backend stopped the reply at its length limit",
}

# How every ConversationLost message of a backend ends (DESIGN.md 6.2 step 2).
NEW_CHAT_BOOTSTRAP = "a new chat starts with a bootstrap request"


def _lost_detail(error: ConversationLost) -> str:
    """The message of a lost conversation without the new-chat phrase it ends with."""
    text = str(error).strip()
    for tail in (f"; {NEW_CHAT_BOOTSTRAP}", NEW_CHAT_BOOTSTRAP):
        if text.endswith(tail):
            text = text[: -len(tail)].rstrip(" ;,")
            break
    return text or "no detail"


def _excerpt(text: str) -> str:
    """At most the first 40 printable characters of the first non-blank line."""
    line = next((line for line in text.split("\n") if line.strip()), "")
    printable = "".join(c if c.isprintable() else " " for c in line.strip())
    return printable[:EXCERPT_CHARS]


class CollectMixin(MachineCore):
    """Collecting a reply (step 2); a part of StepMachine."""

    # Step 2: collect

    def _collect(self, prepare_next: bool) -> TickOutcome:
        state = self.state
        submission = state.submission
        if submission is None:
            raise UlakError(
                f"session {self.session.id}: state AWAITING_REPLY has no submission; "
                "run `ulak new-chat` to start over in a new chat"
            )
        turn_id = submission.turn_id
        try:
            reply = self.backend.collect(submission, None)
        except ConversationLost as error:
            return self._conversation_lost(turn_id, error, prepare_next)
        except BackendError as error:
            return BackendFailed(error)
        if reply is None:
            return WaitingForReply(
                turn_id,
                f"the clipboard still holds the request for {turn_id}; "
                "paste it into the chat and copy the reply",
            )
        warning = ABNORMAL_FINISHES.get(reply.finish_reason or "")
        if warning is not None:
            # D 12.2: an abnormal finish is logged before the reply is
            # consumed or rejected; "stop" and "tool_calls" are normal (M2-2).
            self.session.append_event(
                "warning", turn=turn_id, finish_reason=reply.finish_reason, message=warning
            )
        # Redacted on a copy of the redactor: content that is not consumed
        # must not enter the session map either.
        logged = self._logged_reply(reply, copy.deepcopy(self.redactor))
        native = reply.message is not None
        digest = reply_hash(logged) if reply.raw or native else None
        relay = self.backend.spec.asynchronous
        if not native and not reply.raw.strip():
            # An empty clipboard is never a reply (DESIGN.md 8.2): nothing to ask about.
            # A synchronous backend has no clipboard: its reply had no text.
            empty = EMPTY_CLIPBOARD if relay else EMPTY_REPLY
            return self._reject(turn_id, "empty", digest, empty)
        found = request_copy(
            # A native reply's tool call arguments are its block bodies: only
            # the message's text is searched, as only the text outside the
            # bodies of a text reply is (D 8.2).
            _message_text(reply.message) if reply.message is not None else reply.raw,
            self.session.id,
            submission,
            has_reply_id=reply.reply_to is not None,
            body_verbs=frozenset(
                spec.verb for spec in self.tools.all() if spec.kind != "single_line"
            ),
        )
        if found is not None:
            return self._reject(turn_id, "request_copy", digest, self._copy_message(found, turn_id))
        if digest is not None and digest in self.foreign_replies:
            where = self.foreign_replies[digest]
            same = f"{where} consumed a reply with the same text after the request for {turn_id}"
            question = (
                f"{same} of session {self.session.id} was placed; apply it to session "
                f"{self.session.id} as well? [y/N]"
            )
            if self.io.confirm(question) is not True:
                return self._reject(
                    turn_id,
                    "other_session",
                    digest,
                    f"{same} was placed; nothing applied; if it answers {turn_id} of session "
                    f"{self.session.id}, run `ulak go` in a terminal and answer y; otherwise "
                    f"{self._place_again_hint(turn_id)}",
                )
        other = reply.reply_to is not None and reply.reply_to != turn_id
        blockless = not native and not reply.has_sentinels and reply.reply_to is None
        if submission.part_index < len(submission.parts) and not other:
            if blockless:
                # Text with no sentinel line (a refusal, other copied text) is
                # no evidence that the chat took the part (M1-10): ask first.
                start = self._blockless_start(logged)
                part, total = submission.part_index + 1, len(submission.parts)
                question = f"{start}; place part {part} of {total} anyway? [y/N]"
                if self.io.confirm(question) is not True:
                    return self._reject(
                        turn_id,
                        "no_sentinels",
                        digest,
                        f"{start}; nothing applied; part {part} of {total} was not placed; "
                        f"if the chat only acknowledged part {part - 1}, run `ulak go` in a "
                        "terminal and answer y, or copy its `@@ WAITING` line; if it refused, "
                        "start a new chat",
                    )
            if reply.actions:
                self.io.notify("the model replied before all parts arrived; that reply was ignored")
            return self._place_next_part(submission)
        if reply.waiting:
            return self._reject(
                turn_id,
                "waiting",
                digest,
                "the model is still waiting; run `ulak next` to re-place the final part",
            )
        if other:
            return self._reject(
                turn_id,
                "wrong_turn",
                digest,
                f"this reply is for {reply.reply_to}; the current turn is {turn_id} of session "
                f"{self.session.id}; nothing applied; {self._place_again_hint(turn_id)}",
            )
        if digest is not None and digest in state.consumed_reply_hashes:
            at = self._consumed_at(digest)
            earlier = f"the reply consumed at {at}" if at else "a reply consumed earlier"
            if reply.reply_to is not None:
                return self._reject(
                    turn_id,
                    "duplicate",
                    digest,
                    f"duplicate of {earlier}; nothing applied; copy the model's newest reply, "
                    f"or {self._place_again_hint(turn_id)}",
                )
            question = f"identical to {earlier}; apply anyway? [y/N]"
            if self.io.confirm(question) is not True:
                # The message states the outcome; the question is for the
                # prompt only (docs/plan-deviations.md, M1.11 review).
                return self._reject(
                    turn_id, "duplicate", digest, f"identical to {earlier}; nothing applied"
                )
        elif blockless:
            # Text only: a native message is the API's reply to the
            # request, not clipboard text (DESIGN.md 7.6).
            start = self._blockless_start(logged)
            if self.io.confirm(f"{start}; treat it as the model's reply? [y/N]") is not True:
                rejected = f"{start}; nothing applied"
                if relay:
                    rejected += (
                        f"; copy the model's whole reply to {turn_id} "
                        f"(it starts with `@@ REPLY {turn_id}`)"
                    )
                return self._reject(turn_id, "no_sentinels", digest, rejected)
        elif not native and reply.reply_to is None and self._require_reply_id():
            return self._reject(
                turn_id,
                "missing_reply_id",
                digest,
                f"the reply has no `@@ REPLY {turn_id}` line and require_reply_id is on; "
                "nothing applied",
            )
        return self._consume(reply, turn_id, digest, prepare_next)

    def _blockless_start(self, logged: str) -> str:
        """The start of the D 8.2 question and message for text without ulak blocks.

        A relay backend names the clipboard text; a synchronous backend has
        no clipboard, so its text is "the reply" (M2-3).
        """
        subject = "the clipboard text" if self.backend.spec.asynchronous else "the reply"
        return f"{subject} has no ulak blocks (starts with: {_excerpt(logged)})"

    def _logged_message(self, text: str) -> dict[str, Any] | None:
        """The assistant message of a logged native reply; None for text and relay backends."""
        if self.backend.spec.asynchronous:
            return None
        return _native_message(text)

    def _logged_reply(self, reply: ModelReply, redactor: Redactor) -> str:
        """The reply as logged and hashed (DESIGN.md 7.6, 11.5, 12.1).

        A text reply is its redacted `raw`. A native reply (`message` set)
        is its message with every string the model wrote redacted decoded
        (`_redacted_json`), written as `json.dumps(message, sort_keys=True)`.
        """
        if reply.message is None:
            return redactor.redact(reply.raw, REPLY_ORIGIN).text

        def redact(text: str) -> str:
            return redactor.redact(text, REPLY_ORIGIN).text

        return json.dumps(_redacted_json(reply.message, redact), sort_keys=True, default=str)

    def _copy_message(self, found: RequestCopy, turn_id: str) -> str:
        """The message for clipboard text that holds a request (`request_copy`)."""
        if found.kind == "other":
            return (
                f"the clipboard holds the request {found.turn or '?'} of session "
                f"{found.session}, not a reply for session {self.session.id}; nothing applied; "
                f"{self._place_again_hint(turn_id)}"
            )
        request = f"the request for {found.turn}" if found.turn else "(part of) a ulak request"
        if found.kind == "mixed":
            return (
                f"the clipboard holds {request} together with other text (the conversation "
                "copied as a whole?); nothing applied; copy only the model's reply, for "
                "example with the reply's copy button"
            )
        if found.turn is None:
            return (
                f"the clipboard holds {request}, not a reply; nothing applied; paste the "
                f"request for {turn_id} into the chat and copy only the model's reply"
            )
        return (
            f"the clipboard still holds the request for {turn_id}; paste it into the chat "
            "and copy the reply"
        )

    @staticmethod
    def _place_again_hint(turn_id: str) -> str:
        return (
            f"to answer {turn_id}, run `ulak next` to place its request again, paste it into "
            "the chat and copy the reply"
        )

    def _reject(
        self, turn_id: str, reason: str, digest: str | None, message: str
    ) -> WaitingForReply:
        """Not consumed: only the reason, the turn and the hash are kept (DESIGN.md 8.2)."""
        self.session.append_event("reply_rejected", turn=turn_id, reason=reason, sha256=digest)
        return WaitingForReply(turn_id, message)

    def _consumed_at(self, digest: str) -> str | None:
        found: str | None = None
        for event in self.session.events():
            if (
                event.get("type") == "reply_received"
                and event.get("sha256") == digest
                and not event.get("dry_run")
            ):
                turn = event.get("turn")
                found = turn if isinstance(turn, str) else found
        return found

    def _require_reply_id(self) -> bool:
        table = self.config.backends.get(self.backend.spec.name) or {}
        return table.get("require_reply_id") is True

    def _conversation_lost(
        self, turn_id: str, error: ConversationLost, prepare_next: bool
    ) -> TickOutcome:
        """New chat and a bootstrap in the same tick (DESIGN.md 6.2 step 2).

        With `prepare_next` False (`ulak apply`, which never sends,
        DESIGN.md 6.3 and 19 item 28) the chat is reset and saved and the
        tick returns BackendFailed; the next `go` or `next` sends the
        bootstrap.
        """
        self.session.append_event(
            "reply_rejected", turn=turn_id, reason="conversation_lost", sha256=None
        )
        self._reset_chat()
        if not prepare_next:
            self._save()
            self.io.notify(
                f"the conversation for {turn_id} was lost; the chat was reset and nothing "
                "was sent; run `ulak go` or `ulak next` to send the bootstrap in a new chat"
            )
            return BackendFailed(error)
        # The user is told as in the path above: the model loses its context.
        self.io.notify(
            f"the conversation for {turn_id} was lost ({_lost_detail(error)}); {NEW_CHAT_BOOTSTRAP}"
        )
        return self._prepare()

    def _reset_chat(self) -> None:
        """A new chat: ledger, chat turn counter and refused blocks start again.

        The refusal count means "in a row in this chat" (decision 0031,
        change of 2026-10-26): a bootstrap carries no R1 warning, so the
        new chat's model gets the same warn-then-stop chances.
        """
        state = self.state
        self.builder.ledger.reset()
        state.chat_turns = 0
        state.refused_blocks = []
        self.backend.reset_conversation()
        if state.state == "AWAITING_REPLY":
            state.submission = None
            if state.turns_total == 0:
                state.state = "NEW"
            elif (
                state.conversation
                and state.user_message is not None
                and state.turns_total == state.turns_base
            ):
                # No reply to the current message yet: send it again, as the
                # task of the new chat's bootstrap.
                state.state = "IDLE"
                state.message_pending = True
            else:
                state.state = "APPLIED"

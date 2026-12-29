"""Taking a reply, or saying why not.

Not taken: empty text, a copy of a text ulak made, a reply another chat
took, one for another turn, a duplicate, and text without commands unless
the user says that it is the reply. What is not taken is never stored: the
`reply_rejected` event holds only the reason, the turn and a SHA-256.
"""

from __future__ import annotations

import copy
import hashlib

from ulak.core.step_copy import RequestCopy, request_copy
from ulak.core.step_core import MachineCore
from ulak.core.step_types import REPLY_ORIGIN, TickOutcome, WaitingForReply
from ulak.core.types import UlakError

# At most this many characters of a reply that is not taken are shown.
EXCERPT_CHARS = 40


def reply_hash(text: str) -> str:
    """SHA-256 of the normalised, redacted text of a reply, to recognise it again."""
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def _excerpt(text: str) -> str:
    """At most the first 40 printable characters of the first non-blank line."""
    line = next((line for line in text.split("\n") if line.strip()), "")
    printable = "".join(c if c.isprintable() else " " for c in line.strip())
    return printable[:EXCERPT_CHARS]


class CollectMixin(MachineCore):
    """Collecting a reply; a part of StepMachine."""

    def _collect(self) -> TickOutcome:
        state = self.state
        submission = state.submission
        if submission is None:
            raise UlakError("the text that waits for a reply is lost; start a new chat")
        turn_id = submission.turn_id
        reply = self.relay.collect(submission)
        if reply is None:
            return WaitingForReply(
                turn_id, f"that is ulak's own text {turn_id}; paste it into the chat"
            )
        # Redacted on a copy of the redactor: content that is not taken
        # must not enter the session map either.
        logged = copy.deepcopy(self.redactor).redact(reply.raw, REPLY_ORIGIN).text
        digest = reply_hash(logged)
        if not reply.raw.strip():
            return self._reject(turn_id, "empty", digest, "the copied text is empty")
        found = request_copy(
            reply.raw,
            self.session.id,
            submission,
            has_reply_id=reply.reply_to is not None,
            body_verbs=frozenset(s.verb for s in self.tools.all() if s.kind in ("body", "edit")),
        )
        if found is not None:
            return self._reject(turn_id, "request_copy", digest, self._copy_message(found, turn_id))
        if digest in self.foreign_replies:
            where = self.foreign_replies[digest]
            question = f"{where} already took this same reply. Carry it out here as well? [y/N]"
            if self.io.confirm(question) is not True:
                return self._reject(
                    turn_id, "other_session", digest, f"{where} already took this same reply"
                )
        other = reply.reply_to is not None and reply.reply_to != turn_id
        blockless = not reply.has_sentinels and reply.reply_to is None
        if submission.part_index < len(submission.parts) and not other:
            if blockless:
                # Text without commands (a refusal, something else that was
                # copied) does not show that the chat took the part: ask first.
                part, total = submission.part_index + 1, len(submission.parts)
                start = f"the reply has no commands (it starts with: {_excerpt(logged)})"
                question = f"{start}; go on with part {part} of {total}? [y/N]"
                if self.io.confirm(question) is not True:
                    return self._reject(
                        turn_id, "no_sentinels", digest, f"{start}; part {part} was not copied"
                    )
            if reply.actions:
                self.io.notify("the model replied before all parts arrived; that reply was ignored")
            return self._place_next_part(submission)
        if reply.waiting:
            return self._reject(
                turn_id, "waiting", digest, "the model still waits; paste the last part again"
            )
        if other:
            return self._reject(
                turn_id,
                "wrong_turn",
                digest,
                f"this reply is for {reply.reply_to}, but {turn_id} is open; copy the reply to "
                f"{turn_id}",
            )
        if digest in state.consumed_reply_hashes:
            at = self._consumed_at(digest) or "earlier"
            if reply.reply_to is not None:
                return self._reject(
                    turn_id,
                    "duplicate",
                    digest,
                    f"this reply was carried out already ({at}); copy the newest one",
                )
            question = f"this reply was carried out already ({at}). Carry it out again? [y/N]"
            if self.io.confirm(question) is not True:
                return self._reject(
                    turn_id, "duplicate", digest, f"this reply was carried out already ({at})"
                )
        elif blockless:
            start = f"the copied text has no commands (it starts with: {_excerpt(logged)})"
            if self.io.confirm(f"{start}; is it the reply? [y/N]") is not True:
                return self._reject(
                    turn_id, "no_sentinels", digest, f"{start}; copy the whole reply to {turn_id}"
                )
        return self._consume(reply, turn_id, digest)

    def _copy_message(self, found: RequestCopy, turn_id: str) -> str:
        """The message for copied text that holds a text of ulak's (`request_copy`)."""
        if found.kind == "other":
            return f"that is ulak's text {found.turn or ''} for another chat, not a reply"
        if found.kind == "mixed":
            return (
                "the copied text holds ulak's own text as well; copy only the reply, with the "
                "copy button below it"
            )
        return f"that is ulak's own text; paste it into the chat and copy the reply to {turn_id}"

    def _reject(self, turn_id: str, reason: str, digest: str, message: str) -> WaitingForReply:
        self.session.append_event("reply_rejected", turn=turn_id, reason=reason, sha256=digest)
        return WaitingForReply(turn_id, f"{message}. Nothing was carried out.")

    def _consumed_at(self, digest: str) -> str | None:
        found: str | None = None
        for event in self.session.events():
            if event.get("type") == "reply_received" and event.get("sha256") == digest:
                turn = event.get("turn")
                found = turn if isinstance(turn, str) else found
        return found

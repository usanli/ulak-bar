"""ClipboardTransport: the relay channel of DESIGN.md sections 8.2 and 8.3.

`submit` places part 1 of a request on the clipboard, or the next part
when the previous submission of the same turn has parts left (ADR 0023),
and returns a Submission whose `fingerprint` identifies what it placed.
`collect` reads the clipboard: None while it still holds ulak's own
message, otherwise the text as a RawReply. Which replies are consumed is
the step machine's decision (DESIGN.md 8.2), not the transport's.

The fingerprint is the SHA-256 of the normalised text (`normalise_for_fingerprint`):
line ends become LF and trailing whitespace is stripped from every line and
from the end, because Windows applications may rewrite line ends and
trailing blanks on paste and copy. Leading whitespace counts.

Placed text is always encodable: a lone surrogate (a POSIX argv byte or
file name decoded with surrogateescape) becomes its `\\udXXX` escape before
the request is split into parts (so the parts stay within `max_chars`) and
therefore before it is written and fingerprinted, as
`Session.write_text_artifact` does.
UTF-8 clipboard tools cannot take a lone surrogate, and the Windows read
turns one into U+FFFD, so the fingerprint would no longer match.

Clipboard content is never logged, printed, stored or put into an error
message here: it may hold a password the user copied for something else
(DESIGN.md 8.2).
"""

from __future__ import annotations

import dataclasses
import hashlib
from collections.abc import Sequence
from typing import TYPE_CHECKING, Protocol

from ulak.backends.base import RawReply, RenderedRequest, Submission
from ulak.core.types import BackendError, UlakError

if TYPE_CHECKING:
    from ulak.platform.clipboard import Clipboard

__all__ = [
    "ClipboardTransport",
    "Splitter",
    "encodable",
    "fingerprint",
    "normalise_for_fingerprint",
]


class Splitter(Protocol):
    """`TextProtocolCodec.split_parts`: sections to parts of at most `max_chars`."""

    def __call__(
        self, sections: Sequence[str], max_chars: int, *, turn_id: str | None = None
    ) -> list[str]: ...


def normalise_for_fingerprint(text: str) -> str:
    """CRLF and lone CR to LF, trailing whitespace stripped per line and at the end.

    A leading byte order mark is dropped as well.
    """
    text = text.removeprefix("\ufeff")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(line.rstrip() for line in text.split("\n")).rstrip("\n")


def fingerprint(text: str) -> str:
    """SHA-256 (hex) of the normalised text."""
    # surrogatepass: Windows clipboard text can hold a lone UTF-16 surrogate.
    data = normalise_for_fingerprint(text).encode("utf-8", "surrogatepass")
    return hashlib.sha256(data).hexdigest()


def encodable(text: str) -> str:
    """`text` with every character UTF-8 cannot encode (a lone surrogate) as `\\udXXX`."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return text.encode("utf-8", "backslashreplace").decode("utf-8")
    return text


def _default_splitter() -> Splitter:
    # The packaged parts.md headers without escaping. ClipboardBackend passes
    # its own codec's split_parts instead, so that project templates and the
    # escape_angle_brackets option apply.
    from ulak.codecs.text_protocol import TextProtocolCodec
    from ulak.core.context.estimate import Estimator

    return TextProtocolCodec((), Estimator("chars", 3.5)).split_parts


class ClipboardTransport:
    """Relay transport over a Clipboard (DESIGN.md 5.5 and 8.2).

    `max_chars` is the message limit parts are cut to; it is a public
    attribute so that `ulak next --max-chars N` can re-split the current
    request. `split` cuts the rendered sections into parts (by default the
    packaged text protocol's `split_parts`). With `clear_after_consume`
    (ADR 0008) the clipboard is emptied by `consumed` and before the request
    of a new turn is placed.
    """

    def __init__(
        self,
        clipboard: Clipboard,
        max_chars: int,
        *,
        split: Splitter | None = None,
        clear_after_consume: bool = False,
    ) -> None:
        if max_chars < 1:
            raise ValueError(f"max_chars must be at least 1, not {max_chars}")
        self.clipboard = clipboard
        self.max_chars = max_chars
        self.clear_after_consume = clear_after_consume
        self._split = split

    # Transport protocol

    def submit(
        self,
        rendered: RenderedRequest,
        previous: Submission | None,
        *,
        turn_id: str | None = None,
    ) -> Submission:
        """Place part 1 of `rendered`, or the next part of `previous`.

        The next part of `previous` is placed when it has parts left and
        belongs to the same turn (`turn_id` not given, or equal to
        `previous.turn_id`); `rendered` is not used then, so a fresh process
        can continue from the persisted submission alone. Otherwise
        `rendered` is split into parts and part 1 is placed; when `previous`
        is given, its reply was consumed, so with `clear_after_consume` the
        clipboard is emptied first.

        `turn_id` is an addition to the D 5.5 signature (ClipboardBackend
        passes the request's turn id): it is stored in the Submission and
        given to the splitter for the part headers.
        """
        if previous is not None and self._continues(previous, turn_id):
            parts = previous.parts
            index = previous.part_index
            turn = previous.turn_id or (turn_id or "")
            extra = dict(previous.extra)
        else:
            parts = self.parts_for(rendered, turn_id)
            if previous is not None and self.clear_after_consume:
                self._clear()
            index = 0
            turn = turn_id or ""
            extra = {}
        placed = encodable(parts[index])
        self._write(placed)
        return Submission(
            turn_id=turn,
            parts=parts,
            part_index=index + 1,
            fingerprint=fingerprint(placed),
            extra=extra,
        )

    def collect(self, submission: Submission) -> RawReply | None:
        """The clipboard text, or None while it holds ulak's own message.

        Own message: the text whose fingerprint is the submission's, or any
        part placed before it (a part the user copied again). An empty
        clipboard is returned as "" so that the CLI can explain it.
        """
        text = self._read()
        own = {submission.fingerprint}
        own.update(fingerprint(part) for part in submission.parts[: submission.part_index])
        if fingerprint(text) in own:
            return None
        return RawReply(text=text, message=None, usage=None)

    def reset(self) -> None:
        """A chat in the browser has no state ulak can drop; nothing to do."""

    # Additions used by the backend and the CLI

    def parts_for(self, rendered: RenderedRequest, turn_id: str | None = None) -> tuple[str, ...]:
        """The parts `submit` would place for `rendered` under `max_chars`."""
        if rendered.text is None and not rendered.sections:
            raise BackendError(
                "the clipboard backend needs a text request; the codec rendered no text"
            )
        # Escape before splitting: one lone surrogate becomes six characters,
        # so the splitter has to measure the text that is actually placed.
        sections: Sequence[str] = tuple(
            encodable(section) for section in (rendered.sections or (rendered.text or "",))
        )
        split = self._split if self._split is not None else _default_splitter()
        try:
            parts = split(sections, self.max_chars, turn_id=turn_id or None)
        except ValueError as error:
            raise BackendError(
                f"cannot split the request into parts of at most {self.max_chars} "
                f"characters: {error}"
            ) from None
        if not parts:
            raise BackendError("the request is empty; nothing to place on the clipboard")
        # A guard only: the sections were escaped above, and the part headers
        # come from the codec.
        return tuple(encodable(part) for part in parts)

    def place_again(self, submission: Submission) -> Submission:
        """Place the last placed part of `submission` again (`ulak next` while waiting).

        Returns the submission with the fingerprint of that part.
        """
        if not submission.parts:
            raise BackendError("the submission has no parts to place")
        index = min(max(submission.part_index, 1), len(submission.parts)) - 1
        placed = encodable(submission.parts[index])
        self._write(placed)
        return dataclasses.replace(
            submission, part_index=index + 1, fingerprint=fingerprint(placed)
        )

    def consumed(self, submission: Submission | None = None) -> bool:
        """Called after a reply from the clipboard was consumed (ADR 0008).

        With `clear_after_consume` the clipboard is emptied, so that the
        reply does not linger when no next request follows; returns whether
        it was. The caller calls this only for a reply that came from the
        clipboard, not for `--from-file` or `--stdin`.
        """
        if not self.clear_after_consume:
            return False
        self._clear()
        return True

    # Helpers

    @staticmethod
    def _continues(previous: Submission, turn_id: str | None) -> bool:
        if not 0 <= previous.part_index < len(previous.parts):
            return False
        return not turn_id or not previous.turn_id or previous.turn_id == turn_id

    def _name(self) -> str:
        return str(getattr(self.clipboard, "name", "clipboard"))

    def _read(self) -> str:
        try:
            return self.clipboard.read_text()
        except UlakError:
            raise
        except OSError as error:
            raise BackendError(
                f"cannot read the clipboard ({self._name()}): {error.strerror or error}"
            ) from None

    def _write(self, text: str) -> None:
        try:
            self.clipboard.write_text(text)
        except UlakError:
            raise
        except OSError as error:
            raise BackendError(
                f"cannot write the clipboard ({self._name()}): {error.strerror or error}"
            ) from None

    def _clear(self) -> None:
        try:
            self.clipboard.clear()
        except UlakError:
            raise
        except OSError as error:
            raise BackendError(
                f"cannot clear the clipboard ({self._name()}): {error.strerror or error}"
            ) from None

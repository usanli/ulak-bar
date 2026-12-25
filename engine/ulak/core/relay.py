"""The way of a text to the web chat and of its reply back.

Nothing here touches the clipboard. `send` splits a text into parts and says
which goes next; the app reads it from the state
(`Submission.parts[part_index - 1]`) and puts it on the clipboard. The app
hands a reply over with `give`, and `collect` returns it once. Text whose
fingerprint is that of a part sent earlier is ulak's own and no reply.

The fingerprint is the SHA-256 of the text with LF line ends and without
trailing blanks, because applications rewrite both on paste and copy.

A lone surrogate (a file name decoded with surrogateescape) becomes its
`\\udXXX` escape before the text is split, so that every part can be encoded
and stays within the limit.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence

from ulak.core.config import Config
from ulak.core.protocol import Protocol
from ulak.core.text import split_parts
from ulak.core.types import ModelReply, Submission, UlakError

# The name is stored in every session and is a table of the configuration.
NAME = "clipboard"
DEFAULTS: Mapping[str, int] = {"max_message_chars": 57600, "max_reply_chars": 57600}


def limit(config: Config, key: str) -> int:
    """`max_message_chars` or `max_reply_chars` of `[backends.clipboard]`."""
    value = (config.backends.get(NAME) or {}).get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return DEFAULTS[key]
    return value


def normalise_for_fingerprint(text: str) -> str:
    text = text.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(line.rstrip() for line in text.split("\n")).rstrip("\n")


def fingerprint(text: str) -> str:
    """SHA-256 (hex) of the normalised text."""
    data = normalise_for_fingerprint(text).encode("utf-8", "surrogatepass")
    return hashlib.sha256(data).hexdigest()


def encodable(text: str) -> str:
    """`text` with every character UTF-8 cannot encode as its `\\udXXX` escape."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return text.encode("utf-8", "backslashreplace").decode("utf-8")
    return text


class Relay:
    """Texts out, in parts; one reply in."""

    def __init__(self, protocol: Protocol, max_chars: int) -> None:
        self.protocol = protocol
        self.max_chars = max_chars
        self._reply: str | None = None

    def send(self, sections: Sequence[str], turn_id: str) -> Submission:
        """The text split into messages; the first of them goes now."""
        try:
            parts = split_parts([encodable(s) for s in sections], self.max_chars, turn_id)
        except ValueError as error:
            raise UlakError(f"the size of a message is too small: {error}") from None
        return Submission(turn_id, tuple(parts), 1, fingerprint(parts[0]))

    def next_part(self, sent: Submission) -> Submission:
        """The same text with its next part handed over."""
        index = min(sent.part_index, len(sent.parts) - 1)
        return Submission(sent.turn_id, sent.parts, index + 1, fingerprint(sent.parts[index]))

    def give(self, text: str) -> None:
        """The text the user copied; the next `collect` returns it."""
        self._reply = text

    def collect(self, sent: Submission) -> ModelReply | None:
        """The reply given last, once; None without one, or when it is ulak's own text."""
        text, self._reply = self._reply, None
        if text is None:
            return None
        own = {sent.fingerprint, *(fingerprint(part) for part in sent.parts[: sent.part_index])}
        return None if fingerprint(text) in own else self.protocol.parse(text)

    def reset(self) -> None:
        self._reply = None

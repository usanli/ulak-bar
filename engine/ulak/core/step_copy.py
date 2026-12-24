"""Whether text is, or contains, a copy of a request ulak placed (DESIGN.md 8.2).

`request_copy` is used by step 2 (collect, ulak/core/step_collect.py) and by
the CLI; ulak.core.loop re-exports it.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from ulak.backends.base import Submission


# docs/protocol.md 1.6 steps 1 to 3, as the codec applies them: zero-width
# characters and the byte order mark removed anywhere, no-break spaces made
# ordinary spaces.
_PROTOCOL_CHARS = str.maketrans(
    {"\u200b": None, "\u200c": None, "\u200d": None, "\ufeff": None, "\u00a0": " "}
)
# The title line of a bootstrap request (ulak/prompts/bootstrap.md,
# docs/protocol.md 2.1), of an incremental request (turn.md) and the header
# of a part (parts.md, docs/protocol.md 2.3), compared after `_comparable`.
# The leading `#` of a bootstrap title or a part header may be missing: a
# chat UI renders it as a heading and copies the heading text. A bootstrap
# title is found anywhere in a line ("You said: # ulak t1 (session ...").
# A part header counts as a whole line, or anywhere in a line with its `#`,
# so that a WAITING reply that mentions the part ("ulak t1, part 1 of 2
# received") is not taken for one. The incremental title is matched only
# as a whole line with its `#`, so that a reply line such as "ulak t3" is
# not taken for one.
_REQUEST_TITLE = re.compile(r"#* ?ulak (?P<turn>t[0-9]+) \(session (?P<session>[^,)\s]+)[,)]")
_PART_HEADER = re.compile(r"#* ?ulak (?P<turn>t[0-9]+), part [0-9]+ of [0-9]+(?: \(final\))?")
_PART_HEADER_HASH = re.compile(r"#+ ?ulak (?P<turn>t[0-9]+), part [0-9]+ of [0-9]+")
_TURN_TITLE = re.compile(r"# ulak (?P<turn>t[0-9]+)")
# Lines of the reply protocol section of a bootstrap request, which no
# reply has outside a block body: the lead-in of each example
# (`prompts.protocol_examples`; the backticks are lost when a chat renders
# the request) and the first sentence of the packaged protocol.md. They
# recognise a copy whose title line was cut off by the selection.
_EXAMPLE_LEAD = re.compile(r"Example of `?@@ [A-Z][A-Z_]*`?:")
_PROTOCOL_LEAD = re.compile(
    r"ulak reads lines that start with `?@@`?, a space and an upper-case word\..*"
)
_VERB_LINE = re.compile(r"@@ (?P<verb>[A-Z][A-Z_]*)(?: .*)?")


@dataclass(frozen=True)
class RequestCopy:
    """Text that holds (a copy of) a ulak request, from `request_copy`.

    `kind` is "own" (only this session's request of the current turn),
    "other" (the request of another session) or "mixed" (a request of this
    session together with other text, such as the model's reply copied
    with the whole conversation). `turn` and `session` are what the title
    line names, when it names them.
    """

    kind: Literal["own", "other", "mixed"]
    turn: str | None = None
    session: str | None = None


def _protocol_lines(text: str) -> list[str]:
    """The lines of `text` after the docs/protocol.md 1.6 normalisation."""
    return text.replace("\r\n", "\n").replace("\r", "\n").translate(_PROTOCOL_CHARS).split("\n")


def _comparable(line: str) -> str:
    """A normalised line with its whitespace runs collapsed, for comparing copies."""
    return " ".join(line.split())


def _outside_bodies(lines: Sequence[str], body_verbs: frozenset[str]) -> list[str]:
    """The `_comparable` lines that are not inside the body of a block.

    A body runs from a line `@@ <VERB>` of a verb in `body_verbs` to the
    next `@@ END` line; a verb line without a later `@@ END` starts none.
    """
    outside: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        outside.append(line)
        index += 1
        verb = _VERB_LINE.fullmatch(line)
        if verb is None or verb.group("verb") not in body_verbs:
            continue
        end = next((j for j in range(index, len(lines)) if lines[j] == "@@ END"), None)
        if end is not None:
            index = end
    return outside


def request_copy(
    text: str,
    session_id: str,
    submission: Submission | None,
    *,
    has_reply_id: bool = False,
    body_verbs: frozenset[str] = frozenset(),
) -> RequestCopy | None:
    """Whether `text` is, or contains, a request ulak placed; None when it is not.

    The fingerprint rule of the transport (DESIGN.md 8.2) recognises the
    request as it was placed. A copy that the chat or the user changed
    (a blank line added, the whole conversation selected, part of the
    title line left out of the selection, the request of another session)
    still holds the title line of a request, a part header or a line of the
    reply protocol section (`_EXAMPLE_LEAD`, `_PROTOCOL_LEAD`); its protocol
    examples are valid blocks, so it must never be applied (docs/protocol.md:
    a damaged reply must never cause a wrong edit). Also a copy without
    those lines: text whose every non-blank line is a line of a part placed
    for the current turn.

    Lines inside the body of a block (`body_verbs`: the verbs whose block
    ends with `@@ END`) are not searched for those lines, so a reply that
    edits a file holding such a line (ulak's own docs) is not taken for a
    copy.

    `has_reply_id` is True when the text has a `@@ REPLY` line: a request
    has none at the start of a line, so the text then also holds a reply
    ("mixed").
    """
    ordered = [_comparable(line) for line in _protocol_lines(text)]
    lines = set(ordered)
    lines.discard("")
    if not lines:
        return None
    outside = [line for line in _outside_bodies(ordered, body_verbs) if line]
    for line in outside:
        title = _REQUEST_TITLE.search(line)
        if title is not None and title.group("session") != session_id:
            return RequestCopy("other", title.group("turn"), title.group("session"))
    kind: Literal["own", "mixed"] = "mixed" if has_reply_id else "own"
    for line in outside:
        found = (
            _REQUEST_TITLE.search(line)
            or _PART_HEADER.fullmatch(line)
            or _PART_HEADER_HASH.search(line)
            or _TURN_TITLE.fullmatch(line)
        )
        if found is not None:
            return RequestCopy(kind, found.group("turn"), session_id)
    if any(_EXAMPLE_LEAD.fullmatch(line) or _PROTOCOL_LEAD.fullmatch(line) for line in outside):
        return RequestCopy(kind, None, None)
    if submission is None:
        return None
    placed = {
        _comparable(line)
        for part in submission.parts[: max(submission.part_index, 1)]
        for line in _protocol_lines(part)
    }
    if lines <= placed:
        return RequestCopy("own", submission.turn_id or None, session_id)
    return None

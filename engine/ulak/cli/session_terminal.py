"""Terminal safety and the texts the session commands print about replies.

Control characters in anything the model wrote are escaped before it
reaches the terminal (`terminal_text`, `terminal_line`); error messages
pass the redactor (`printable_error`, D 11.5). The refusal, empty and
malformed reply hints (ADR 0025, DESIGN.md 8.7, decision 0031) and
`TerminalIO`, which asks the user the step machine's questions, live
here too, and the line that names what a request left out for space
(`left_out_line`, DESIGN.md 8.3). Split out of
ulak/cli/commands_session.py.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from typing import TextIO

from ulak.cli.i18n import tr
from ulak.core.config import Config
from ulak.core.loop import REFUSALS_TO_STOP, omitted_items, read_contents
from ulak.core.redact.redactor import Redactor
from ulak.core.session import Session
from ulak.core.step_collect import EMPTY_CLIPBOARD, EMPTY_REPLY, EXCERPT_CHARS

# The excerpt the step machine puts into the D 8.2 questions and message:
# "the clipboard text" on a relay backend, "the reply" on a synchronous one
# (M2-3); the second question is asked while parts are left (M1-10).
_BLOCKLESS = re.compile(
    r"^(?:the clipboard text|the reply) has no ulak blocks \(starts with: (?P<excerpt>.*)\); "
    r"(?:treat it as the model's reply\? \[y/N\]"
    r"|place part \d+ of \d+ anyway\? \[y/N\]"
    r"|nothing applied(?:; .*)?)$",
    re.DOTALL,
)


# A prompt of ulak's that offers a fixed set of answers (`[y/N]`,
# `[y/N/a]`, `[y/n/a/q]`). Used only to avoid adding a second `[y/N]` to a
# confirmation; whether a question came from the model is decided by
# `TerminalIO.free_question`, never by its text.
_CHOICES = re.compile(r"\[[A-Za-z](?:/[A-Za-z])+\]\s*$")


# Terminal safety


# C0 (except tab and line feed), DEL, C1, the line and paragraph separators
# and the bidirectional controls (U+061C, U+200E, U+200F, U+202A to U+202E,
# U+2066 to U+2069).
_UNSAFE = re.compile(
    "[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028\u2029\u202a-\u202e\u2066-\u2069]"
)


_NAMED = {"\r": "\\r", "\n": "\\n", "\t": "\\t"}


def _escape_char(match: re.Match[str]) -> str:
    char = match.group()
    if char in _NAMED:
        return _NAMED[char]
    code = ord(char)
    return f"\\x{code:02x}" if code < 0x100 else f"\\u{code:04x}"


def terminal_text(text: str) -> str:
    """`text` with control characters escaped; line feeds and tabs are kept.

    CR LF counts as a line end, a lone CR is escaped.
    """
    return _UNSAFE.sub(_escape_char, text.replace("\r\n", "\n"))


def terminal_line(text: str) -> str:
    """`text` as one line: every control character escaped, line feeds as `\\n`."""
    return re.sub("[\n\t]", _escape_char, terminal_text(text))


# At most this many items, each cut at this many characters, in the line
# that names what a request left out for space.
MAX_LEFT_OUT_SHOWN = 5
MAX_LEFT_OUT_CHARS = 120


def left_out_line(session: Session, turn_id: str) -> str | None:
    """`Left out for space: a; b` for the request of `turn_id`, or None.

    From the turn's `contents.json` (G10), whose omitted lines are already
    redacted. None when nothing was left out or the turn has no record.
    The line stays short: at most `MAX_LEFT_OUT_SHOWN` items, the rest
    counted, and each item cut at `MAX_LEFT_OUT_CHARS` characters.
    """
    omitted = omitted_items(read_contents(session, turn_id))
    if not omitted:
        return None
    shown = []
    for item in omitted[:MAX_LEFT_OUT_SHOWN]:
        if len(item) > MAX_LEFT_OUT_CHARS:
            item = item[: MAX_LEFT_OUT_CHARS - 3].rstrip() + "..."
        shown.append(item)
    rest = len(omitted) - len(shown)
    if rest:
        shown.append(tr("and {count} more", count=rest))
    return terminal_line(tr("Left out for space:") + " " + "; ".join(shown))


def _indented(text: str) -> list[str]:
    """The lines of model text, escaped, each indented by two spaces.

    The indent keeps a line of the model's from passing for one of ulak's
    own output lines or prompts.
    """
    return [f"  {line}" if line else "" for line in terminal_text(text).strip("\n").split("\n")]


# Refusal hint (ADR 0025)

_REFUSAL_PHRASES_RAW = (
    # English
    "i'm sorry",
    "i am sorry",
    "sorry, i can't",
    "sorry, i cannot",
    "can't help with",
    "cannot help with",
    "can't assist",
    "cannot assist",
    "unable to help",
    "unable to assist",
    "unable to respond",
    "wasn't able to respond",
    "was not able to respond",
    "not able to respond",
    "can't respond",
    "cannot respond",
    "not able to help",
    "i can't provide",
    "throttled",
    "too many requests",
    "rate limit",
    "try again later",
    "retry later",
    "something went wrong",
    # Turkish
    "üzgünüm",
    "yardımcı olamam",
    "yardımcı olamıyorum",
    "yanıt veremiyorum",
    "yanıtlayamıyorum",
    "cevap veremiyorum",
    "maalesef",
    "bunu yapamam",
    "daha sonra tekrar dene",
    "bir sorun oluştu",
    "bir hata oluştu",
)


def _fold(text: str) -> str:
    """Case folded, Turkish dotted and dotless i as plain i, typographic apostrophes as '."""
    folded = text.casefold().replace("i\u0307", "i").replace("\u0131", "i")
    return folded.replace("\u2019", "'").replace("\u2018", "'").replace("\u02bc", "'")


_REFUSAL_PHRASES = tuple(_fold(phrase) for phrase in _REFUSAL_PHRASES_RAW)


# The task is part of the session, so narrowing it means a new session
# (docs/clipboard-chat-tips.md, "Empty replies and refusals").
REFUSAL_HINT = (
    "hint: this looks like a refusal; do not resend the same request: narrow the task in "
    'a new session (ulak edit "<narrower task>") and paste its request into a new chat'
)


# The same for a synchronous backend, which has no chat to paste into (M2-3).
SYNC_REFUSAL_HINT = (
    "hint: this looks like a refusal; `ulak go` sends the same request again; narrow the "
    'task in a new session: ulak edit "<narrower task>"'
)


EMPTY_HINT = (
    "hint: the clipboard is empty: the chat may have refused the request (narrow the task "
    'in a new session, ulak edit "<narrower task>", and paste its request into a new '
    "chat), or a DLP policy may have blocked the prompt (leave the file that triggered it "
    "out of the context, see docs/clipboard-chat-tips.md)"
)


# The step machine's message for an empty clipboard (ulak/core/step_collect.py).
_EMPTY_MESSAGE = EMPTY_CLIPBOARD


# The same outcome from a synchronous backend, which has no clipboard.
_EMPTY_SYNC_MESSAGE = EMPTY_REPLY


_EMPTY_SYNC_HINT = (
    "hint: a warning above names the reason when the server gave one (a content filter, a "
    "refusal); `ulak go` sends the same request again, so if it was filtered or refused, "
    'narrow the task in a new session: ulak edit "<narrower task>"'
)


# DESIGN.md 8.7, the user's next step after a block refused as malformed or
# missing_end on a relay backend. In the Windows trial the chat had already
# removed lines around markup before the reply was copied, so the model kept
# resending the same damaged block.
MALFORMED_HINT = (
    "hint: a block arrived incomplete; the next request asks the model to resend it. If "
    "the reply in the chat shows the same gap, the chat changed the text (markup such as "
    "`<a href=...>` is at risk): ask the model to resend the block unchanged inside a "
    "four-backtick fence, or make the change by hand (docs/clipboard-chat-tips.md)"
)


# Decision 0031 (R1): what to do after the session stopped because the same
# block was refused REFUSALS_TO_STOP times in a row (`{mode}` is the session's mode). A plain
# session is finished, so a new chat means a new session. The chat steps
# apply to a relay backend and a block the chat may have damaged (as for
# MALFORMED_HINT); otherwise REPEATED_REFUSAL_NEXT_PLAIN.
REPEATED_REFUSAL_NEXT = (
    "next: look at that block in the chat; if it shows the same gap, the chat changed the "
    "text. Open a new chat and start a new session there (ulak {mode} TASK), asking the "
    "model to send the block inside a four-backtick fence; or narrow the change to fewer "
    "lines or one file; or make the change by hand (docs/clipboard-chat-tips.md)"
)


# `ulak apply` and `ulak status` after the reply that refused a block the
# REFUSALS_TO_STOP-th time: no next request is prepared.
REPEATED_REFUSAL_APPLIED = f"the same block was refused {REFUSALS_TO_STOP} times in a row"


REPEATED_REFUSAL_NEXT_PLAIN = (
    "next: start a new session (ulak {mode} TASK) with a narrower change, fewer lines or "
    "one file; or make the change by hand"
)


# The reasons of the codec's structural EDIT refusals (ulak/codecs/
# text_protocol.py), the ones a chat causes when it drops or merges lines.
# A block refused for a bad argument (a missing path, an unquoted path with
# a blank) is the model's mistake and gets no MALFORMED_HINT. The session
# log keeps only the problem text, so the reason after the kind is matched.
_DAMAGE_REASONS = (
    "`@@ SEARCH` without `@@ REPLACE`",
    "`@@ SEARCH` directly after `@@ SEARCH`",
    "`@@ REPLACE` before `@@ SEARCH`",
    "`@@ REPLACE` directly after `@@ REPLACE`",
    "no `@@ SEARCH` / `@@ REPLACE` section",
    "text between `@@ EDIT` and its first `@@ SEARCH`",
)


def chat_damage(problem: str) -> bool:
    """Whether a problem line refuses a block the chat may have damaged.

    True for `missing_end` and for the structural EDIT defects of
    `_DAMAGE_REASONS`; false for argument errors and ignored lines.
    """
    if "): missing_end, " in problem:
        return True
    return any(f"): malformed, {reason}" in problem for reason in _DAMAGE_REASONS)


def refusal_kind(excerpt: str) -> str | None:
    """ "empty", "refusal" or None for the excerpt of text without blocks (ADR 0025).

    The excerpt is what the D 8.2 question shows (at most 40 characters of
    the first non-blank line); a refusal phrase further on is not seen.
    """
    if not excerpt.strip():
        return "empty"
    folded = _fold(excerpt)
    if any(phrase in folded for phrase in _REFUSAL_PHRASES):
        return "refusal"
    return None


# The same hints in the words of the shell and of `ulak gui`, whose user
# narrows the task with a new conversation (`/new`, the New chat button)
# and resends with an empty line or Continue instead of `ulak go`. The
# shell and the page translate them (ulak/cli/i18n_tr.py). A warning that
# a synchronous backend printed on stderr does not reach the gui, so these
# texts do not point at one.
_SHELL_NARROW = "type /new, then a narrower message"
_GUI_NARROW = "start a New chat with a narrower message"
_SURFACE_HINTS: dict[str, dict[tuple[str, bool], str]] = {
    "cli": {
        ("refusal", True): REFUSAL_HINT,
        ("refusal", False): SYNC_REFUSAL_HINT,
        ("empty", True): EMPTY_HINT,
        ("empty", False): _EMPTY_SYNC_HINT,
    },
    "shell": {
        ("refusal", True): (
            "hint: this looks like a refusal; do not resend the same request: "
            f"{_SHELL_NARROW}, and paste its request into a new chat"
        ),
        ("refusal", False): (
            "hint: this looks like a refusal; Enter on an empty line sends the same request "
            f"again; {_SHELL_NARROW}"
        ),
        ("empty", True): (
            "hint: the clipboard is empty: the chat may have refused the request "
            f"({_SHELL_NARROW}, and paste its request into a new chat), or a DLP policy may "
            "have blocked the prompt (leave the file that triggered it out of the context, "
            "see docs/clipboard-chat-tips.md)"
        ),
        ("empty", False): (
            "hint: the server may have filtered or refused the request; Enter on an empty "
            f"line sends the same request again, so if it was filtered or refused, {_SHELL_NARROW}"
        ),
    },
    "gui": {
        ("refusal", True): (
            "hint: this looks like a refusal; do not resend the same request: "
            f"{_GUI_NARROW} and paste its request into a new chat in the browser"
        ),
        ("refusal", False): (
            f"hint: this looks like a refusal; Continue sends the same request again; {_GUI_NARROW}"
        ),
        ("empty", True): (
            f"hint: the clipboard is empty: the chat may have refused the request ({_GUI_NARROW} "
            "and paste its request into a new chat in the browser), or a DLP policy may have "
            "blocked the prompt (leave the file that triggered it out of the context, see "
            "docs/clipboard-chat-tips.md)"
        ),
        ("empty", False): (
            "hint: the server may have filtered or refused the request; Continue sends the "
            f"same request again, so if it was filtered or refused, {_GUI_NARROW}"
        ),
    },
}


def blockless_hint(text: str, asynchronous: bool, surface: str = "cli") -> str | None:
    """The ADR 0025 hint for a step machine question or message about a reply, or None.

    `text` is the D 8.2 question or rejection for text without blocks, or
    the message for blank text. `asynchronous` is the backend's
    `spec.asynchronous`: a relay backend gets the hints that name the chat
    and the clipboard, a synchronous backend the ones that do not (M2-3).
    `surface` picks the words: `cli` (the subcommands), `shell` or `gui`.
    """
    hints = _SURFACE_HINTS[surface]
    if text == _EMPTY_MESSAGE:
        return hints[("empty", True)]
    if text == _EMPTY_SYNC_MESSAGE:
        return hints[("empty", False)]
    match = _BLOCKLESS.match(text)
    if match is None:
        return None
    kind = refusal_kind(match.group("excerpt"))
    if kind is None:
        return None
    return hints[(kind, asynchronous)]


def pasted_refusal_hint(text: str, surface: str) -> str | None:
    """The relay refusal hint for pasted text that is no reply, or None.

    The gui refuses pasted text without an `@@` line before the step
    machine sees it; when the text looks like a refusal, measured on the
    same excerpt as the D 8.2 question (the first 40 printable characters
    of its first non-blank line), the user gets the hint `ulak go` gives.
    Blank text gets none: it is not "the clipboard is empty".
    """
    line = next((line for line in text.split("\n") if line.strip()), "")
    excerpt = "".join(c if c.isprintable() else " " for c in line.strip())[:EXCERPT_CHARS]
    if refusal_kind(excerpt) != "refusal":
        return None
    return _SURFACE_HINTS[surface][("refusal", True)]


# The user


class TerminalIO:
    """UserIO for the terminal (DESIGN.md 6.2): questions on `prompts`, answers from `stdin`.

    Not interactive (`--no-input`): every question returns None, which the
    step machine treats as "nobody could be asked". An end of input does
    the same from then on. `notify` writes to `out`.

    The driver sets two hooks. `free_question` returns the model's pending
    question (`state.pending_question`): an `ask` with exactly that text
    is the model's ASK, shown with its lines indented, and takes the first
    of `answers` (`ulak answer TEXT`) before stdin is read. Every other
    `ask` is one of ulak's own prompts, shown on one line, and never takes
    `answers`. The prompt's text plays no part in that decision, so a
    question that ends in `[y/n]` is still the model's. `before_prompt`
    runs before every question and notification, so that the results of a
    consumed reply are printed before anything is asked about them.
    """

    def __init__(
        self,
        stdin: TextIO,
        *,
        out: TextIO,
        prompts: TextIO,
        interactive: bool,
        answers: Sequence[str] = (),
    ) -> None:
        self.stdin = stdin
        self.out = out
        self.prompts = prompts
        self.interactive = interactive
        self.answers = list(answers)
        self.hint_shown = False
        # The backend's `spec.asynchronous`, set by the driver: picks the hints.
        self.asynchronous = True
        self.free_question: Callable[[], str | None] | None = None
        self.before_prompt: Callable[[], None] | None = None
        self._eof = False

    def _before(self) -> None:
        hook = self.before_prompt
        if hook is not None:
            hook()

    def _is_free(self, prompt: str) -> bool:
        source = self.free_question
        if source is None:
            return False
        pending = source()
        return pending is not None and prompt == pending

    def _read(self, shown: str) -> str | None:
        if not self.interactive or self._eof:
            return None
        self.prompts.write(shown + " ")
        self.prompts.flush()
        try:
            line = self.stdin.readline()
        except (OSError, ValueError):
            line = ""
        if not line:
            self._eof = True
            self.prompts.write("\n")
            self.prompts.flush()
            return None
        return line.rstrip("\r\n")

    def show_hint(self, text: str) -> None:
        """The ADR 0025 hint for text without blocks, once per invocation."""
        hint = blockless_hint(text, self.asynchronous)
        if hint is None or self.hint_shown:
            return
        self.hint_shown = True
        self.out.write(hint + "\n")
        self.out.flush()

    def confirm(self, prompt: str) -> bool | None:
        self._before()
        if not self.interactive or self._eof:
            return None
        self.show_hint(prompt)
        shown = terminal_line(prompt)
        if _CHOICES.search(prompt) is None:
            shown += " [y/N]"
        answer = self._read(shown)
        if answer is None:
            return None
        return answer.strip().casefold() in ("y", "yes")

    def confirm_text(self, prompt: str) -> bool | None:
        """A yes or no question whose lines ulak wrote (the project file approval)."""
        if not self.interactive or self._eof:
            return None
        answer = self._read(terminal_text(prompt) + " [y/N]")
        if answer is None:
            return None
        return answer.strip().casefold() in ("y", "yes")

    def ask(self, prompt: str) -> str | None:
        self._before()
        if not self._is_free(prompt):
            return self._read(terminal_line(prompt))
        if self.answers:
            return self.answers.pop(0)
        # The model's question: its lines are kept, indented after the
        # first, so that none of them looks like ulak's own.
        return self._read("\n".join(_indented(prompt)).removeprefix("  "))

    def notify(self, text: str) -> None:
        self._before()
        self.out.write(terminal_text(text).rstrip("\n") + "\n")
        self.out.flush()


def printable_error(message: str, config: Config | None = None) -> str:
    """An error message ready for the terminal: redacted, then on one escaped line."""
    return terminal_line(_error_redactor(config).redact(message, "/<error>").text)


def _error_redactor(config: Config | None) -> Redactor:
    # D 11.5: every printed UlakError message passes the redactor. No map:
    # an error message must not teach the session map anything.
    disabled: Sequence[str] = config.redact.disable if config is not None else ()
    return Redactor(
        enabled=True,
        mode="placeholder",
        disabled=disabled,
        allow_paths=(),
        entropy=False,
        map_path=None,
    )

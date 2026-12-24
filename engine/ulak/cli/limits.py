"""Message sizes of the clipboard relay: presets, size checks and saving (R2).

Two keys of `[backends.clipboard]` say how much text goes through the
chat at once: `max_message_chars`, the longest request part ulak places
on the clipboard, and `max_reply_chars`, the reply length the model is
asked to stay under. Both can be one of PRESETS or a number, and both
can be measured with a size check the user carries to the chat once:

- request: a message of numbered lines; the model answers with the last
  line it can see, so ulak knows how much of the message arrived;
- reply: a request for numbered lines; ulak counts how many came back
  whole.

The suggestion is 90 percent of what was measured, as the M1.R trial
used (docs/verified-facts.md: 32,000 characters echoed whole, 28,800 set;
owner measurement 2026-10-25: a 64,000 character check arrived whole).
`write_setting` stores a value in the file that sets it now (the project
file when that sets it, otherwise the global file). Nothing here touches
the network.
"""

from __future__ import annotations

import dataclasses
import re
import tomllib
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Any

from ulak.core import config as config_module
from ulak.core.config import Config
from ulak.core.types import UlakError
from ulak.platform import fileops

__all__ = [
    "KEYS",
    "OTHER_KEYS",
    "PRESETS",
    "ReplyMeasure",
    "RequestMeasure",
    "build_reply_check",
    "build_request_check",
    "check_word",
    "current",
    "read_reply_check",
    "read_request_check",
    "reply_line",
    "request_lines",
    "resolve_value",
    "suggestion",
    "with_value",
    "write_setting",
]

# Measured on the owner's Copilot Chat (2026-10-25): the whole 64,000
# character request check arrived, and the model wrote the whole reply
# check (about 66,600 characters); 57,600 is 90 percent of 64,000. 8,000
# is the value ulak used first, safe for chats that take less.
PRESETS: dict[str, int] = {"minimum": 8000, "recommended": 57600, "maximum": 64000}
KEYS: dict[str, str] = {
    "request": "backends.clipboard.max_message_chars",
    "reply": "backends.clipboard.max_reply_chars",
}
# Two more sizes a user can set while ulak runs: how much command output and
# how long a file goes into a request whole. They need no size check.
OTHER_KEYS: dict[str, str] = {
    "output": "commands.output_max_chars",
    "file": "context.max_file_chars",
}
# The defaults of the two keys, equal to the clipboard backend's DEFAULTS (a
# test keeps them equal; the CLI does not import the backend packages).
DEFAULTS: dict[str, int] = {"max_message_chars": 57600, "max_reply_chars": 57600}
LABELS: dict[str, str] = {"request": "request to the chat", "reply": "reply from the model"}
SMALLEST = 1000
LARGEST = 1_000_000
# Default sizes of the checks: twice the largest preset, so a chat that
# takes more than the presets shows it.
REQUEST_CHECK_SIZE = 128000
REPLY_CHECK_LINES = 3600

_WORDS = (
    "apple", "river", "stone", "cloud", "maple", "tiger", "lemon", "piano",
    "ocean", "pearl", "cedar", "amber", "delta", "flint", "grove", "heron",
)  # fmt: skip
_LINE_WIDTH = 80
_FILLER = "size check line, no task here; "
_LAST = re.compile(r"ULAK-LAST\s+L?(\d{1,6})\s+([A-Za-z]+)")
_REQUEST_HEAD = (
    "ulak size check (request). This message is made of numbered lines and contains no task.\n"
    "Please reply with one line only and nothing else: ULAK-LAST, then the number and the word "
    "of the last numbered line you can see in this message, for example: ULAK-LAST L00012 "
    "maple\n\n"
)
_REQUEST_TAIL = (
    "\nThat was the last line. Please reply with one line only: ULAK-LAST, then the number "
    "and the word of the last numbered line you can see.\n"
)
_REPLY_TEXT = "ulak relay line, keep writing"


def resolve_value(text: str) -> int:
    """A preset name or a number of characters; UlakError for anything else."""
    word = text.strip().casefold()
    if word in PRESETS:
        return PRESETS[word]
    digits = word.replace(",", "").replace("_", "").replace(".", "")
    if not digits.isdigit():
        names = ", ".join(PRESETS)
        raise UlakError(f"{text!r} is not a number of characters or one of {names}")
    value = int(digits)
    if not SMALLEST <= value <= LARGEST:
        raise UlakError(f"{value:,} is not between {SMALLEST:,} and {LARGEST:,} characters")
    return value


def suggestion(measured: int) -> int:
    """90 percent of `measured`, rounded down to a hundred, at least SMALLEST."""
    return max(SMALLEST, measured * 9 // 10 // 100 * 100)


def other(config: Config) -> dict[str, int]:
    """The values in force of `OTHER_KEYS`."""
    return {
        "output": config.commands.output_max_chars,
        "file": config.context.max_file_chars,
    }


def apply_other(
    config: Config, global_dir: Path | None, root: Path | None, what: str, value: int
) -> tuple[Config, Path, str | None]:
    """`apply_setting` for `OTHER_KEYS`: save the value; the new config, the file, a warning."""
    dotted = OTHER_KEYS[what]
    before = config.origins.get(dotted, "default")
    path = write_setting(config, global_dir, root, dotted, value)
    if before.startswith(("env", "cli")):
        return config, path, f"{dotted} is also set by {before}, which wins over the file"
    origins = {**config.origins, dotted: origin_for(path, root)}
    if what == "output":
        commands = dataclasses.replace(config.commands, output_max_chars=value)
        return dataclasses.replace(config, commands=commands, origins=origins), path, None
    context = dataclasses.replace(config.context, max_file_chars=value)
    return dataclasses.replace(config, context=context, origins=origins), path, None


def preset_of(value: int) -> str | None:
    for name, size in PRESETS.items():
        if size == value:
            return name
    return None


def current(config: Config) -> dict[str, dict[str, Any]]:
    """The two values in force with their presets and origins, for `/limits` and the page."""
    table = config.backends.get("clipboard") or {}
    found: dict[str, dict[str, Any]] = {}
    for what, dotted in KEYS.items():
        key = dotted.rsplit(".", 1)[1]
        value = table.get(key, DEFAULTS[key])
        number = value if isinstance(value, int) and not isinstance(value, bool) else DEFAULTS[key]
        found[what] = {
            "key": dotted,
            "label": LABELS[what],
            "value": number,
            "preset": preset_of(number),
            "origin": config.origins.get(dotted, "default"),
        }
    return found


# The request check


def check_word(number: int) -> str:
    """The word of line `number` of the request check."""
    return _WORDS[(number * 7 + 3) % len(_WORDS)]


def _request_line(number: int) -> str:
    head = f"L{number:05d} {check_word(number)} "
    filler = (_FILLER * 4)[: _LINE_WIDTH - len(head)]
    return head + filler + "\n"


def build_request_check(size: int = REQUEST_CHECK_SIZE) -> str:
    """A request check of about `size` characters."""
    room = max(size - len(_REQUEST_HEAD) - len(_REQUEST_TAIL), _LINE_WIDTH + 1)
    count = max(room // (_LINE_WIDTH + 1), 1)
    lines = "".join(_request_line(number) for number in range(1, count + 1))
    return _REQUEST_HEAD + lines + _REQUEST_TAIL


def request_lines(check: str) -> int:
    """The number of numbered lines in a request check."""
    return sum(1 for line in check.split("\n") if re.fullmatch(r"L\d{5} .*", line))


@dataclasses.dataclass(frozen=True)
class RequestMeasure:
    line: int  # the last line the model saw
    lines: int  # lines in the check
    received: int  # characters of the check up to the end of that line
    complete: bool  # the model saw the last line


def read_request_check(check: str, reply: str) -> RequestMeasure | None:
    """What the model's answer says about the check; None when it names no line of it."""
    found = _LAST.search(reply)
    if found is None:
        return None
    number = int(found.group(1))
    total = request_lines(check)
    if not 1 <= number <= total or found.group(2).casefold() != check_word(number):
        return None
    end = len(_REQUEST_HEAD) + number * (_LINE_WIDTH + 1)
    complete = number == total
    return RequestMeasure(number, total, len(check) if complete else end, complete)


# The reply check


def reply_line(number: int) -> str:
    return f"R{number:05d} {_REPLY_TEXT}"


def build_reply_check(lines: int = REPLY_CHECK_LINES) -> str:
    """A request for `lines` numbered lines in the reply."""
    return (
        "ulak size check (reply). This message contains no task. Please write, as your whole "
        f"reply, the numbered lines from R00001 to R{lines:05d}, each on its own line and "
        "exactly in this form, with nothing before or after them:\n\n"
        f"{reply_line(1)}\n{reply_line(2)}\n{reply_line(3)}\n...\n{reply_line(lines)}\n\n"
        "After the last line write ULAK-END on a line of its own. If you have to stop "
        "earlier, stop there; please do not shorten or skip lines.\n"
    )


@dataclasses.dataclass(frozen=True)
class ReplyMeasure:
    lines: int  # whole records in order from R00001
    chars: int  # their characters with the separators that arrived after them
    complete: bool  # every record and ULAK-END arrived


# A line that holds only a code fence, such as ``` or ~~~text.
_FENCE_LINE = re.compile(r"[^\S\n]*(?:`{3,}|~{3,})[^`~\s]*[^\S\n]*\n?")
# ULAK-END ends the reply when a line end, the end or a closing fence follows.
_REPLY_END = re.compile(r"ULAK-END[^\S\n]*(?:\n|$|(?:`{3,}|~{3,})[^\S\n]*(?:\n|$))")


def read_reply_check(reply: str, lines: int) -> ReplyMeasure:
    """Count the whole numbered records from R00001 on, in order.

    A record ends at whitespace: a chat that joins the lines with spaces
    gives the same count as one that keeps them. Blank and fence lines are
    dropped; "\r\n" counts as one character, as the clipboard adds the
    "\r". `chars` counts each record and the whitespace that really
    follows it, so a missing final line end is not counted.
    """
    text = "".join(
        raw
        for raw in reply.replace("\r\n", "\n").splitlines(keepends=True)
        if raw.strip() and _FENCE_LINE.fullmatch(raw) is None
    )
    first = re.search(r"(?<!\S)" + re.escape(reply_line(1)) + r"(?=\s|$)", text)
    if first is None:
        return ReplyMeasure(0, 0, False)
    position = first.start()
    number = 1
    chars = 0
    while True:
        record = reply_line(number)
        end = position + len(record)
        if not text.startswith(record, position) or (end < len(text) and not text[end].isspace()):
            break
        while end < len(text) and text[end].isspace():
            end += 1
        chars += end - position
        position = end
        number += 1
    complete = number - 1 == lines and _REPLY_END.match(text, position) is not None
    return ReplyMeasure(number - 1, chars, complete)


# Saving


def with_value(config: Config, dotted: str, value: int, origin: str) -> Config:
    """`config` with one `[backends.<name>]` key set in memory."""
    _, backend, key = dotted.split(".", 2)
    table = {**(config.backends.get(backend) or {}), key: value}
    return dataclasses.replace(
        config,
        backends={**config.backends, backend: table},
        origins={**config.origins, dotted: origin},
    )


def write_setting(
    config: Config, global_dir: Path | None, root: Path | None, dotted: str, value: int
) -> Path:
    """Store `dotted = value` in the file that sets it now; the path written.

    The project file when its value is the one in force (so the change
    takes effect), otherwise the global file. Other lines and comments
    stay; the file must still parse afterwards.
    """
    origin = config.origins.get(dotted, "default")
    if origin.startswith("project") and root is not None:
        path = root / config_module.PROJECT_FILE
    elif global_dir is not None:
        path = global_dir / config_module.GLOBAL_FILE
    else:
        raise UlakError("there is no global configuration directory to keep the setting in")
    table, key = dotted.rsplit(".", 1)
    try:
        old = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        old = ""
    except OSError as error:
        raise UlakError(f"cannot read {path}: {error.strerror or error}") from None
    new = _set_line(old, table, key, value)
    try:
        tomllib.loads(new)
    except tomllib.TOMLDecodeError as error:
        raise UlakError(f"{path} would not parse after the change ({error}); edit it by hand")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fileops.atomic_write_bytes(path, new.encode("utf-8"))
    except OSError as error:
        raise UlakError(f"cannot write {path}: {error.strerror or error}") from None
    return path


def origin_for(path: Path, root: Path | None) -> str:
    if root is not None and path == root / config_module.PROJECT_FILE:
        return f"project:{config_module.PROJECT_FILE}"
    return f"global:{path}"


_HEADER = re.compile(r"\s*\[\s*([A-Za-z0-9_.\-\" ]+?)\s*\]\s*(#.*)?")


def _set_line(text: str, table: str, key: str, value: int) -> str:
    """`text` with `key = value` in `[table]`: replaced, added to the table, or a new table."""
    lines = text.split("\n") if text else []
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = [line.rstrip("\r") for line in lines]
    entry = f"{key} = {value}"
    start = None
    for index, line in enumerate(lines):
        header = _HEADER.fullmatch(line)
        if (
            header is not None
            and not line.lstrip().startswith("[[")
            and header.group(1).replace('"', "").replace(" ", "") == table
        ):
            start = index
            break
    if start is None:
        while lines and not lines[-1].strip():
            lines.pop()
        if lines:
            lines.append("")
        lines += [f"[{table}]", entry, ""]
        return newline.join(lines)
    end = len(lines)
    for index in range(start + 1, len(lines)):
        if lines[index].lstrip().startswith("["):
            end = index
            break
    pattern = re.compile(rf"\s*{re.escape(key)}\s*=")
    for index in range(start + 1, end):
        if pattern.match(lines[index]):
            lines[index] = entry
            return newline.join(lines)
    insert = end
    while insert > start + 1 and not lines[insert - 1].strip():
        insert -= 1
    lines.insert(insert, entry)
    return newline.join(lines)


def describe(values: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """Lines for `/limits`: each value, its preset and origin, then the choices."""
    lines: list[str] = []
    for what in KEYS:
        item = values[what]
        preset = f" ({item['preset']})" if item["preset"] else ""
        lines.append(
            f"{item['label']}: {item['value']:,} characters{preset}, set by {item['origin']}"
        )
    presets = ", ".join(f"{name} {size:,}" for name, size in PRESETS.items())
    lines.append(f"presets: {presets}")
    lines.append(
        "/limits request|reply minimum|recommended|maximum|N sets one; "
        "/limits measure request|reply [SIZE] measures it with the chat"
    )
    return lines


# Shared by the shell and the web page


@dataclasses.dataclass(frozen=True)
class CheckResult:
    what: str
    measured: int
    suggested: int
    complete: bool
    message: str


def reply_lines_for(size: int | None) -> int:
    """The number of reply-check lines for about `size` characters."""
    if size is None:
        return REPLY_CHECK_LINES
    return max(size // (len(reply_line(1)) + 1), 10)


def build_check(what: str, size: int | None) -> tuple[str, int]:
    """The check text for `what` and its size in lines (reply) or characters (request)."""
    if what == "request":
        text = build_request_check(size or REQUEST_CHECK_SIZE)
        return text, len(text)
    if what == "reply":
        lines = reply_lines_for(size)
        return build_reply_check(lines), lines
    raise UlakError(f"unknown size {what!r}; request or reply")


def measure_result(what: str, check: str, amount: int, reply: str) -> CheckResult:
    """Read the model's answer to a check; UlakError when it measures nothing."""
    if reply.strip() == check.strip():
        raise UlakError("the clipboard still holds the size check: copy the model's reply first")
    if what == "request":
        found = read_request_check(check, reply)
        if found is None:
            raise UlakError(
                "the reply does not name a line of the size check; copy the model's whole "
                "reply, which should be one ULAK-LAST line"
            )
        message = (
            f"the model saw line {found.line:,} of {found.lines:,}: {found.received:,} "
            "characters of the message arrived"
        )
        if found.complete:
            message += " (the whole check; the chat may take more, a larger size tells)"
        measured, complete = found.received, found.complete
    else:
        counted = read_reply_check(reply, amount)
        if counted.lines == 0:
            raise UlakError(
                "no numbered line of the size check came back; copy the model's whole reply"
            )
        message = (
            f"{counted.lines:,} of {amount:,} lines came back whole: {counted.chars:,} characters"
        )
        if counted.complete:
            message += " (all of them; the model may write more, a larger size tells)"
        measured, complete = counted.chars, counted.complete
    return CheckResult(what, measured, suggestion(measured), complete, message)


def apply_setting(
    config: Config,
    backend: object,
    global_dir: Path | None,
    root: Path | None,
    what: str,
    value: int,
) -> tuple[Config, Path, str | None]:
    """Save `what = value`, apply it to `backend`; the new config, the file and a warning.

    The warning says when the environment or the command line sets the
    key, so the saved value is not the one in force.
    """
    dotted = KEYS[what]
    before = config.origins.get(dotted, "default")
    path = write_setting(config, global_dir, root, dotted, value)
    warning = None
    if before.startswith(("env", "cli")):
        warning = f"{dotted} is also set by {before}, which wins over the file"
        return config, path, warning
    new = with_value(config, dotted, value, origin_for(path, root))
    key = dotted.rsplit(".", 1)[1]
    transport = getattr(backend, "clipboard_transport", None)
    if what == "request" and transport is not None and hasattr(transport, "max_chars"):
        transport.max_chars = value
    options = getattr(backend, "options", None)
    if isinstance(options, Mapping):
        backend.options = MappingProxyType({**options, key: value})  # type: ignore[attr-defined]
    return new, path, warning

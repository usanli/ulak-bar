"""Message sizes: size checks, and saving what the user sets.

`max_message_chars` is the longest text that goes into the chat at once and
`max_reply_chars` the reply length the model is asked to stay under. A size
check that the user carries to the chat once measures them:

- request: a message of numbered lines; the model answers with the last
  line it can see, so ulak knows how much of the message arrived;
- reply: a request for numbered lines; ulak counts how many came back whole.

The suggestion is 90 percent of what was measured. `save` stores a value in
the file that sets it now: the project's settings in memory when they set it,
otherwise the user's own. Both checks are always built the same way, so nothing has to be
remembered between a check and its answer.
"""

from __future__ import annotations

import dataclasses
import re
import tomllib
from pathlib import Path

from ulak.core.relay import limit
from ulak.core import config as config_module
from ulak.core.config import Config
from ulak.core.memory import settings
from ulak.core.types import UlakError
from ulak.platform import fileops

KEYS: dict[str, str] = {
    "request": "backends.clipboard.max_message_chars",
    "reply": "backends.clipboard.max_reply_chars",
}
# How much command output and how long a file goes into a text whole.
OTHER_KEYS: dict[str, str] = {
    "output": "commands.output_max_chars",
    "file": "context.max_file_chars",
}
SMALLEST = 1000
LARGEST = 1_000_000
# Twice what most chats take, so that a chat that takes more shows it.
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
    """A number of characters; UlakError for anything else."""
    digits = text.strip().replace(",", "").replace("_", "").replace(".", "")
    if not digits.isdecimal():
        raise UlakError(f"{text!r} is not a number of characters")
    value = int(digits)
    if not SMALLEST <= value <= LARGEST:
        raise UlakError(f"{value:,} is not between {SMALLEST:,} and {LARGEST:,} characters")
    return value


def suggestion(measured: int) -> int:
    """90 percent of `measured`, rounded down to a hundred, at least SMALLEST."""
    return max(SMALLEST, measured * 9 // 10 // 100 * 100)


def current(config: Config) -> dict[str, dict[str, int]]:
    """The values in force of `KEYS`."""
    return {what: {"value": limit(config, key.rsplit(".", 1)[1])} for what, key in KEYS.items()}


def other(config: Config) -> dict[str, int]:
    """The values in force of `OTHER_KEYS`."""
    return {"output": config.commands.output_max_chars, "file": config.context.max_file_chars}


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


def save(
    config: Config, global_dir: Path | None, root: Path | None, what: str, value: int
) -> tuple[Config, str | None]:
    """Save one size; the new configuration, and a warning when something else still wins."""
    dotted = {**KEYS, **OTHER_KEYS}.get(what)
    if dotted is None:
        raise UlakError(f"unknown size {what!r}; one of {', '.join([*KEYS, *OTHER_KEYS])}")
    before = config.origins.get(dotted, "default")
    path = write_setting(config, global_dir, root, dotted, value)
    if before.startswith(("env", "cli")):
        return config, f"{dotted} is also set by {before}, which wins over {path}"
    if before == config_module.PROJECT_ORIGIN:
        return config, "Saved in the global settings; ulak.toml still wins in this folder."
    origins = {**config.origins, dotted: origin_for(path)}
    if what == "output":
        commands = dataclasses.replace(config.commands, output_max_chars=value)
        return dataclasses.replace(config, commands=commands, origins=origins), None
    if what == "file":
        context = dataclasses.replace(config.context, max_file_chars=value)
        return dataclasses.replace(config, context=context, origins=origins), None
    _, backend, key = dotted.split(".")
    table = {**(config.backends.get(backend) or {}), key: value}
    backends = {**config.backends, backend: table}
    return dataclasses.replace(config, backends=backends, origins=origins), None


def write_setting(
    config: Config, global_dir: Path | None, root: Path | None, dotted: str, value: int | str | bool
) -> Path:
    """Store `dotted = value` in the file that sets it now; the path written.

    The settings of the project in memory when they hold the value in force (so
    the change takes effect), otherwise the global file; never a file in the
    project folder. Other lines and comments stay; the file must still parse
    afterwards.
    """
    origin = config.origins.get(dotted, "default")
    slug = ""
    if origin.startswith(config_module.SETTINGS_ORIGIN) and global_dir is not None:
        name = origin.removeprefix(config_module.SETTINGS_ORIGIN)
        slug = name.removesuffix(".toml")
        path = global_dir / "project-settings" / name
    elif global_dir is not None:
        path = global_dir / config_module.GLOBAL_FILE
    else:
        raise UlakError("there is no settings folder to keep the size in")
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
        if slug and global_dir is not None:
            settings.write_text(global_dir, slug, new)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            fileops.atomic_write_bytes(path, new.encode("utf-8"))
    except OSError as error:
        raise UlakError(f"cannot write {path}: {error.strerror or error}") from None
    return path


def origin_for(path: Path) -> str:
    if path.parent.name == "project-settings":
        return f"{config_module.SETTINGS_ORIGIN}{path.name}"
    return f"global:{path}"


_HEADER = re.compile(r"\s*\[\s*([A-Za-z0-9_.\-\" ]+?)\s*\]\s*(#.*)?")


def _set_line(text: str, table: str, key: str, value: int | str | bool) -> str:
    """`text` with `key = value` in `[table]`: replaced, added to the table, or a new table."""
    lines = text.split("\n") if text else []
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = [line.rstrip("\r") for line in lines]
    entry = f"{key} = {config_module.format_toml_value(value)}"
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


def build_check(what: str) -> str:
    """The text of the size check `what`, `request` or `reply`."""
    if what == "request":
        return build_request_check()
    if what == "reply":
        return build_reply_check()
    raise UlakError(f"unknown size {what!r}; request or reply")


def read_check(what: str, reply: str) -> int:
    """The characters the chat's answer to a check vouches for; UlakError when it says nothing."""
    check = build_check(what)
    if reply.strip() == check.strip():
        raise UlakError("that is still the size check: copy the chat's answer")
    if what == "request":
        found = read_request_check(check, reply)
        if found is None:
            raise UlakError("the answer names no line of the size check; copy all of it")
        return found.received
    counted = read_reply_check(reply, REPLY_CHECK_LINES)
    if counted.lines == 0:
        raise UlakError("no numbered line of the size check came back; copy the whole answer")
    return counted.chars

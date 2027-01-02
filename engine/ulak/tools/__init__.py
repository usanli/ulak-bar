"""The commands: one module per verb, each with a module-level `SPEC: ToolSpec`.

This module also holds the small argument helpers the verb modules share
(path decoration and quoting).
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from ulak.core.types import Mode, ToolArgError, ToolSpec

_QUOTES = "`'\""

# Significant digits a number in a reply line may have. Longer numbers are
# refused before int(), which raises ValueError above 4300 digits on 3.11.
_MAX_DIGITS = 18


class ToolRegistry:
    """The commands ulak knows, in the order they are listed to the model."""

    def __init__(self, specs: Sequence[ToolSpec]) -> None:
        self._specs = tuple(specs)

    @classmethod
    def discover(cls) -> ToolRegistry:
        """The built-in commands."""
        from ulak.tools import (
            check,
            create,
            delete,
            done,
            edit,
            find,
            mem,
            note,
            read,
            report,
            rewrite,
            run,
            tree,
            undo,
        )

        modules = (
            read, find, tree, run, edit, create, rewrite, delete, check, undo, note, mem,
            report, done,
        )  # fmt: skip
        return cls([module.SPEC for module in modules])

    def all(self) -> tuple[ToolSpec, ...]:
        return self._specs

    def for_mode(self, mode: Mode) -> tuple[ToolSpec, ...]:
        return tuple(spec for spec in self._specs if mode in spec.modes)


# Argument helpers shared by the verb modules.


def strip_path(text: str) -> str:
    """Remove surrounding whitespace, backticks and quotes from a path (P 1.3)."""
    text = text.strip()
    while len(text) >= 2 and text[0] in _QUOTES and text[-1] == text[0]:
        text = text[1:-1].strip()
    return text


def take_token(text: str) -> tuple[str, str, bool]:
    """Split off the first token: (token, rest, quoted).

    A token is either a run of non-blank characters or a quoted string
    (backticks, single or double quotes; a run of backticks closes with the
    same run). The token comes back with its decoration stripped; the rest
    has its leading blanks removed.
    """
    text = text.lstrip()
    if not text:
        return "", "", False
    if text[0] in _QUOTES:
        quote = text[0]
        width = len(text) - len(text.lstrip(quote)) if quote == "`" else 1
        end = text.find(quote * width, width)
        if end < 0:
            raise ToolArgError(f"unterminated {quote} quote in {_shown(text)}")
        rest = text[end + width :]
        if rest and not rest[0].isspace():
            raise ToolArgError(f"expected a blank after the closing {quote} in {_shown(text)}")
        return strip_path(text[width:end]), rest.lstrip(), True
    match = re.match(r"\S+", text)
    assert match is not None
    return strip_path(match.group()), text[match.end() :].lstrip(), False


def single_path(verb: str, argument: str) -> str:
    """The argument of a verb that takes exactly one path."""
    path, rest, quoted = take_token(argument)
    if not path:
        raise ToolArgError(f"{verb} needs a path")
    if rest:
        hint = "" if quoted else "; a path containing spaces must be quoted"
        raise ToolArgError(f"{verb} takes one path, got extra text {_shown(rest)}{hint}")
    return path


def text_int(verb: str, digits: str) -> int:
    """A run of ASCII digits from a reply line as an int.

    Raises ToolArgError for a number with more than 18 significant digits,
    so that a model reply cannot make parse_args raise ValueError.
    """
    significant = digits.lstrip("0")
    if len(significant) > _MAX_DIGITS:
        raise ToolArgError(f"{verb}: number {_shown(digits)} is too large")
    return int(significant or "0")


def body_text(argument: str, body: str) -> str:
    """Text of a DONE block.

    The grammar gives it no argument; text a model writes after the
    verb anyway is kept as the first line instead of being lost. Leading and
    trailing newlines are removed.
    """
    parts = [part for part in (argument.strip(), body.strip("\r\n")) if part]
    return "\n".join(parts)


def file_content(body: str) -> str:
    """CREATE and REWRITE content: the body with a final newline unless empty (P 1.4)."""
    if body and not body.endswith("\n"):
        return body + "\n"
    return body


def _shown(text: str) -> str:
    return repr(text if len(text) <= 60 else text[:57] + "...")

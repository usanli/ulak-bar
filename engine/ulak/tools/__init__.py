"""Tool registry by discovery, plus plugin tools (DESIGN.md section 5.4).

Every module under ulak/tools/ that defines a module-level `SPEC: ToolSpec`
is one built-in verb. A plugin module named in `[core] plugins` may expose
`TOOLS: tuple[ToolSpec, ...]`. Discovery uses `pkgutil.iter_modules`, which
also works when ulak runs from the zipapp.

This module also holds the small argument helpers the verb modules share
(docs/protocol.md section 1.3: path decoration and quoting).
"""

from __future__ import annotations

import importlib
import pkgutil
import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from ulak.core.types import ConfigError, Mode, ToolArgError, ToolSpec

__all__ = [
    "ToolRegistry",
    "body_text",
    "check_arguments",
    "file_content",
    "is_int",
    "nonblank",
    "single_path",
    "strip_path",
    "take_token",
    "text_int",
]

# Order of the built-in verbs in the registry and therefore in prompts: the
# order of the verb tables in docs/protocol.md section 1.2. A built-in module
# that is not listed here comes after these, by module name.
_BUILTIN_ORDER = (
    "read",
    "find",
    "tree",
    "run",
    "edit",
    "create",
    "rewrite",
    "delete",
    "done",
    "ask",
    "plan",
)

# A verb must be a sentinel verb (docs/protocol.md section 1.1) and must not
# be one of the protocol's own sentinel words.
_VERB = re.compile(r"[A-Z]+")
_RESERVED_VERBS = frozenset({"END", "SEARCH", "REPLACE", "REPLY", "WAITING"})

_QUOTES = "`'\""

# Significant digits a number in a reply line may have. Longer numbers are
# refused before int(), which raises ValueError above 4300 digits on 3.11.
_MAX_DIGITS = 18


class ToolRegistry:
    """The verbs known to this run: built-in modules plus plugin tools."""

    def __init__(self, specs: Sequence[ToolSpec]) -> None:
        by_verb: dict[str, ToolSpec] = {}
        for spec in specs:
            if not isinstance(spec, ToolSpec):
                raise ConfigError(f"tool spec must be a ToolSpec, got {type(spec).__name__}")
            verb = spec.verb
            if not isinstance(verb, str) or not _VERB.fullmatch(verb):
                raise ConfigError(f"tool verb {verb!r} must be upper-case letters A to Z only")
            if verb in _RESERVED_VERBS:
                raise ConfigError(f"tool verb {verb} is reserved by the reply protocol")
            if verb in by_verb:
                raise ConfigError(f"tool verb {verb} is defined twice")
            by_verb[verb] = spec
        self._specs = tuple(specs)
        self._by_verb = by_verb

    @classmethod
    def discover(cls, plugins: Sequence[str] = ()) -> ToolRegistry:
        """Scan ulak.tools.* for SPEC and the plugin modules for TOOLS.

        A plugin listed more than once is read once, at its first position;
        `ulak.backends.available` applies the same rule.
        """
        specs = list(_builtin_specs())
        for name in dict.fromkeys(plugins):
            specs.extend(_plugin_specs(name))
        return cls(specs)

    def all(self) -> tuple[ToolSpec, ...]:
        return self._specs

    def for_verb(self, verb: str) -> ToolSpec | None:
        return self._by_verb.get(verb)

    def for_mode(self, mode: Mode) -> tuple[ToolSpec, ...]:
        return tuple(spec for spec in self._specs if mode in spec.modes)


def _builtin_specs() -> list[ToolSpec]:
    names = sorted(
        (info.name for info in pkgutil.iter_modules(__path__) if not info.name.startswith("_")),
        key=lambda name: (
            _BUILTIN_ORDER.index(name) if name in _BUILTIN_ORDER else len(_BUILTIN_ORDER),
            name,
        ),
    )
    specs: list[ToolSpec] = []
    for name in names:
        module = importlib.import_module(f"{__name__}.{name}")
        spec = getattr(module, "SPEC", None)
        if isinstance(spec, ToolSpec):
            specs.append(spec)
    return specs


def _plugin_specs(name: str) -> list[ToolSpec]:
    try:
        module = importlib.import_module(name)
    except Exception as exc:  # any failure in third-party code is a configuration problem
        raise ConfigError(
            f"[core] plugins: cannot import {name}: {type(exc).__name__}: {exc}"
        ) from exc
    tools = getattr(module, "TOOLS", None)
    if tools is None:
        return []
    if not isinstance(tools, (tuple, list)) or not all(isinstance(t, ToolSpec) for t in tools):
        raise ConfigError(f"[core] plugins: {name}.TOOLS must be a tuple of ToolSpec")
    return list(tools)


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


def check_arguments(
    verb: str, args: Mapping[str, Any], allowed: Iterable[str], required: Iterable[str]
) -> None:
    """Native tool arguments: an object with only `allowed` keys and every `required` key."""
    if not isinstance(args, Mapping):
        raise ToolArgError(f"{verb} arguments must be an object, got {type(args).__name__}")
    allowed_set = set(allowed)
    unknown = sorted(str(name) for name in args if name not in allowed_set)
    if unknown:
        raise ToolArgError(
            f"{verb}: unknown argument(s) {', '.join(unknown)}; "
            f"expected: {', '.join(sorted(allowed_set))}"
        )
    missing = [name for name in required if name not in args]
    if missing:
        raise ToolArgError(f"{verb}: missing argument(s) {', '.join(missing)}")


def nonblank(verb: str, name: str, value: object) -> str:
    """A native string argument that the text grammar could not leave empty.

    parse_args refuses an empty path, scope, regex or command; from_json uses
    this so that both codecs refuse the same input.
    """
    if not isinstance(value, str):
        raise ToolArgError(f"{verb}: {name} must be a string, got {type(value).__name__}")
    if not value.strip():
        raise ToolArgError(f"{verb}: {name} must not be empty")
    return value


def is_int(value: object) -> bool:
    """A JSON integer: int but not bool."""
    return isinstance(value, int) and not isinstance(value, bool)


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
    """Text of a DONE, ASK or PLAN block.

    The grammar gives these verbs no argument; text a model writes after the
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

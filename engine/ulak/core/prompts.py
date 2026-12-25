"""The packaged prompt texts in `ulak/prompts`, and the list of commands made from the tools."""

from __future__ import annotations

import string
from collections.abc import Sequence
from importlib import resources

from ulak.core.types import ToolSpec

_PACKAGE = "ulak.prompts"


def render(name: str, /, **values: str) -> str:
    """`<name>.md` with its placeholders filled, without the final line end.

    A value is not substituted again, so a file that holds `${mode}` cannot
    inject anything.
    """
    text = resources.files(_PACKAGE).joinpath(f"{name}.md").read_text(encoding="utf-8")
    return string.Template(text).substitute(values).rstrip("\n")


def verb_list(specs: Sequence[ToolSpec]) -> str:
    """One line per command: how to write it and what it does."""
    return "\n".join(f"- `@@ {spec.usage}`: {spec.description}" for spec in specs)

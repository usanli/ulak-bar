"""REWRITE: replace the whole content of an existing file.

Grammar (docs/protocol.md sections 1.2 and 1.4): `@@ REWRITE <path>`, the file
content as body, `@@ END`. The content is the body with a final newline
added unless the body is empty; native tool arguments get the same rule so
both codecs produce the same file.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ulak.core.types import (
    Action,
    ActionResult,
    Hunk,
    RewriteFile,
    ToolArgError,
    ToolSpec,
    default_from_json,
)
from ulak.tools import file_content, nonblank, single_path
from ulak.tools.context import ToolContext
from ulak.tools.edit import apply_single

JSON_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "properties": {
        "path": {"type": "string", "description": "Existing file relative to the repository root."},
        "content": {"type": "string", "description": "The complete file content."},
    },
    "required": ["path", "content"],
    "additionalProperties": False,
}


def parse_args(argument: str, body: str, hunks: tuple[Hunk, ...]) -> RewriteFile:
    return RewriteFile(path=single_path("REWRITE", argument), content=file_content(body))


def from_json(args: Mapping[str, Any]) -> RewriteFile:
    action = default_from_json(args, action_type=RewriteFile)
    assert isinstance(action, RewriteFile)
    missing = [name for name in ("path", "content") if name not in args]
    if missing:
        raise ToolArgError(f"REWRITE: missing argument(s) {', '.join(missing)}")
    path = nonblank("REWRITE", "path", action.path)
    return RewriteFile(path=path, content=file_content(action.content))


def handle(action: Action, ctx: ToolContext) -> ActionResult:
    if not isinstance(action, RewriteFile):
        raise TypeError(f"REWRITE handler got {type(action).__name__}")
    return apply_single(action, ctx)


SPEC = ToolSpec(
    verb="REWRITE",
    kind="body",
    action_type=RewriteFile,
    modes=frozenset({"edit", "auto"}),
    description="Replace the whole content of an existing file with the body.",
    example="@@ REWRITE README.md\n# util\n@@ END",
    json_schema=JSON_SCHEMA,
    parse_args=parse_args,
    handle=handle,
    from_json=from_json,
)

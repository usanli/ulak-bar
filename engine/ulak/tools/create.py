"""CREATE: create a new file; refused if it exists.

Grammar (docs/protocol.md sections 1.2 and 1.4): `@@ CREATE <path>`, the file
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
    CreateFile,
    Hunk,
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
        "path": {"type": "string", "description": "New file relative to the repository root."},
        "content": {"type": "string", "description": "The complete file content."},
    },
    "required": ["path", "content"],
    "additionalProperties": False,
}


def parse_args(argument: str, body: str, hunks: tuple[Hunk, ...]) -> CreateFile:
    return CreateFile(path=single_path("CREATE", argument), content=file_content(body))


def from_json(args: Mapping[str, Any]) -> CreateFile:
    action = default_from_json(args, action_type=CreateFile)
    assert isinstance(action, CreateFile)
    missing = [name for name in ("path", "content") if name not in args]
    if missing:
        raise ToolArgError(f"CREATE: missing argument(s) {', '.join(missing)}")
    path = nonblank("CREATE", "path", action.path)
    return CreateFile(path=path, content=file_content(action.content))


def handle(action: Action, ctx: ToolContext) -> ActionResult:
    if not isinstance(action, CreateFile):
        raise TypeError(f"CREATE handler got {type(action).__name__}")
    return apply_single(action, ctx)


SPEC = ToolSpec(
    verb="CREATE",
    kind="body",
    action_type=CreateFile,
    modes=frozenset({"edit", "auto"}),
    description="Create a new file with the body as its content; refused if the file exists.",
    example="@@ CREATE tests/test_util.py\nfrom app.util import add_one\n@@ END",
    json_schema=JSON_SCHEMA,
    parse_args=parse_args,
    handle=handle,
    from_json=from_json,
)

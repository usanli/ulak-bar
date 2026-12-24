"""DELETE: delete a file.

Grammar (docs/protocol.md section 1.2): `@@ DELETE <path>`.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ulak.core.types import (
    Action,
    ActionResult,
    DeleteFile,
    Hunk,
    ToolArgError,
    ToolSpec,
    default_from_json,
)
from ulak.tools import nonblank, single_path
from ulak.tools.context import ToolContext
from ulak.tools.edit import apply_single

JSON_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "properties": {
        "path": {"type": "string", "description": "File relative to the repository root."},
    },
    "required": ["path"],
    "additionalProperties": False,
}


def parse_args(argument: str, body: str, hunks: tuple[Hunk, ...]) -> DeleteFile:
    return DeleteFile(path=single_path("DELETE", argument))


def from_json(args: Mapping[str, Any]) -> DeleteFile:
    # DeleteFile.path defaults to "", so the default conversion would accept
    # a call without a path; parse_args refuses one.
    action = default_from_json(args, action_type=DeleteFile)
    assert isinstance(action, DeleteFile)
    if "path" not in args:
        raise ToolArgError("DELETE: missing argument path")
    return DeleteFile(path=nonblank("DELETE", "path", action.path))


def handle(action: Action, ctx: ToolContext) -> ActionResult:
    if not isinstance(action, DeleteFile):
        raise TypeError(f"DELETE handler got {type(action).__name__}")
    return apply_single(action, ctx)


SPEC = ToolSpec(
    verb="DELETE",
    kind="single_line",
    action_type=DeleteFile,
    modes=frozenset({"edit", "auto"}),
    description="Delete a file.",
    example="@@ DELETE src/app/old_util.py",
    json_schema=JSON_SCHEMA,
    parse_args=parse_args,
    handle=handle,
    from_json=from_json,
)

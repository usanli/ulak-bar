"""TREE: directory tree of the repository or a subdirectory.

Grammar (docs/protocol.md section 1.2): `@@ TREE`, `@@ TREE <path>` or
`@@ TREE <path> <depth>`. Without a depth the configured default applies
(`depth=None`). Native tool arguments are `path` and an optional `depth`.

The handler lists with `RepoMap.tree` (DESIGN.md 9.3: line counts, no
outlines); without a depth it uses `[context] map_depth`. The listing is
the detail and the summary is empty. Refusals give the reason as the
summary (a path policy rule, `missing`, `not_a_directory`) and the message,
with the closest existing directories for a policy rule or a missing
directory, as the detail.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ulak.core.types import (
    Action,
    ActionResult,
    Hunk,
    ListTree,
    PolicyRefusal,
    ToolArgError,
    ToolSpec,
)
from ulak.tools import (
    check_arguments,
    is_int,
    nonblank,
    take_token,
    text_int,
)
from ulak.tools.context import ToolContext, with_close_paths

JSON_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "properties": {
        "path": {
            "type": "string",
            "description": "Directory relative to the repository root; '.' for the root.",
        },
        "depth": {
            "type": "integer",
            "minimum": 1,
            "description": "Levels to show; omit for the default.",
        },
    },
    "required": [],
    "additionalProperties": False,
}


def _depth(value: int) -> int:
    if value < 1:
        raise ToolArgError(f"TREE depth must be at least 1, got {value}")
    return value


def parse_args(argument: str, body: str, hunks: tuple[Hunk, ...]) -> ListTree:
    path, rest, quoted = take_token(argument)
    if not path:
        if argument.strip():
            raise ToolArgError("TREE needs a non-empty path")
        return ListTree()
    if not rest:
        return ListTree(path=path)
    if not (rest.isascii() and rest.isdigit()):
        hint = "" if quoted else "; a path containing spaces must be quoted"
        raise ToolArgError(f"TREE expects [<path> [<depth>]], got extra text {rest[:60]!r}{hint}")
    return ListTree(path=path, depth=_depth(text_int("TREE", rest)))


def from_json(args: Mapping[str, Any]) -> ListTree:
    check_arguments("TREE", args, ("path", "depth"), ())
    path = nonblank("TREE", "path", args.get("path", "."))
    depth = args.get("depth")
    if depth is None:
        return ListTree(path=path)
    if not is_int(depth):
        raise ToolArgError(f"TREE: depth must be an integer, got {type(depth).__name__}")
    assert isinstance(depth, int)
    return ListTree(path=path, depth=_depth(depth))


def to_json(action: Action) -> Mapping[str, Any]:
    assert isinstance(action, ListTree)
    data: dict[str, Any] = {"path": action.path}
    if action.depth is not None:
        data["depth"] = action.depth
    return data


def _directories(files: list[str]) -> list[str]:
    """Every directory that holds one of `files`, as relative paths."""
    found: dict[str, None] = {}
    for rel in files:
        parts = rel.split("/")[:-1]
        for end in range(1, len(parts) + 1):
            found["/".join(parts[:end])] = None
    return list(found)


def handle(action: Action, ctx: ToolContext) -> ActionResult:
    if not isinstance(action, ListTree):
        raise TypeError(f"TREE cannot handle {type(action).__name__}")
    depth = action.depth if action.depth is not None else max(1, ctx.config.context.map_depth)
    shown = action.path.strip().replace("\\", "/")
    try:
        listing = ctx.repo_map.tree(action.path, depth)
    except PolicyRefusal as refusal:
        detail = with_close_paths(str(refusal), shown, _directories(ctx.repository_files()))
        return ctx.result(action, "refused", refusal.rule, detail)
    except NotADirectoryError as error:
        return ctx.result(
            action,
            "refused",
            "not_a_directory",
            f"{error.filename} is a file; use READ to see it",
        )
    except FileNotFoundError as error:
        rel = str(error.filename)
        detail = with_close_paths(
            f"{rel} does not exist", rel, _directories(ctx.repository_files())
        )
        return ctx.result(action, "refused", "missing", detail)
    except OSError as error:
        reason = error.strerror or type(error).__name__
        return ctx.result(action, "failed", "os_error", f"cannot list {shown}: {reason}")
    return ctx.result(action, "ok", "", listing)


SPEC = ToolSpec(
    verb="TREE",
    kind="single_line",
    action_type=ListTree,
    modes=frozenset({"ask", "plan", "edit", "auto"}),
    description="Show the directory tree of the repository or of a path, optionally to a depth.",
    example="@@ TREE src 2",
    json_schema=JSON_SCHEMA,
    parse_args=parse_args,
    handle=handle,
    from_json=from_json,
    to_json=to_json,
)

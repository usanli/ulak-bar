"""DELETE: delete a file.

Grammar: `@@ DELETE <path>`.
"""

from __future__ import annotations

from ulak.core.types import DeleteFile, Hunk, ToolSpec
from ulak.tools import single_path


def parse_args(argument: str, body: str, hunks: tuple[Hunk, ...]) -> DeleteFile:
    return DeleteFile(path=single_path("DELETE", argument))


SPEC = ToolSpec(
    verb="DELETE",
    kind="single_line",
    action_type=DeleteFile,
    modes=frozenset({"edit", "auto"}),
    usage="DELETE <path>",
    description="delete a file",
    parse_args=parse_args,
)

"""CREATE: create a new file; refused if it exists.

Grammar: `@@ CREATE <path>`, the file
content as body, `@@ END`. The content is the body with a final newline
added unless the body is empty; native tool arguments get the same rule so
every path produces the same file.
"""

from __future__ import annotations

from ulak.core.types import CreateFile, Hunk, ToolSpec
from ulak.tools import file_content, single_path


def parse_args(argument: str, body: str, hunks: tuple[Hunk, ...]) -> CreateFile:
    return CreateFile(path=single_path("CREATE", argument), content=file_content(body))


SPEC = ToolSpec(
    verb="CREATE",
    kind="body",
    action_type=CreateFile,
    modes=frozenset({"edit", "auto"}),
    usage="CREATE <path>",
    description="make a new file; its content follows, then `@@ END`",
    parse_args=parse_args,
)

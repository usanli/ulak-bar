"""REWRITE: replace the whole content of an existing file.

Grammar: `@@ REWRITE <path>`, the file
content as body, `@@ END`. The content is the body with a final newline
added unless the body is empty; native tool arguments get the same rule so
every path produces the same file.
"""

from __future__ import annotations

from ulak.core.types import Hunk, RewriteFile, ToolSpec
from ulak.tools import file_content, single_path


def parse_args(argument: str, body: str, hunks: tuple[Hunk, ...]) -> RewriteFile:
    return RewriteFile(path=single_path("REWRITE", argument), content=file_content(body))


SPEC = ToolSpec(
    verb="REWRITE",
    kind="body",
    action_type=RewriteFile,
    modes=frozenset({"edit", "auto"}),
    usage="REWRITE <path>",
    description="replace a whole file; its new content follows, then `@@ END`",
    parse_args=parse_args,
)

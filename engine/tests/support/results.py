"""A result as one line, for assertions."""

from __future__ import annotations

from ulak.core.types import ActionResult


def result_text(result: ActionResult) -> str:
    """The status, then the summary after a comma when there is one."""
    status = result.status.replace("_", " ")
    if result.summary.startswith("by user"):
        return f"{status} {result.summary}"
    return f"{status}, {result.summary}" if result.summary else status

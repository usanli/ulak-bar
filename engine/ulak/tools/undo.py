"""UNDO: take back the last change made in this chat.

`@@ UNDO` takes back every file of the last reply that changed something;
the next UNDO the one before it. `@@ UNDO <path>` takes back the last change
of that one file. A file that something else changed afterwards is left
alone. The panel can bring back what an UNDO took away.
"""

from __future__ import annotations

from ulak.core.baseline import _key
from ulak.core.types import Action, ActionResult, Hunk, ToolSpec, UndoChange
from ulak.core.undo import UndoStore
from ulak.tools import single_path
from ulak.tools.context import ToolContext


def parse_args(argument: str, body: str, hunks: tuple[Hunk, ...]) -> UndoChange:
    return UndoChange(path=single_path("UNDO", argument) if argument.strip() else "")


def handle(action: Action, ctx: ToolContext) -> ActionResult:
    if not isinstance(action, UndoChange):
        raise TypeError(f"UNDO handler got {type(action).__name__}")
    store = UndoStore(ctx.session, ctx.files)
    changes = store.open_changes()
    if action.path:
        wanted = _key(ctx.policies.path.resolve(action.path, for_write=True).rel)
        changes = [c for c in changes if _key(c.path) == wanted]
    if not changes:
        return ctx.result(action, "refused", "", "there is no change of yours left to undo here")
    last = max(changes, key=lambda c: c.seq).step
    outcomes = store.reverse([c for c in changes if c.step == last], force=False)
    lines: dict[str, str] = {}
    left = False
    for outcome in outcomes:
        if outcome.status in ("restored", "deleted"):
            ctx.ledger.forget(outcome.path)
        else:
            left = True
        lines[outcome.path] = f"{outcome.path}: {outcome.detail}"
    detail = "\n".join(lines.values())
    if left:
        return ctx.result(action, "failed", "not everything could be undone", detail)
    return ctx.result(action, "ok", "undone; READ a file again before you change it", detail)


SPEC = ToolSpec(
    verb="UNDO",
    kind="single_line",
    action_type=UndoChange,
    modes=frozenset({"edit", "auto"}),
    usage="UNDO [<path>]",
    description=(
        "take back the changes of your last reply that changed files, or only the last one of that "
        "file; for when I ask for it or a change made things worse"
    ),
    parse_args=parse_args,
    handle=handle,
)

"""CHECK: run the project's checks, or its tests, and send only what went wrong.

`@@ CHECK` takes no argument. The step machine knows how the checks run
(`ToolContext.checks`): the `[[checks]]` of the configuration, or else the
test commands ulak finds in the project, which are allowed or asked about as
the same RUN would be.
"""

from __future__ import annotations

from ulak.core.types import Action, ActionResult, CheckProject, Hunk, RunCommand, ToolSpec
from ulak.tools.context import ToolContext


def parse_args(argument: str, body: str, hunks: tuple[Hunk, ...]) -> CheckProject:
    return CheckProject()


def handle(action: Action, ctx: ToolContext) -> ActionResult:
    if not isinstance(action, CheckProject):
        raise TypeError(f"CHECK handler got {type(action).__name__}")
    results = ctx.checks()
    if not results:
        return ctx.result(
            action, "refused", "", "ulak finds no tests here; RUN the command that checks this"
        )
    names = ", ".join(f"`{_command(result)}`" for result in results)
    failed = [r for r in results if r.status != "ok" or r.exit_code != 0]
    if not failed:
        return ctx.result(action, "ok", f"passed ({names})", exit_code=0)
    first = failed[0]
    if first.status != "ok":
        return ctx.result(action, first.status, f"`{_command(first)}` {first.summary}", first.detail)
    detail = "\n".join(
        (f"{_command(r)}:\n" if len(failed) > 1 else "") + r.detail.strip("\n") for r in failed
    )
    summary = f"failed, `{_command(first)}` ended with {first.summary}"
    return ctx.result(
        action,
        "ok",
        summary,
        detail,
        detail_ref=first.detail_ref,
        exit_code=first.exit_code if first.exit_code is not None else -1,
    )


def _command(result: ActionResult) -> str:
    action = result.action
    return " ".join(action.command.split()) if isinstance(action, RunCommand) else ""


SPEC = ToolSpec(
    verb="CHECK",
    kind="single_line",
    action_type=CheckProject,
    modes=frozenset({"edit", "auto"}),
    usage="CHECK",
    description=(
        "run the project's tests or checks. You get one line when they pass, else only the errors "
        "and the code they name"
    ),
    parse_args=parse_args,
    handle=handle,
)

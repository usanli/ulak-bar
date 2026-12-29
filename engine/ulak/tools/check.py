"""CHECK: run the project's checks, or its tests, and send only what went wrong.

`@@ CHECK` takes no argument. The step machine knows how the checks run
(`ToolContext.checks`): the `[[checks]]` of the configuration, or else the
test commands ulak finds in the project, which are allowed or asked about as
the same RUN would be.
"""

from __future__ import annotations

import re

from ulak.core.types import Action, ActionResult, CheckProject, Hunk, RunCommand, ToolSpec
from ulak.tools.context import ToolContext

# The line of a test runner that counts the tests, looked for at the end of its output.
_COUNT = re.compile(
    r"\b\d+ (?:passed|passing|deselected|skipped)\b|\bRan \d+ tests?\b|\bTests:? .*\d|"
    r"\b(?:Executed|with) \d+ tests?\b|\bno tests ran\b",
    re.IGNORECASE,
)
_COVERAGE = re.compile(r"TOTAL\b.*\d%")
TALLY_WITHIN = 200
MAX_TALLY = 160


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
        told = "; ".join(line for result in results if (line := _tally(ctx, result)))
        summary = f"passed ({names})" + (f": {told}" if told else "")
        return ctx.result(action, "ok", summary, exit_code=0)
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


def _tally(ctx: ToolContext, result: ActionResult) -> str:
    """How many tests ran, in the runner's own words, and the coverage; "" when it does not say.

    "passed" alone would hide that no test ran, or fewer than before.
    """
    if not result.detail_ref:
        return ""
    try:
        text = (ctx.session.dir / result.detail_ref).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    lines = [" ".join(line.strip("= \t").split()) for line in text.splitlines()[-TALLY_WITHIN:]]
    counts = [line for line in lines if _COUNT.search(line)][-1:]
    counts += [line for line in lines if _COVERAGE.match(line)][-1:]
    return ", ".join(line[:MAX_TALLY] for line in counts)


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

"""RUN: run a shell command in the repository root.

Grammar: `@@ RUN <command>`; the rest of the
line is the command, kept as written. It may go on below, up to `@@ END`;
without that, as far as an open quote or here-document needs
(`shell_lines`). The protocol layer does not judge
commands; the command policy does.

`handle` asks `CommandPolicy` first:

- "deny": `refused`, the reason as the summary.
- "confirm": `ctx.confirm("RUN <command>: run this command? (<reason>)")`;
  None (nobody can be asked) or False gives `needs_confirmation` with an
  empty summary and the reason in the detail, and the command does not
  run.
- "allow", or "confirm" answered True: `ctx.runner.run(command)`. A
  command that ran is `ok` whatever its exit code; the summary is `exit <code>` or `timed
  out after <N> s`, and the project files it changed (`ulak.core.changes`), the detail the output as
  truncated for the model, `detail_ref` the full output file. A command
  that could not be started is `failed` with the reason; an OSError from
  the runner (its output directory or output file cannot be written, which
  can happen after the command ran) is `failed` with reason `os_error`.

The command reaches the policy, the prompt and the runner exactly as the
model sent it: nothing is normalised and no placeholder is restored.
Summaries and details pass through
`ctx.result`, which redacts them under an origin that `[redact]
allow_paths` cannot exempt; the runner has already redacted the output,
and a second pass leaves its placeholders whole. `ctx.runner` writes
`run-<k>.txt` into its output directory, so the step machine applies a
reply with `ctx.for_turn(turn_id)`, whose runner writes into that turn's
directory.
"""

from __future__ import annotations

from ulak.core import changes
from ulak.core.exec.runner import CommandOutput
from ulak.core.shell_lines import goes_on
from ulak.core.types import (
    Action,
    ActionResult,
    Hunk,
    RunCommand,
    ToolArgError,
    ToolSpec,
    UlakError,
)
from ulak.tools.context import ToolContext

# How many of the files a command changed its result names.
MAX_CHANGED = 12


def parse_args(argument: str, body: str, hunks: tuple[Hunk, ...]) -> RunCommand:
    command = f"{argument}\n{body}".strip()
    if not command:
        raise ToolArgError("RUN needs a command")
    return RunCommand(command=command)


def handle(action: Action, ctx: ToolContext) -> ActionResult:
    if not isinstance(action, RunCommand):
        raise TypeError(f"RUN handler got {type(action).__name__}")
    command = action.command
    policy = ctx.policies.command
    decision = policy.decide(command)
    reason = policy.explain(command)

    if decision == "deny":
        return ctx.result(action, "refused", reason, f"the command was not run: {reason}")
    if decision == "confirm":
        answer = ctx.confirm(f"RUN {command}: run this command? ({reason})")
        if answer is not True:
            who = "nobody could be asked" if answer is None else "I said no"
            return ctx.result(action, "needs_confirmation", "", who)

    before = changes.look(ctx.root, ctx.git)
    try:
        output = ctx.runner.run(command)
    except UlakError as error:
        message = str(error)
        return ctx.result(action, "failed", message, f"the command was not run: {message}")
    except OSError as error:
        # From the runner's output file, so the command may have run.
        reason = error.strerror or type(error).__name__
        return ctx.result(
            action,
            "failed",
            "os_error",
            f"the command may have run, but its output could not be recorded: {reason}",
        )
    return ctx.result(
        action,
        "ok",
        _outcome(output, ctx.runner.timeout_s) + _changed(output, before, ctx),
        output.truncated_for_model,
        detail_ref=output.full_output_ref,
        exit_code=output.exit_code,
        duration_s=output.duration_s,
    )


def _outcome(output: CommandOutput, timeout_s: float) -> str:
    if output.timed_out:
        return f"timed out after {timeout_s:g} s; see what it did before you run it again"
    return f"exit {output.exit_code}"


def _changed(output: CommandOutput, before: changes.Look | None, ctx: ToolContext) -> str:
    """What the command did to the files of the project, as far as git shows it.

    Exit 0 does not say that a script changed what it was meant to change.
    Without a change that is said only when the output says nothing either.
    """
    after = changes.look(ctx.root, ctx.git) if before is not None else None
    if before is None or after is None:
        return ""
    found = changes.between(before, after)
    if found:
        more = len(found) - MAX_CHANGED
        named = ", ".join(found[:MAX_CHANGED]) + (f" and {more} more" if more > 0 else "")
        return f"; changed: {named}"
    if output.exit_code == 0 and not output.output.strip():
        return ", no output; git shows no changed file in this folder"
    return ""


SPEC = ToolSpec(
    verb="RUN",
    kind="open_line",
    action_type=RunCommand,
    modes=frozenset({"edit", "auto"}),
    usage="RUN <command>",
    description=(
        "run a shell command in the project folder; the result names the project files it changed. One of several lines ends with `@@ END`; "
        "to write a file use CREATE instead"
    ),
    parse_args=parse_args,
    handle=handle,
    goes_on=goes_on,
)

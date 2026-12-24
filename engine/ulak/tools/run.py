"""RUN: run a shell command in the repository root.

Grammar (docs/protocol.md section 1.2): `@@ RUN <command>`; the rest of the
line is the command, kept as written. The protocol layer does not judge
commands; the command policy does (DESIGN.md section 10.2).

`handle` (DESIGN.md 6.2 step 3, 10, 11.3) asks `CommandPolicy` first:

- dry run: nothing is asked or run; `skipped`, summary
  `(dry run), policy decision: <decision> (<reason>)`.
- "deny": `refused`, the reason as the summary.
- "confirm": `ctx.confirm("RUN <command>: run this command? (<reason>)")`;
  None (nobody can be asked) or False gives `needs_confirmation` with an
  empty summary and the reason in the detail, and the command does not
  run.
- "allow", or "confirm" answered True: `ctx.runner.run(command)`. A
  command that ran is `ok` whatever its exit code (docs/protocol.md 3:
  the command ran); the summary is `exit 0`, `exit <code> (command
  failed)` for any other code, so that a failure reads as one, or `timed
  out after <N> s`, the detail the output as
  truncated for the model, `detail_ref` the full output file. A command
  that could not be started is `failed` with the reason; an OSError from
  the runner (its output directory or output file cannot be written, which
  can happen after the command ran) is `failed` with reason `os_error`.

The command reaches the policy, the prompt and the runner exactly as the
model sent it: nothing is normalised and no placeholder is restored
(DESIGN.md 10.3 and 11.5). Summaries and details pass through
`ctx.result`, which redacts them under an origin that `[redact]
allow_paths` cannot exempt; the runner has already redacted the output,
and a second pass leaves its placeholders whole. `ctx.runner` writes
`run-<k>.txt` into its output directory, so the step machine applies a
reply with `ctx.for_turn(turn_id)`, whose runner writes into that turn's
directory.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ulak.core.edit.applier import DRY_RUN
from ulak.core.exec.runner import CommandOutput
from ulak.core.types import (
    Action,
    ActionResult,
    Hunk,
    RunCommand,
    ToolArgError,
    ToolSpec,
    UlakError,
    default_from_json,
)
from ulak.tools import nonblank
from ulak.tools.context import ToolContext

JSON_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "properties": {
        "command": {"type": "string", "description": "Shell command run in the repository root."},
    },
    "required": ["command"],
    "additionalProperties": False,
}


def parse_args(argument: str, body: str, hunks: tuple[Hunk, ...]) -> RunCommand:
    command = argument.strip()
    if not command:
        raise ToolArgError("RUN needs a command")
    return RunCommand(command=command)


def from_json(args: Mapping[str, Any]) -> RunCommand:
    # Same rule as parse_args: a command is required and kept without the
    # surrounding blanks.
    action = default_from_json(args, action_type=RunCommand)
    assert isinstance(action, RunCommand)
    if "command" not in args:
        raise ToolArgError("RUN: missing argument command")
    return RunCommand(command=nonblank("RUN", "command", action.command).strip())


def handle(action: Action, ctx: ToolContext) -> ActionResult:
    if not isinstance(action, RunCommand):
        raise TypeError(f"RUN handler got {type(action).__name__}")
    command = action.command
    policy = ctx.policies.command
    decision = policy.decide(command)
    reason = policy.explain(command)

    if ctx.dry_run:
        return ctx.result(
            action,
            "skipped",
            f"{DRY_RUN}, policy decision: {decision} ({reason})",
            f"dry run: the command was not run\ncommand: {command}\n"
            f"policy decision: {decision} ({reason})",
        )
    if decision == "deny":
        return ctx.result(action, "refused", reason, f"the command was not run: {reason}")
    if decision == "confirm":
        answer = ctx.confirm(f"RUN {command}: run this command? ({reason})")
        if answer is not True:
            who = (
                "nobody could be asked (non-interactive)"
                if answer is None
                else "the user answered no"
            )
            return ctx.result(
                action,
                "needs_confirmation",
                "",
                f"the command needs confirmation ({reason}) and {who}; it was not run",
            )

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
        _outcome(output, ctx.runner.timeout_s),
        output.truncated_for_model,
        detail_ref=output.full_output_ref,
        exit_code=output.exit_code,
        duration_s=output.duration_s,
    )


# After the exit code of a RUN that exited with a code other than 0.
COMMAND_FAILED = "(command failed)"


def _outcome(output: CommandOutput, timeout_s: float) -> str:
    if output.timed_out:
        return f"timed out after {timeout_s:g} s"
    if output.exit_code != 0:
        return f"exit {output.exit_code} {COMMAND_FAILED}"
    return f"exit {output.exit_code}"


SPEC = ToolSpec(
    verb="RUN",
    kind="single_line",
    action_type=RunCommand,
    modes=frozenset({"edit", "auto"}),
    description="Run a shell command in the repository root; the rest of the line is the command.",
    example="@@ RUN python -m pytest -q",
    json_schema=JSON_SCHEMA,
    parse_args=parse_args,
    handle=handle,
    from_json=from_json,
)

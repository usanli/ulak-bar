"""Exit codes, the error wrapper and the context of one session command.

`_guarded` turns errors into exit codes, `_open` finds the root, loads
the configuration and builds the terminal for one command, and the
approval helpers print the auto approval warning once per invocation
(decision 0026). The exit codes are listed in ulak/cli/commands_session.py.
Split out of ulak/cli/commands_session.py.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import sys
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from ulak.backends import load
from ulak.backends.base import Backend
from ulak.cli import output
from ulak.cli.session_terminal import TerminalIO, printable_error, terminal_line, terminal_text
from ulak.core import config as config_module
from ulak.core.baseline import baseline_line, net_change_lines, net_changes, record_baseline
from ulak.core.config import Config
from ulak.core.gitinfo import GitInfo
from ulak.core.loop import action_types
from ulak.core.redact.rules import SECRET_FILE_PATTERNS
from ulak.core.session import Session
from ulak.core.types import ConfigError, UlakError
from ulak.tools import ToolRegistry

EXIT_OK = 0


EXIT_ERROR = 1


EXIT_USAGE = 2


EXIT_WAITING = 3


EXIT_REFUSED = 4


EXIT_INTERRUPTED = 130


# Printed on stderr once by every invocation with `[commands] approval =
# "auto"` (decision 0026).
AUTO_APPROVAL_WARNING = "approval: auto; commands, deletes and large rewrites run without asking"


# Set by `ulak.cli.main` for the length of one invocation, so that the
# warning is printed once although main and the command both know the mode.
# Outside main (a handler called directly) every call prints it.
_invocation: dict[str, bool] | None = None


# Errors


class UsageError(UlakError):
    """A command line that cannot work; exit code 2."""


def _warn_app_control(error: BaseException) -> None:
    """The request for IT when `error` says application control refused a program.

    A ClipboardError keeps the program and the Windows error code (DESIGN.md
    3.2); the text is the one `ulak doctor` prints.
    """
    # Imported here: commands_setup imports this module.
    from ulak.cli.commands_setup import app_control_error_lines

    for line in app_control_error_lines(error):
        output.warn(line)


def _guarded(run: Callable[[argparse.Namespace], int]) -> Callable[[argparse.Namespace], int]:
    def handler(args: argparse.Namespace) -> int:
        try:
            return run(args)
        except UsageError as error:
            output.warn(f"error: {terminal_line(str(error))}")
            return EXIT_USAGE
        except UlakError as error:
            output.warn(f"error: {printable_error(str(error))}")
            _warn_app_control(error)
            return EXIT_ERROR
        except BrokenPipeError:
            # `ulak status | head`: the reader is gone. Nothing is reported
            # (where to?), and the output still buffered must not raise again
            # when the interpreter flushes it at exit.
            output.discard_output()
            return EXIT_ERROR
        except OSError as error:
            # A file ulak itself reads or writes (the session directory, a
            # file named on the command line); the message names it.
            where = f" ({error.filename})" if error.filename else ""
            output.warn("error: " + terminal_line(f"{error.strerror or error}{where}"))
            return EXIT_ERROR
        except KeyboardInterrupt:
            # 130 (128 + SIGINT), as shells report it; an addition to the
            # planned codes 0 to 4 (docs/plan-deviations.md).
            output.warn("interrupted; the session state on disk is kept")
            return EXIT_INTERRUPTED

    return handler


# Context of one invocation


@dataclass
class _Context:
    root: Path
    global_dir: Path
    config: Config
    io: TerminalIO
    out: TextIO
    registry: ToolRegistry
    verbose: bool = False

    def say(self, text: str) -> None:
        self.out.write(text + "\n")
        self.out.flush()


def _open(
    args: argparse.Namespace,
    *,
    cli: Mapping[str, Any] | None = None,
    out: TextIO | None = None,
    answers: Sequence[str] = (),
    trust: bool = True,
    prompts: bool = True,
) -> _Context:
    """Root, configuration and terminal for one command.

    With `trust` the user may be asked to approve the checks and allow
    entries of a project `ulak.toml` (D 14.1); commands that run nothing
    pass False and leave unapproved entries out without asking. Without
    `prompts` nothing is ever read from stdin as an answer (`apply
    --stdin`, whose stdin holds the reply): the terminal is not
    interactive from before the configuration loads.
    """
    override = Path(args.root) if args.root else None
    cwd = Path.cwd()
    root = config_module.find_root(cwd, override)
    if root is None:
        if override is not None:
            raise ConfigError(f"--root {args.root} is not a directory")
        from ulak.cli.commands_setup import NO_ROOT_HINT, auto_init_root

        root = auto_init_root(cwd, config_module.global_config_dir(os.environ, sys.platform))
        if root is None:
            raise ConfigError(
                f"no repository root found: no ulak.toml or .git in {cwd} or above; " + NO_ROOT_HINT
            )
    stream = out if out is not None else sys.stdout
    io = TerminalIO(
        sys.stdin,
        out=stream,
        prompts=sys.stderr,
        interactive=prompts and not args.no_input,
        answers=answers,
    )
    global_dir = config_module.global_config_dir(os.environ, sys.platform)
    values: dict[str, Any] = dict(cli or {})
    if args.clipboard_file:
        values["backends.clipboard.file"] = args.clipboard_file
    values.update(approval_values(args))
    loaded = config_module.load_config(
        root,
        global_dir=global_dir,
        env=os.environ,
        cli=values,
        confirm=io.confirm_text if trust else None,
    )
    for warning in loaded.warnings:
        output.warn(f"warning: {terminal_line(warning)}")
    warn_approval(loaded)
    registry = ToolRegistry.discover(loaded.core.plugins)
    return _Context(root, global_dir, loaded, io, stream, registry, verbose=bool(args.verbose))


def approval_values(args: argparse.Namespace) -> dict[str, Any]:
    """The command line layer for `--auto-approve` (decision 0026)."""
    if getattr(args, "auto_approve", False):
        return {"commands.approval": "auto"}
    return {}


def warn_approval(config: Config) -> None:
    """The one warning line of an invocation with approval "auto" (decision 0026)."""
    if config.commands.approval == "auto":
        warn_auto_approval()


def warn_auto_approval() -> None:
    """Print `AUTO_APPROVAL_WARNING`, once per invocation of `ulak.cli.main`."""
    state = _invocation
    if state is not None:
        if state["warned"]:
            return
        state["warned"] = True
    output.warn(AUTO_APPROVAL_WARNING)


@contextlib.contextmanager
def invocation() -> Iterator[None]:
    """One run of `ulak.cli.main`: the auto approval warning is printed at most once."""
    global _invocation
    previous = _invocation
    _invocation = {"warned": False}
    try:
        yield
    finally:
        _invocation = previous


def approval_line(config: Config) -> str:
    """`approval: ask`, or the mode with its origin when it is not the default."""
    origin = config.origins.get("commands.approval", "default")
    line = f"approval: {config.commands.approval}"
    return line if origin == "default" else terminal_line(f"{line} ({origin})")


def _session(ctx: _Context) -> Session | None:
    return Session.latest_unfinished(ctx.root, action_types=action_types(ctx.registry))


def _require_session(ctx: _Context, args: argparse.Namespace) -> Session | None:
    session = _session(ctx)
    if session is None:
        ctx.say(
            f"no unfinished session in {ctx.root}; start one with `ulak edit TASK` "
            "(or ask, plan, auto)"
        )
        return None
    if args.backend and args.backend != session.state.backend:
        raise UsageError(
            f"session {session.id} uses backend {session.state.backend}; --backend applies "
            "only when a session starts"
        )
    _name_if_older(ctx, session)
    return session


def _task_excerpt(task: str, limit: int = 60) -> str:
    first = task.strip().split("\n", 1)[0]
    return first if len(first) <= limit else first[: limit - 3] + "..."


def _name_if_older(ctx: _Context, session: Session) -> None:
    """Say which session a command continues when a newer session exists (DESIGN.md 8.6).

    `go`, `next` and the other commands continue the latest unfinished
    session; when a newer one finished or stopped, the user would otherwise
    not know that the command switched to an older session.
    """
    summaries = Session.list_sessions(ctx.root, action_types=action_types(ctx.registry))
    if not summaries or summaries[0].id == session.id:
        return
    newest = summaries[0]
    state = session.state
    ctx.say(
        terminal_line(
            f"continuing session {session.id} ({state.mode}, turn t{state.turn}: "
            f"{_task_excerpt(state.task)}); the newer session {newest.id} is "
            f"{newest.state.lower()}"
        )
    )


def _git(root: Path, config: Config) -> GitInfo:
    """GitInfo of the root with the never-send list plus `[redact] extra_secret_files`."""
    return GitInfo(root, secret_patterns=(*SECRET_FILE_PATTERNS, *config.redact.extra_secret_files))


def start_baseline(
    root: Path, config: Config, session: Session, say: Callable[[str], None]
) -> None:
    """Record the session baseline right after `Session.create` (decision 0028).

    One line tells the user what was recorded, or why nothing was (no git,
    not a repository); a clean tree says nothing.
    """
    line = baseline_line(record_baseline(session, _git(root, config)))
    if line is not None:
        say(terminal_line(line))


def net_change_report(root: Path, config: Config, session: Session) -> list[str]:
    """The session's net diff against its start, for DONE and `ulak status` (decision 0028)."""
    git = _git(root, config) if session.state.baseline is not None else None
    return [terminal_line(line) for line in net_change_lines(net_changes(session, root, git))]


# At most this many commands and checks are named in one line.
MAX_COMMANDS_NAMED = 8


def commands_ran(
    session: Session, turns: Collection[str] | None = None, *, after: int = 0
) -> list[tuple[str, list[str]]]:
    """`RUN <command>` and `check <name>` that ran, each with its turns, in log order.

    Read from the `command_run` and `check_run` events (D 12.2); `turns`
    limits them to those steps and `after` to events with a higher
    sequence number. A check logged with `started` false could not start
    and is left out. The command text is the logged one, which is
    redacted.
    """
    found: dict[str, list[str]] = {}
    for event in session.events():
        kind = event.get("type")
        turn = event.get("turn")
        if not isinstance(turn, str) or (turns is not None and turn not in turns):
            continue
        if after and not (isinstance(event.get("seq"), int) and event["seq"] > after):
            continue
        if kind == "command_run" and isinstance(event.get("command"), str):
            label = f"RUN {event['command']}"
        elif (
            kind == "check_run"
            and isinstance(event.get("name"), str)
            and event.get("started") is not False
        ):
            label = f"check {event['name']}"
        else:
            continue
        seen = found.setdefault(label, [])
        if turn not in seen:
            seen.append(turn)
    return list(found.items())


def commands_named(ran: Sequence[tuple[str, list[str]]], *, with_turns: bool) -> str:
    """The commands of `commands_ran` joined by "; ", at most `MAX_COMMANDS_NAMED`."""
    if with_turns:
        items = [f"{label} ({', '.join(steps)})" for label, steps in ran]
    else:
        items = [label for label, _steps in ran]
    named = items[:MAX_COMMANDS_NAMED]
    if len(items) > len(named):
        named.append(f"{len(items) - len(named)} more")
    return "; ".join(named)


def session_steps(session: Session) -> set[str]:
    """Every `t<N>` turn the session logged an event for, for `ulak undo --session`."""
    return {
        turn
        for event in session.events()
        if isinstance(turn := event.get("turn"), str) and turn.startswith("t")
    }


def commands_line(session: Session, turns: Collection[str] | None = None) -> str | None:
    """What ran besides ulak's own writes, and that undo leaves its files (M1.T16).

    For the finish line (`turns` None: the whole session) and for `ulak
    undo` (`turns`: the steps it reverses, every step of the session for
    `--session`). None when nothing ran.
    """
    ran = commands_ran(session, turns)
    if not ran:
        return None
    named = commands_named(ran, with_turns=turns is None)
    if turns is None:
        text = f"commands that ran: {named}; `ulak undo` does not restore files they changed"
    else:
        steps = ", ".join(dict.fromkeys(step for _label, ran_in in ran for step in ran_in))
        text = f"commands that ran in {steps}: {named}; undo does not restore files they changed"
    return terminal_line(text)


def _backend(ctx: _Context, name: str) -> Backend:
    backend = load(name, ctx.config)
    spec = backend.spec
    if spec.experimental and spec.banner:
        output.warn(terminal_text(spec.banner))
    return backend

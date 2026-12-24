from __future__ import annotations

import argparse
import contextlib
import os
import sys
from collections.abc import Sequence
from typing import Any, NoReturn, TextIO, cast

from ulak import __version__
from ulak.backends import available
from ulak.backends.base import BackendSpec
from ulak.cli import output
from ulak.core.types import ConfigError


class _Parser(argparse.ArgumentParser):
    """An ArgumentParser that takes long options only as written.

    argparse accepts any unique prefix of a long option by default, so
    `--auto` (also the name of a mode) or `--a` would turn on
    `--auto-approve` (decision 0026). Subparsers use this class too:
    `add_subparsers` creates them with the class of the parser it is
    called on.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("allow_abbrev", False)
        super().__init__(*args, **kwargs)


def _global_options(*, suppress_defaults: bool) -> argparse.ArgumentParser:
    """Build a parent parser holding the global options.

    The top-level parser gets the real defaults. Every subparser gets a copy
    with argparse.SUPPRESS defaults: argparse copies the subparser namespace
    over the parent one, so a real default there would overwrite a value given
    before the subcommand (`ulak --verbose doctor`).
    """

    def default(value: object) -> object:
        return argparse.SUPPRESS if suppress_defaults else value

    parent = _Parser(add_help=False)
    group = parent.add_argument_group("global options")
    group.add_argument(
        "--root", metavar="DIR", default=default(None), help="repository root (default: detect)"
    )
    group.add_argument(
        "--backend", metavar="NAME", default=default(None), help="backend to use for this run"
    )
    group.add_argument(
        "--clipboard-file",
        metavar="PATH",
        default=default(None),
        help="use this file instead of the system clipboard",
    )
    group.add_argument(
        "--no-input",
        action="store_true",
        default=default(False),
        help="never prompt; take the non-interactive path",
    )
    group.add_argument(
        "--auto-approve",
        action="store_true",
        default=default(False),
        help=(
            "for this run, answer yes to the confirmations of commands, deletes and large "
            "rewrites ([commands] approval = auto); denied commands stay denied; the path "
            "rules govern actions, not commands, so commands run unconfined"
        ),
    )
    group.add_argument(
        "--verbose", action="store_true", default=default(False), help="print more detail"
    )
    return parent


def _colour_options() -> dict[str, Any]:
    """Keyword arguments that keep argparse output free of ANSI colour.

    Python 3.14 added ArgumentParser(color=True), which colours help and usage
    errors on a terminal. ulak prints no colour unless ULAK_COLOR=1. Subparsers
    inherit the setting from the top-level parser.
    """
    if sys.version_info >= (3, 14):
        return {"color": output.color_enabled()}
    return {}


def _backend_specs(plugins: Sequence[str]) -> list[BackendSpec]:
    """Every discoverable backend; the built-in ones when a plugin cannot be loaded."""
    try:
        return available(plugins)
    except ConfigError as error:
        # The message can quote an exception raised while a plugin module
        # was imported: redacted and escaped like every printed error.
        from ulak.cli.commands_session import printable_error

        output.warn(f"warning: {printable_error(str(error))}")
        return available(())


def _global_settings() -> tuple[tuple[str, ...], str]:
    """`[core] plugins` and `[commands] approval` from the global file and the environment.

    Read before the command line is parsed, so that plugin backends can add
    subcommands, and so that every invocation in auto mode prints its
    warning, also one whose command loads no configuration (`ulak init`).
    Both keys are global only (D 14.1), so the project file cannot change
    them. A configuration error is left for the command to report.
    """
    from ulak.core import config

    try:
        loaded = config.load_config(
            None,
            global_dir=config.global_config_dir(os.environ, sys.platform),
            env=os.environ,
            cli={},
            confirm=None,
        )
    except ConfigError:
        return (), "ask"
    return loaded.core.plugins, loaded.commands.approval


def build_parser(plugins: Sequence[str] = ()) -> argparse.ArgumentParser:
    """The `ulak` parser with every command, including those of the backends.

    `spec.register_cli(subparsers)` is called for every backend that
    `ulak.backends.available(plugins)` finds (DESIGN.md 5.5).
    """
    from ulak.cli import commands_session, commands_setup

    parser: argparse.ArgumentParser = _Parser(
        prog="ulak",
        parents=[_global_options(suppress_defaults=False)],
        description="A coding agent harness that works with any model.",
        **_colour_options(),
    )
    parser.add_argument("--version", action="version", version=f"ulak {__version__}")
    parser.add_argument(
        "--screen",
        choices=("normal", "alternate"),
        default="normal",
        help="interactive shell screen ownership (default: normal)",
    )
    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND")
    sub_parents = [_global_options(suppress_defaults=True)]
    commands_session.add_session_parsers(subparsers, sub_parents)
    commands_setup.add_setup_parsers(subparsers, sub_parents)
    from ulak.web import server as web_server

    web_server.add_gui_parser(subparsers, sub_parents)
    from ulak import brand

    # An edition without an update channel has no `ulak update` (ADR 0047).
    if brand.current().updates:
        from ulak.cli import commands_update

        commands_update.add_update_parser(subparsers, sub_parents)
    for spec in _backend_specs(plugins):
        if spec.register_cli is not None:
            spec.register_cli(subparsers)
    return parser


def _exit_code(error: SystemExit) -> int:
    code = error.code
    if code is None:
        return 0
    if isinstance(code, int):
        return code
    return 1


def _configure_streams() -> None:
    """Windows pipes default to the ANSI code page; force UTF-8 where possible."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def _missing_command(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """No command (or no subcommand of `config`, `prompts`): the choices and where help is."""
    command = getattr(args, "command", None)
    target = parser
    if command:
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction) and command in action.choices:
                target = action.choices[command]
    target.print_usage(sys.stderr)
    choices: list[str] = []
    for action in target._actions:
        if isinstance(action, argparse._SubParsersAction):
            choices = list(action.choices)
    prog = target.prog
    listed = f" (one of: {', '.join(choices)})" if choices else ""
    output.warn(f"{prog}: error: a command is required{listed}; run `{prog} --help` for help")


def _interactive_streams() -> bool:
    """True when both stdin and stdout are terminals (the condition for the shell)."""
    for stream in (sys.stdin, sys.stdout):
        isatty = getattr(stream, "isatty", None)
        if not callable(isatty):
            return False
        try:
            if not isatty():
                return False
        except (OSError, ValueError):
            return False
    return True


def _opens_shell(args: argparse.Namespace) -> bool:
    """`ulak` with no subcommand on a terminal, without --no-input (task U1)."""
    if getattr(args, "command", None) is not None:
        return False
    if getattr(args, "no_input", False):
        return False
    return _interactive_streams()


def _run_shell(args: argparse.Namespace) -> int:
    """Find the repository root as every session command does, then open the shell."""
    from pathlib import Path

    from ulak.cli import shell
    from ulak.core import config as config_module

    override = Path(args.root) if args.root else None
    cwd = Path.cwd()
    root = config_module.find_root(cwd, override)
    if root is None:
        if override is not None:
            raise ConfigError(f"--root {args.root} is not a directory")
        import os
        import sys

        from ulak.cli.commands_setup import NO_ROOT_HINT, auto_init_root

        root = auto_init_root(cwd, config_module.global_config_dir(os.environ, sys.platform))
        if root is None:
            raise ConfigError(
                f"no repository root found: no ulak.toml or .git in {cwd} or above; " + NO_ROOT_HINT
            )
    code: int = shell.run_shell(root, args)
    return code


class _Stdout(output.PipeStdout):
    """Let closed stdout bypass command and argparse OSError handlers on every OS."""

    def _raise_output_error(self, error: OSError) -> NoReturn:
        if isinstance(error, BrokenPipeError):
            raise output.ClosedStdoutPipe from error
        # Only the inner Windows pipe wrapper may interpret EINVAL as a
        # broken pipe. File errors and other stdout errors stay unchanged.
        raise error


def main(argv: list[str] | None = None) -> int:
    _configure_streams()
    with (
        output.windows_pipe_stdout(abort_on_broken_pipe=True),
        contextlib.redirect_stdout(cast(TextIO, _Stdout(sys.stdout))),
    ):
        try:
            code = _main(argv)
            output.flush_stdout()
        except (BrokenPipeError, output.ClosedStdoutPipe):
            # The reader of a pipe went away (`ulak doctor | head`). Both
            # POSIX EPIPE and Windows pipe EINVAL bypass command OSError
            # handlers and argparse as ClosedStdoutPipe. What is still
            # buffered goes to the null device, so the flush at exit
            # cannot fail.
            output.discard_output()
            return 1
    return code


def _main(argv: list[str] | None) -> int:
    from ulak.cli import commands_session

    plugins, approval = _global_settings()
    parser = build_parser(plugins)
    try:
        args = parser.parse_args(argv)
    except SystemExit as error:
        return _exit_code(error)
    handler = getattr(args, "handler", None)
    if handler is None and _opens_shell(args):
        # The shell reports errors like the session commands do
        # (UsageError, UlakError, OSError, Ctrl+C as 130).
        handler = commands_session._guarded(_run_shell)
    if handler is None:
        _missing_command(parser, args)
        return 2
    with commands_session.invocation():
        if approval == "auto" or getattr(args, "auto_approve", False):
            commands_session.warn_auto_approval()
        code: int = handler(args)
    return code

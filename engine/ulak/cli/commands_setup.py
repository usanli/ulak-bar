"""Setup commands: init, agents-prompt, doctor, config, prompts and probe.

PLAN.md tasks M0.3, M1.12, M1.15; A3 (owner request of 2026-10-18).

- `ulak init [--force] [--agents-template]` writes `ulak.toml` (the D 14
  listing with every key a project file may set as an active line at its
  default; global-only keys, `[commands] allow`, `[[checks]]` and the keys
  the global file sets stay commented out, so the file asks for no
  approval) and `.ulakignore` (a comment header) unless they exist, then
  prints the privacy notes (the clipboard history one on Windows only),
  a OneDrive warning when the
  repository lies in a synced folder, and test commands it suggests as
  commented `[[checks]]` lines (ADR 0012). `npm test` is suggested only
  when package.json has a test script other than the one `npm init`
  writes (otherwise init says so and lists the scripts the file has),
  `make test` only when the Makefile has a `test` target. AGENTS.md (the
  four sections of DESIGN.md 9.7) only with `--agents-template`; the
  closing line otherwise names `ulak agents-prompt`.
- `ulak agents-prompt [--print | --to-file PATH]` places a prompt that has
  the user's own agent write AGENTS.md; `ulak agents-prompt --save
  [--from-file PATH | --stdin] [--force]` writes the answer (DESIGN.md 9.7).
- `ulak doctor [--offline | --probe] [--no-clipboard]` prints the sections
  of DESIGN.md 3.4. Without `--probe` it never opens a socket: the only
  programs it starts are `git --version` and the clipboard tools. When
  Windows refuses to start git because application control blocks it
  (DESIGN.md 3.2), doctor says so and prints a request text for IT
  (`APP_CONTROL_REQUEST`, also in docs/install-windows.md); so does every
  setup command whose OSError or ulak error carries that Windows error
  code. The clipboard module keeps the code on its ClipboardError, so a
  blocked clipboard tool gets the same lines after the clipboard line
  (docs/plan-deviations.md, D1). With
  `--probe` it builds the configured backend and, when the backend has a
  `probe` method (the openai backend), says what it sends, sends one
  minimal request, reports the HTTP status or the failure with the
  guidance of DESIGN.md 3.4 (a 407 proxy challenge, a certificate failure,
  an authentication failure), then reads the model list and prints the
  configured model's entry. The error classes are matched here; the
  network code stays in the backend.
- `ulak config show | check | trust [--clear]` (ADR 0009, DESIGN.md 14.1).
  `show` merges the `DEFAULTS` of every discoverable backend (DESIGN.md 5.5).
- `ulak prompts export [--global] [--backend NAME] [--force] | show NAME`
  (DESIGN.md 13).
- `ulak probe [--size N]` places the channel probe on the clipboard;
  `ulak probe --check [--size N]` compares the copied reply with it and
  prints the table and the recommended settings (DESIGN.md 8.9,
  ulak/cli/probe.py).

Every error message passes the redactor before it is printed (DESIGN.md
11.5).
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import ntpath
import os
import platform
import posixpath
import re
import subprocess
import sys
import tomllib
from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path, PureWindowsPath
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, TypeAlias

from ulak import brand
from ulak.backends import available
from ulak.backends import defaults as backend_defaults
from ulak.backends import load as load_backend
from ulak.cli import output
from ulak.cli import probe as probe_module
from ulak.cli.commands_session import (
    approval_line,
    approval_values,
    printable_error,
    terminal_line,
    terminal_text,
    warn_approval,
)
from ulak.codecs.text_protocol import SENTINEL
from ulak.core import config
from ulak.core.context.builder import INSTRUCTIONS_CAP_BYTES, fence_for
from ulak.core.context.ignore import IgnoreRules
from ulak.core.context.repo_map import STAGE_FULL, STAGE_TOP_LEVEL, MapEntry, RepoMap
from ulak.core.gitinfo import find_git
from ulak.core.licensing import get_license_gate
from ulak.core.loop import request_copy
from ulak.core.policy import CommandPolicy, PathPolicy
from ulak.core.prompts import Templates
from ulak.core.redact.redactor import PLACEHOLDER_RE, Redactor
from ulak.core.redact.rules import RULES_VERSION, SECRET_FILE_PATTERNS
from ulak.core.session import ensure_ulak_dir, ulak_dir
from ulak.core.textfile import Eol, TextFileStore, split_lines
from ulak.core.types import (
    AuthError,
    BackendError,
    ConfigError,
    ProxyAuthRequired,
    TlsVerificationFailed,
    UlakError,
)
from ulak.platform import clipboard as clipboard_module
from ulak.platform import fileops
from ulak.platform.procs import app_control_code
from ulak.tools.edit import repository_newline

__all__ = [
    "AGENTS_PROMPT_NOTE",
    "APP_CONTROL_REQUEST",
    "EXAMPLE_BODY",
    "SUGGESTED_HEADER",
    "AgentsPrompt",
    "add_agents_prompt_parser",
    "add_config_parser",
    "add_doctor_parser",
    "add_init_parser",
    "add_probe_parser",
    "add_prompts_parser",
    "add_setup_parsers",
    "app_control_code",
    "app_control_error_lines",
    "app_control_lines",
    "app_control_request",
    "build_agents_prompt",
    "global_file_keys",
    "make_targets",
    "onedrive_folder",
    "store_package",
    "store_redirect",
    "strip_outer_fence",
]

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_WAITING = 3

Handler = Callable[[argparse.Namespace], int]

if TYPE_CHECKING:
    # argparse._SubParsersAction is generic only for type checkers.
    SubParsers: TypeAlias = argparse._SubParsersAction[argparse.ArgumentParser]


# Registration


def add_setup_parsers(subparsers: SubParsers, parents: list[argparse.ArgumentParser]) -> None:
    """Register init, doctor, config, prompts and probe."""
    add_init_parser(subparsers, parents)
    add_agents_prompt_parser(subparsers, parents)
    add_doctor_parser(subparsers, parents)
    add_config_parser(subparsers, parents)
    add_prompts_parser(subparsers, parents)
    add_probe_parser(subparsers, parents)


def _handled(run: Handler) -> Handler:
    """Print errors redacted and on one line, and turn them into exit code 1."""

    def handler(args: argparse.Namespace) -> int:
        try:
            return run(args)
        except UlakError as error:
            output.warn(f"error: {printable_error(str(error))}")
            # A ClipboardError or CommandStartError for a program that
            # application control refused carries the code and the program.
            for line in app_control_error_lines(error):
                output.warn(line)
            return EXIT_ERROR
        except OSError as error:
            where = f" ({error.filename})" if error.filename else ""
            output.warn("error: " + printable_error(f"{error.strerror or error}{where}"))
            # A CreateProcess failure on Windows carries no file name
            # (_winapi raises it without one); the request then keeps its
            # placeholders.
            for line in app_control_error_lines(error):
                output.warn(line)
            return EXIT_ERROR

    return handler


def _root_override(args: argparse.Namespace) -> Path | None:
    return Path(args.root) if args.root else None


def _context(args: argparse.Namespace) -> tuple[Path | None, Path, dict[str, Any]]:
    override = _root_override(args)
    root = config.find_root(Path.cwd(), override)
    if override is not None and root is None:
        raise ConfigError(f"--root {args.root} is not a directory")
    global_dir = config.global_config_dir(os.environ, sys.platform)
    cli: dict[str, Any] = {}
    if args.backend:
        cli["core.backend"] = args.backend
    if args.clipboard_file:
        cli["backends.clipboard.file"] = args.clipboard_file
    cli.update(approval_values(args))
    return root, global_dir, cli


def backend_problem(name: str, loaded: config.Config) -> str | None:
    """Why `name` is no backend of this installation, or None when it is one.

    The message is the one starting a session would give (`load`), without
    building a backend.
    """
    try:
        specs = available(loaded.core.plugins)
    except ConfigError as error:
        return str(error)
    if any(spec.name == name for spec in specs):
        return None
    try:
        load_backend(name, loaded)
    except ConfigError as error:
        return str(error)
    return None


def _load(args: argparse.Namespace) -> config.Config:
    root, global_dir, cli = _context(args)
    # No prompt here: approving a project file happens in the commands that
    # use its checks and allow entries.
    loaded = config.load_config(root, global_dir=global_dir, env=os.environ, cli=cli, confirm=None)
    for warning in loaded.warnings:
        output.warn(f"warning: {terminal_line(warning)}")
    warn_approval(loaded)
    return loaded


# init

# The DESIGN.md 14 listing from `[core]` on, as in ulak.toml.example at the
# repository root. That file is not part of the package (nor of the zipapp,
# which holds `ulak/` only), so the package carries the same text;
# tests/test_cli.py checks that the two stay identical.
EXAMPLE_BODY = r"""[core]
backend = "clipboard"              # clipboard | openai | m365copilot | fake
default_mode = "edit"              # ask | plan | edit | auto; the ulak shell starts in this mode
instructions_file = "AGENTS.md"    # relative to the repository root; fallback: .github/copilot-instructions.md
ignore_file = ".ulakignore"        # gitignore syntax, read after .gitignore
protected_paths = [".git", ".ulak", "ulak.toml", ".ulakignore"]  # ulak's own actions never write or delete these
# plugins = []                       # global only; importable module names providing SPEC and/or TOOLS

[context]
max_file_chars = 60000             # larger files are sent as outline only
max_files = 20000                  # repository scan cap
map_depth = 4                      # tree depth in bootstrap requests
map_entries_per_dir = 40           # entries listed per directory in the map
find_max_results = 200             # FIND lists at most this many matches
rewrite_hint_lines = 80            # files shorter than this may be REWRITTEN whole (prompt hint only)
pinned = []                        # always included (priority 0), in this order
exclude = []                       # globs, in addition to ignore files
include_git_status = true          # a git status summary in bootstrap requests

[files]
fallback_encoding = ""             # e.g. "cp1254"; empty = non-UTF-8 files are unsupported
newline = "auto"                   # auto | lf | crlf (for new files)

[apply]
strict = false                     # all-or-nothing across a reply
preview = "never"                  # never | always | ask; --preview sets ask for one command
                                   # never: write without showing the diff (ulak show --diff shows it later)
                                   # always: print each diff, then write without asking
                                   # ask: print each diff and ask y/n/a/q per file before writing
confirm_delete = true              # ask before a DELETE block removes a file
confirm_rewrite_over = 500         # lines

[commands]
allow = ["git status", "git status --short", "git diff --stat", "git log --oneline -n *"]
                                   # project-file entries need one-time approval (14.1)
always_confirm = []                # added to the built-in list
                                   # the built-in list (DESIGN.md 10.2) wins over allow: npm run, npx, git diff
                                   # without a summary option and the rest always ask; [[checks]] do not
# approval = "ask"                   # global only; ask | auto (also ULAK_COMMANDS_APPROVAL and --auto-approve)
# shell = "auto"                     # global only; auto | a prefix such as "pwsh -NoProfile -Command"
timeout = 300                      # seconds before a command is stopped
output_max_chars = 12000           # command output sent to the model: first lines plus the tail
output_filter = ""                 # regex; keep matching lines plus two lines of context
# env = {}                           # global only
env_passthrough = []               # names of KEY/SECRET/TOKEN-like variables that child processes may still see

[check_options]
run_all = false                    # false: stop at the first failing check
show_passing_output = false        # true: send the output of passing checks too
# [[checks]] entries: name, cmd, timeout, filter; project-file entries need one-time approval (14.1)
#
# [[checks]]
# name = "tests"
# cmd = "python -m pytest -q"
# timeout = 300
#
# [[checks]]
# name = "lint"
# cmd = "ruff check ."

[auto]
max_iterations = 20                # ask whether to go on after this many replies with write actions (no answer: stop)
max_turns = 40                     # the same for consumed replies of any kind; when --max-iterations N is given and this key is not set explicitly: 3 * N
stop_when_checks_pass = false      # true: auto mode finishes when the checks pass, without DONE

[redact]
enabled = true                     # redact secrets in everything ulak sends
mode = "placeholder"               # placeholder | block
disable = []                       # rule names
allow_paths = []                   # globs exempt from content redaction (never from file exclusion)
entropy = false                    # true: also redact long random-looking strings
extra_secret_files = []            # globs added to the never-send list

[session]
stale_after_hours = 12             # idle hours after which resume starts a new chat
keep = 0                           # unused: ulak never deletes sessions on its own; run ulak sessions prune --keep N

[update]
url = "@UPDATE_URL@"  # signed release manifest: https, a path or a UNC share

[backends.clipboard]
# Presets: minimum 8000, recommended 57600 (90 percent of the 64000 a Microsoft 365 web chat
# took whole in the owner's measurement), maximum 64000. `/limits measure request` and
# `/limits measure reply` in the shell, or Settings, Message size in `ulak gui`, measure your chat.
max_message_chars = 57600          # longest request part placed on the clipboard
max_reply_chars = 57600            # reply length the model is asked to stay under
turns_per_chat = 20                # Assumption
require_reply_id = false           # true: a reply without its @@ REPLY line is not applied
poll_ms = 700                      # ulak watch
protocol_reminder = "short"        # short | full | none
plain_replies = false              # true: the model answers in ordinary text; only commands have tags
escape_angle_brackets = false      # true when `ulak probe` shows that <...> is dropped
clear_after_consume = false        # true: clear the clipboard after ulak took a reply from it
powershell_fallback = true         # Windows only
file = ""                          # path of a file used instead of the system clipboard; --clipboard-file overrides

[backends.openai]
# base_url = ""                      # global only; e.g. "https://gateway.example.invalid/v1"; for azure the resource URL
flavor = "openai"                  # openai | azure
# api_key_env = "ULAK_OPENAI_API_KEY"   # global only
# api_key_header = ""                # global only; "" = flavour default (Authorization: Bearer, or api-key for azure); e.g. "Ocp-Apim-Subscription-Key"
model = ""                         # omitted from the body when empty; azure v1 sends model = deployment
deployment = ""                    # azure
api_version = ""                   # azure: "" = v1 API; a date such as "2024-10-21" = classic API
max_context_tokens = 100000        # the model's window; codec = tools subtracts the tool definitions; the builder subtracts the reserve and keeps a 10 percent margin
reserve_for_reply = 8000           # tokens kept free for the model's answer
max_tokens_param = "max_completion_tokens"   # max_completion_tokens | max_tokens | none
chars_per_token = 3.5              # initial estimate; calibrated from usage
codec = "text"                     # text | tools
temperature = 0.0                  # sent unless omit_params lists it
omit_params = []                   # e.g. ["temperature"] for reasoning models
# extra_body = {}                    # global only
# extra_headers = {}                 # global only
# proxy = ""                         # global only; "" = autodetect; "none" = disable; or a URL
# ca_bundle = ""                     # global only; path; empty = system store
# verify_tls = true                  # global only; false accepted only for localhost
timeout = 120                      # per socket operation; overall deadline is 3x
max_retries = 3                    # retries after a timeout, HTTP 429 or 5xx
price_input_per_million = 0.0      # price per million input tokens, for ulak cost
price_output_per_million = 0.0     # price per million output tokens, for ulak cost
currency = "USD"                   # shown with the prices

[backends.m365copilot]
flavor = "graph-beta"              # graph-beta | workiq
# tenant_id = ""                     # global only
# client_id = ""                     # global only
# login_host = "login.microsoftonline.com"   # global only
# graph_host = "graph.microsoft.com"         # global only; ignored for workiq
auth_flow = "device_code"          # device_code | auth_code
auth_code_port = 0                 # 0 = random free port on 127.0.0.1 (auth_code only)
scopes = []                        # [] = flavour default: graph-beta -> the seven documented scopes + offline_access; workiq -> api://workiq.svc.cloud.microsoft/WorkIQAgent.Ask + offline_access
time_zone = "UTC"                  # IANA name for locationHint
web_grounding = false              # true: Copilot may search the web for an answer
allow_auto_mode = false            # terms of use: keep the loop human directed; also sets turns_per_invocation = 1
entity_tags = []                   # extra tag names to strip from answers, beyond Person, Event, File
max_message_chars = 8000           # Assumption; the API documents no limit
timeout = 180                      # seconds per request; a Retry-After wait past 3 x timeout ends the call
max_retries = 3                    # retries after a timeout, HTTP 429 or 5xx

[backends.fake]
script = ""                        # directory with t1.txt, t2.txt, ...
record = ""                        # directory to write rendered requests to
""".replace("@UPDATE_URL@", brand.current().update_url)

_INIT_HEADER = """\
# ulak project configuration, written by `ulak init`.
#
# Every key is listed commented out with its built-in default, so this
# file behaves like no file and the defaults of a later version reach
# this project. Remove the "# " in front of a key to set it here.
# `ulak config show` prints the merged values with their origins and
# `ulak config check` validates this file.
#
# Keep in mind:
# - keys marked "global only" are rejected in this file; set them in the
#   global file (%APPDATA%\\ulak\\config.toml on Windows,
#   ~/.config/ulak/config.toml elsewhere; ULAK_CONFIG_DIR overrides the
#   directory);
# - [commands] allow and [[checks]] entries from this file are used only
#   after you approve them once, and so are values less safe than the ones
#   they replace (redaction off, confirm_delete = false and the rest of the
#   list in DESIGN.md 14.1);
# - [auto] max_turns and [backends.clipboard] poll_ms change what ulak does
#   once set, even to the value shown: max_turns keeps `--max-iterations N`
#   from raising the turn limit to 3 * N, and poll_ms keeps `ulak watch` at
#   that interval with the PowerShell clipboard fallback on Windows, which
#   otherwise polls every 2000 ms;
# - a key set here wins over your global file.

"""

SUGGESTED_HEADER = (
    '# Checks suggested by `ulak init` for this repository; remove the "# " to use them:'
)

_ULAKIGNORE = """\
# .ulakignore: files that ulak leaves out of the repository map, out of the
# files it adds to requests by itself, and out of FIND results.
#
# Same syntax as .gitignore, read after it, so a "!" line can include a
# path again. The model can still ask to READ an ignored file. Secret files
# (.env, *.pem, id_rsa and the rest of the built-in list) are always left
# out and cannot be included again.
#
# Examples:
# docs/generated/
# *.snap
"""

_AGENTS = """\
# Instructions for coding agents

ulak sends this file with the first request of every chat. Keep it short
and specific: what a new colleague needs to know before changing code
here. Replace the text under each heading.

## What this project is

What the code does, who uses it, and where its main parts live.

## How to run the tests

{tests}

## Conventions

Code style, naming, error handling, and how changes are committed.

## Constraints

What must not change: public interfaces, generated or vendored files,
dependencies that must not be added.
"""

_TESTS_PLACEHOLDER = "The command that runs the test suite, and how to run one test."

# ADR 0008, DESIGN.md 8.8. The acceptance text of PLAN.md M1.12.
CLIPBOARD_NOTE = "note: the Windows clipboard history (Win+V) and cloud clipboard keep copied text"
REQUEST_NOTE = (
    "note: every request contains excerpts of this repository; "
    "redaction hides the secrets its rules recognise"
)


def privacy_notes(platform_name: str) -> tuple[str, ...]:
    """The privacy notes of `ulak init` and `ulak doctor` (DESIGN.md 8.8).

    The clipboard history note only on Windows: Win+V and the cloud
    clipboard do not exist on macOS or Linux.
    """
    if platform_name == "win32":
        return (CLIPBOARD_NOTE, REQUEST_NOTE)
    return (REQUEST_NOTE,)


# After `ulak init --agents-template` created AGENTS.md: the template is
# sent as it is until the user fills it in (DESIGN.md 9.7).
AGENTS_NOTE = (
    "next: fill in AGENTS.md (replace the text under each heading); it is sent with the "
    "first request of every chat"
)
# The closing line of `ulak init` when the repository has no instructions
# file (A3, owner request of 2026-10-18).
AGENTS_PROMPT_NOTE = (
    "AGENTS.md (optional; ulak works without AGENTS.md): run `ulak agents-prompt`, paste "
    "the prompt into your coding agent or chat, copy the answer, then run "
    "`ulak agents-prompt --save`"
)

# Instruction files in the order of ADR 0017, after `[core] instructions_file`.
_INSTRUCTION_FILES = ("AGENTS.md", ".github/copilot-instructions.md")

# Marker files at the repository root and the check they suggest (ADR 0012).
_SUGGESTIONS: tuple[tuple[tuple[str, ...], str, str], ...] = (
    (
        ("pyproject.toml", "setup.py", "setup.cfg", "tox.ini", "pytest.ini"),
        "pytest",
        "python -m pytest -q",
    ),
    (("package.json",), "npm-test", "npm test"),
    (("Cargo.toml",), "cargo-test", "cargo test"),
    (("go.mod",), "go-test", "go test ./..."),
    (("pom.xml",), "maven-test", "mvn -q test"),
    (("build.gradle", "build.gradle.kts"), "gradle-test", "gradle test"),
    (("*.sln", "*.csproj", "*.fsproj"), "dotnet-test", "dotnet test"),
    (("Makefile", "makefile", "GNUmakefile"), "make-test", "make test"),
)


def add_init_parser(subparsers: SubParsers, parents: list[argparse.ArgumentParser]) -> None:
    parser = subparsers.add_parser(
        "init",
        parents=parents,
        help="create ulak.toml and .ulakignore",
        description=(
            "Create ulak.toml (every key with its default value) and .ulakignore in the "
            "repository root unless they exist. The root is the nearest directory with "
            "ulak.toml or .git, else the current directory. AGENTS.md is not created: "
            "`ulak agents-prompt` asks your own agent to write it."
        ),
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="rewrite ulak.toml and .ulakignore when they exist (AGENTS.md is never rewritten)",
    )
    parser.add_argument(
        "--agents-template",
        action="store_true",
        help="also create AGENTS.md with empty sections to fill in, unless an instructions "
        "file exists",
    )
    parser.set_defaults(handler=_handled(run_init))


def suggested_checks(root: Path) -> list[tuple[str, str]]:
    """(name, command) for the test runners whose marker files are in `root`.

    `npm test` only when package.json has a test script (`_has_test_script`).
    """
    found: list[tuple[str, str]] = []
    for markers, name, command in _SUGGESTIONS:
        for marker in markers:
            try:
                if "*" in marker:
                    present = any(path.is_file() for path in root.glob(marker))
                else:
                    present = (root / marker).is_file()
            except OSError:
                present = False
            if present:
                if name == "npm-test":
                    present = _has_test_script(_package_scripts(root) or {})
                elif name == "make-test":
                    present = "test" in make_targets(root / marker)
                if present:
                    found.append((name, command))
                break
    return found


# A Makefile rule line: target names, then one colon (not `:=` or `::=`).
_MAKE_RULE = re.compile(
    r"^([A-Za-z0-9_][A-Za-z0-9_.+/-]*(?:[ \t]+[A-Za-z0-9_][A-Za-z0-9_.+/-]*)*)[ \t]*:(?![:=])"
)
# Makefiles larger than this are not read for their targets.
_MAX_MAKEFILE_BYTES = 256 * 1024


def make_targets(path: Path) -> list[str]:
    """The explicit targets of a Makefile, in file order; [] when it cannot be read.

    Pattern rules (`%.o: %.c`), special targets (`.PHONY`), variable
    assignments and recipe lines are not targets. CRLF line ends are
    accepted.
    """
    try:
        with open(path, "rb") as handle:
            data = handle.read(_MAX_MAKEFILE_BYTES + 1)
    except OSError:
        return []
    if len(data) > _MAX_MAKEFILE_BYTES:
        data = data[:_MAX_MAKEFILE_BYTES]
    targets: dict[str, None] = {}
    for line in data.decode("utf-8", errors="replace").splitlines():
        match = _MAKE_RULE.match(line)
        if match is None:
            continue
        for name in match.group(1).split():
            targets.setdefault(name, None)
    return list(targets)


# The text of the test script `npm init` writes; that script only fails.
_NPM_PLACEHOLDER_TEST = "no test specified"
# package.json files larger than this are not read for their scripts.
_MAX_PACKAGE_JSON_BYTES = 1024 * 1024
# Script names `ulak init` lists when package.json has no test script, and
# the characters shown of each (a longer name is cut and marked "...").
_MAX_SCRIPT_NAMES = 10
_MAX_SCRIPT_NAME_CHARS = 40

NO_TEST_SCRIPT_NOTE = "package.json has no test script, so no npm check is suggested"


def _package_scripts(root: Path) -> dict[str, str] | None:
    """The `scripts` table of `root/package.json`; None when there is no such file.

    A file that cannot be read, is too large, is not JSON or has no
    `scripts` table gives an empty table. Read as UTF-8 with or without a
    byte order mark; JSON ignores CRLF line ends.
    """
    path = root / "package.json"
    try:
        if not path.is_file():
            return None
        with open(path, "rb") as handle:
            data = handle.read(_MAX_PACKAGE_JSON_BYTES + 1)
    except OSError:
        return {}
    if len(data) > _MAX_PACKAGE_JSON_BYTES:
        return {}
    try:
        value = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return {}
    scripts = value.get("scripts") if isinstance(value, dict) else None
    if not isinstance(scripts, dict):
        return {}
    return {
        name: command
        for name, command in scripts.items()
        if isinstance(name, str) and isinstance(command, str)
    }


def _has_test_script(scripts: Mapping[str, str]) -> bool:
    """`npm test` runs a script that can pass (not the one `npm init` writes)."""
    command = scripts.get("test", "")
    return bool(command.strip()) and _NPM_PLACEHOLDER_TEST not in command


def _shown_name(name: str) -> str:
    """A script name as init lists it: a longer one is cut and ends in "..."."""
    if len(name) <= _MAX_SCRIPT_NAME_CHARS:
        return name
    return name[:_MAX_SCRIPT_NAME_CHARS] + "..."


def suggestion_notes(root: Path) -> list[str]:
    """What `ulak init` says about a marker file whose check it does not suggest.

    A package.json without a test script: `NO_TEST_SCRIPT_NOTE`, then the
    names of the scripts it has, which a check can run with `npm run`.
    """
    scripts = _package_scripts(root)
    if scripts is None or _has_test_script(scripts):
        return []
    lines = [NO_TEST_SCRIPT_NOTE]
    names = [_shown_name(name) for name in scripts if name != "test"]
    if names:
        shown = ", ".join(names[:_MAX_SCRIPT_NAMES])
        if len(names) > _MAX_SCRIPT_NAMES:
            shown += ", ..."
        lines.append(
            terminal_line(
                f'  package.json scripts: {shown}; a check can run one: cmd = "npm run NAME"'
            )
        )
    return lines


# ADR 0012: the allowlist entry suggested for each suggested check, by name.
_ALLOW_FOR_CHECK = {
    "pytest": "python -m pytest*",
    "npm-test": "npm test",
    "cargo-test": "cargo test*",
    "go-test": "go test*",
    "maven-test": "mvn -q test",
    "gradle-test": "gradle test*",
    "dotnet-test": "dotnet test*",
    "make-test": "make test",
}

# The commented `allow` line of the [commands] table in the generated ulak.toml.
_ALLOW_LINE = re.compile(r"^# allow = (\[.*\])$", re.MULTILINE)

ALLOW_NOTE = "  # with the test commands ulak init found"


def suggested_allow(checks: Sequence[tuple[str, str]]) -> list[str]:
    """The `[commands] allow` entries for the suggested checks (ADR 0012)."""
    return [_ALLOW_FOR_CHECK[name] for name, _command in checks if name in _ALLOW_FOR_CHECK]


def _allow_line(entries: Sequence[str]) -> str:
    """The commented `allow = [...]`: the default entries, then `entries`.

    The defaults are those of the [commands] table of ulak.toml.example.
    """
    match = re.search(r"^allow = (\[.*\])$", EXAMPLE_BODY, re.MULTILINE)
    defaults: list[str] = []
    if match is not None:
        value = tomllib.loads(f"allow = {match.group(1)}")["allow"]
        defaults = [entry for entry in value if isinstance(entry, str)]
    merged = [*defaults, *(entry for entry in entries if entry not in defaults)]
    return f"# allow = {config.format_toml_value(merged)}"


def _checks_lines(checks: Sequence[tuple[str, str]]) -> list[str]:
    lines: list[str] = []
    for index, (name, command) in enumerate(checks):
        if index:
            lines.append("#")
        lines.append("# [[checks]]")
        lines.append(f"# name = {config.format_toml_value(name)}")
        lines.append(f"# cmd = {config.format_toml_value(command)}")
    return lines


# Keys whose effect depends on whether they are set, not only on their
# value (their origin is read): `[auto] max_turns` (loop.turn_limits,
# DESIGN.md 6.5) and the clipboard poll interval
# (commands_session.watch_poll_ms). `ulak init` writes them commented out,
# so that the file it writes behaves like no file.
PRESENCE_KEYS = frozenset({"auto.max_turns", "backends.clipboard.poll_ms"})

_TABLE_LINE = re.compile(r"\[([A-Za-z0-9_.-]+)\]")
_KEY_LINE = re.compile(r"([A-Za-z0-9_-]+) = ")


def init_toml(checks: Sequence[tuple[str, str]], global_keys: Collection[str] = frozenset()) -> str:
    """The text `ulak init` writes to ulak.toml (A3, changed by R3).

    The `EXAMPLE_BODY` listing with every key commented out (R3, owner
    decision 2026-10-20): the file behaves like no file, so defaults
    changed by a later version reach the project, and nothing in it asks
    for approval. `global_keys` (dotted names the global file sets) are
    still named in the report of `ulak init`. `[[checks]]` and the
    suggested allow entries stay comments.
    """
    lines: list[str] = []
    for line in EXAMPLE_BODY.splitlines():
        if _TABLE_LINE.fullmatch(line) is None and _KEY_LINE.match(line) is not None:
            line = "# " + line
        lines.append(line)
    text = _INIT_HEADER + "\n".join(lines) + "\n"
    allow = suggested_allow(checks)
    if allow:
        # In place of the commented default line, inside the [commands]
        # table, so that removing the "# " uses it.
        line = _allow_line(allow) + ALLOW_NOTE
        text = _ALLOW_LINE.sub(lambda _match: line, text, count=1)
    if checks:
        text += "\n" + "\n".join([SUGGESTED_HEADER, *_checks_lines(checks)]) + "\n"
    return text


def init_agents(checks: Sequence[tuple[str, str]]) -> str:
    """The text `ulak init` writes to AGENTS.md."""
    if checks:
        tests = "\n".join(f"- `{command}`" for _name, command in checks)
    else:
        tests = _TESTS_PLACEHOLDER
    return _AGENTS.format(tests=tests)


def _write_new(path: Path, data: bytes, force: bool) -> str:
    """Create `path`; "created", "rewrote" (with force) or "kept"."""
    if path.is_dir():
        raise ConfigError(f"cannot write {path}: a directory is in the way")
    exists = os.path.lexists(path)
    if exists and not force:
        return "kept"
    if exists:
        fileops.atomic_write_bytes(path, data)
        return "rewrote"
    try:
        # Exclusive creation: a file that appeared meanwhile is kept.
        with open(path, "xb") as handle:
            handle.write(data)
    except FileExistsError:
        return "kept"
    return "created"


def auto_init_root(cwd: Path, global_dir: Path | None) -> Path | None:
    """R3: the first command in a folder without `ulak.toml` or `.git` runs `ulak init` there.

    Returns the folder as the root after writing the starter files, or
    None (the caller reports "no repository root found") for the home
    folder, a drive or file system root, or a folder ulak cannot write.
    """
    try:
        here = cwd.resolve()
    except OSError:
        return None
    if home_or_drive_root(here):
        return None
    try:
        created = write_starter_files(here, global_dir)
    except (ConfigError, OSError):
        return None
    if created:
        output.warn(
            terminal_line(
                f"ulak init: created {', '.join(created)} in {here} (no ulak.toml or .git was "
                "found here or above)"
            )
        )
    return here


NO_ROOT_HINT = (
    "run ulak in a project folder (not the home folder or a drive root) or pass --root DIR"
)


def home_or_drive_root(folder: Path) -> bool:
    """R3 and G4: True for the home folder or a drive or file system root.

    ulak writes no starter files there: `auto_init_root` reports that no
    root was found, and `ulak gui` refuses such a folder in its picker
    when it holds no `ulak.toml` or `.git`. A folder that cannot be
    resolved counts as one. The home folder is compared by identity as
    well: on a file system that ignores case, and through the macOS
    `/System/Volumes/Data` firmlink, `resolve()` keeps a spelling that
    names the home folder but differs from `Path.home()`.
    """
    try:
        here = folder.resolve()
    except OSError:
        return True
    if here.parent == here:
        return True
    try:
        home = Path.home().resolve()
    except (OSError, RuntimeError):
        return False
    if here == home:
        return True
    try:
        return os.path.samefile(here, home)
    except OSError:
        return False


def write_starter_files(root: Path, global_dir: Path | None) -> list[str]:
    """What `ulak init` writes, without its report: the names created (G4).

    `ulak gui` calls this before the first message of a chat whose folder
    has no `ulak.toml`. Files that exist are kept; AGENTS.md is not
    written. A global file that cannot be read gives every key its
    default, as `ulak init` does after its warning.
    """
    if os.path.lexists(root / config.PROJECT_FILE):
        return []
    global_keys: frozenset[str] = frozenset()
    if global_dir is not None:
        global_keys, _problem = global_file_keys(global_dir)
    created: list[str] = []
    toml = init_toml(suggested_checks(root), global_keys).encode("utf-8")
    if _write_new(root / config.PROJECT_FILE, toml, False) == "created":
        created.append(config.PROJECT_FILE)
    if _write_new(root / ".ulakignore", _ULAKIGNORE.encode("utf-8"), False) == "created":
        created.append(".ulakignore")
    return created


def global_file_keys(global_dir: Path) -> tuple[frozenset[str], str | None]:
    """The dotted keys the global file sets, and a problem when it cannot be read.

    No global file gives no keys and no problem. `[[checks]]` entries are
    not keys of the listing and are left out.
    """
    path = global_dir / config.GLOBAL_FILE
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return frozenset(), None
    except OSError as error:
        return frozenset(), f"cannot read {path}: {error.strerror or error}"
    try:
        parsed = tomllib.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        return frozenset(), f"cannot read {path}: {error}"
    keys: set[str] = set()
    for section, table in parsed.items():
        if not isinstance(table, dict):
            continue
        if section == "backends":
            for name, backend_table in table.items():
                if isinstance(backend_table, dict):
                    keys.update(f"backends.{name}.{key}" for key in backend_table)
            continue
        keys.update(f"{section}.{key}" for key in table)
    return frozenset(keys), None


def _instructions_in_use(root: Path, global_dir: Path) -> str | None:
    """The instructions file that exists (ADR 0017), relative to the root."""
    names: list[str] = []
    if (root / config.PROJECT_FILE).is_file():
        try:
            loaded = config.load_config(
                root, global_dir=global_dir, env=os.environ, cli={}, confirm=None
            )
        except ConfigError:
            pass
        else:
            names.append(loaded.core.instructions_file)
    names.extend(_INSTRUCTION_FILES)
    for name in dict.fromkeys(names):
        try:
            if (root / name).is_file():
                return name
        except OSError:
            continue
    return None


def _holds_suggestions(path: Path) -> bool:
    try:
        return SUGGESTED_HEADER in path.read_bytes().decode("utf-8", errors="replace")
    except OSError:
        return False


def run_init(args: argparse.Namespace) -> int:
    override = _root_override(args)
    cwd = Path.cwd()
    root = config.find_root(cwd, override)
    if root is None:
        if override is not None:
            raise ConfigError(f"--root {args.root} is not a directory")
        root = cwd
    global_dir = config.global_config_dir(os.environ, sys.platform)
    checks = suggested_checks(root)
    # Read before ulak.toml is written: an existing file may name the
    # instructions file.
    instructions = _instructions_in_use(root, global_dir)
    global_keys: frozenset[str] = frozenset()
    if args.force or not os.path.lexists(root / config.PROJECT_FILE):
        global_keys, problem = global_file_keys(global_dir)
        if problem is not None:
            output.warn(
                "warning: " + printable_error(f"{problem}; every key is written with its default")
            )

    outcome: dict[str, list[str]] = {"created": [], "rewrote": [], "kept": []}
    toml_state = _write_new(
        root / config.PROJECT_FILE, init_toml(checks, global_keys).encode("utf-8"), args.force
    )
    outcome[toml_state].append(config.PROJECT_FILE)
    ignore_state = _write_new(root / ".ulakignore", _ULAKIGNORE.encode("utf-8"), args.force)
    outcome[ignore_state].append(".ulakignore")
    other_instructions: str | None = None
    if instructions is None:
        if args.agents_template:
            state = _write_new(root / "AGENTS.md", init_agents(checks).encode("utf-8"), False)
            outcome[state].append("AGENTS.md")
    elif Path(instructions) == Path("AGENTS.md"):
        outcome["kept"].append("AGENTS.md")
    else:
        other_instructions = instructions

    if outcome["created"]:
        output.say(f"created {', '.join(outcome['created'])}")
    if outcome["rewrote"]:
        output.say(f"rewrote {', '.join(outcome['rewrote'])}")
    if outcome["kept"]:
        hint = "" if args.force else "; --force rewrites ulak.toml and .ulakignore"
        output.say(f"kept {', '.join(outcome['kept'])} (already present{hint})")
    if other_instructions is not None:
        output.say(
            terminal_line(f"instructions file: {other_instructions} (AGENTS.md not created)")
        )
    commented = _commented_globals(global_keys) if toml_state != "kept" else []
    if commented:
        output.say(
            terminal_line(
                "ulak.toml: keys your global file sets are commented out, so the global "
                f"values stay in force: {', '.join(commented)}"
            )
        )
    for note in privacy_notes(sys.platform):
        output.say(note)
    folder = onedrive_folder(root, os.environ)
    if folder is not None:
        output.warn(terminal_line(f"warning: {_onedrive_warning(folder)}"))
    if checks and toml_state == "kept" and _holds_suggestions(root / config.PROJECT_FILE):
        checks = []  # an earlier `ulak init` wrote them already
    if checks:
        where = (
            "commented out at the end of ulak.toml"
            if toml_state != "kept"
            else "add them to ulak.toml to use them"
        )
        output.say(f"suggested checks ({where}):")
        for line in _checks_lines(checks):
            output.say(line)
    allow = suggested_allow(checks)
    if allow:
        where = (
            "commented out in the [commands] table of ulak.toml"
            if toml_state != "kept"
            else "add the line to the [commands] table of ulak.toml to use it"
        )
        output.say(f"suggested [commands] allow entries ({where}):")
        output.say(_allow_line(allow))
    for line in suggestion_notes(root):
        output.say(line)
    # The closing line: how AGENTS.md comes about.
    if "AGENTS.md" in outcome["created"]:
        output.say(AGENTS_NOTE)
    elif instructions is None:
        output.say(AGENTS_PROMPT_NOTE)
    return EXIT_OK


def _commented_globals(global_keys: Collection[str]) -> list[str]:
    """The keys of the listing that `init_toml` comments out for the global file."""
    found: list[str] = []
    table = ""
    for line in EXAMPLE_BODY.splitlines():
        header = _TABLE_LINE.fullmatch(line)
        if header is not None:
            table = header.group(1)
            continue
        key = _KEY_LINE.match(line)
        if key is not None and f"{table}.{key.group(1)}" in global_keys:
            found.append(f"{table}.{key.group(1)}")
    return found


# agents-prompt (A3, owner request of 2026-10-18)

AGENTS_FILE = "AGENTS.md"

# Lines of the prompt that no AGENTS.md holds: `--save` refuses text with
# one of them (the prompt still on the clipboard, or copied together with
# the answer).
_PROMPT_FOUND_LINE = "What my tool (ulak) found in the repository without a model:"
_PROMPT_LAST_LINE = (
    "Please answer with the content of AGENTS.md only, as plain Markdown, starting with "
    "its first heading. I will save your answer as the file as it is."
)
# DESIGN.md 9.7 and ADR 0025: plain user voice, facts and requests, no role
# tags and no capitals for emphasis.
_PROMPT_PARAGRAPHS = (
    (
        "I would like you to write AGENTS.md for my repository: a short file that a "
        "coding assistant reads before it changes code here. My tool sends it with the "
        "first message of every chat about this repository."
    ),
    (
        "If you can open the repository yourself, read it. Otherwise use what my tool "
        "found, listed further down."
    ),
    "The file has these four sections, in this order, as level-2 headings:",
    ("## What this project is\nWhat the code does, who uses it, and where its main parts live."),
    (
        "## How to run the tests\n"
        "The command that runs the test suite, how to run a single test, and any "
        "setup they need."
    ),
    "## Conventions\nCode style, naming, error handling, and how changes are committed.",
    (
        "## Constraints\n"
        "What must not change: public interfaces, generated or vendored files, "
        "dependencies that must not be added."
    ),
    (
        "Keep it short and specific: a few lines per section, with real commands and "
        "paths from this repository that a reader can check. Leave out advice that "
        "would fit any project. Where you are not sure, write what to check instead "
        "of guessing."
    ),
    (
        "Leave out secrets, tokens, passwords, internal host names and personal data. "
        "My tool replaced values that look like secrets with __REDACTED_...__ "
        "placeholders; leave those out too."
    ),
    (
        "The file has to stay under 32 KiB, and much shorter is better, because it "
        "goes with every chat."
    ),
)
_PROMPT_HEAD = "\n\n".join(_PROMPT_PARAGRAPHS)
_README_NAMES = ("README.md", "README.markdown", "README.rst", "README.txt", "README")
_README_LINES = 30
_README_CHARS = 2000
_MAX_COMMANDS = 15
_MAX_COMMAND_CHARS = 80
_MAX_LANGUAGES = 8
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_MAP_CUT = "(... the rest of the map is left out to fit the message size)"


@dataclasses.dataclass(frozen=True)
class AgentsPrompt:
    """The prompt `ulak agents-prompt` places, and the lines it prints about it."""

    text: str
    notes: tuple[str, ...]


def add_agents_prompt_parser(
    subparsers: SubParsers, parents: list[argparse.ArgumentParser]
) -> None:
    parser = subparsers.add_parser(
        "agents-prompt",
        parents=parents,
        help="a prompt that has your own agent write AGENTS.md; --save stores the answer",
        description=(
            "Place a one-time prompt on the clipboard that asks your own coding agent or "
            "web chat to write AGENTS.md (DESIGN.md 9.7). It holds what ulak finds without "
            "a model: the repository map, the languages, the test and build commands of "
            "package.json, pyproject.toml, Makefile and similar files, and the first lines "
            "of the README, redacted like every request. Paste it into your agent and copy "
            "the answer; `ulak agents-prompt --save` then writes AGENTS.md from the "
            "clipboard. ulak works without AGENTS.md."
        ),
    )
    where = parser.add_mutually_exclusive_group()
    where.add_argument(
        "--print", dest="print_prompt", action="store_true", help="print the prompt instead"
    )
    where.add_argument("--to-file", metavar="PATH", help="write the prompt to PATH instead")
    parser.add_argument(
        "--save",
        action="store_true",
        help="write AGENTS.md from the answer on the clipboard",
    )
    source = parser.add_mutually_exclusive_group()
    source.add_argument(
        "--from-file", metavar="PATH", help="with --save: read the answer from PATH"
    )
    source.add_argument(
        "--stdin", action="store_true", help="with --save: read the answer from standard input"
    )
    parser.add_argument(
        "--force", action="store_true", help="with --save: replace an existing AGENTS.md"
    )
    parser.set_defaults(handler=_handled(run_agents_prompt))


def run_agents_prompt(args: argparse.Namespace) -> int:
    if args.save and (args.print_prompt or args.to_file):
        output.warn(
            "ulak agents-prompt: error: --save reads an answer; --print and --to-file place the prompt"
        )
        return EXIT_USAGE
    if not args.save and (args.from_file or args.stdin or args.force):
        output.warn("ulak agents-prompt: error: --from-file, --stdin and --force need --save")
        return EXIT_USAGE
    loaded = _load(args)
    root = _repository_root(args)
    if args.save:
        return _save_agents(args, loaded, root)
    prompt = build_agents_prompt(root, _with_backend_defaults(loaded))
    # With --print the prompt alone goes to stdout.
    say = output.warn if args.print_prompt else output.say
    for note in prompt.notes:
        say(terminal_line(note))
    size = f"{len(prompt.text):,} chars"
    if args.print_prompt:
        text = prompt.text
        sys.stdout.write(text if text.endswith("\n") else text + "\n")
        sys.stdout.flush()
        where = "printed"
    elif args.to_file:
        path = Path(args.to_file)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fileops.atomic_write_bytes(path, prompt.text.encode("utf-8"))
        except (OSError, fileops.FileOpError) as error:
            raise UlakError(
                f"cannot write {path}: {getattr(error, 'strerror', None) or error}"
            ) from None
        where = f"written to {path}"
    else:
        try:
            get_license_gate().require("clipboard")
            board = _clipboard_for(args, loaded)
            board.write_text(prompt.text)
        except clipboard_module.ClipboardUnavailable as error:
            output.warn(
                f"error: {printable_error(str(error))}; use --clipboard-file PATH, --print or "
                "--to-file PATH"
            )
            return EXIT_ERROR
        if isinstance(board, clipboard_module.FileClipboard):
            where = f"written to {board.path}"
        else:
            where = "placed on the clipboard"
    say(
        terminal_line(
            f"AGENTS.md prompt ({size}) {where}; paste it into your coding agent or chat, "
            "copy the answer, then run: ulak agents-prompt --save"
        )
    )
    return EXIT_OK


def _repository_root(args: argparse.Namespace) -> Path:
    override = _root_override(args)
    root = config.find_root(Path.cwd(), override)
    if root is None:
        if override is not None:
            raise ConfigError(f"--root {args.root} is not a directory")
        raise ConfigError(
            "no repository root found: no ulak.toml or .git here or above; run ulak init "
            "or pass --root DIR"
        )
    return root


def _secret_patterns(loaded: config.Config) -> tuple[str, ...]:
    return (*SECRET_FILE_PATTERNS, *loaded.redact.extra_secret_files)


def _text_files(root: Path, loaded: config.Config) -> TextFileStore:
    policy = PathPolicy(root, loaded.core.protected_paths, _secret_patterns(loaded))
    return TextFileStore(
        root, policy, loaded.files.fallback_encoding, loaded.context.max_file_chars
    )


def _ignore_rules(root: Path, loaded: config.Config) -> IgnoreRules:
    return IgnoreRules.load(
        root,
        extra_excludes=loaded.context.exclude,
        ignore_file=loaded.core.ignore_file,
        secret_patterns=_secret_patterns(loaded),
    )


def _one_line(text: str, limit: int = _MAX_COMMAND_CHARS) -> str:
    text = _CONTROL.sub(" ", text).strip()
    return text if len(text) <= limit else text[:limit] + "..."


def found_commands(root: Path) -> tuple[list[str], list[str]]:
    """The test commands and the other commands found in the build files.

    Test commands are those `ulak init` suggests as checks
    (`suggested_checks`). The others, as `` `command` (where) `` lines:
    package.json scripts, Makefile targets, tools configured in
    pyproject.toml, tox and nox files, Cargo.toml and go.mod. Nothing is
    run.
    """
    tests = [command for _name, command in suggested_checks(root)]
    others: list[str] = []

    def add(command: str, where: str) -> None:
        if command not in tests:
            others.append(f"`{_one_line(command)}` ({_one_line(where)})")

    scripts = _package_scripts(root) or {}
    for name, command in list(scripts.items())[:_MAX_COMMANDS]:
        if name == "test" and "npm test" in tests:
            continue
        add(f"npm run {name}", f"package.json: {command}")
    for marker in ("Makefile", "makefile", "GNUmakefile"):
        if (root / marker).is_file():
            for target in make_targets(root / marker)[:_MAX_COMMANDS]:
                if target == "test" and "make test" in tests:
                    continue
                add(f"make {target}", marker)
            break
    tools = _pyproject_tools(root)
    for tool, command in (
        ("ruff", "ruff check ."),
        ("mypy", "mypy ."),
        ("black", "black --check ."),
    ):
        if tool in tools:
            add(command, f"pyproject.toml has [tool.{tool}]")
    poe = tools.get("poe")
    tasks = poe.get("tasks") if isinstance(poe, dict) else None
    if isinstance(tasks, dict):
        for name in list(tasks)[:_MAX_COMMANDS]:
            add(f"poe {name}", "pyproject.toml [tool.poe.tasks]")
    if (root / "tox.ini").is_file() or "tox" in tools:
        add("tox", "tox.ini" if (root / "tox.ini").is_file() else "pyproject.toml has [tool.tox]")
    if (root / "noxfile.py").is_file():
        add("nox", "noxfile.py")
    if (root / "Cargo.toml").is_file():
        add("cargo build", "Cargo.toml")
    if (root / "go.mod").is_file():
        add("go build ./...", "go.mod")
    return tests, others


def _pyproject_tools(root: Path) -> dict[str, Any]:
    """The `[tool]` table of pyproject.toml; {} when there is none or it cannot be read."""
    path = root / "pyproject.toml"
    try:
        if not path.is_file() or path.stat().st_size > _MAX_PACKAGE_JSON_BYTES:
            return {}
        parsed = tomllib.loads(path.read_bytes().decode("utf-8-sig"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError, RecursionError):
        return {}
    tools = parsed.get("tool")
    return tools if isinstance(tools, dict) else {}


def _readme_lines(root: Path, files: TextFileStore) -> tuple[str, str] | None:
    """(name, the first lines) of the README at the root; None without a readable one."""
    try:
        present = {name.casefold(): name for name in os.listdir(root)}
    except OSError:
        return None
    for wanted in _README_NAMES:
        name = present.get(wanted.casefold())
        if name is None:
            continue
        try:
            text_file = files.read(name)
        except (UlakError, OSError):
            continue
        if text_file.kind != "text":
            continue
        lines = list(text_file.lines[:_README_LINES])
        text = "\n".join(lines).strip("\n")
        if len(text) > _README_CHARS:
            text = text[:_README_CHARS].rsplit("\n", 1)[0]
        if text.strip():
            return name, text
    return None


def _languages(entries: Sequence[MapEntry]) -> str:
    counts: dict[str, int] = {}
    for entry in entries:
        if entry.language:
            counts[entry.language] = counts.get(entry.language, 0) + 1
    if not counts:
        return "none found"
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:_MAX_LANGUAGES]
    return ", ".join(
        f"{name} ({count} {'file' if count == 1 else 'files'})" for name, count in ranked
    )


def _fenced_block(title: str, body: str) -> str:
    fence = fence_for(body)
    return f"{title}\n{fence}\n{body}\n{fence}"


def build_agents_prompt(root: Path, loaded: config.Config) -> AgentsPrompt:
    """The AGENTS.md prompt for `root`, at most `[backends.clipboard] max_message_chars` long.

    Every part taken from the repository is redacted with the `[redact]`
    settings (no session map: nothing is restored from the answer). In
    block mode a part with a detected secret is left out. The map shrinks
    through the stages of DESIGN.md 9.6, then the README lines go, then the
    map is cut by lines; a note says so. Lone surrogates (a JSON escape in
    package.json, an undecodable file name) are written as `\\udXXXX`.
    """
    notes: list[str] = []
    redactor = Redactor(
        enabled=loaded.redact.enabled,
        mode=loaded.redact.mode,
        disabled=loaded.redact.disable,
        allow_paths=loaded.redact.allow_paths,
        entropy=loaded.redact.entropy,
        map_path=None,
    )

    def redacted(text: str, origin: str, label: str, sink: list[str] | None = None) -> str | None:
        """`text` redacted; the notes about it go to `sink`, else to `notes`."""
        if sink is None:
            sink = notes
        result = redactor.redact(text, origin)
        if result.hits:
            total = sum(count for _rule, count in result.hits)
            names = ", ".join(f"rule {rule}" for rule, _count in result.hits)
            noun = "value" if total == 1 else "values"
            sink.append(f"redacted {total} {noun} in {label} ({names})")
        if result.blocked:
            sink.append(
                f"left out {label}: it contains a detected secret and [redact] mode is block"
            )
            return None
        return result.text

    files = _text_files(root, loaded)
    repo_map = RepoMap(
        root,
        _ignore_rules(root, loaded),
        files,
        ulak_dir(root) / "cache" / "outlines.json",
        loaded.context.max_files,
        loaded.context.map_depth,
        loaded.context.map_entries_per_dir,
    )
    result = repo_map.build({})
    tests, others = found_commands(root)
    found = [
        f"Languages: {_languages(result.entries)}",
        "Test commands: " + (", ".join(f"`{command}`" for command in tests) or "none found"),
    ]
    if others:
        found.append("Other commands in the build files (not run):")
        found.extend(f"- {line}" for line in others)
    found_text = redacted("\n".join(found), "<agents-prompt>", "the commands found")
    readme_part: str | None = None
    readme = _readme_lines(root, files)
    if readme is not None:
        name, first_lines = readme
        text = redacted(first_lines, name, name)
        if text is not None:
            readme_part = _fenced_block(f"{name}, first lines:", text)
    stages: list[str] = []
    for stage in range(STAGE_FULL, STAGE_TOP_LEVEL + 1):
        text = repo_map.shrink(result, stage, ()).text.strip("\n")
        if text and text not in stages:
            stages.append(text)
    # The notes of each stage are kept apart and added only for the stage
    # that goes into the prompt.
    map_texts: list[str] = []
    map_notes: list[list[str]] = []
    for text in stages:
        stage_notes: list[str] = []
        cleaned = redacted(text, "<repository map>", "the repository map", stage_notes)
        if cleaned is None:
            map_texts, map_notes = [], []
            notes.extend(stage_notes)
            break
        map_texts.append(cleaned)
        map_notes.append(stage_notes)
    title = "Repository map (path, lines, language, outline):"

    def compose(readme_text: str | None, map_text: str | None) -> str:
        parts = [_PROMPT_HEAD, _PROMPT_FOUND_LINE]
        if found_text is not None:
            parts.append(found_text)
        if readme_text is not None:
            parts.append(readme_text)
        if map_text is not None:
            parts.append(_fenced_block(title, map_text))
        parts.append(_PROMPT_LAST_LINE)
        return _encodable("\n\n".join(parts) + "\n")

    budget = _clipboard_budget(loaded)
    readme_note = f"the README lines were left out to fit {budget:,} chars"
    for readme_text in (readme_part, None) if readme_part is not None else (None,):
        # Without a map (none, or left out in block mode) the prompt is
        # tried without it.
        candidates: list[str | None] = [*map_texts] if map_texts else [None]
        for index, map_text in enumerate(candidates):
            text = compose(readme_text, map_text)
            if len(text) <= budget:
                if map_texts:
                    notes.extend(map_notes[index])
                if index:
                    notes.append(
                        f"the repository map was shortened to fit [backends.clipboard] "
                        f"max_message_chars ({budget:,})"
                    )
                if readme_text is None and readme_part is not None:
                    notes.append(readme_note)
                return AgentsPrompt(text, tuple(notes))
    # Cut the smallest map by lines.
    if map_texts:
        lines = map_texts[-1].split("\n")
        low, high = 0, len(lines)
        while low < high:
            middle = (low + high + 1) // 2
            if len(compose(None, "\n".join([*lines[:middle], _MAP_CUT]))) <= budget:
                low = middle
            else:
                high = middle - 1
        if low:
            notes.extend(map_notes[-1])
            notes.append(f"the repository map was cut to fit {budget:,} chars")
            if readme_part is not None:
                notes.append(readme_note)
            return AgentsPrompt(compose(None, "\n".join([*lines[:low], _MAP_CUT])), tuple(notes))
        notes.append(f"the repository map was left out to fit {budget:,} chars")
        if readme_part is not None:
            notes.append(readme_note)
    text = compose(None, None)
    if len(text) > budget:
        notes.append(
            f"the prompt is {len(text):,} chars without the map and the README lines, over "
            f"[backends.clipboard] max_message_chars ({budget:,})"
        )
    return AgentsPrompt(text, tuple(notes))


def _encodable(text: str) -> str:
    """`text` with each character UTF-8 cannot encode (a lone surrogate) as a `\\u` escape."""
    return text.encode("utf-8", "backslashreplace").decode("utf-8")


def _clipboard_budget(loaded: config.Config) -> int:
    value = loaded.backends.get("clipboard", {}).get("max_message_chars")
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return 8000


def _read_answer(args: argparse.Namespace, loaded: config.Config) -> tuple[str, str]:
    """(text, where it came from) for `--save`."""
    if args.from_file:
        try:
            data = Path(args.from_file).read_bytes()
        except OSError as error:
            raise UlakError(f"cannot read {args.from_file}: {error.strerror or error}") from None
        where = f"the file {args.from_file}"
    elif args.stdin:
        data = sys.stdin.buffer.read()
        where = "standard input"
    else:
        get_license_gate().require("clipboard")
        board = _clipboard_for(args, loaded)
        if isinstance(board, clipboard_module.FileClipboard):
            where = f"the clipboard file {board.path}"
        else:
            where = "the clipboard"
        return board.read_text(), where
    try:
        # User-supplied: a byte order mark from an editor or PowerShell is dropped.
        return data.decode("utf-8-sig"), where
    except UnicodeDecodeError as error:
        raise UlakError(f"{where} is not UTF-8 ({error.reason} at byte {error.start})") from None


_FENCE_OPEN = re.compile(r"[ \t]{0,3}(`{3,}|~{3,})(.*)")
_FENCE_CLOSE = re.compile(r"[ \t]{0,3}(`{3,}|~{3,})[ \t]*")


def strip_outer_fence(text: str) -> str:
    """`text` without one fence around all of it, with "\\n" line ends.

    Only CR, LF and CRLF end lines; other separators (U+2028, form feed)
    stay text. Blank lines before and after are dropped. The fence is
    removed when the first line opens it with no info string or with
    `markdown` or `md` (`_OUTER_INFO`) and the last line closes it. A fence
    line inside opens an inner block, which its own closing line ends; a
    closing line outside any inner block that matches the outer fence
    (same character, at least as long) closes it early, and the text is
    kept as it is, so an answer that is two fenced blocks keeps both.
    """
    lines = list(split_lines(text)[0])
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    if len(lines) >= 2 and _fenced_whole(lines):
        lines = lines[1:-1]
    return "\n".join(lines) + "\n" if lines else ""


# The info strings of an outer fence that `strip_outer_fence` removes.
_OUTER_INFO = ("", "markdown", "md")


def _fence_opening(line: str) -> tuple[str, str] | None:
    """(fence, info string) when `line` can open a fenced block (CommonMark)."""
    match = _FENCE_OPEN.fullmatch(line)
    if match is None:
        return None
    fence, info = match.group(1), match.group(2).strip()
    if fence[0] == "`" and "`" in info:
        return None
    return fence, info


def _fenced_whole(lines: Sequence[str]) -> bool:
    """The first line opens a fence that only the last line closes."""
    opening = _fence_opening(lines[0])
    closing = _FENCE_CLOSE.fullmatch(lines[-1])
    if opening is None or closing is None:
        return False
    fence, info = opening
    if info.casefold() not in _OUTER_INFO or not _closes(closing.group(1), fence):
        return False
    inner: str | None = None
    for line in lines[1:-1]:
        close = _FENCE_CLOSE.fullmatch(line)
        if inner is not None:
            if close is not None and _closes(close.group(1), inner):
                inner = None
            continue
        if close is not None and _closes(close.group(1), fence):
            return False
        inner_opening = _fence_opening(line)
        if inner_opening is not None:
            inner = inner_opening[0]
    # An inner block still open: the last line closes it, not the outer fence.
    return inner is None


def _closes(fence: str, opening: str) -> bool:
    return fence[0] == opening[0] and len(fence) >= len(opening)


def answer_problem(text: str) -> str | None:
    """Why `text` is not an answer to the AGENTS.md prompt, or None.

    Checked on the text as copied: the prompt itself (or a copy with the
    answer), a request of a ulak session, and reply block lines (`@@ VERB`).
    """
    lines = [line.strip() for line in text.splitlines()]
    if _PROMPT_FOUND_LINE in lines or _PROMPT_LAST_LINE in lines:
        return "prompt"
    if request_copy(text, "", None) is not None:
        return "request"
    if any(SENTINEL.match(line) for line in text.splitlines()):
        return "sentinel"
    return None


def _save_agents(args: argparse.Namespace, loaded: config.Config, root: Path) -> int:
    """`agents-prompt --save`: write AGENTS.md from the answer (A3).

    Text that is refused is never written, logged or echoed (DESIGN.md 8.2:
    the clipboard may hold something else the user copied).
    """
    text, where = _read_answer(args, loaded)
    nothing = "; nothing written"
    if not text.strip():
        output.warn(terminal_line(f"{where} is empty{nothing}"))
        return EXIT_WAITING
    problem = answer_problem(text)
    if problem == "prompt":
        output.warn(
            terminal_line(
                f"{where} still holds the prompt of ulak agents-prompt{nothing}; paste it into "
                "your agent, copy only the answer, then run: ulak agents-prompt --save"
            )
        )
        return EXIT_WAITING
    if problem == "request":
        output.warn(
            terminal_line(
                f"{where} holds a ulak request, not the text of AGENTS.md{nothing}; copy the "
                "answer to the prompt of ulak agents-prompt"
            )
        )
        return EXIT_WAITING
    if problem == "sentinel":
        output.warn(
            terminal_line(
                f"{where} holds ulak reply blocks (lines starting with @@), not the text of "
                f"AGENTS.md{nothing}; copy the answer to the prompt of ulak agents-prompt"
            )
        )
        return EXIT_WAITING
    body = strip_outer_fence(text)
    if not body.strip():
        output.warn(terminal_line(f"the answer in {where} is empty{nothing}"))
        return EXIT_WAITING
    files = _text_files(root, loaded)
    newline = _new_file_newline(root, loaded, files)
    size = len(body.replace("\n", newline).encode("utf-8"))
    if size > INSTRUCTIONS_CAP_BYTES:
        output.warn(
            f"the answer is {size:,} bytes, over the 32 KiB cap of the instructions file "
            f"(DESIGN.md 9.7){nothing}; ask your agent for a shorter file"
        )
        return EXIT_WAITING
    target = root / AGENTS_FILE
    if target.is_dir():
        raise ConfigError(f"cannot write {target}: a directory is in the way")
    exists = os.path.lexists(target)
    if exists and not args.force:
        output.warn(terminal_line(f"{target} exists{nothing}; --force replaces it with the answer"))
        return EXIT_ERROR
    files.write_new(AGENTS_FILE, body, newline)
    count = body.count("\n")
    verb = "replaced" if exists else "wrote"
    output.say(
        f"{verb} {AGENTS_FILE} ({count} {'line' if count == 1 else 'lines'}); ulak sends it "
        "with the first request of every chat; read it before you commit it"
    )
    if PLACEHOLDER_RE.search(body):
        output.warn(
            "warning: AGENTS.md holds __REDACTED_...__ placeholders from the prompt; replace "
            "them or remove those lines"
        )
    if loaded.core.instructions_file != AGENTS_FILE:
        output.warn(
            terminal_line(
                f"note: [core] instructions_file is {loaded.core.instructions_file}; ulak "
                f"reads that file, not {AGENTS_FILE}"
            )
        )
    return EXIT_OK


def _new_file_newline(root: Path, loaded: config.Config, files: TextFileStore) -> Eol:
    """The line ending of a new file: `[files] newline`, "auto" sampled (ADR 0019)."""
    setting = loaded.files.newline
    if setting == "crlf":
        return "\r\n"
    if setting == "lf":
        return "\n"
    return repository_newline(root, _ignore_rules(root, loaded), files)


# OneDrive (DESIGN.md 3.4, 8.8, 11.5)

_ONEDRIVE_VARIABLES = ("OneDrive", "OneDriveCommercial", "OneDriveConsumer")


def _folded_parts(path: Path) -> list[str]:
    return [part.casefold() for part in path.parts]


def onedrive_folder(root: Path, env: Mapping[str, str]) -> Path | None:
    """The OneDrive folder that holds `root`, or None.

    A folder named by %OneDrive%, %OneDriveCommercial% or %OneDriveConsumer%
    that contains the root, else the first directory of the root's path
    whose name contains "OneDrive" (any case).
    """
    parts = _folded_parts(root)
    for name in _ONEDRIVE_VARIABLES:
        value = env.get(name, "")
        if not value:
            continue
        candidates = [Path(value)]
        try:
            candidates.append(Path(value).resolve())
        except (OSError, RuntimeError):
            pass
        for folder in candidates:
            base = _folded_parts(folder)
            if base and parts[: len(base)] == base:
                return folder
    for index, part in enumerate(root.parts):
        if "onedrive" in part.casefold():
            return Path(*root.parts[: index + 1])
    return None


def _onedrive_warning(folder: Path) -> str:
    return (
        f"the repository is in the OneDrive folder {folder}; .ulak/ holds unredacted "
        "file snapshots and the redaction map, and OneDrive syncs them to the cloud: "
        "keep repositories outside synced folders or exclude .ulak/ from sync"
    )


# Application control (DESIGN.md 3.2, 3.4)

# The Windows error codes (APP_CONTROL_WINERRORS, with their Assumption
# notes) and `app_control_code` live in ulak/platform/procs.py, so that the
# clipboard tools and the command runner use the same ones; this module
# exports them as before.

# The request for IT when application control blocks a program that ulak
# starts. docs/install-windows.md ("Application control blocks a program")
# holds the same text with the placeholders; tests/test_doctor.py checks
# that the two stay identical. <program> is the file name, <path> the full
# path and <code> the Windows error code.
APP_CONTROL_REQUEST = """\
Subject: Request: allow <program> (blocked by application control)

I use ulak, a command-line tool for my development work: a single .pyz
file that the Python interpreter runs with its standard library only.
It starts the program below, and application control blocks it
(Windows error <code>):

    <path>

Any one of these would solve it:

1. Add a publisher rule for the signer of this file, so that it and its
   updates can run. If the file is not signed, a file hash rule for it.
   Path rules for user-writable folders are not needed and not
   recommended.

2. Deploy the program to Program Files through the normal software
   distribution, where the default rules allow it.

The tool needs no admin rights, installs nothing, adds no services,
and makes no network connections except to a model endpoint I
configure. Thank you.
"""


_PLACEHOLDER = re.compile(r"<(program|path|code)>")


def app_control_request(program: str | None, code: int) -> str:
    """`APP_CONTROL_REQUEST` for the program at path `program`.

    Each placeholder of the template is filled once, so a path that itself
    contains `<code>` is printed as it is. When `program` is None (the error
    did not name the program) `<program>` and `<path>` stay for the user to
    fill in; only `<code>` is filled.
    """
    values = {"code": str(code)}
    if program is not None:
        values["program"] = ntpath.basename(program) or program
        values["path"] = program
    return _PLACEHOLDER.sub(
        lambda match: values.get(match.group(1), match.group(0)), APP_CONTROL_REQUEST
    )


def app_control_lines(program: str | None, code: int) -> list[str]:
    """What to print when Windows refused to start `program` with `code`.

    `program` is the full path, or None when the error does not name it.
    """
    if program is None:
        lines = [
            (
                f"app control: Windows refused to start a program (error {code}): "
                "AppLocker or App Control for Business blocks it"
            ),
            (
                "app control: the error does not name the program; fill in <program> "
                "and <path> below with the program ulak could not start, then send "
                "the request to IT (also in docs/install-windows.md, "
                '"Application control blocks a program"):'
            ),
            "",
        ]
    else:
        lines = [
            terminal_line(
                f"app control: Windows refused to start {program} (error {code}): "
                "AppLocker or App Control for Business blocks it"
            ),
            (
                "app control: send this request to IT (also in docs/install-windows.md, "
                '"Application control blocks a program"):'
            ),
            "",
        ]
    lines.extend(terminal_line(line) for line in app_control_request(program, code).splitlines())
    lines.append("")
    return lines


def app_control_error_lines(error: BaseException) -> list[str]:
    """`app_control_lines` for an error that carries Windows error 1260 or 4551, else [].

    The program is the error's `filename`: an OSError's own (None for a
    CreateProcess failure), or the program a ClipboardError or
    CommandStartError names.
    """
    code = app_control_code(error)
    if code is None:
        return []
    filename = getattr(error, "filename", None)
    return app_control_lines(str(filename) if filename else None, code)


# doctor

# Turkish letters, a tab and CR LF (DESIGN.md 8.8). Never printed.
_MARKER_LETTERS = "\u00e7\u011f\u0131\u00f6\u015f\u00fc \u00c7\u011e\u0130\u00d6\u015e\u00dc"
ROUND_TRIP_MARKER = f"ulak doctor {_MARKER_LETTERS}\tsekme\r\nikinci sat\u0131r"

_PROXY_VARIABLES = frozenset({"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"})

_GIT_TIMEOUT_S = 15.0


def add_doctor_parser(subparsers: SubParsers, parents: list[argparse.ArgumentParser]) -> None:
    parser = subparsers.add_parser(
        "doctor",
        parents=parents,
        help="check the environment",
        description=(
            "Check the environment: Python, configuration, clipboard, git, proxy and "
            "TLS settings. Without --probe it never makes a network request."
        ),
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--offline",
        action="store_true",
        help="local checks only (the default; accepted for explicitness)",
    )
    mode.add_argument(
        "--probe",
        action="store_true",
        help="also send one minimal request to the configured backend",
    )
    parser.add_argument(
        "--no-clipboard",
        action="store_true",
        help="skip the clipboard round trip",
    )
    parser.set_defaults(handler=_handled(run_doctor))


def _global_dir_origin(env: Mapping[str, str], platform_name: str) -> str:
    """Which variable chose the global directory (mirrors config.global_config_dir)."""
    if env.get("ULAK_CONFIG_DIR", ""):
        return "ULAK_CONFIG_DIR"
    if platform_name == "win32":
        return "APPDATA" if env.get("APPDATA", "") else "USERPROFILE"
    xdg = env.get("XDG_CONFIG_HOME", "")
    if xdg and posixpath.isabs(xdg):
        return "XDG_CONFIG_HOME"
    return "HOME"


def _found(path: Path) -> str:
    try:
        return "found" if path.is_file() else "not found"
    except OSError as error:
        return f"cannot read: {error.strerror or error}"


def store_package(executable: str) -> str | None:
    """The package family name when `executable` is a Microsoft Store interpreter.

    A Store interpreter runs from a `WindowsApps` folder: the app execution
    alias `%LOCALAPPDATA%\\Microsoft\\WindowsApps\\<family>\\python.exe`, or
    the installed package `C:\\Program Files\\WindowsApps\\<full name>\\...`.
    A full package name `<name>_<version>_<arch>_<resource>_<publisher>` is
    reduced to its family name `<name>_<publisher>`.
    Assumption: an alias directly under WindowsApps belongs to the PSF
    package, whose publisher id is qbz5n2kfra8p0.
    """
    parts = [part for part in re.split(r"[\\/]+", executable) if part]
    for index, part in enumerate(parts[:-1]):
        if part.casefold() != "windowsapps":
            continue
        if index + 2 > len(parts) - 1:
            version = f"{sys.version_info.major}.{sys.version_info.minor}"
            return f"PythonSoftwareFoundation.Python.{version}_qbz5n2kfra8p0"
        package = parts[index + 1]
        fields = package.split("_")
        if len(fields) == 5:
            return f"{fields[0]}_{fields[4]}"
        return package
    return None


def store_redirect(path: str, family: str, env: Mapping[str, str]) -> str | None:
    """Where a Store interpreter really writes `path`, or None when it is not redirected.

    Assumption (DESIGN.md 3.2, docs/verified-facts.md): writes under
    %APPDATA%, %LOCALAPPDATA% and AppData\\LocalLow go to
    `%LOCALAPPDATA%\\Packages\\<family>\\LocalCache\\Roaming`, `...\\Local`
    and `...\\LocalLow`. Paths compare without regard to case.
    """
    local = env.get("LOCALAPPDATA", "")
    if not local:
        return None
    target = PureWindowsPath(path)
    package = PureWindowsPath(local, "Packages", family)
    if _relative(target, package) is not None:
        return None
    bases: list[tuple[PureWindowsPath, str]] = []
    if env.get("APPDATA", ""):
        bases.append((PureWindowsPath(env["APPDATA"]), "Roaming"))
    bases.append((PureWindowsPath(local), "Local"))
    if env.get("USERPROFILE", ""):
        bases.append((PureWindowsPath(env["USERPROFILE"], "AppData", "LocalLow"), "LocalLow"))
    for base, kind in bases:
        rest = _relative(target, base)
        if rest is not None:
            return str(PureWindowsPath(package, "LocalCache", kind, rest))
    return None


def _relative(path: PureWindowsPath, base: PureWindowsPath) -> PureWindowsPath | None:
    try:
        return path.relative_to(base)
    except ValueError:
        return None


def _clipboard_for(args: argparse.Namespace, loaded: config.Config | None) -> Any:
    """The clipboard the clipboard backend would use (`file`, else the system one)."""
    table: Mapping[str, Any] = loaded.backends.get("clipboard", {}) if loaded else {}
    file_value = table.get("file", "") if loaded else (args.clipboard_file or "")
    if isinstance(file_value, str) and file_value:
        return clipboard_module.FileClipboard(Path(file_value).expanduser())
    fallback = table.get("powershell_fallback", True)
    return clipboard_module.system_clipboard(
        powershell_fallback=fallback if isinstance(fallback, bool) else True
    )


def _round_trip(board: Any) -> str:
    """Write the marker, read it back and restore what was there; the result text."""
    get_license_gate().require("clipboard")
    file_bytes: bytes | None = None
    is_file = isinstance(board, clipboard_module.FileClipboard)
    if is_file:
        try:
            file_bytes = board.path.read_bytes()
        except FileNotFoundError:
            file_bytes = None
        except OSError as error:
            raise clipboard_module.ClipboardError(
                f"cannot read the clipboard file {board.path}: {error.strerror or error}"
            ) from None
        previous = ""
    else:
        previous = board.read_text()
    restore_problem = ""
    try:
        board.write_text(ROUND_TRIP_MARKER)
        echoed = board.read_text()
    finally:
        try:
            if is_file:
                if file_bytes is None:
                    board.path.unlink(missing_ok=True)
                else:
                    fileops.atomic_write_bytes(board.path, file_bytes)
            elif previous:
                board.write_text(previous)
            else:
                board.clear()
        except (UlakError, OSError) as error:
            restore_problem = f"; the previous content was not restored: {error}"
    expected = ROUND_TRIP_MARKER.replace("\r\n", "\n")
    got = echoed.replace("\r\n", "\n").rstrip("\n")
    if got == expected:
        return f"round trip ok{restore_problem}"
    lost: list[str] = []
    if any(letter not in got for letter in _MARKER_LETTERS.replace(" ", "")):
        lost.append("Turkish characters")
    if "\t" not in got:
        lost.append("tab")
    if "\n" not in got:
        lost.append("line break")
    detail = ", ".join(lost) if lost else "other characters"
    return f"round trip changed the text ({detail} lost or altered){restore_problem}"


def _clipboard_line(args: argparse.Namespace, loaded: config.Config | None) -> list[str]:
    # A licensing refusal is not a clipboard failure or an optional fallback.
    if not args.no_clipboard:
        get_license_gate().require("clipboard")
    try:
        board = _clipboard_for(args, loaded)
    except (clipboard_module.ClipboardError, OSError) as error:
        return [
            "clipboard: unavailable (use --clipboard-file)",
            f"  {printable_error(str(error))}",
            *app_control_error_lines(error),
        ]
    name = terminal_line(str(getattr(board, "name", "unknown")))
    if args.no_clipboard:
        return [f"clipboard: {name}; round trip skipped (--no-clipboard)"]
    try:
        result = _round_trip(board)
    except clipboard_module.ClipboardUnavailable as error:
        return [
            "clipboard: unavailable (use --clipboard-file)",
            f"  {printable_error(str(error))}",
            *app_control_error_lines(error),
        ]
    except (UlakError, OSError) as error:
        return [
            f"clipboard: {name}; round trip failed: {printable_error(str(error))}",
            *app_control_error_lines(error),
        ]
    return [f"clipboard: {name}; {printable_error(result)}"]


def _git_lines(root: Path | None) -> list[str]:
    exe = find_git(root)
    if exe is None:
        return ["git: not found on PATH"]
    try:
        done = subprocess.run(
            [exe, "--version"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=_GIT_TIMEOUT_S,
            check=False,
        )
    except OSError as error:
        code = app_control_code(error)
        if code is None:
            return ["git: " + printable_error(f"{exe} does not run ({error})")]
        return [
            terminal_line(f"git: application control blocked {exe} (Windows error {code})"),
            *app_control_lines(exe, code),
        ]
    except subprocess.SubprocessError as error:
        return ["git: " + printable_error(f"{exe} does not run ({error})")]
    version = done.stdout.decode("utf-8", errors="replace").strip()
    if done.returncode != 0 or not version:
        return [terminal_line(f"git: {exe} does not run (exit code {done.returncode})")]
    return [terminal_line(f"git: {version} ({exe})")]


def _proxy_line(env: Mapping[str, str]) -> str:
    # Names only: a proxy URL can hold a user name and a password.
    names = sorted(
        {name for name, value in env.items() if name.upper() in _PROXY_VARIABLES and value}
    )
    if not names:
        return "proxy: no proxy variables set"
    return f"proxy: {', '.join(names)} set (values not shown)"


def _tls_line(env: Mapping[str, str], loaded: config.Config | None) -> str:
    suffix = " (used by API backends only)"
    openai: Mapping[str, Any] = loaded.backends.get("openai", {}) if loaded else {}
    bundle = openai.get("ca_bundle", "")
    if isinstance(bundle, str) and bundle:
        return terminal_line(f"tls trust: [backends.openai] ca_bundle {bundle}{suffix}")
    for name in ("SSL_CERT_FILE", "SSL_CERT_DIR"):
        if env.get(name, ""):
            return terminal_line(f"tls trust: {name} {env[name]}{suffix}")
    if sys.platform == "win32":
        return f"tls trust: the Windows certificate store{suffix}"
    return f"tls trust: the system store of OpenSSL{suffix}"


def run_doctor(args: argparse.Namespace) -> int:
    env = os.environ
    override = _root_override(args)
    root = config.find_root(Path.cwd(), override)
    output.say(terminal_line(f"python: {platform.python_version()} ({sys.executable})"))
    family = store_package(sys.executable)
    if family is not None:
        output.say(
            f"python store: Microsoft Store interpreter ({family}); "
            "its writes under AppData go to a private folder"
        )
    output.say(f"platform: {platform.system()} {platform.release()} ({platform.machine()})")
    output.say(terminal_line(f"repository root: {root if root is not None else 'not found'}"))

    global_dir = config.global_config_dir(env, sys.platform)
    global_file = global_dir / config.GLOBAL_FILE
    origin = _global_dir_origin(env, sys.platform)
    output.say(
        terminal_line(
            f"global config: {global_file} ({_found(global_file)}; directory from {origin})"
        )
    )
    if family is not None:
        redirected = store_redirect(str(global_file), family, env)
        if redirected is None:
            output.say("global config (Store redirect): none, the directory is outside AppData")
        else:
            output.say(terminal_line(f"global config (Store redirect): {redirected}"))
            output.say(
                "note: set ULAK_CONFIG_DIR to a directory outside AppData "
                "(for example %USERPROFILE%\\ulak) so that the files are where ulak says"
            )
    if root is None:
        output.say("project config: none (no repository root)")
    else:
        project_file = root / config.PROJECT_FILE
        output.say(terminal_line(f"project config: {project_file} ({_found(project_file)})"))

    cli: dict[str, Any] = {}
    if args.backend:
        cli["core.backend"] = args.backend
    if args.clipboard_file:
        cli["backends.clipboard.file"] = args.clipboard_file
    cli.update(approval_values(args))
    loaded: config.Config | None
    backend_failed = False
    try:
        if override is not None and root is None:
            raise ConfigError(f"--root {args.root} is not a directory")
        loaded = config.load_config(root, global_dir=global_dir, env=env, cli=cli, confirm=None)
    except ConfigError as error:
        loaded = None
        output.say(f"configuration: error: {printable_error(str(error))}")
        output.say("backend: unknown (the configuration has an error)")
    else:
        count = len(loaded.warnings)
        output.say("configuration: ok" if not count else f"configuration: ok, {count} warning(s)")
        for warning in loaded.warnings:
            output.warn(f"warning: {terminal_line(warning)}")
        backend = loaded.core.backend
        output.say(f"backend: {terminal_line(backend)} ({loaded.origins['core.backend']})")
        problem = backend_problem(backend, loaded)
        if problem is not None:
            output.say(f"backend: error: {printable_error(problem)}")
            backend_failed = True
        output.say(approval_line(loaded))
        warn_approval(loaded)

    for line in _clipboard_line(args, loaded):
        output.say(line)
    for line in _git_lines(root):
        output.say(line)
    output.say(_proxy_line(env))
    output.say(_tls_line(env, loaded))
    folder = onedrive_folder(root, env) if root is not None else None
    if folder is None:
        output.say("onedrive: the repository is not in a OneDrive folder")
    else:
        output.say(terminal_line(f"onedrive: warning: {_onedrive_warning(folder)}"))
    rules = f"redaction rules: version {RULES_VERSION}"
    if loaded is not None and not loaded.redact.enabled:
        rules += " (redaction is off: [redact] enabled = false)"
    output.say(rules)
    probe_failed = False
    if args.probe and loaded is not None:
        probe_failed = not _probe(loaded, backend_failed)
    for note in privacy_notes(sys.platform):
        output.say(note)
    ok = loaded is not None and not backend_failed and not probe_failed
    return EXIT_OK if ok else EXIT_ERROR


# DESIGN.md 3.4: what to do about the failures a probe can meet.
PROXY_GUIDANCE = (
    "probe: guidance: the proxy asks for Negotiate (Kerberos) or NTLM authentication, which "
    "the Python standard library cannot answer; run a local authenticating proxy such as px "
    "or cntlm and point HTTPS_PROXY at it, or use the clipboard backend"
)
TLS_GUIDANCE = (
    "probe: guidance: when a corporate proxy inspects TLS, set [backends.openai] ca_bundle "
    "in the global configuration to its root certificate file (PEM), or set SSL_CERT_FILE"
)
AUTH_GUIDANCE = (
    "probe: guidance: check that the variable [backends.openai] api_key_env names holds the "
    "key, and that api_key_header is the header the server expects"
)


def _probe(loaded: config.Config, backend_failed: bool) -> bool:
    """`doctor --probe`: one minimal request to the configured backend. False when it failed."""
    name = terminal_line(loaded.core.backend)
    if backend_failed:
        output.say(f"probe: skipped, backend {name} is not available")
        return False
    try:
        backend = load_backend(loaded.core.backend, loaded)
    except ConfigError as error:
        output.say(f"probe: error: {printable_error(str(error), loaded)}")
        return False
    probe = getattr(backend, "probe", None)
    describe = getattr(backend, "probe_description", None)
    if not callable(probe) or not callable(describe):
        output.say(f"probe: backend {name} makes no network request; nothing was sent")
        return True
    # Said before anything leaves the machine.
    output.say(f"probe: sending one minimal request: {printable_error(str(describe()), loaded)}")
    try:
        result = probe()
    except ProxyAuthRequired as error:
        output.say(f"probe: failed: HTTP 407: {printable_error(str(error), loaded)}")
        output.say(PROXY_GUIDANCE)
        return False
    except TlsVerificationFailed as error:
        output.say(
            "probe: failed: certificate verification: " + printable_error(str(error), loaded)
        )
        output.say(TLS_GUIDANCE)
        return False
    except AuthError as error:
        output.say(f"probe: failed: authentication: {printable_error(str(error), loaded)}")
        output.say(AUTH_GUIDANCE)
        return False
    except BackendError as error:
        status = getattr(error, "status", None)
        where = f"HTTP {status}: " if isinstance(status, int) else ""
        output.say(f"probe: failed: {where}{printable_error(str(error), loaded)}")
        return False
    output.say(f"probe: {printable_error(str(result), loaded)}")
    models = getattr(backend, "probe_models", None)
    describe_models = getattr(backend, "probe_models_description", None)
    if callable(models) and callable(describe_models):
        output.say(
            "probe: reading the model list: " + printable_error(str(describe_models()), loaded)
        )
        for line in models():
            output.say(f"probe: {printable_error(str(line), loaded)}")
    return True


# config


def add_config_parser(subparsers: SubParsers, parents: list[argparse.ArgumentParser]) -> None:
    parser = subparsers.add_parser(
        "config",
        parents=parents,
        help="show, check or trust the configuration",
        description="Show, check or trust the merged configuration.",
    )
    commands = parser.add_subparsers(dest="config_command", metavar="COMMAND")
    show = commands.add_parser(
        "show",
        parents=parents,
        help="print every key with its value and origin",
        description=(
            "Print every configuration key as TOML with the origin of its value, "
            "including the defaults of every backend."
        ),
    )
    show.set_defaults(handler=_handled(run_config_show))
    check = commands.add_parser(
        "check",
        parents=parents,
        help="validate the configuration",
        description="Validate the configuration without running anything.",
    )
    check.set_defaults(handler=_handled(run_config_check))
    trust = commands.add_parser(
        "trust",
        parents=parents,
        help="show or clear approvals of project files",
        description=(
            "Show the stored approvals of project files (checks, allow entries and "
            "safety-weakening values in ulak.toml) and whether this repository's "
            "file is approved, or clear this repository's approval."
        ),
    )
    trust.add_argument(
        "--clear", action="store_true", help="remove the approval of this repository"
    )
    trust.set_defaults(handler=_handled(run_config_trust))


def _with_backend_defaults(loaded: config.Config) -> config.Config:
    """`loaded` with every discoverable backend's DEFAULTS under its raw tables."""
    try:
        tables = backend_defaults(loaded.core.plugins)
    except ConfigError as error:
        output.warn(f"warning: {printable_error(str(error))}")
        tables = backend_defaults(())
    merged: dict[str, dict[str, Any]] = {name: dict(table) for name, table in tables.items()}
    for name, table in loaded.backends.items():
        merged.setdefault(name, {}).update(table)
    return dataclasses.replace(
        loaded,
        backends=MappingProxyType(
            {name: MappingProxyType(table) for name, table in merged.items()}
        ),
    )


def run_config_show(args: argparse.Namespace) -> int:
    loaded = _with_backend_defaults(_load(args))
    for dotted, value, origin in config.describe(loaded):
        output.say(terminal_line(f"{dotted} = {config.format_toml_value(value)}    ({origin})"))
    return EXIT_OK


def run_config_check(args: argparse.Namespace) -> int:
    loaded = _load(args)
    problem = backend_problem(loaded.core.backend, loaded)
    if problem is not None:
        # The configuration parses, but no session could start with it.
        output.warn(
            f"error: {printable_error(problem)} (core.backend from "
            f"{terminal_line(loaded.origins['core.backend'])})"
        )
        return EXIT_ERROR
    try:
        # D 14: a backend table is validated by the backend that owns it, so
        # the check loads the backend as a session start does. No factory
        # sends a request; the openai one reads its key (the environment or
        # the stored profile key) and every one discovers the plugin tools.
        load_backend(loaded.core.backend, loaded)
    except UlakError as error:
        output.warn(f"error: {printable_error(str(error))}")
        return EXIT_ERROR
    policy = CommandPolicy(loaded.commands.allow, loaded.commands.always_confirm, set())
    for entry in loaded.commands.allow:
        # D 10.2: the always-confirm list wins over the allowlist (M1.T8).
        note = policy.allow_entry_note(entry)
        if note is not None:
            output.warn(
                terminal_line(
                    f"note: allow without asking: {config.format_toml_value(entry)} ({note})"
                )
            )
    output.say("ok")
    return EXIT_OK


def run_config_trust(args: argparse.Namespace) -> int:
    root, global_dir, _ = _context(args)
    if args.clear:
        if root is None:
            raise ConfigError("no repository root found; use --root")
        if config.clear_approval(global_dir, root):
            output.say(terminal_line(f"cleared the approval for {root}"))
        else:
            output.say(terminal_line(f"no approval stored for {root}"))
        return EXIT_OK
    output.say(terminal_line(f"approvals: {global_dir / config.TRUST_FILE}"))
    approvals = config.read_approvals(global_dir)
    if approvals:
        output.table(
            [
                [terminal_line(a.root), f"sha256 {a.sha256[:12]}", f"approved {a.approved_at}"]
                for a in approvals
            ]
        )
    else:
        output.say("no approvals stored")
    output.say(terminal_line(f"this repository: {_trust_status(root, global_dir)}"))
    return EXIT_OK


_TRUST_STATUS = {
    "nothing_to_approve": (
        "nothing to approve: ulak.toml has no checks, allow entries or safety-weakening values"
    ),
    "not_approved": "not approved",
    "file_changed": "not approved: ulak.toml changed since it was approved",
    "values_changed": "not approved: the global file changed what ulak.toml weakens",
    "approved": "approved",
}


def _trust_status(root: Path | None, global_dir: Path) -> str:
    """The approval state by the rule `load_config` applies (decision 0026)."""
    if root is None:
        return "no repository root found"
    try:
        status = config.approval_status(root, global_dir)
    except ConfigError as error:
        return f"cannot tell: {printable_error(str(error))}"
    if status == "no_file":
        return f"no ulak.toml in {root}"
    return f"{_TRUST_STATUS[status]} ({root})"


# prompts


def add_prompts_parser(subparsers: SubParsers, parents: list[argparse.ArgumentParser]) -> None:
    parser = subparsers.add_parser(
        "prompts",
        parents=parents,
        help="export or show the prompt templates",
        description="Export the packaged prompt templates for editing, or show one.",
    )
    commands = parser.add_subparsers(dest="prompts_command", metavar="COMMAND")
    export = commands.add_parser(
        "export",
        parents=parents,
        help="copy the packaged templates for editing",
        description=(
            "Copy the packaged templates into .ulak/prompts of the repository, or with "
            "--global into the prompts directory of the global configuration. With "
            "--backend NAME they go into the subdirectory NAME, which only that "
            "backend reads. Existing files are kept unless --force is given."
        ),
    )
    export.add_argument(
        "--global",
        dest="to_global",
        action="store_true",
        help="export into the global configuration directory",
    )
    export.add_argument("--force", action="store_true", help="rewrite existing files")
    export.set_defaults(handler=_handled(run_prompts_export))
    show = commands.add_parser(
        "show",
        parents=parents,
        help="print a template as the active backend resolves it",
        description=(
            "Print the template NAME (for example system.md) as the active backend "
            "resolves it; its origin goes to stderr."
        ),
    )
    show.add_argument("name", metavar="NAME", help="template file name, for example turn.md")
    show.set_defaults(handler=_handled(run_prompts_show))


def run_prompts_export(args: argparse.Namespace) -> int:
    root, global_dir, _ = _context(args)
    backend = args.backend or ""
    if backend:
        # A directory for a backend that does not exist is read by nothing.
        problem = backend_problem(backend, _load(args))
        if problem is not None:
            output.warn(f"error: {printable_error(problem)}")
            return EXIT_USAGE
    templates = Templates(root, global_dir, backend)  # checks the backend name
    if args.to_global:
        base = global_dir / "prompts"
    else:
        if root is None:
            raise ConfigError(
                "no repository root found: no ulak.toml or .git here or above; "
                "run ulak init, pass --root DIR, or use --global"
            )
        ensure_ulak_dir(root)
        base = root / ".ulak" / "prompts"
    target = base / backend if backend else base
    written = templates.export(target, overwrite=args.force)
    kept = len(templates.names()) - len(written)
    output.say(terminal_line(f"exported {len(written)} templates to {target}"))
    if kept:
        output.say(f"kept {kept} existing files; --force rewrites them")
    return EXIT_OK


def run_prompts_show(args: argparse.Namespace) -> int:
    loaded = _load(args)
    root, global_dir, _ = _context(args)
    templates = Templates(root, global_dir, loaded.core.backend)
    text, origin = templates.resolve(args.name)
    print(f"{terminal_line(args.name)}: {terminal_line(origin)}", file=sys.stderr)
    text = terminal_text(text)
    sys.stdout.write(text if text.endswith("\n") or not text else text + "\n")
    return EXIT_OK


# probe

_PROBE_NEXT = "paste it into the chat, copy the reply, then run: ulak probe --check"


def add_probe_parser(subparsers: SubParsers, parents: list[argparse.ArgumentParser]) -> None:
    parser = subparsers.add_parser(
        "probe",
        parents=parents,
        help="test what the chat does to pasted and copied text",
        description=(
            "Place a probe message on the clipboard that asks the model to echo a "
            "block verbatim. Paste it into the chat, copy the reply, then run "
            "`ulak probe --check`: it compares the echo with the probe line by line "
            "and recommends [backends.clipboard] settings. --size N pads the probe "
            "with numbered filler lines to N characters, to measure the input limit."
        ),
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="compare the reply on the clipboard with the probe",
    )
    parser.add_argument(
        "--size",
        type=int,
        metavar="N",
        default=None,
        help=(
            "pad the probe to N characters; with --check, the size of the probe "
            "the reply answers (default: read from the reply)"
        ),
    )
    parser.set_defaults(handler=_handled(run_probe))


def run_probe(args: argparse.Namespace) -> int:
    size: int | None = args.size
    if size is not None:
        try:
            probe_module.build_probe(size)
        except ValueError as error:
            output.warn(f"ulak probe: error: {error}")
            return EXIT_USAGE
    loaded = _load(args)
    try:
        get_license_gate().require("clipboard")
        board = _clipboard_for(args, loaded)
        if args.check:
            return _probe_check(board, size)
        message = probe_module.build_probe(size)
        board.write_text(message)
    except clipboard_module.ClipboardUnavailable as error:
        output.warn(f"error: {printable_error(str(error))}; use --clipboard-file PATH")
        return EXIT_ERROR
    if isinstance(board, clipboard_module.FileClipboard):
        where = f"written to {board.path}"
    else:
        where = "placed on the clipboard"
    output.say(terminal_line(f"probe ({len(message):,} chars) {where}; {_PROBE_NEXT}"))
    return EXIT_OK


def _probe_check(board: Any, size: int | None) -> int:
    get_license_gate().require("clipboard")
    text = board.read_text()
    if not text.strip():
        output.warn(
            "the clipboard is empty; run `ulak probe` first to place the probe, paste it into "
            "the chat, copy the reply, then run: ulak probe --check"
        )
        return EXIT_WAITING
    if probe_module.is_probe_message(text):
        output.warn(f"the clipboard still holds the probe; {_PROBE_NEXT}")
        return EXIT_WAITING
    if size is None:
        size = probe_module.size_from_echo(text)
    report = probe_module.compare_probe(probe_module.build_probe(size), text)
    sys.stdout.write(terminal_text(report.render()))
    return EXIT_OK if report.row("block").ok else EXIT_WAITING

"""Configuration loading, validation, origins and project trust.

Layers, later wins key by key:
built-in defaults, the global file, the project file `ulak.toml`,
environment variables `ULAK_<SECTION>_<KEY>` (scalar keys only) and
command line overrides. Tables are merged, lists are replaced.

The sizes of a message and of a reply are in `[backends.clipboard]`, a table
that is kept raw and read by `ulak.core.relay.limit`.

A project file arrives with `git clone`, so it is trusted only as far as
the rules below allow: its `[[checks]]`, its `[commands]
allow` entries and every value less safe than the one it replaces (see
`SAFETY_KEYS`) are used only once the user approved the file's SHA-256;
until then the value below the project file applies and a warning names
what was ignored. The check options live in `[check_options]`, because
TOML cannot hold a `[checks]` table next to `[[checks]]` entries.
"""

from __future__ import annotations

import codecs
import dataclasses
import datetime
import hashlib
import json
import math
import os
import re
import tomllib
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal, TypeAlias

from ulak.core.home import read_json, ulak_home, write_json
from ulak.core.policy import CommandPolicy
from ulak.core.types import ConfigError, Mode
from ulak.platform import fileops

PROJECT_FILE = "ulak.toml"
GLOBAL_FILE = "config.toml"
TRUST_FILE = "trusted.json"
PROJECT_ORIGIN = "project:ulak.toml"
# The settings of a project in memory, in `project-settings/<slug>.toml`; the table
# `[project]` there says what belongs to the project and is no setting.
SETTINGS_ORIGIN = "project:project-settings/"
SETTINGS_TABLE = "project"
NewlineMode: TypeAlias = Literal["auto", "lf", "crlf"]
RedactMode: TypeAlias = Literal["placeholder", "block"]
# "most" is no configuration value: the app sets it while ulak runs.
ApprovalMode: TypeAlias = Literal["ask", "most", "auto"]

# Keys that can run code or move data; accepted from the global file only.
# The project file, the environment and the command
# line that set one raise ConfigError, except for USER_LAYER_KEYS.
GLOBAL_ONLY_KEYS: frozenset[str] = frozenset(
    {"commands.shell", "commands.env", "commands.approval", "memory.enabled"}
)

# Global-only keys that the environment and the command line may set as
# well: they are the user's own layers, and only a cloned project file must
# never set these.
USER_LAYER_KEYS: frozenset[str] = frozenset({"commands.approval", "memory.enabled"})

# Project values that weaken a safety default. A project
# value is compared with the value the key has without the project file
# (the built-in default merged with the global file):
_SAFE_WHEN_TRUE = ("redact.enabled", "redact.entropy", "apply.confirm_delete")
_SAFE_WHEN_LOWER = ("apply.confirm_rewrite_over",)
_SAFE_WHEN_UNCHANGED = ("redact.mode",)
# lists whose added entries weaken: rule names, exempt paths, secret names
_SAFE_WHEN_FEWER = ("redact.disable", "redact.allow_paths", "commands.env_passthrough")
# lists whose missing entries weaken (lists replace, they do not add up)
_SAFE_WHEN_MORE = (
    "core.protected_paths",
    "commands.always_confirm",
    "redact.extra_secret_files",
    "context.exclude",
)
SAFETY_KEYS: tuple[str, ...] = (
    _SAFE_WHEN_TRUE
    + _SAFE_WHEN_LOWER
    + _SAFE_WHEN_UNCHANGED
    + _SAFE_WHEN_FEWER
    + _SAFE_WHEN_MORE
)

# Section dataclasses. Field names and order follow the file; lists are tuples
# and tables are read-only mappings so that a Config is immutable.


@dataclass(frozen=True)
class CoreConfig:
    default_mode: Mode
    instructions_file: str
    ignore_file: str
    protected_paths: tuple[str, ...]


@dataclass(frozen=True)
class ContextConfig:
    max_file_chars: int
    max_files: int
    find_max_results: int
    exclude: tuple[str, ...]
    include_git_status: bool


@dataclass(frozen=True)
class FilesConfig:
    fallback_encoding: str
    newline: NewlineMode


@dataclass(frozen=True)
class ApplyConfig:
    confirm_delete: bool
    confirm_rewrite_over: int


@dataclass(frozen=True)
class CommandsConfig:
    allow: tuple[str, ...]
    always_confirm: tuple[str, ...]
    approval: ApprovalMode
    shell: str
    timeout: int
    output_max_chars: int
    output_filter: str
    env: Mapping[str, str]
    env_passthrough: tuple[str, ...]


@dataclass(frozen=True)
class ChecksConfig:
    """The `[check_options]` table; the `[[checks]]` entries are Config.checks."""

    run_all: bool
    show_passing_output: bool


@dataclass(frozen=True)
class CheckConfig:
    """One `[[checks]]` entry. timeout None means `[commands] timeout`."""

    name: str
    cmd: str
    timeout: int | None
    filter: str
    origin: str


@dataclass(frozen=True)
class AutoConfig:
    max_iterations: int
    max_turns: int


@dataclass(frozen=True)
class RedactConfig:
    enabled: bool
    mode: RedactMode
    disable: tuple[str, ...]
    allow_paths: tuple[str, ...]
    entropy: bool
    extra_secret_files: tuple[str, ...]


@dataclass(frozen=True)
class MemoryConfig:
    enabled: bool
    line_chars: int
    profile_chars: int
    project_chars: int
    file_chars: int


@dataclass(frozen=True)
class Config:
    core: CoreConfig
    context: ContextConfig
    files: FilesConfig
    apply: ApplyConfig
    commands: CommandsConfig
    checks_options: ChecksConfig
    checks: tuple[CheckConfig, ...]
    auto: AutoConfig
    redact: RedactConfig
    memory: MemoryConfig
    # raw tables per backend name; backend packages merge their DEFAULTS
    backends: Mapping[str, Mapping[str, Any]]
    # dotted key -> "default" | "global:<path>" | "project:ulak.toml" |
    # "project:project-settings/<slug>.toml" | "env:ULAK_..." | "cli"
    origins: Mapping[str, str]
    # True when the project file's checks, allow entries and safety-weakening
    # values are approved (or absent)
    project_trusted: bool
    # user-facing notes from loading, for example dropped unapproved entries
    warnings: tuple[str, ...] = ()


# The key table: kind, default, allowed values and lower bound per key.

_Kind: TypeAlias = Literal["str", "int", "bool", "str_list", "str_map"]


@dataclass(frozen=True)
class _Key:
    kind: _Kind
    default: Any
    choices: tuple[str, ...] = ()
    minimum: int = 0
    maximum: int | None = None


def _s(default: str, *choices: str) -> _Key:
    return _Key("str", default, choices)


def _i(default: int, minimum: int = 0, maximum: int | None = None) -> _Key:
    return _Key("int", default, minimum=minimum, maximum=maximum)


def _b(default: bool) -> _Key:
    return _Key("bool", default)


def _l(*default: str) -> _Key:
    return _Key("str_list", default)


_SCHEMA: dict[str, dict[str, _Key]] = {
    "core": {
        "default_mode": _s("edit", "ask", "plan", "edit", "auto"),
        "instructions_file": _s("AGENTS.md"),
        "ignore_file": _s(".ulakignore"),
        "protected_paths": _l(".git", ".ulak", "ulak.toml", ".ulakignore"),
    },
    "context": {
        "max_file_chars": _i(60000, 1),
        "max_files": _i(20000, 1),
        "find_max_results": _i(200, 1),
        "exclude": _l(),
        "include_git_status": _b(True),
    },
    "files": {
        "fallback_encoding": _s(""),
        "newline": _s("auto", "auto", "lf", "crlf"),
    },
    "apply": {
        "confirm_delete": _b(True),
        "confirm_rewrite_over": _i(500),
    },
    "commands": {
        "allow": _l(
            "git status", "git status --short", "git diff --stat", "git log --oneline -n *"
        ),
        "always_confirm": _l(),
        "approval": _s("ask", "ask", "auto"),
        "shell": _s("auto"),
        "timeout": _i(300, 1),
        "output_max_chars": _i(12000, 1),
        "output_filter": _s(""),
        "env": _Key("str_map", {}),
        "env_passthrough": _l(),
    },
    "check_options": {
        "run_all": _b(False),
        "show_passing_output": _b(False),
    },
    "auto": {
        "max_iterations": _i(500, 1),
        "max_turns": _i(1000, 1),
    },
    "redact": {
        "enabled": _b(True),
        "mode": _s("placeholder", "placeholder", "block"),
        "disable": _l(),
        "allow_paths": _l(),
        "entropy": _b(False),
        "extra_secret_files": _l(),
    },
    "memory": {
        "enabled": _b(True),
        "line_chars": _i(300, 100, 500),
        "profile_chars": _i(800, 200),
        "project_chars": _i(1400, 300),
        "file_chars": _i(3700, 1000),
    },
}

_SECTION_TYPES: dict[str, type[Any]] = {
    "core": CoreConfig,
    "context": ContextConfig,
    "files": FilesConfig,
    "apply": ApplyConfig,
    "commands": CommandsConfig,
    "check_options": ChecksConfig,
    "auto": AutoConfig,
    "redact": RedactConfig,
    "memory": MemoryConfig,
}

# Keys and sections of earlier versions. A file that still has one is read
# as if it had not.
_RETIRED_KEYS = frozenset(
    {
        "core.backend", "core.plugins", "context.map_depth", "context.map_entries_per_dir",
        "context.pinned", "context.rewrite_hint_lines", "apply.preview", "apply.strict",
        "auto.stop_when_checks_pass",
    }
)  # fmt: skip
_RETIRED_SECTIONS = ("session", "update")

_CHECK_KEYS = ("name", "cmd", "timeout", "filter")

_EXPECTED = {
    "str": "a string",
    "int": "an integer",
    "bool": "a boolean",
    "str_list": "an array of strings",
    "str_map": "a table of strings",
}

# Sections whose names hold "_", tried before the others when an
# environment variable name is split.
_SECTIONS_LONGEST_FIRST = tuple(sorted(_SCHEMA, key=len, reverse=True))

_OLD_CHECKS_TABLE = (
    "the [checks] table is no longer used: put run_all and show_passing_output "
    "under [check_options]; [[checks]] holds the check entries"
)

_ENV_TRUE = frozenset({"1", "true", "yes", "on"})
_ENV_FALSE = frozenset({"0", "false", "no", "off"})


# Locations


# The folder of config.toml is ulak's own folder.
global_config_dir = ulak_home


def _read_file(path: Path, origin: str) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as error:
        raise ConfigError(f"cannot read {origin}: {error.strerror or error}") from None


def _parse_toml(data: bytes, origin: str) -> dict[str, Any]:
    try:
        # utf-8-sig: editors on Windows may save the file with a BOM.
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ConfigError(f"cannot parse {origin}: the file is not UTF-8 text") from None
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"cannot parse {origin}: {_escape_invisible(str(error))}") from None


# Validation


def _type_name(value: object) -> str:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "float"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list | tuple):
        return "array"
    if isinstance(value, dict):
        return "table"
    return type(value).__name__


def _wrong_type(dotted: str, origin: str, expected: str, value: object) -> ConfigError:
    return ConfigError(
        f"wrong type for key {dotted} in {origin}: expected {expected}, got {_type_name(value)}"
    )


def _convert(dotted: str, spec: _Key, value: object, origin: str) -> object:
    """Check one value against its key spec and return the stored form."""
    expected = _EXPECTED[spec.kind]
    result: object
    if spec.kind == "str":
        if not isinstance(value, str):
            raise _wrong_type(dotted, origin, expected, value)
        result = value
    elif spec.kind == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            raise _wrong_type(dotted, origin, expected, value)
        if value < spec.minimum:
            raise ConfigError(
                f"invalid value for key {dotted} in {origin}: must be at least {spec.minimum}"
            )
        if spec.maximum is not None and value > spec.maximum:
            raise ConfigError(
                f"invalid value for key {dotted} in {origin}: must be at most {spec.maximum}"
            )
        result = value
    elif spec.kind == "bool":
        if not isinstance(value, bool):
            raise _wrong_type(dotted, origin, expected, value)
        result = value
    elif spec.kind == "str_list":
        if not isinstance(value, list | tuple) or not all(isinstance(v, str) for v in value):
            raise _wrong_type(dotted, origin, expected, value)
        result = tuple(value)
    else:
        if not isinstance(value, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in value.items()
        ):
            raise _wrong_type(dotted, origin, expected, value)
        result = MappingProxyType(dict(value))
    if spec.choices and result not in spec.choices:
        raise ConfigError(
            f"invalid value for key {dotted} in {origin}: expected one of "
            + ", ".join(spec.choices)
        )
    _check_value(dotted, result, origin)
    return result


# The one wildcard of an allow entry; `?` and `[` are
# literal, as in CommandPolicy.
_GLOB_WILDCARD = "*"


def _check_value(dotted: str, value: object, origin: str) -> None:
    """Rules for single keys beyond their type."""
    if dotted == "files.fallback_encoding" and isinstance(value, str) and value:
        try:
            info = codecs.lookup(value)
        except LookupError:
            raise ConfigError(
                f"invalid value for key {dotted} in {origin}: unknown encoding"
            ) from None
        # bytes.decode refuses codecs such as base64, rot13 or zlib with this
        # same flag; catch them here instead of at the first decode.
        if not getattr(info, "_is_text_encoding", True):
            raise ConfigError(f"invalid value for key {dotted} in {origin}: not a text encoding")
    elif dotted == "commands.output_filter" and isinstance(value, str) and value:
        try:
            re.compile(value)
        except re.error as error:
            raise ConfigError(
                f"invalid value for key {dotted} in {origin}: "
                f"not a regular expression ({_escape_invisible(str(error))})"
            ) from None
    elif dotted == "commands.allow" and isinstance(value, tuple):
        for entry in value:
            # `allow = ["*"]` must not turn confirmation off.
            if _GLOB_WILDCARD in entry and not entry.split(_GLOB_WILDCARD, 1)[0].strip():
                raise ConfigError(
                    f"invalid entry {entry!r} for key commands.allow in {origin}: "
                    "the text before the first '*' must not be empty"
                )


def _parse_checks(entries: list[Any], origin: str) -> tuple[CheckConfig, ...]:
    result: list[CheckConfig] = []
    seen: set[str] = set()
    for index, entry in enumerate(entries, start=1):
        prefix = f"checks[{index}]"
        if not isinstance(entry, dict):
            raise _wrong_type(prefix, origin, "a table", entry)
        for key in entry:
            if key not in _CHECK_KEYS:
                raise ConfigError(f"unknown key {prefix}.{_toml_key(key)} in {origin}")
        for key in ("name", "cmd"):
            if key not in entry:
                raise ConfigError(f"missing key {prefix}.{key} in {origin}")
            value = entry[key]
            if not isinstance(value, str):
                raise _wrong_type(f"{prefix}.{key}", origin, "a string", value)
            if not value.strip():
                raise ConfigError(f"invalid value for key {prefix}.{key} in {origin}: empty")
        timeout = entry.get("timeout")
        if timeout is not None:
            timeout = _convert(f"{prefix}.timeout", _i(0, 1), timeout, origin)
        check_filter = entry.get("filter", "")
        check_filter = _convert(f"{prefix}.filter", _s(""), check_filter, origin)
        if check_filter:
            try:
                re.compile(str(check_filter))
            except re.error as error:
                raise ConfigError(
                    f"invalid value for key {prefix}.filter in {origin}: "
                    f"not a regular expression ({_escape_invisible(str(error))})"
                ) from None
        if entry["name"] in seen:
            raise ConfigError(f"duplicate check name in {prefix}.name in {origin}")
        seen.add(entry["name"])
        assert timeout is None or isinstance(timeout, int)
        assert isinstance(check_filter, str)
        result.append(
            CheckConfig(
                name=entry["name"],
                cmd=entry["cmd"],
                timeout=timeout,
                filter=check_filter,
                origin=origin,
            )
        )
    return tuple(result)


# Layers


@dataclass
class _Layer:
    origin: str
    values: dict[str, Any] = dataclasses.field(default_factory=dict)
    checks: tuple[CheckConfig, ...] | None = None
    backends: dict[str, dict[str, Any]] = dataclasses.field(default_factory=dict)
    # Project layer only: the allow entries in force below it (defaults and
    # global file). Entries the project lists from these allow nothing new.
    allowed_below: tuple[str, ...] = ()
    # Project layer only: the always-confirm entries in force below it, for
    # marking allow entries the list overrides in the trust question.
    always_confirm_below: tuple[str, ...] = ()


def _file_layer(data: Mapping[str, Any], origin: str, *, project: bool) -> _Layer:
    layer = _Layer(origin)
    for section, table in data.items():
        if section == "backends":
            if not isinstance(table, dict):
                raise _wrong_type("backends", origin, "a table", table)
            for name, backend_table in table.items():
                if not isinstance(backend_table, dict):
                    raise _wrong_type(_key_path("backends", name), origin, "a table", backend_table)
                for key, value in backend_table.items():
                    layer.backends.setdefault(name, {})[key] = value
            continue
        if section == "checks":
            if isinstance(table, dict):
                raise ConfigError(f"{_OLD_CHECKS_TABLE} ({origin})")
            if not isinstance(table, list):
                raise _wrong_type(section, origin, "an array of tables", table)
            layer.checks = _parse_checks(table, origin)
            continue
        if section in _RETIRED_SECTIONS:
            continue
        keys = _SCHEMA.get(section)
        if keys is None:
            raise ConfigError(f"unknown key {_toml_key(section)} in {origin}")
        if not isinstance(table, dict):
            raise _wrong_type(section, origin, "a table", table)
        for key, value in table.items():
            dotted = f"{section}.{key}"
            if dotted in _RETIRED_KEYS:
                continue
            spec = keys.get(key)
            if spec is None:
                raise ConfigError(f"unknown key {_key_path(section, key)} in {origin}")
            if project and dotted in GLOBAL_ONLY_KEYS:
                raise ConfigError(_global_only(dotted, origin))
            layer.values[dotted] = _convert(dotted, spec, value, origin)
    return layer


def _global_only(dotted: str, origin: str) -> str:
    """The error for a global-only key in a project file.

    For a key the user's own layers may set as well (USER_LAYER_KEYS) it
    says where the key belongs.
    """
    text = f"key {dotted} is not accepted from {origin}"
    if dotted in USER_LAYER_KEYS:
        variable = "ULAK_" + dotted.replace(".", "_").upper()
        text += (
            f"; it is global only: set it in the global config.toml or with the environment "
            f"variable {variable}"
        )
    return text


def _env_layers(env: Mapping[str, str]) -> list[_Layer]:
    """One layer per ULAK_<SECTION>_<KEY> variable whose section is known.

    Other ULAK_ variables (ULAK_CONFIG_DIR, ULAK_COLOR, an API key variable)
    are not configuration keys and are ignored.
    """
    layers: list[_Layer] = []
    for name in sorted(env):
        if not name.startswith("ULAK_"):
            continue
        rest = name[len("ULAK_") :].lower()
        # The variable name is shown in messages and in `config show`.
        origin = f"env:{_escape_invisible(name)}"
        section = next((s for s in _SECTIONS_LONGEST_FIRST if rest.startswith(s + "_")), None)
        if section is None:
            if rest.startswith("checks_"):
                renamed = "ULAK_CHECK_OPTIONS_" + rest[len("checks_") :].upper()
                raise ConfigError(
                    f"{origin} is no longer used: the check options moved to "
                    f"[check_options]; set {_escape_invisible(renamed)}"
                )
            continue
        key = rest[len(section) + 1 :]
        dotted = f"{section}.{key}"
        if dotted in _RETIRED_KEYS:
            continue
        if dotted in GLOBAL_ONLY_KEYS and dotted not in USER_LAYER_KEYS:
            raise ConfigError(f"key {dotted} is not accepted from {origin}")
        spec = _SCHEMA[section].get(key)
        if spec is None:
            raise ConfigError(f"unknown key {_key_path(section, key)} in {origin}")
        layer = _Layer(origin)
        layer.values[dotted] = _parse_env_value(dotted, spec, env[name], origin)
        layers.append(layer)
    return layers


def _parse_env_value(dotted: str, spec: _Key, raw: str, origin: str) -> object:
    # The raw value never goes into an error message: it may be a secret.
    if spec.kind in ("str_list", "str_map"):
        raise ConfigError(
            f"key {dotted} cannot be set from {origin}: only scalar keys can be set "
            "from the environment"
        )
    value: object = raw
    if spec.kind == "int":
        try:
            value = int(raw.strip())
        except ValueError:
            raise ConfigError(
                f"wrong type for key {dotted} in {origin}: expected an integer"
            ) from None
    elif spec.kind == "bool":
        lowered = raw.strip().lower()
        if lowered in _ENV_TRUE:
            value = True
        elif lowered in _ENV_FALSE:
            value = False
        else:
            raise ConfigError(
                f"wrong type for key {dotted} in {origin}: expected a boolean "
                "(true, false, 1, 0, yes, no, on, off)"
            )
    return _convert(dotted, spec, value, origin)


def _cli_layer(cli: Mapping[str, Any]) -> _Layer:
    """Dotted keys from command line options; None values are not given."""
    layer = _Layer("cli")
    for dotted, value in cli.items():
        if value is None:
            continue
        if dotted in GLOBAL_ONLY_KEYS and dotted not in USER_LAYER_KEYS:
            raise ConfigError(f"key {dotted} is not accepted from cli")
        parts = dotted.split(".")
        if parts[0] == "backends" and len(parts) == 3 and all(parts):
            layer.backends.setdefault(parts[1], {})[parts[2]] = value
            continue
        spec = _SCHEMA.get(parts[0], {}).get(parts[1]) if len(parts) == 2 else None
        if spec is None:
            raise ConfigError(f"unknown key {_escape_invisible(dotted)} in cli")
        layer.values[dotted] = _convert(dotted, spec, value, "cli")
    return layer


# Trust


def _root_key(root: Path) -> str:
    # normcase: one approval per directory on case-insensitive Windows paths.
    return os.path.normcase(str(root.resolve()))


def _store_path(global_dir: Path) -> Path:
    return global_dir / TRUST_FILE


def _read_store(global_dir: Path) -> tuple[dict[str, dict[str, Any]], str | None]:
    """Approvals keyed by root key, and a warning when the file is unusable.

    An entry holds `root`, `sha256`, `approved_at` and `weakened`: the
    safety-weakening values the question showed, as `key = value` lines.
    An entry without a usable `weakened` list approved
    none.
    """
    path = _store_path(global_dir)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}, None
    except (OSError, UnicodeDecodeError) as error:
        return {}, f"ignored {path}: cannot read it ({error})"
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return {}, f"ignored {path}: not valid JSON"
    approvals = data.get("approvals") if isinstance(data, dict) else None
    if not isinstance(approvals, dict):
        return {}, f"ignored {path}: unexpected content"
    result: dict[str, dict[str, Any]] = {}
    for key, entry in approvals.items():
        if (
            isinstance(entry, dict)
            and all(isinstance(entry.get(name), str) for name in ("root", "sha256"))
            and isinstance(entry.get("approved_at", ""), str)
        ):
            weakened = entry.get("weakened", [])
            if not isinstance(weakened, list) or not all(isinstance(w, str) for w in weakened):
                weakened = []
            result[key] = {
                "root": entry["root"],
                "sha256": entry["sha256"],
                "approved_at": entry.get("approved_at", ""),
                "weakened": weakened,
            }
    return result, None


def _write_store(global_dir: Path, approvals: Mapping[str, Mapping[str, Any]]) -> None:
    """Write trusted.json through the retrying atomic replace helper.

    Mode 0600 where the platform has file modes. Raises OSError or
    fileops.FileOpError (a read-only, locked or access-denied target).
    """
    global_dir.mkdir(parents=True, exist_ok=True)
    text = json.dumps({"version": 1, "approvals": approvals}, indent=2, sort_keys=True) + "\n"
    fileops.atomic_write_bytes(_store_path(global_dir), text.encode("utf-8"), mode=0o600)


def _write_problem(error: OSError | fileops.FileOpError) -> str:
    if isinstance(error, fileops.FileOpError):
        return f"{error}. {error.hint}" if error.hint else str(error)
    return str(error)


def _store_approval(global_dir: Path, root: Path, digest: str, shown: Sequence[str]) -> None:
    approvals, _ = _read_store(global_dir)
    approvals[_root_key(root)] = {
        "root": str(root.resolve()),
        "sha256": digest,
        "approved_at": datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds"),
        "weakened": list(shown),
    }
    _write_store(global_dir, approvals)


@dataclass(frozen=True)
class _Weakened:
    """A project value less safe than the value below it."""

    dotted: str
    value: Any
    below: Any

    @property
    def line(self) -> str:
        """`key = value`, as trusted.json stores what an approval showed."""
        return f"{self.dotted} = {format_toml_value(self.value)}"


def _weakened(layer: _Layer, below: Mapping[str, Any]) -> list[_Weakened]:
    """The project values that weaken a safety default, in `SAFETY_KEYS` order."""
    found: dict[str, _Weakened] = {}
    for dotted, value in layer.values.items():
        old = below[dotted]
        if dotted in _SAFE_WHEN_TRUE:
            weak = old is True and value is False
        elif dotted in _SAFE_WHEN_LOWER:
            weak = value > old
        elif dotted in _SAFE_WHEN_UNCHANGED:
            weak = value != old
        elif dotted in _SAFE_WHEN_FEWER:
            weak = any(entry not in old for entry in value)
        elif dotted in _SAFE_WHEN_MORE:
            # A new "!" entry undoes one below it (gitignore syntax) even
            # when every old entry is still in the list.
            weak = any(entry not in value for entry in old) or any(
                isinstance(entry, str) and entry.startswith("!") and entry not in old
                for entry in value
            )
        else:
            continue
        if weak:
            found[dotted] = _Weakened(dotted, value, old)
    return [found[dotted] for dotted in SAFETY_KEYS if dotted in found]


def _asked_again(
    name: str, stored: Mapping[str, Any] | None, digest: str, weakened: Sequence[_Weakened]
) -> str:
    """Why the question comes back for a stored approval; "" for a first question."""
    if stored is None:
        return ""
    if stored.get("by") == "ulak":
        return f"{name} was changed outside ulak"
    when = _escape_invisible(str(stored["approved_at"])) or "an earlier run"
    if stored["sha256"] != digest:
        return (
            f"{name} changed since you approved it on {when}; "
            "any change to the file asks again"
        )
    new = [item.line for item in weakened if item.line not in stored["weakened"]]
    return (
        f"{name} is unchanged since you approved it on {when}, but with the global file "
        f"as it is now it also weakens: {', '.join(_escape_invisible(line) for line in new)}"
    )


def _trust_prompt(
    path: Path, layer: _Layer, weakened: Sequence[_Weakened], reason: str = ""
) -> str:
    # Names, commands, entries and values come from a file that may arrive
    # with a clone. They are shown as TOML strings, which escape control,
    # format and bidi characters, so a carriage return or an ANSI sequence
    # cannot hide the command that runs or fake another line.
    lines = [reason] if reason else []
    lines.append(
        f"{_escape_invisible(str(path))} asks for commands and settings"
        " that run code or weaken a safety default:"
    )
    for check in layer.checks or ():
        lines.append(f"  check {_toml_string(check.name)}: {_toml_string(check.cmd)}")
    # D 10.2: the always-confirm list wins over [commands] allow. The
    # question marks an entry it overrides, for every command the entry
    # matches or for some of them, with the list the approved file
    # puts in force. The mark quotes an always-confirm entry, which may come
    # from the same file, so it is escaped too.
    always = layer.values.get("commands.always_confirm", layer.always_confirm_below)
    for entry in _new_allow(layer):
        line = f"  allow without asking: {_toml_string(entry)}"
        note = CommandPolicy((), always, set()).allow_entry_note(entry)
        if note is not None:
            line += f"    ({_escape_invisible(note)})"
        lines.append(line)
    for item in weakened:
        old = format_toml_value(item.below)
        lines.append(f"  {item.line}    (without this file: {old})")
    lines.append(
        "Use them in this repository? A yes is stored, and ulak asks again only when the "
        "file changes; after a no, ulak asks again next time."
    )
    return "\n".join(lines)


def _plural(count: int, word: str, plural: str) -> str:
    return f"{count} {word if count == 1 else plural}"


def _global_layers(global_dir: Path | None) -> list[_Layer]:
    """The global file's layer, or none when there is no global file."""
    if global_dir is None:
        return []
    global_path = global_dir / GLOBAL_FILE
    origin = f"global:{global_path}"
    data = _read_file(global_path, origin)
    if data is None:
        return []
    return [_file_layer(_parse_toml(data, origin), origin, project=False)]


def _project_layer(
    path: Path, origin: str, below_layers: Sequence[_Layer], warnings: list[str]
) -> tuple[_Layer, str, list[_Weakened]] | None:
    """A project's layer, its file's hash and the values it weakens; None without a file."""
    data = _read_file(path, origin)
    if data is None:
        return None
    tables = _parse_toml(data, origin)
    if origin.startswith(SETTINGS_ORIGIN):
        tables.pop(SETTINGS_TABLE, None)
        for dotted in sorted(GLOBAL_ONLY_KEYS):
            section, key = dotted.split(".")
            table = tables.get(section)
            if isinstance(table, dict) and key in table:
                del table[key]
                warnings.append(f"ignored {dotted} in {path.name}: it belongs in config.toml")
    layer = _file_layer(tables, origin, project=True)
    below = _defaults()
    for lower in below_layers:
        below.update(lower.values)
    allowed = below.get("commands.allow", ())
    layer.allowed_below = tuple(allowed) if isinstance(allowed, (tuple, list)) else ()
    always = below.get("commands.always_confirm", ())
    layer.always_confirm_below = tuple(always) if isinstance(always, (tuple, list)) else ()
    return layer, hashlib.sha256(data).hexdigest(), _weakened(layer, below)


def _new_allow(layer: _Layer) -> list[str]:
    """The project's allow entries that are not in force without the file anyway."""
    below = {" ".join(entry.split()) for entry in layer.allowed_below}
    return [
        entry
        for entry in layer.values.get("commands.allow", ())
        if " ".join(entry.split()) not in below
    ]


def _needs_approval(layer: _Layer, weakened: Sequence[_Weakened]) -> bool:
    return bool(layer.checks or _new_allow(layer) or weakened)


def _covers(stored: Mapping[str, Any] | None, digest: str, weakened: Sequence[_Weakened]) -> bool:
    # The hash covers the file, the stored lines cover what weakened at
    # approval time: after a change of the global file the same file can
    # weaken a value the question never showed, so it asks again.
    return (
        stored is not None
        and stored["sha256"] == digest
        and all(item.line in stored["weakened"] for item in weakened)
    )


class _Approvals:
    """Where the approval of a project file is kept: by folder, or by project."""

    def __init__(self, global_dir: Path | None, root: Path, settings: Path | None) -> None:
        self.global_dir = global_dir
        self.root = root
        self.settings = settings
        self.path = root / PROJECT_FILE if settings is None else settings

    @property
    def where(self) -> Path:
        assert self.global_dir is not None
        return settings_hashes(self.global_dir) if self.settings else _store_path(self.global_dir)

    def read(self, warnings: list[str]) -> Mapping[str, Any] | None:
        if self.global_dir is None:
            return None
        if self.settings is not None:
            found = read_json(self.where).get(self.settings.stem)
            if not isinstance(found, dict) or not isinstance(found.get("sha256"), str):
                return None
            return {"approved_at": "", "weakened": [], **found}
        approvals, problem = _read_store(self.global_dir)
        if problem is not None:
            warnings.append(problem)
        return approvals.get(_root_key(self.root))

    def covers(
        self, stored: Mapping[str, Any] | None, digest: str, weakened: Sequence[_Weakened]
    ) -> bool:
        if stored is not None and self.settings is not None and stored.get("by") == "ulak":
            return bool(stored["sha256"] == digest)
        return _covers(stored, digest, weakened)

    def store(self, digest: str, shown: Sequence[str]) -> None:
        assert self.global_dir is not None
        if self.settings is None:
            _store_approval(self.global_dir, self.root, digest, shown)
        else:
            store_settings_hash(self.global_dir, self.settings.stem, digest, shown)


def settings_hashes(home: Path) -> Path:
    """The hashes of the project settings that ulak wrote or the user approved."""
    return home / "state" / "settings-sha.json"


def store_settings_hash(
    home: Path, slug: str, digest: str | None, shown: Sequence[str] | None = None
) -> None:
    """Keep the hash of a settings file, as approved with `shown` or as written by ulak.

    With `digest` None the entry goes.
    """
    path = settings_hashes(home)
    data = {name: value for name, value in read_json(path).items() if name != slug}
    if digest is not None:
        at = datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds")
        entry: dict[str, Any] = {"sha256": digest, "approved_at": at}
        data[slug] = {**entry, **({"by": "ulak"} if shown is None else {"weakened": list(shown)})}
    write_json(path, data)


def _apply_trust(
    layer: _Layer,
    approvals: _Approvals,
    digest: str,
    confirm: Callable[[str], bool | None] | None,
    warnings: list[str],
    weakened: Sequence[_Weakened],
) -> bool:
    """Keep or drop the project's checks, allow entries and weakened values: whether they stay."""
    checks = layer.checks or ()
    allow = _new_allow(layer)
    if not _needs_approval(layer, weakened):
        return True
    name = approvals.path.name
    stored = approvals.read(warnings)
    approved = approvals.covers(stored, digest, weakened)
    reason = "" if approved else _asked_again(name, stored, digest, weakened)
    prompt = _trust_prompt(approvals.path, layer, weakened, reason)
    if not approved and confirm is not None and confirm(prompt) is True:
        approved = True
        if approvals.global_dir is None:
            warnings.append(f"approval of {name} applies to this run only: no global directory")
        else:
            try:
                approvals.store(digest, [item.line for item in weakened])
            except (OSError, fileops.FileOpError) as error:
                warnings.append(
                    f"approval of {name} applies to this run only: cannot write "
                    f"{approvals.where} ({_write_problem(error)})"
                )
    if approved:
        return True
    parts = []
    if checks:
        parts.append(_plural(len(checks), "check", "checks"))
    if allow:
        parts.append(_plural(len(allow), "allow entry", "allow entries"))
    if weakened:
        names = ", ".join(item.dotted for item in weakened)
        parts.append(f"the key{'s' if len(weakened) != 1 else ''} {names}")
    listed = parts[-1] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]
    warnings.append(
        f"{name}: {listed} not approved and ignored; "
        "they are used once you approve them when ulak asks"
    )
    layer.checks = None
    layer.values.pop("commands.allow", None)
    for item in weakened:
        layer.values.pop(item.dotted, None)
    return False


# Loading


def _defaults() -> dict[str, Any]:
    values: dict[str, Any] = {}
    for section, keys in _SCHEMA.items():
        for key, spec in keys.items():
            default = spec.default
            if spec.kind == "str_map":
                default = MappingProxyType(dict(default))
            values[f"{section}.{key}"] = default
    return values


def load_config(
    root: Path | None,
    *,
    global_dir: Path | None,
    env: Mapping[str, str],
    cli: Mapping[str, Any],
    confirm: Callable[[str], bool | None] | None,
    settings: Path | None = None,
) -> Config:
    """Merge defaults, global file, project file, environment and cli.

    `settings`: the settings of the folder's project in memory, which are read
    instead of its ulak.toml.


    root None means no project file; global_dir None means no global file
    and no stored approvals. confirm is asked (once) when the project file
    holds checks, allow entries or safety-weakening values
    that trusted.json does not approve; True approves and stores the
    file's hash, anything else drops them, so the values below the project
    file apply.
    """
    warnings: list[str] = []
    layers = _global_layers(global_dir)
    project_trusted = True
    if root is not None:
        path = root / PROJECT_FILE if settings is None else settings
        origin = PROJECT_ORIGIN if settings is None else f"{SETTINGS_ORIGIN}{settings.name}"
        project = _project_layer(path, origin, layers, warnings)
        if project is not None:
            layer, digest, weakened = project
            approvals = _Approvals(global_dir, root, settings)
            project_trusted = _apply_trust(layer, approvals, digest, confirm, warnings, weakened)
            layers.append(layer)
    layers.extend(_env_layers(env))
    layers.append(_cli_layer(cli))

    values = _defaults()
    origins = dict.fromkeys(values, "default")
    origins["checks"] = "default"
    checks: tuple[CheckConfig, ...] = ()
    backends: dict[str, dict[str, Any]] = {}
    for layer in layers:
        for dotted, value in layer.values.items():
            values[dotted] = value
            origins[dotted] = layer.origin
        if layer.checks is not None:
            checks = layer.checks
            origins["checks"] = layer.origin
        for name, table in layer.backends.items():
            target = backends.setdefault(name, {})
            for key, value in table.items():
                target[key] = value
                origins[f"backends.{name}.{key}"] = layer.origin

    sections = {
        section: cls(
            **{field.name: values[f"{section}.{field.name}"] for field in dataclasses.fields(cls)}
        )
        for section, cls in _SECTION_TYPES.items()
    }
    return Config(
        core=sections["core"],
        context=sections["context"],
        files=sections["files"],
        apply=sections["apply"],
        commands=sections["commands"],
        checks_options=sections["check_options"],
        checks=checks,
        auto=sections["auto"],
        redact=sections["redact"],
        memory=sections["memory"],
        backends=MappingProxyType(
            {name: MappingProxyType(table) for name, table in backends.items()}
        ),
        origins=MappingProxyType(origins),
        project_trusted=project_trusted,
        warnings=tuple(warnings),
    )


@dataclass(frozen=True)
class Offered:
    """What a folder's ulak.toml has to give to the settings of its project."""

    digest: str
    # Keys and `checks` that were not approved.
    dropped: tuple[str, ...]
    warnings: tuple[str, ...]


def offer_project_file(
    root: Path, global_dir: Path, confirm: Callable[[str], bool | None] | None
) -> Offered | None:
    """Ask, where that is needed, what may be taken over from ulak.toml; None without one.

    Raises ConfigError for a file that cannot be used.
    """
    warnings: list[str] = []
    found = _project_layer(
        root / PROJECT_FILE, PROJECT_ORIGIN, _global_layers(global_dir), warnings
    )
    if found is None:
        return None
    layer, digest, weakened = found
    before = {*layer.values, *(("checks",) if layer.checks else ())}
    _apply_trust(
        layer, _Approvals(global_dir, root, None), digest, confirm, warnings, weakened
    )
    left = {*layer.values, *(("checks",) if layer.checks else ())}
    return Offered(digest, tuple(sorted(before - left)), tuple(warnings))


# TOML text


_BARE_KEY = re.compile(r"[A-Za-z0-9_-]+\Z")


def format_toml_value(value: object) -> str:
    """Render a value as a single-line TOML value (inline tables and arrays)."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if math.isnan(value):
            return "nan"
        if math.isinf(value):
            return "inf" if value > 0 else "-inf"
        return repr(value)
    if isinstance(value, str):
        return _toml_string(value)
    if isinstance(value, Mapping):
        if not value:
            return "{}"
        items = ", ".join(f"{_toml_key(str(k))} = {format_toml_value(v)}" for k, v in value.items())
        return "{ " + items + " }"
    if isinstance(value, Sequence):
        return "[" + ", ".join(format_toml_value(item) for item in value) + "]"
    if isinstance(value, datetime.date | datetime.time):
        return value.isoformat()
    return _toml_string(str(value))


def _toml_key(key: str) -> str:
    return key if _BARE_KEY.match(key) else _toml_string(key)


def _key_path(*parts: str) -> str:
    """A TOML dotted key; parts that are not bare keys are quoted and escaped."""
    return ".".join(_toml_key(part) for part in parts)


_TOML_ESCAPES = {
    '"': '\\"',
    "\\": "\\\\",
    "\b": "\\b",
    "\t": "\\t",
    "\n": "\\n",
    "\f": "\\f",
    "\r": "\\r",
}


def _is_invisible(char: str) -> bool:
    # Control (C0, DEL, C1), format (bidi overrides and isolates, zero
    # width), surrogate, private use and unassigned characters, and the
    # line and paragraph separators.
    category = unicodedata.category(char)
    return category[0] == "C" or category in ("Zl", "Zp")


def _unicode_escape(char: str) -> str:
    code = ord(char)
    return f"\\u{code:04x}" if code <= 0xFFFF else f"\\U{code:08x}"


def _escape_invisible(text: str) -> str:
    """Replace characters that a terminal would act on or not show."""
    return "".join(_unicode_escape(char) if _is_invisible(char) else char for char in text)


def _toml_string(text: str) -> str:
    """A TOML basic string in which every invisible character is escaped."""
    parts = []
    for char in text:
        escape = _TOML_ESCAPES.get(char)
        if escape is None and _is_invisible(char):
            escape = _unicode_escape(char)
        parts.append(char if escape is None else escape)
    return '"' + "".join(parts) + '"'

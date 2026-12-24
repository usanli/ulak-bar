"""Backend discovery and loading (DESIGN.md section 5.5, ADR 0004).

Backends are discovered, not registered: every subpackage of
`ulak.backends` and every plugin module named in `[core] plugins` that
exposes a module-level `SPEC: BackendSpec` is a backend. The core calls
only `available` and `load`; it never imports a backend package.
`defaults` returns each backend's `DEFAULTS` table for `ulak config show`
(DESIGN.md 5.5), which may not import a backend package either.

Discovery uses `pkgutil.iter_modules` over this package's `__path__`, which
works for a source checkout and inside the zipapp (zipimport) alike.
"""

from __future__ import annotations

import importlib
import pkgutil
from collections.abc import Mapping, Sequence
from types import MappingProxyType, ModuleType
from typing import TYPE_CHECKING, Any

from ulak.backends.base import BackendSpec
from ulak.core.types import ConfigError

if TYPE_CHECKING:
    from ulak.backends.base import Backend
    from ulak.core.config import Config

__all__ = ["available", "defaults", "load", "merge_options"]


def _builtin_modules() -> list[ModuleType]:
    modules = []
    for info in sorted(pkgutil.iter_modules(__path__), key=lambda info: info.name):
        if not info.ispkg:
            continue  # base.py and other plain modules are not backends
        modules.append(importlib.import_module(f"{__name__}.{info.name}"))
    return modules


def _plugin_module(name: str) -> ModuleType:
    # Same rule and wording as the tool registry (ulak/tools/__init__.py): any
    # failure while importing third-party code is a configuration problem.
    try:
        return importlib.import_module(name)
    except Exception as error:
        raise ConfigError(
            f"[core] plugins: cannot import {name}: {type(error).__name__}: {error}"
        ) from error


def _discovered(plugins: Sequence[str]) -> list[tuple[BackendSpec, ModuleType]]:
    """Every backend SPEC with the module that defines it, in the order of `available`."""
    found: list[tuple[BackendSpec, ModuleType]] = []
    owners: dict[str, str] = {}
    sources = [(module, False) for module in _builtin_modules()]
    # A plugin listed more than once is read once, at its first position;
    # ToolRegistry.discover applies the same rule.
    sources.extend((_plugin_module(name), True) for name in dict.fromkeys(plugins))
    for module, is_plugin in sources:
        spec = getattr(module, "SPEC", None)
        if spec is None:
            continue
        if not isinstance(spec, BackendSpec):
            raise ConfigError(f"SPEC in module {module.__name__!r} is not a BackendSpec")
        if spec.name in owners:
            if owners[spec.name] == module.__name__:
                continue  # one module reached twice, e.g. a built-in also listed as a plugin
            kind = "plugin " if is_plugin else ""
            raise ConfigError(
                f"backend name {spec.name!r} is defined by {owners[spec.name]!r} "
                f"and by {kind}{module.__name__!r}"
            )
        owners[spec.name] = module.__name__
        found.append((spec, module))
    return found


def available(plugins: Sequence[str] = ()) -> list[BackendSpec]:
    """Scan ulak.backends.* and the plugin modules for a module-level SPEC.

    Built-in backends come first, sorted by name, then plugin backends in
    the order of `plugins`; a name listed twice counts once. A plugin module
    without `SPEC` (for example one exposing only `TOOLS`) is skipped. A
    plugin that cannot be imported, a
    `SPEC` that is not a BackendSpec and two backends with the same name
    raise ConfigError.
    """
    return [spec for spec, _module in _discovered(plugins)]


def defaults(plugins: Sequence[str] = ()) -> dict[str, Mapping[str, Any]]:
    """The `DEFAULTS` table of every backend that `available(plugins)` finds, by name.

    In the order of `available`. Each table is a read-only copy; a backend
    module without `DEFAULTS` has an empty table. A `DEFAULTS` that is not a
    mapping raises ConfigError, as do the discovery errors of `available`.
    For display (`ulak config show`, DESIGN.md 5.5); factories keep calling
    `merge_options` with their own table.
    """
    tables: dict[str, Mapping[str, Any]] = {}
    for spec, module in _discovered(plugins):
        table = getattr(module, "DEFAULTS", None)
        if table is None:
            table = {}
        if not isinstance(table, Mapping):
            raise ConfigError(f"DEFAULTS in module {module.__name__!r} is not a mapping")
        tables[spec.name] = MappingProxyType(dict(table))
    return tables


def load(name: str, config: Config) -> Backend:
    """available(config.core.plugins) lookup by name, then SPEC.factory(config).

    Unknown names raise ConfigError listing the available ones.
    """
    from ulak.core.licensing import get_license_gate

    get_license_gate().require_backend(name)
    specs = available(config.core.plugins)
    for spec in specs:
        if spec.name == name:
            return spec.factory(config)
    raise ConfigError(unknown_backend_message(name, specs))


# Backends DESIGN.md section 15 describes that later milestones deliver.
# Empty since M3.3: every backend of section 15 is in this build.
PLANNED_BACKENDS: tuple[str, ...] = ()


def unknown_backend_message(name: str, specs: Sequence[BackendSpec]) -> str:
    """The error for a backend name that no discovered backend has."""
    names = ", ".join(sorted(spec.name for spec in specs))
    text = f"unknown backend {name!r}; available backends: {names}"
    if name in PLANNED_BACKENDS:
        text += f" ({name} is planned for a later release and not in this one)"
    return text


def _type_matches(default: Any, value: Any) -> bool:
    if default is None:
        return True
    if isinstance(default, bool):
        return isinstance(value, bool)
    if isinstance(default, int):
        return isinstance(value, int) and not isinstance(value, bool)
    if isinstance(default, float):
        return isinstance(value, int | float) and not isinstance(value, bool)
    if isinstance(default, str):
        return isinstance(value, str)
    if isinstance(default, list | tuple):
        return isinstance(value, list | tuple)
    if isinstance(default, Mapping):
        return isinstance(value, Mapping)
    return isinstance(value, type(default))


def _type_label(value: Any) -> str:
    if isinstance(value, bool):
        return "a boolean"
    if isinstance(value, int):
        return "an integer"
    if isinstance(value, float):
        return "a number"
    if isinstance(value, str):
        return "a string"
    if isinstance(value, list | tuple):
        return "an array"
    if isinstance(value, Mapping):
        return "a table"
    return type(value).__name__


def merge_options(name: str, defaults: Mapping[str, Any], config: Config) -> dict[str, Any]:
    """DEFAULTS of backend `name` merged with its raw `[backends.<name>]` table.

    Backend factories call this. A key that is not in `defaults`, or a value
    whose type differs from the default's, raises ConfigError naming the
    dotted key and where it was set.
    """
    options = dict(defaults)
    table = config.backends.get(name, {})
    for key, value in table.items():
        dotted = f"backends.{name}.{key}"
        origin = config.origins.get(dotted, "configuration")
        if key not in defaults:
            known = ", ".join(sorted(defaults)) or "none"
            raise ConfigError(f"unknown key {dotted} in {origin}; known keys: {known}")
        if not _type_matches(defaults[key], value):
            raise ConfigError(
                f"wrong type for key {dotted} in {origin}: expected "
                f"{_type_label(defaults[key])}, got {_type_label(value)}"
            )
        options[key] = value
    return options

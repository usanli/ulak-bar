"""Saved connection profiles: how ulak reaches the model (ADR 0033).

A profile is a named way to reach a model: the clipboard relay to a web
chat, or one of the API backends (OpenAI, an OpenAI-compatible server,
Azure OpenAI, the Microsoft 365 Copilot Chat API). The shell's first run
asks for one and `/backend` switches, sets one up again or goes back to
the clipboard.

Two files in the global configuration directory, both written only
after the user confirmed a choice:

- `profiles.json`: `{"version": 1, "active": "<name>", "profiles":
  {"<name>": {"kind": "...", "settings": {...}}}}`. No secret: the
  settings are the backend keys of `KIND_SETTINGS` (a base URL, a
  model, a tenant id).
- `profile-keys.bin`: the API keys, `{"<name>": "<key>"}` as JSON,
  protected at rest by `ulak.platform.secretstore` (DPAPI in user scope
  on Windows, file mode 0600 elsewhere), as the Chat API token cache is.

The active profile is a configuration layer of its own (`config_layer`),
above the project file and below the environment and the command line:
the way to reach the model is the user's choice, not the repository's.
A key is never part of the configuration: the openai backend reads the
variable `api_key_env` names first and only when that is empty the key
stored for the active profile (`stored_key`). Keys never appear in
messages, logs or `ulak config show`.

Reading is lenient: a missing, unreadable or malformed file means no
profile, and the configuration is what it was before profiles existed.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ulak.platform import fileops, secretstore

__all__ = [
    "CLIPBOARD",
    "KEYS_FILE",
    "KINDS",
    "KIND_BACKEND",
    "KIND_LABELS",
    "KIND_SETTINGS",
    "PROFILES_FILE",
    "Profile",
    "ProfileError",
    "ProfileStore",
    "valid_name",
]

PROFILES_FILE = "profiles.json"
KEYS_FILE = "profile-keys.bin"
VERSION = 1

# The clipboard relay is a profile without settings, always available.
CLIPBOARD = "clipboard"

KINDS: tuple[str, ...] = ("clipboard", "openai", "openai-compatible", "azure", "m365copilot")
KIND_BACKEND: Mapping[str, str] = {
    "clipboard": "clipboard",
    "openai": "openai",
    "openai-compatible": "openai",
    "azure": "openai",
    "m365copilot": "m365copilot",
}
KIND_LABELS: Mapping[str, str] = {
    "clipboard": "Clipboard relay",
    "openai": "OpenAI API",
    "openai-compatible": "OpenAI-compatible API",
    "azure": "Azure OpenAI",
    "m365copilot": "Microsoft 365 Copilot Chat API",
}
# The backend keys a profile of each kind may set (under its backend's table).
KIND_SETTINGS: Mapping[str, tuple[str, ...]] = {
    "clipboard": (),
    "openai": ("base_url", "flavor", "model"),
    "openai-compatible": ("base_url", "flavor", "model"),
    "azure": ("base_url", "flavor", "deployment", "api_version", "model"),
    "m365copilot": ("tenant_id", "client_id"),
}
# Whether a kind uses an API key.
KIND_KEYED: Mapping[str, bool] = {
    "clipboard": False,
    "openai": True,
    "openai-compatible": True,
    "azure": True,
    "m365copilot": False,
}

_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")


class ProfileError(Exception):
    """A profile cannot be saved: a bad name, kind or setting, or a write failed."""


def valid_name(name: str) -> bool:
    """1 to 32 of a-z, 0-9, `-` and `_`, starting with a letter or digit."""
    return bool(_NAME.fullmatch(name))


@dataclass(frozen=True)
class Profile:
    """One saved way to reach the model; `has_key` says whether a key is stored."""

    name: str
    kind: str
    settings: Mapping[str, str] = field(default_factory=dict)
    has_key: bool = False

    @property
    def backend(self) -> str:
        return KIND_BACKEND[self.kind]

    @property
    def label(self) -> str:
        return KIND_LABELS[self.kind]

    @property
    def keyed(self) -> bool:
        return KIND_KEYED[self.kind]

    def summary(self) -> str:
        """One line for a picker: the kind and what tells two profiles apart."""
        parts = [self.label]
        for key in ("model", "deployment", "base_url", "tenant_id"):
            value = self.settings.get(key, "")
            if value:
                parts.append(value)
                break
        if self.keyed:
            parts.append("key stored" if self.has_key else "no key stored")
        return ", ".join(parts)


@dataclass(frozen=True)
class _State:
    active: str | None
    profiles: Mapping[str, Mapping[str, Any]]


class ProfileStore:
    """The two profile files in `global_dir` (None: nothing is read or written)."""

    def __init__(self, global_dir: Path | None) -> None:
        self.global_dir = global_dir

    @property
    def path(self) -> Path | None:
        return None if self.global_dir is None else self.global_dir / PROFILES_FILE

    @property
    def keys_path(self) -> Path | None:
        return None if self.global_dir is None else self.global_dir / KEYS_FILE

    # Reading

    def exists(self) -> bool:
        """Whether a choice was ever stored (the shell's first run asks until then)."""
        path = self.path
        return path is not None and path.is_file()

    def _state(self) -> _State:
        path = self.path
        if path is None:
            return _State(None, {})
        try:
            data = json.loads(path.read_bytes().decode("utf-8"))
        except (OSError, ValueError):
            return _State(None, {})
        if not isinstance(data, dict) or data.get("version") != VERSION:
            return _State(None, {})
        raw = data.get("profiles")
        profiles: dict[str, Mapping[str, Any]] = {}
        if isinstance(raw, dict):
            for name, entry in raw.items():
                if (
                    isinstance(name, str)
                    and valid_name(name)
                    and name != CLIPBOARD
                    and isinstance(entry, dict)
                    and entry.get("kind") in KINDS
                    and entry.get("kind") != "clipboard"
                    and isinstance(entry.get("settings", {}), dict)
                ):
                    profiles[name] = entry
        active = data.get("active")
        if not isinstance(active, str) or (active != CLIPBOARD and active not in profiles):
            active = None
        return _State(active, profiles)

    def _keys(self) -> dict[str, str]:
        path = self.keys_path
        if path is None or not path.is_file():
            return {}
        try:
            data = json.loads(secretstore.read_protected(path).decode("utf-8"))
        except (OSError, ValueError, secretstore.SecretStoreError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {name: key for name, key in data.items() if isinstance(key, str) and key}

    def active(self) -> str | None:
        """The active profile's name (`clipboard` for the relay), or None when none was chosen."""
        return self._state().active

    def profiles(self) -> list[Profile]:
        """The saved API profiles in name order (the clipboard relay is not one of them)."""
        state = self._state()
        keys = self._keys()
        out: list[Profile] = []
        for name in sorted(state.profiles):
            entry = state.profiles[name]
            kind = entry["kind"]
            settings = {
                key: value
                for key, value in entry.get("settings", {}).items()
                if key in KIND_SETTINGS[kind] and isinstance(value, str)
            }
            out.append(Profile(name, kind, settings, has_key=name in keys))
        return out

    def get(self, name: str) -> Profile | None:
        return next((item for item in self.profiles() if item.name == name), None)

    def stored_key(self, name: str | None) -> str:
        """The API key stored for profile `name` ("" when there is none)."""
        if not name or name == CLIPBOARD:
            return ""
        return self._keys().get(name, "")

    def config_layer(self) -> tuple[str, dict[str, Any], dict[str, dict[str, Any]]] | None:
        """(profile name, dotted values, backend tables) of the active profile, or None."""
        state = self._state()
        name = state.active
        if name is None:
            return None
        if name == CLIPBOARD:
            return name, {"core.backend": "clipboard"}, {}
        profile = self.get(name)
        if profile is None:
            return None
        return name, {"core.backend": profile.backend}, {profile.backend: dict(profile.settings)}

    # Writing

    def _write(self, active: str | None, profiles: Mapping[str, Mapping[str, Any]]) -> None:
        path = self.path
        if path is None:
            raise ProfileError("no global configuration directory to keep profiles in")
        data = {"version": VERSION, "active": active, "profiles": dict(profiles)}
        payload = (json.dumps(data, indent=2, sort_keys=True) + "\n").encode("utf-8")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fileops.atomic_write_bytes(path, payload)
        except (OSError, fileops.FileOpError) as error:
            raise ProfileError(f"cannot write {path}: {error}") from None

    def _write_keys(self, keys: Mapping[str, str]) -> None:
        path = self.keys_path
        if path is None:
            raise ProfileError("no global configuration directory to keep keys in")
        if not keys:
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            except OSError as error:
                raise ProfileError(f"cannot remove {path}: {error.strerror}") from None
            return
        payload = json.dumps(dict(keys), sort_keys=True).encode("utf-8")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            secretstore.write_protected(path, payload)
        except (OSError, fileops.FileOpError, secretstore.SecretStoreError) as error:
            # The message names the file, never the key.
            raise ProfileError(f"cannot write {path}: {type(error).__name__}") from None

    def save(self, profile: Profile, *, key: str | None = None, activate: bool = True) -> None:
        """Store `profile` (replacing one of the same name) and, when given, its key.

        `key` None keeps a stored key; "" removes it. With `activate` the
        profile becomes the active one.
        """
        if not valid_name(profile.name) or profile.name == CLIPBOARD:
            raise ProfileError(f"not a profile name: {profile.name!r}")
        if profile.kind not in KINDS or profile.kind == "clipboard":
            raise ProfileError(f"not a profile kind: {profile.kind!r}")
        unknown = set(profile.settings) - set(KIND_SETTINGS[profile.kind])
        if unknown:
            raise ProfileError(f"unknown settings for {profile.kind}: {sorted(unknown)}")
        state = self._state()
        profiles = dict(state.profiles)
        profiles[profile.name] = {"kind": profile.kind, "settings": dict(profile.settings)}
        if key is not None:
            keys = self._keys()
            if key.strip():
                keys[profile.name] = key.strip()
            else:
                keys.pop(profile.name, None)
            self._write_keys(keys)
        self._write(profile.name if activate else state.active, profiles)

    def activate(self, name: str) -> None:
        """Make `name` (a saved profile or `clipboard`) the active one."""
        state = self._state()
        if name != CLIPBOARD and name not in state.profiles:
            raise ProfileError(f"no saved profile named {name!r}")
        self._write(name, state.profiles)

    def remove(self, name: str) -> None:
        """Forget profile `name` and its key; the clipboard relay is active if it was."""
        state = self._state()
        if name not in state.profiles:
            raise ProfileError(f"no saved profile named {name!r}")
        profiles = {key: value for key, value in state.profiles.items() if key != name}
        keys = self._keys()
        if name in keys:
            del keys[name]
            self._write_keys(keys)
        active = CLIPBOARD if state.active == name else state.active
        self._write(active, profiles)

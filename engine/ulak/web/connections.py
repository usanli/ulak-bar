"""Connections of the gui session (ADR 0033): profiles and backend switching.

`ConnectionsMixin` lists the saved profiles (never a key), sets one up,
uses or removes one, and loads the configuration and backend again
through the caller's `rebuild`. `_profile_from` checks what the page
sent for a new connection as `connect.setup` does.
"""

from __future__ import annotations

import contextlib
from collections.abc import Mapping
from typing import Any

from ulak.cli.commands_session import ClipboardPoller, printable_error
from ulak.cli.connect import KIND_DESCRIPTIONS, OPENAI_URL, check_url, suggest_name
from ulak.cli.connect import describe as describe_profile
from ulak.cli.shell import _OPEN_TURN, _error_text, _turn, _with_approval
from ulak.core.profiles import (
    CLIPBOARD,
    KIND_BACKEND,
    KIND_LABELS,
    Profile,
    ProfileError,
    ProfileStore,
    valid_name,
)
from ulak.core.types import UlakError
from ulak.tools import ToolRegistry
from ulak.web.core import Loaded, SessionCore

# The API kinds a connection can be set up for, in the shell's order.
API_KINDS = ("openai", "openai-compatible", "azure", "m365copilot")
# The longest value of a connection setting the page may send.
MAX_SETTING = 2000


class ConnectionsMixin(SessionCore):
    """Saved connection profiles and switching the backend (ADR 0033)."""

    @property
    def switchable(self) -> bool:
        """Whether the page may change how ulak reaches the model."""
        return self.rebuild is not None and self.global_dir is not None

    def _no_stored_choice(self) -> bool:
        global_dir = self.global_dir
        if global_dir is None or (global_dir.exists() and not global_dir.is_dir()):
            # Nothing could be stored there: the configured backend stays.
            return False
        return not ProfileStore(global_dir).exists()

    def _active_profile(self) -> str | None:
        """The stored active profile when it is the backend in use, else `clipboard` or None.

        `--backend` or `ULAK_CORE_BACKEND` win over the stored profile; the
        page then shows the backend's name without a profile.
        """
        name = self.backend.spec.name
        if self.global_dir is not None:
            store = ProfileStore(self.global_dir)
            active = store.active()
            if active == CLIPBOARD:
                return CLIPBOARD if name == CLIPBOARD else None
            profile = store.get(active) if active else None
            if profile is not None and profile.backend == name:
                return profile.name
        return CLIPBOARD if name == CLIPBOARD else None

    def profiles(self) -> dict[str, Any]:
        """The saved connections for the page: names, kinds, settings, never a key."""
        saved: list[dict[str, Any]] = []
        if self.global_dir is not None:
            for profile in ProfileStore(self.global_dir).profiles():
                saved.append(
                    {
                        "name": profile.name,
                        "kind": profile.kind,
                        "label": profile.label,
                        "summary": profile.summary(),
                        "settings": dict(profile.settings),
                        "keyed": profile.keyed,
                        "has_key": profile.has_key,
                    }
                )
        kinds = [
            {
                "kind": kind,
                "label": KIND_LABELS[kind],
                "description": KIND_DESCRIPTIONS[kind],
                "fields": [
                    {"name": name, "label": label, "hint": hint}
                    for name, label, hint in _KIND_FIELDS[kind]
                ],
                "key": _KIND_KEY[kind],
            }
            for kind in API_KINDS
        ]
        with self.cond:
            active = self.profile
            first_run = self.first_run
        return {
            "available": self.switchable,
            "active": active,
            "backend": self.backend.spec.name,
            "first_run": self.switchable and first_run,
            "clipboard": {
                "label": KIND_LABELS[CLIPBOARD],
                "description": KIND_DESCRIPTIONS[CLIPBOARD],
            },
            "profiles": saved,
            "kinds": kinds,
        }

    def _can_switch(self) -> bool:
        if self.switchable:
            return True
        self.add(
            "error",
            "cannot switch the backend here: there is no global configuration directory to "
            "keep connections in; use the terminal shell's /backend",
        )
        return False

    def _may_leave(self, what: str) -> bool:
        """Whether the conversation may end for `what`; asks while a request is open."""
        machine = self._active()
        if machine is None or machine.state.state not in _OPEN_TURN:
            return True
        question = (
            f"request {_turn(machine)} is still open; {what} ends this conversation and "
            "leaves it unanswered; go on? [y/N]"
        )
        return self.io.choose(question) == "y"

    def _choice_stored(self) -> None:
        with self.cond:
            self.first_run = False
            self._changed()

    def _skip_connection(self) -> None:
        if not self.first_run:
            return
        self._choice_stored()
        self.add(
            "notice",
            f"kept the {self.backend.spec.name} backend for this run; the question comes back "
            "next time",
        )

    def _backend_pinned(self, wanted: str) -> bool:
        """Whether `--backend` or ULAK_CORE_BACKEND keep a backend other than `wanted`."""
        origin = self.config.origins.get("core.backend", "default")
        pinned = origin == "cli" or origin.startswith("env:")
        return pinned and wanted != self.backend.spec.name

    def _store_for_next_start(self, store: ProfileStore, name: str) -> None:
        """The choice of a switch that the command line overrides: kept for the next start.

        The backend in use does not change, so the conversation goes on.
        """
        self._choice_stored()
        self.add(
            "command",
            f"saved {describe_profile(store, name)} as the connection for the next start",
            command="backend",
        )
        self.add(
            "warning",
            f"warning: the {self.backend.spec.name} backend is still in use: --backend or "
            "ULAK_CORE_BACKEND wins over the connection; start ulak gui without it",
        )

    def _switch_in_place(self, name: str) -> bool:
        """While a request is open: run a `backend` command that ends nothing.

        True when the command was handled: it is refused, names the
        connection in use, or is overridden by the command line. False
        when it would switch the backend; the wait then pauses first.
        """
        if not self.switchable or self.global_dir is None:
            self._can_switch()
            return True
        store = ProfileStore(self.global_dir)
        wanted = name.strip().lower()
        if wanted == CLIPBOARD:
            backend = CLIPBOARD
        else:
            profile = store.get(wanted)
            if profile is None:
                self._use_profile(name)
                return True
            backend = profile.backend
        if wanted == self.profile or self._backend_pinned(backend):
            self._use_profile(name)
            return True
        return False

    def _use_profile(self, name: str) -> None:
        """`backend`: use a saved connection or the clipboard relay."""
        if not self._can_switch():
            return
        store = ProfileStore(self.global_dir)
        name = name.strip().lower()
        known = [CLIPBOARD, *(profile.name for profile in store.profiles())]
        if name not in known:
            self.add("error", f"unknown backend {name or '(none)'}; one of {', '.join(known)}")
            return
        chosen = store.get(name)
        wanted = CLIPBOARD if chosen is None else chosen.backend
        try:
            if name != self.profile and self._backend_pinned(wanted):
                store.activate(name)
                self._store_for_next_start(store, name)
                return
            if name == self.profile:
                first_run = self.first_run
                if store.active() != name:
                    store.activate(name)
                self._choice_stored()
                text = f"Backend: {describe_profile(store, name)}"
                if first_run:
                    self.add("command", text, command="backend")
                else:
                    self.add("notice", text)
                return
            if not self._may_leave("switching the backend"):
                return
            previous = store.active()
            store.activate(name)
        except ProfileError as error:
            self.add("error", str(error))
            return
        self._reload_backend(store, name, previous)

    def _setup_profile(self, payload: Mapping[str, Any]) -> None:
        """`backend_setup`: store a new connection (or one set up again) and use it."""
        if not self._can_switch():
            return
        store = ProfileStore(self.global_dir)
        try:
            profile, key = _profile_from(store, payload)
        except ProfileError as error:
            self.add("error", f"not saved: {error}")
            return
        pinned = self._backend_pinned(profile.backend)
        if not pinned and not self._may_leave("switching the backend"):
            return
        previous = store.active()
        try:
            store.save(profile, key=key)
        except ProfileError as error:
            self.add("error", f"not saved: {error}")
            return
        if pinned:
            self._store_for_next_start(store, profile.name)
            return
        self._reload_backend(store, profile.name, previous, new=True)

    def _remove_profile(self, name: str) -> None:
        """`backend_remove`: forget a saved connection and its key."""
        if not self._can_switch():
            return
        store = ProfileStore(self.global_dir)
        if store.get(name) is None:
            self.add("error", f"no saved connection named {name or '(none)'}")
            return
        question = f"Remove {name}? Its settings and stored key are deleted. [y/N]"
        if self.io.choose(question) != "y":
            return
        in_use = self.profile == name
        if in_use and not self._may_leave("removing the connection in use"):
            return
        try:
            store.remove(name)
        except ProfileError as error:
            self.add("error", str(error))
            return
        self.add("command", f"removed {name} and its stored key", command="backend")
        if in_use:
            self._reload_backend(store, CLIPBOARD, None)
        else:
            self.touch()

    def _reload_backend(
        self, store: ProfileStore, name: str, previous: str | None, *, new: bool = False
    ) -> None:
        """Load the configuration and backend of the profile just chosen; say what changed.

        The new backend is built first. When it cannot be built, the
        previous choice is put back and the backend in use and its open
        conversation stay as they are; the error is shown. Otherwise the
        open conversation ends (its backend is gone).
        """
        rebuild = self.rebuild
        assert rebuild is not None
        try:
            loaded = rebuild()
        except (UlakError, OSError) as error:
            self.add("error", printable_error(_error_text(error), self.config))
            if previous is not None and previous != name:
                with contextlib.suppress(ProfileError):
                    store.activate(previous)
                self.add("notice", f"kept {describe_profile(store, previous)}")
            self.touch()
            return
        if self._active() is not None:
            self._end("the backend changed")
        self._apply(loaded)
        self._choice_stored()
        self.add("command", "now using " + describe_profile(store, name), command="backend")
        for note in loaded.notes:
            self.add("warning" if note.startswith("warning:") else "notice", note)
        profile = store.get(name)
        wanted = CLIPBOARD if profile is None else profile.backend
        if wanted != self.backend.spec.name:
            self.add(
                "warning",
                f"warning: the {self.backend.spec.name} backend is still in use: --backend or "
                "ULAK_CORE_BACKEND wins over the connection; start ulak gui without it",
            )
            return
        if profile is not None and profile.kind == "m365copilot":
            self.add(
                "notice",
                "sign in once with `ulak auth login` in a terminal before the first message",
            )
        if new and profile is not None and KIND_BACKEND[profile.kind] == "openai":
            self._offer_probe()

    def _apply(self, loaded: Loaded) -> None:
        """Use a configuration and backend loaded again; the conversation has ended."""
        config = loaded.config
        if self.config.commands.approval == "ask" and config.commands.approval != "ask":
            # The page may have switched approval to ask; it never goes back to auto.
            config = _with_approval(config, "ask")
        clipboard = loaded.clipboard
        with self.cond:
            self.config = config
            self.backend = loaded.backend
            self.registry = ToolRegistry.discover(config.core.plugins)
            self.clipboard = clipboard
            self.poll_ms = loaded.poll_ms
            self.poller = ClipboardPoller(clipboard, self._read_failed) if clipboard else None
            self.watch_clipboard = self._watch_wanted and clipboard is not None
            self.read_error = None
            self.machine = None
            self.relay = None
            self.note = None
            self.profile = self._active_profile()
            self.chats_version += 1
            self._changed()

    def _offer_probe(self) -> None:
        """Offer one short test request to the API just set up (nothing is sent without yes)."""
        backend = self.backend
        probe = getattr(backend, "probe", None)
        description = getattr(backend, "probe_description", None)
        if not callable(probe) or not callable(description):
            return
        if self.io.choose(f"send one short test request now? {description()} [y/N]") != "y":
            return
        try:
            result = probe()
        except (UlakError, OSError) as error:
            self.add("error", "test request failed: " + printable_error(str(error), self.config))
            self.add("notice", "Backend sets it up again")
            return
        self.add("notice", f"test request: {result}")


# What the page asks for each API kind (the questions of `connect.setup`):
# (setting, label, hint).
_KIND_FIELDS: Mapping[str, tuple[tuple[str, str, str], ...]] = {
    "openai": (("model", "Model", "The model name as the OpenAI model list writes it."),),
    "openai-compatible": (
        (
            "base_url",
            "Base URL",
            (
                "The address requests go to, for example https://gateway.example.invalid/v1, "
                "or http://127.0.0.1:11434/v1 for Ollama."
            ),
        ),
        ("model", "Model", "The model name the server expects."),
    ),
    "azure": (
        (
            "base_url",
            "Resource URL",
            (
                "The address of the resource, for example "
                "https://<resource>.openai.azure.com/openai/v1."
            ),
        ),
        ("deployment", "Deployment", "The name of the model deployment in your Azure resource."),
    ),
    "m365copilot": (
        ("tenant_id", "Tenant id", "Your Microsoft Entra tenant id (a GUID)."),
        (
            "client_id",
            "Client id",
            (
                "The application (client) id your administrator registered for ulak "
                "(docs/m365-admin.md)."
            ),
        ),
    ),
}
# Whether a kind needs an API key: "required", "optional" or "none".
_KIND_KEY: Mapping[str, str] = {
    "openai": "required",
    "openai-compatible": "optional",
    "azure": "required",
    "m365copilot": "none",
}
_SETTING_WHAT = {
    "base_url": "the base URL",
    "deployment": "the deployment",
    "tenant_id": "the tenant id",
    "client_id": "the client id",
    "model": "a model name",
}


def _clean(value: Any, what: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ProfileError(f"{what} must be text")
    text = value.strip()
    if len(text) > MAX_SETTING or not all(ch.isprintable() for ch in text):
        raise ProfileError(f"{what} is too long or holds control characters")
    return text


def _profile_from(store: ProfileStore, payload: Mapping[str, Any]) -> tuple[Profile, str | None]:
    """The profile and key a `backend_setup` command describes; checked as `connect.setup` does.

    The key is None when a stored key is kept, "" for no key. Messages
    never contain the key.
    """
    kind = payload.get("kind")
    if kind not in API_KINDS:
        shown = kind if isinstance(kind, str) and kind.isprintable() and len(kind) < 40 else "?"
        raise ProfileError(
            f"{shown} is not a kind of API connection; one of {', '.join(API_KINDS)}"
        )
    raw = payload.get("settings") or {}
    if not isinstance(raw, Mapping):
        raise ProfileError("the settings must be an object")
    name = _clean(payload.get("name"), "the name").lower()
    if name and (not valid_name(name) or name == CLIPBOARD):
        raise ProfileError("use 1 to 32 of a-z, 0-9, - and _ for the name")
    old = store.get(name) if name else None
    existing = bool(payload.get("existing"))
    if existing:
        if old is None:
            raise ProfileError(f"no saved connection named {name or '(none)'}")
        if old.kind != kind:
            raise ProfileError(f"{name} is an {old.label} connection, not {KIND_LABELS[kind]}")
    elif old is not None:
        raise ProfileError(
            f"a connection named {name} already exists; choose another name or set it up again"
        )

    def value(key: str) -> str:
        found = _clean(raw.get(key), _SETTING_WHAT[key])
        if not found:
            raise ProfileError(f"{_SETTING_WHAT[key]} is needed")
        return found

    settings: dict[str, str] = {}
    if kind == "openai":
        settings["base_url"] = OPENAI_URL
        settings["flavor"] = "openai"
    elif kind in ("openai-compatible", "azure"):
        what = "the resource URL" if kind == "azure" else "the base URL"
        url = _clean(raw.get("base_url"), what)
        if not url:
            raise ProfileError(f"{what} is needed")
        problem = check_url(url)
        if problem is not None:
            raise ProfileError(f"{what}: {problem}")
        settings["base_url"] = url.rstrip("/")
        settings["flavor"] = "azure" if kind == "azure" else "openai"
    if kind == "azure":
        settings["deployment"] = value("deployment")
    if kind == "m365copilot":
        settings["tenant_id"] = value("tenant_id")
        settings["client_id"] = value("client_id")
    if kind in ("openai", "openai-compatible"):
        settings["model"] = value("model")
    key: str | None = None
    if _KIND_KEY[kind] != "none":
        given = _clean(payload.get("key"), "the API key")
        if given:
            key = given
        elif existing and old is not None and old.has_key:
            key = None
        elif _KIND_KEY[kind] == "optional":
            key = ""
        else:
            raise ProfileError("the API key is needed")
    if not name:
        name = suggest_name(store, kind, settings.get("base_url", ""))
    return Profile(name, kind, settings), key

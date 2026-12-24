"""How ulak reaches the model: the first-run question and `/backend` (ADR 0033).

The shell asks once, after the theme and the safety note, whether the
model is reached through the clipboard relay (a web chat in the browser)
or one of the API backends, and `/backend` changes it at any time: use a
saved connection, set one up again with a new key, remove it, add a new
one, or go back to the clipboard. What is chosen is kept by
`ulak.core.profiles` (names and settings in `profiles.json`, keys in a
protected file); this module only asks.

Every question is drawn in the overlay of the shell's bottom region, as
the theme picker is, and nothing reaches the transcript but one control
line per finished choice. An API key is typed or pasted into a field
that shows one dot per character and never the key; it is not kept in
the history and not written anywhere but the protected key file. On a
plain terminal (lines are echoed) no key is read: the user is told to
set the key variable instead.

Values are checked before they are stored: a URL must be http or https
and carry no user name or password (the key goes in its own field),
names are short identifiers. Nothing here sends a request; the shell
offers a test request after a setup, through the backend.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from ulak.cli import selector
from ulak.cli.i18n import tr
from ulak.cli.onboard import OnboardUI, PaletteLike
from ulak.cli.render import clean_line
from ulak.cli.term import Key, display_width
from ulak.core.profiles import (
    CLIPBOARD,
    KIND_LABELS,
    Profile,
    ProfileStore,
    valid_name,
)

__all__ = [
    "CANCEL",
    "KIND_DESCRIPTIONS",
    "OPENAI_URL",
    "Choice",
    "ModelLister",
    "check_url",
    "choose_backend",
    "describe",
    "first_run",
    "setup",
    "suggest_name",
]

# The OpenAI API's base URL for the `openai` kind.
OPENAI_URL = "https://api.openai.com/v1"

KIND_DESCRIPTIONS = {
    "clipboard": "Copy and paste through a web chat in your browser; no key, no network",
    "openai": "api.openai.com with your API key",
    "openai-compatible": "Your own base URL: a company gateway, OpenRouter, a local server",
    "azure": "An Azure OpenAI resource: its URL, a deployment and a key",
    "m365copilot": "Sign in to your tenant, no key; experimental preview API",
}
_API_KINDS = ("openai", "openai-compatible", "azure", "m365copilot")

# The option of the model list that opens a field to type a name.
_TYPE = "\x00type"

# (kind, settings so far, API key) -> the server's chat model ids, newest
# first, or a message why they cannot be read. The shell builds the backend
# for it; this module sends nothing itself.
ModelLister = Callable[[str, Mapping[str, str], str], "list[str] | str"]

# What `first_run` and `choose_backend` return when the user left with
# Ctrl+C, Ctrl+D or the end of input (Esc is None: nothing changed).
CANCEL = "\x00cancel"


@dataclass(frozen=True)
class Choice:
    """What the user chose: the profile now active, and whether it was set up just now."""

    name: str
    new: bool = False


class _Left(Exception):
    """Ctrl+C, Ctrl+D or the end of input inside a question."""


# Drawing helpers


def _paint(palette: PaletteLike, text: str, role: str, *, bold: bool = False) -> str:
    return palette.paint(text, role, bold=bold)


def _wrap(text: str, width: int) -> list[str]:
    words = text.split()
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}" if current else word
        if current and display_width(candidate) > width:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    return lines or [""]


def _palette(ui: OnboardUI) -> PaletteLike:
    theme = getattr(ui.screen.palette, "theme", None) if hasattr(ui.screen, "palette") else None
    return ui.make_palette(theme if isinstance(theme, str) else "ansi")


# Choosing


def _choose(
    ui: OnboardUI,
    title: str,
    description: str,
    options: Sequence[selector.Option],
    current: str | None,
) -> str | None:
    """One of `options` through the shared selector, or a numbered list on a plain terminal.

    None when the user cancelled with Esc; raises _Left for Ctrl+C,
    Ctrl+D or the end of input.
    """
    if ui.line_input:
        lines = [f"  {title}", f"  {description}"]
        enabled = [option for option in options if not option.disabled]
        for number, option in enumerate(enabled, 1):
            lines.append(f"    {number}. {option.label}: {option.description}")
        lines.append("  Type a number (an empty line cancels).")
        ui.screen.print_block(lines)
        while True:
            key = ui.read_key()
            if key is None:
                raise _Left
            if key.name in ("ctrl_c", "ctrl_d"):
                raise _Left
            text = key.char.strip() if key.name == "paste" else ""
            if not text:
                return None
            if text.isdigit() and 1 <= int(text) <= len(enabled):
                return enabled[int(text) - 1].value
            ui.screen.print_block([f"  Type 1 to {len(enabled)}, or an empty line."])
    last: list[str] = []

    def read(timeout: float | None) -> Key | None:
        if timeout is not None:
            return None  # type-ahead before the selector appeared is not read
        key = ui.read_key()
        last[:] = [key.name if key is not None else "eof"]
        return key

    value = selector.select(
        ui.screen,  # type: ignore[arg-type]
        read,
        title,
        options,
        current,
        description=description,
        unicode=ui.unicode,
        palette=_palette(ui),
    )
    ui.show([])
    if value is None and last and last[0] in ("ctrl_c", "ctrl_d", "eof"):
        raise _Left
    return value


def _ask(
    ui: OnboardUI,
    title: str,
    help_text: str,
    *,
    secret: bool = False,
    default: str = "",
    check: Callable[[str], str | None] | None = None,
) -> str | None:
    """A one-line answer; None when the user went back with Esc.

    `secret` shows one dot per character, never the text. Enter with an
    empty field gives `default`. `check(value)` returns a problem to show
    (the field stays open) or None. Raises _Left for Ctrl+C, Ctrl+D or
    the end of input. On a plain terminal a secret is not read: "" is
    returned and the caller says how to set the key instead.
    """
    palette = _palette(ui)
    if ui.line_input:
        if secret:
            return ""
        ui.screen.print_block([f"  {title}", *(f"  {line}" for line in _wrap(help_text, 70))])
        while True:
            key = ui.read_key()
            if key is None or key.name in ("ctrl_c", "ctrl_d"):
                raise _Left
            value = key.char.strip() if key.name == "paste" else ""
            value = value or default
            problem = check(value) if check is not None else None
            if problem is None:
                return value
            ui.screen.print_block([f"  {tr(problem)}"])
    text = ""
    problem = None
    while True:
        width = max(ui.size()[0] - 4, 20)
        if secret:
            shown = "•" * min(len(text), width - 12)
            if len(text) > width - 12:
                shown += f" ({len(text)})"
        else:
            shown = clean_line(text)
            if display_width(shown) > width - 4:
                shown = "…" + shown[-(width - 6) :]
        placeholder = ""
        if not text and default:
            placeholder = _paint(
                palette, f"{clean_line(default)} " + tr("(Enter keeps it)"), "text_secondary"
            )
        lines = ["", "  " + _paint(palette, tr(title), "text_primary", bold=True)]
        lines += [
            "  " + _paint(palette, line, "text_secondary") for line in _wrap(tr(help_text), width)
        ]
        lines.append("")
        marker = _paint(palette, "❯" if ui.unicode else ">", "selection_marker", bold=True)
        cursor = _paint(palette, "▏" if ui.unicode else "_", "accent")
        lines.append(f"  {marker} {shown}{cursor}{placeholder}")
        if problem is not None:
            lines.append("  " + _paint(palette, tr(problem), "error"))
        lines.append("")
        lines.append("  " + _paint(palette, tr("Enter save · Esc back"), "text_secondary"))
        ui.show(lines)
        key = ui.read_key()
        if key is None or key.name in ("ctrl_c", "ctrl_d"):
            ui.show([])
            raise _Left
        if key.name == "esc":
            ui.show([])
            return None
        if key.name == "enter":
            value = text.strip() or default
            problem = check(value) if check is not None else None
            if problem is None:
                ui.show([])
                return value
            continue
        if key.name == "backspace":
            text = text[:-1]
        elif key.name in ("char", "paste") and key.char:
            # A pasted key arrives in one piece; line breaks are not part of it.
            text += "".join(ch for ch in key.char if ch.isprintable())
        problem = None


# Checks


# scheme://authority, then anything. Network modules (urllib) stay in
# ulak/backends (tests/test_isolation.py), so the shell reads URLs itself;
# the openai backend checks the URL again when it is built.
_URL = re.compile(r"(?i)(?P<scheme>[a-z][a-z0-9+.-]*)://(?P<authority>[^/?#\s]*)(?P<rest>\S*)")


def _host(value: str) -> str:
    """The host of an http(s) URL, lower case, without port or brackets ("" when none)."""
    found = _URL.fullmatch(value.strip())
    if found is None:
        return ""
    authority = found.group("authority").rpartition("@")[2]
    if authority.startswith("["):
        return authority[1:].partition("]")[0].lower()
    return authority.partition(":")[0].lower()


def check_url(value: str) -> str | None:
    """Why `value` is no usable base URL, or None."""
    found = _URL.fullmatch(value.strip())
    if found is None or found.group("scheme").lower() not in ("http", "https") or not _host(value):
        return "a URL starting with https:// (or http:// for a server on this machine)"
    if "@" in found.group("authority"):
        return "no user name or password in the URL; the key has its own field"
    return None


def _required(what: str) -> Callable[[str], str | None]:
    def check(value: str) -> str | None:
        return None if value.strip() else tr("{what} is needed", what=tr(what))

    return check


def suggest_name(store: ProfileStore, kind: str, base_url: str = "") -> str:
    """A free profile name for `kind`: the host's first label, or the kind's short name."""
    base = {"openai": "openai", "azure": "azure", "m365copilot": "m365"}.get(kind, "api")
    if kind == "openai-compatible" and base_url:
        host = _host(base_url)
        if host in ("localhost", "127.0.0.1", "::1"):
            base = "local"
        elif host:
            label = re.sub(r"[^a-z0-9_-]", "", host.split(".")[0].lower())[:24]
            if label and label != "api":
                base = label
    if not valid_name(base):
        base = "api"
    taken = {profile.name for profile in store.profiles()}
    name = base
    number = 2
    while name in taken:
        name = f"{base}-{number}"
        number += 1
    return name


# Setting a profile up


def _pick_model(
    ui: OnboardUI,
    label: str,
    kind: str,
    settings: Mapping[str, str],
    key: str,
    models: ModelLister | None,
    default: str,
) -> str | None:
    """The model: chosen from the server's list when it can be read, else typed.

    None when Esc went back. Raises _Left for Ctrl+C, Ctrl+D or the end of
    input.
    """
    problem = ""
    if models is not None:
        palette = _palette(ui)
        if not ui.line_input:
            reading = "Reading the model list from the server\u2026"
            ui.show(["", "  " + _paint(palette, reading, "text_secondary")])
        found = models(kind, settings, key)
        ui.show([])
        if isinstance(found, str):
            problem = found
        elif found:
            options = [selector.Option(name, name, "") for name in found]
            options.append(
                selector.Option(_TYPE, "Type a model name", "One the list does not show")
            )
            current = default if default in found else found[0]
            value = _choose(
                ui,
                f"{label}: model",
                tr("{count} chat models from the server, newest first.", count=len(found)),
                options,
                current,
            )
            if value is None:
                return None
            if value != _TYPE:
                return value
        else:
            problem = "the server lists no chat model"
    hint = tr("The model name the server expects, as its documentation or model list writes it.")
    if problem:
        hint = tr("The model list could not be read ({problem}).", problem=tr(problem)) + " " + hint
    return _ask(
        ui,
        tr("{label}: model", label=label),
        hint,
        default=default,
        check=_required("a model name"),
    )


def setup(
    ui: OnboardUI,
    store: ProfileStore,
    kind: str,
    *,
    existing: Profile | None = None,
    models: ModelLister | None = None,
) -> Choice | None:
    """Ask what profile `kind` needs, store it and make it active; None when Esc went back.

    With `existing` the questions start from its settings, the name is
    kept and Enter on the key field keeps the stored key. `models`
    (the shell's) reads the server's chat models once the URL and key are
    known; the model is then chosen from that list, newest first, or
    typed when the list cannot be read. Raises _Left
    for Ctrl+C, Ctrl+D or the end of input, ProfileError when it cannot
    be stored.
    """
    old = dict(existing.settings) if existing is not None else {}
    settings: dict[str, str] = {}
    label = KIND_LABELS[kind]
    if kind == "openai":
        settings["base_url"] = OPENAI_URL
        settings["flavor"] = "openai"
    elif kind in ("openai-compatible", "azure"):
        what = "resource URL" if kind == "azure" else "base URL"
        example = (
            "https://<resource>.openai.azure.com/openai/v1"
            if kind == "azure"
            else "https://gateway.example.invalid/v1, or http://127.0.0.1:11434/v1 for Ollama"
        )
        url = _ask(
            ui,
            f"{label}: {what}",
            tr("The address requests go to, for example {example}.", example=example),
            default=old.get("base_url", ""),
            check=lambda value: (
                check_url(value) if value else tr("{what} is needed", what=tr(f"the {what}"))
            ),
        )
        if url is None:
            return None
        settings["base_url"] = url.rstrip("/")
        settings["flavor"] = "azure" if kind == "azure" else "openai"
    if kind == "azure":
        deployment = _ask(
            ui,
            f"{label}: deployment",
            "The name of the model deployment in your Azure resource.",
            default=old.get("deployment", ""),
            check=_required("the deployment"),
        )
        if deployment is None:
            return None
        settings["deployment"] = deployment
    if kind == "m365copilot":
        for key, what, hint in (
            ("tenant_id", "tenant id", "Your Microsoft Entra tenant id (a GUID)."),
            (
                "client_id",
                "client id",
                (
                    "The application (client) id your administrator registered for ulak "
                    "(docs/m365-admin.md)."
                ),
            ),
        ):
            value = _ask(
                ui,
                f"{label}: {what}",
                hint,
                default=old.get(key, ""),
                check=_required(f"the {what}"),
            )
            if value is None:
                return None
            settings[key] = value
    key_value: str | None = None
    if kind in ("openai", "openai-compatible", "azure"):
        has_key = existing is not None and existing.has_key
        optional = kind == "openai-compatible"
        if ui.line_input:
            # Lines are echoed on a plain terminal: no key is typed there.
            key_value = None
            ui.screen.print_block(
                [
                    (
                        "  The API key is not read on this terminal (it would be shown). Set "
                        "ULAK_OPENAI_API_KEY in your environment, or run /backend again in a "
                        "terminal that supports it."
                    )
                ]
            )
        else:
            hint = (
                "Paste the key and press Enter. It is stored encrypted for your user "
                "(DPAPI on Windows, a file only you can read elsewhere) and never shown."
            )
            if has_key:
                hint += " Enter alone keeps the stored key."
            elif optional:
                hint += " Leave it empty for a server that needs no key."
            answer = _ask(
                ui,
                f"{label}: API key",
                hint,
                secret=True,
                check=None if (has_key or optional) else _required("the API key"),
            )
            if answer is None:
                return None
            key_value = answer if answer else (None if has_key else "")
    if kind in ("openai", "openai-compatible"):
        key_for_list = key_value
        if key_for_list is None and existing is not None:
            key_for_list = store.stored_key(existing.name)
        model = _pick_model(
            ui, label, kind, settings, key_for_list or "", models, old.get("model", "")
        )
        if model is None:
            return None
        settings["model"] = model
    name = existing.name if existing is not None else ""
    if not name:
        suggested = suggest_name(store, kind, settings.get("base_url", ""))
        answer = _ask(
            ui,
            "Name for this connection",
            "A short name to pick it later with /backend: a-z, 0-9, - and _.",
            default=suggested,
            check=lambda value: (
                None
                if valid_name(value) and value != CLIPBOARD
                else "use 1 to 32 of a-z, 0-9, - and _"
            ),
        )
        if answer is None:
            return None
        name = answer
    store.save(Profile(name, kind, settings), key=key_value)
    return Choice(name, new=True)


def _api_options() -> list[selector.Option]:
    return [
        selector.Option(kind, KIND_LABELS[kind], KIND_DESCRIPTIONS[kind]) for kind in _API_KINDS
    ]


def _kind_options() -> list[selector.Option]:
    clipboard = selector.Option(CLIPBOARD, KIND_LABELS["clipboard"], KIND_DESCRIPTIONS["clipboard"])
    return [clipboard, *_api_options()]


def first_run(
    ui: OnboardUI, store: ProfileStore, *, models: ModelLister | None = None
) -> Choice | None | str:
    """The first-run question: how to reach the model.

    The clipboard relay is stored as the choice when picked; an API kind
    is set up at once. Esc keeps the clipboard relay for this session
    without storing a choice, so the question comes back next time
    (None). `CANCEL` when the user left with Ctrl+C, Ctrl+D or the end of
    input.
    """
    try:
        while True:
            kind = _choose(
                ui,
                "How do you reach the model?",
                "You can change this later with /backend.",
                _kind_options(),
                CLIPBOARD,
            )
            if kind is None:
                return None
            if kind == CLIPBOARD:
                store.activate(CLIPBOARD)
                return Choice(CLIPBOARD)
            done = setup(ui, store, kind, models=models)
            if done is not None:
                return done
    except _Left:
        ui.show([])
        return CANCEL


def choose_backend(
    ui: OnboardUI, store: ProfileStore, *, models: ModelLister | None = None
) -> Choice | None | str:
    """`/backend`: saved connections, the clipboard relay and a new connection.

    A saved connection opens a second list: use it, set it up again (a new
    key), or remove it. Returns the profile now active, None when nothing
    changed, `CANCEL` when the user left with Ctrl+C or Ctrl+D.
    """
    try:
        while True:
            active = store.active() or CLIPBOARD
            saved = store.profiles()
            options = [
                selector.Option(CLIPBOARD, KIND_LABELS["clipboard"], KIND_DESCRIPTIONS["clipboard"])
            ]
            options += [
                selector.Option(profile.name, profile.name, profile.summary()) for profile in saved
            ]
            options.append(
                selector.Option(
                    "+new", "New API connection", "Set up OpenAI, a gateway, Azure or Microsoft 365"
                )
            )
            value = _choose(
                ui,
                "Backend",
                "How ulak reaches the model. The choice applies to every ulak command.",
                options,
                active,
            )
            if value is None:
                return None
            if value == CLIPBOARD:
                store.activate(CLIPBOARD)
                return Choice(CLIPBOARD)
            if value == "+new":
                kind = _choose(
                    ui,
                    "New API connection",
                    "What kind of API?",
                    _api_options(),
                    None,
                )
                if kind is None:
                    continue
                done = setup(ui, store, kind, models=models)
                if done is not None:
                    return done
                continue
            profile = store.get(value)
            if profile is None:
                continue
            again = tr("Set up again with a new key") if profile.keyed else tr("Set up again")
            action = _choose(
                ui,
                profile.name,
                profile.summary(),
                [
                    selector.Option("use", "Use it", "Reach the model through this connection"),
                    selector.Option("again", again, "Change its settings or key"),
                    selector.Option("remove", "Remove it", "Forget it and its stored key"),
                ],
                "use",
            )
            if action is None:
                continue
            if action == "use":
                store.activate(profile.name)
                return Choice(profile.name)
            if action == "again":
                done = setup(ui, store, profile.kind, existing=profile, models=models)
                if done is not None:
                    return done
                continue
            confirm = _choose(
                ui,
                tr("Remove {name}?", name=profile.name),
                "Its settings and stored key are deleted.",
                [
                    selector.Option("", "Keep it", ""),
                    selector.Option("yes", tr("Remove {name}", name=profile.name), ""),
                ],
                "",
            )
            if confirm == "yes":
                store.remove(profile.name)
                if active == profile.name:
                    return Choice(CLIPBOARD)
    except _Left:
        ui.show([])
        return CANCEL


def describe(store: ProfileStore, name: str) -> str:
    """One line for the transcript about the profile now active."""
    if name == CLIPBOARD:
        return tr("clipboard relay: copy each request into your web chat and copy its reply")
    profile = store.get(name)
    if profile is None:
        return name
    return f"{profile.name}: {profile.summary()}"

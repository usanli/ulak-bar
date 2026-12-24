"""ClipboardBackend: TextProtocolCodec plus ClipboardTransport (DESIGN.md 15.1).

`make_backend` is `SPEC.factory`: it merges `[backends.clipboard]` with
DEFAULTS, checks the values, and picks the clipboard: `FileClipboard` when
`file` is set (also by `--clipboard-file PATH`), otherwise the system
clipboard. The system clipboard is chosen on first use, not when the
backend is built, so commands that never touch the clipboard (`status`,
`show`, `undo`) work on a machine without one.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from types import MappingProxyType
from typing import Any

from ulak.backends import merge_options
from ulak.backends.base import BackendSpec, Codec, Submission, Transport
from ulak.backends.clipboard import DEFAULTS, SPEC
from ulak.backends.clipboard.transport import ClipboardTransport
from ulak.codecs.text_protocol import TextProtocolCodec
from ulak.core.config import Config
from ulak.core.context.estimate import Estimator
from ulak.core.types import Budget, ConfigError, ModelReply, ToolSpec, TurnRequest
from ulak.platform.clipboard import Clipboard, FileClipboard, system_clipboard
from ulak.tools import ToolRegistry

__all__ = ["ClipboardBackend", "make_backend"]

_REMINDERS = ("short", "full", "none")
_POSITIVE = ("max_message_chars", "max_reply_chars", "turns_per_chat", "poll_ms")


class _SystemClipboard:
    """The system clipboard, chosen by `system_clipboard()` on first use.

    `name` is the plain attribute "system" and never resolves: on Python
    3.11 `isinstance(x, Clipboard)` reads every protocol member with
    hasattr, which would otherwise select the clipboard as a side effect
    and let ClipboardUnavailable escape. `resolve()` returns the chosen
    implementation (its `name` is "win32", "pbcopy", "xclip", ...).
    """

    def __init__(self, *, powershell_fallback: bool = True) -> None:
        self.name = "system"
        self.powershell_fallback = powershell_fallback
        self._clipboard: Clipboard | None = None

    def resolve(self) -> Clipboard:
        """The system clipboard implementation; raises ClipboardUnavailable when none fits."""
        if self._clipboard is None:
            self._clipboard = system_clipboard(powershell_fallback=self.powershell_fallback)
        return self._clipboard

    def read_text(self) -> str:
        return self.resolve().read_text()

    def write_text(self, text: str) -> None:
        self.resolve().write_text(text)

    def clear(self) -> None:
        self.resolve().clear()

    def sequence(self) -> int | None:
        return self.resolve().sequence()


class ClipboardBackend:
    """Relay backend: the user carries each request to a web chat and back.

    Keyword arguments mirror `[backends.clipboard]`; `options` keeps the
    whole merged table for the CLI (`poll_ms`, `turns_per_chat`,
    `require_reply_id`). `specs=None` discovers the built-in tools.
    """

    def __init__(
        self,
        clipboard: Clipboard,
        *,
        max_message_chars: int = 57600,
        escape_angle_brackets: bool = False,
        clear_after_consume: bool = False,
        specs: Sequence[ToolSpec] | None = None,
        options: Mapping[str, Any] | None = None,
    ) -> None:
        if specs is None:
            specs = ToolRegistry.discover().all()
        self.spec: BackendSpec = SPEC
        # The concrete codec and transport under their own names, for the
        # methods beyond the D 5.5 protocols (codec.templates, split_parts,
        # max_chars, place_again, consumed); `codec` and `transport` are the
        # same objects typed as the protocols. The unit is chars, so the
        # estimator's ratio is never used (DESIGN.md 9.5).
        self.text_codec = TextProtocolCodec(
            specs, Estimator("chars", 3.5), escape_angle_brackets=escape_angle_brackets
        )
        # The codec's split_parts, so parts use the codec's templates (which
        # the composition root may replace) and its escaping.
        self.clipboard_transport = ClipboardTransport(
            clipboard,
            max_message_chars,
            split=self.text_codec.split_parts,
            clear_after_consume=clear_after_consume,
        )
        self.codec: Codec = self.text_codec
        self.transport: Transport = self.clipboard_transport
        merged = dict(DEFAULTS)
        merged.update(options or {})
        merged.update(
            max_message_chars=max_message_chars,
            escape_angle_brackets=escape_angle_brackets,
            clear_after_consume=clear_after_consume,
        )
        self.options: Mapping[str, Any] = MappingProxyType(merged)

    @property
    def clipboard(self) -> Clipboard:
        """The clipboard the transport uses (for `ulak watch` and `ulak doctor`)."""
        return self.clipboard_transport.clipboard

    def send(self, request: TurnRequest, previous: Submission | None) -> Submission:
        """transport.submit(codec.render(request), previous), with the turn id."""
        rendered = self.codec.render(request)
        return self.clipboard_transport.submit(rendered, previous, turn_id=request.turn_id)

    def collect(self, submission: Submission, request: TurnRequest | None) -> ModelReply | None:
        raw = self.transport.collect(submission)
        if raw is None:
            return None
        return self.codec.parse(raw, request)

    def reset_conversation(self) -> None:
        self.transport.reset()

    def budget(self) -> Budget:
        return Budget(limit=self.clipboard_transport.max_chars, unit="chars", reserve_for_reply=0)

    def calibration_key(self) -> str | None:
        return None

    def consumed(self, submission: Submission | None = None) -> bool:
        """After a clipboard reply was consumed: clear it when `clear_after_consume` is on."""
        return self.clipboard_transport.consumed(submission)


def _check(options: Mapping[str, Any], config: Config) -> None:
    def fail(key: str, reason: str) -> ConfigError:
        dotted = f"backends.clipboard.{key}"
        origin = config.origins.get(dotted, "configuration")
        return ConfigError(f"invalid value for key {dotted} in {origin}: {reason}")

    for key in _POSITIVE:
        if options[key] < 1:
            raise fail(key, f"{options[key]} is not a positive integer")
    if options["protocol_reminder"] not in _REMINDERS:
        allowed = ", ".join(_REMINDERS)
        raise fail("protocol_reminder", f"{options['protocol_reminder']!r} is not one of {allowed}")


def make_backend(config: Config) -> ClipboardBackend:
    """SPEC.factory: `[backends.clipboard]` merged with DEFAULTS, plus discovered tools."""
    options = merge_options("clipboard", DEFAULTS, config)
    _check(options, config)
    clipboard: Clipboard
    if options["file"]:
        clipboard = FileClipboard(Path(options["file"]).expanduser())
    else:
        clipboard = _SystemClipboard(powershell_fallback=options["powershell_fallback"])
    specs = ToolRegistry.discover(config.core.plugins).all()
    return ClipboardBackend(
        clipboard,
        max_message_chars=options["max_message_chars"],
        escape_angle_brackets=options["escape_angle_brackets"],
        clear_after_consume=options["clear_after_consume"],
        specs=specs,
        options=options,
    )

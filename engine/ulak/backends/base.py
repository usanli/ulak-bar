"""Backend, transport and codec interfaces (DESIGN.md section 5.5).

Protocols and dataclasses only. Nothing here imports a concrete backend,
a codec or the tools package, so any module may import it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, Protocol

from ulak.core.types import Budget, ModelReply, ToolSpec, TurnRequest, Usage

if TYPE_CHECKING:
    from ulak.core.config import Config
    from ulak.core.context.estimate import Estimator


@dataclass(frozen=True)
class RenderedRequest:
    text: str | None  # text codec: the current turn's user message
    sections: tuple[str, ...]  # text codec: the rendered sections, for splitting into parts
    # chat messages (text codec when spec.history is "replay"; tools codec always)
    messages: list[dict[str, Any]] | None
    tools: list[dict[str, Any]] | None
    size: int  # in the backend's unit, from the codec's estimator


@dataclass(frozen=True)
class Submission:
    turn_id: str
    # relay: text parts; synchronous transports: [serialised request body]
    parts: tuple[str, ...]
    part_index: int  # next part to place (relay) or len(parts)
    fingerprint: str  # sha256 of the last placed text (relay) or of the body
    extra: Mapping[str, str]  # transport state, e.g. conversation id


@dataclass(frozen=True)
class RawReply:
    text: str | None  # text backends
    message: Mapping[str, Any] | None  # native backends: the assistant message
    usage: Usage | None
    finish_reason: str | None = None  # "length" becomes a `truncated` problem in the codec
    warnings: tuple[str, ...] = ()


class Codec(Protocol):
    name: str

    def __init__(self, specs: Sequence[ToolSpec], estimator: Estimator) -> None: ...

    def render(self, request: TurnRequest) -> RenderedRequest: ...

    def measure(self, request: TurnRequest) -> int:
        """estimator.measure over the rendered text or message contents."""
        ...

    def parse(self, raw: RawReply, request: TurnRequest | None) -> ModelReply:
        """Raw reply to ModelReply.

        `request` is used only for the tools codec's call-id map; relay
        backends pass None in a fresh process.
        """
        ...


class Transport(Protocol):
    def submit(self, rendered: RenderedRequest, previous: Submission | None) -> Submission:
        """Relay: place part 1 (or the next part when previous has parts left) and return.

        Synchronous: serialise the request body into parts[0] and return
        WITHOUT network I/O.
        """
        ...

    def collect(self, submission: Submission) -> RawReply | None:
        """Relay: read the channel; None = nothing new (own message still there).

        Synchronous: perform the network call from the persisted submission;
        never None; raises BackendError.
        """
        ...

    def reset(self) -> None:
        """Start a new conversation."""
        ...


@dataclass(frozen=True)
class BackendSpec:
    name: str
    experimental: bool
    unit: Literal["chars", "tokens"]
    asynchronous: bool  # collect may return None
    reports_usage: bool
    history: Literal["none", "replay"]  # replay = the codec renders previous turns as messages
    factory: Callable[[Config], Backend]
    # drivers stop after this many Prepared outcomes (None = unlimited)
    turns_per_invocation: int | None = None
    banner: str | None = None  # printed once per invocation when experimental
    # adds subcommands (e.g. `ulak auth`) to the argparse subparsers
    register_cli: Callable[[Any], None] | None = None


class Backend(Protocol):
    spec: BackendSpec
    codec: Codec
    transport: Transport

    def send(self, request: TurnRequest, previous: Submission | None) -> Submission:
        """transport.submit(codec.render(request), previous)."""
        ...

    def collect(self, submission: Submission, request: TurnRequest | None) -> ModelReply | None:
        """codec.parse(raw, request) when the transport has a raw reply, else None."""
        ...

    def reset_conversation(self) -> None: ...

    def budget(self) -> Budget:
        """The raw limit; the builder applies reserve and margin."""
        ...

    def calibration_key(self) -> str | None:
        """E.g. "openai/<model or deployment>"; None = no calibration."""
        ...

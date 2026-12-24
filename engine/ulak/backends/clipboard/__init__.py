"""The clipboard backend: relay through a web chat (DESIGN.md sections 8 and 15.1).

Composition: `TextProtocolCodec` plus `ClipboardTransport`. The user pastes
each request into the chat and copies the reply back; `collect` returns
None while the clipboard still holds ulak's own message. Configuration is
the `[backends.clipboard]` table (DESIGN.md section 14); `file` (or the
`--clipboard-file PATH` option) replaces the system clipboard with a file.

The implementation lives in `transport.py` and `backend.py` and is imported
only when the backend is built, so discovery stays cheap.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from ulak.backends.base import BackendSpec

if TYPE_CHECKING:
    from ulak.backends.base import Backend
    from ulak.core.config import Config

DEFAULTS: Mapping[str, Any] = MappingProxyType(
    {
        # Measured on the owner's Copilot Chat (a 64,000 character check
        # arrived whole); 57,600 is 90 percent of that (owner decision
        # 2026-10-25). Other chats: measure with `/limits measure request`.
        "max_message_chars": 57600,
        # The reply length the model is asked to stay under (R2); measure
        # with `/limits measure reply`.
        "max_reply_chars": 57600,
        "turns_per_chat": 20,  # Assumption
        "require_reply_id": False,
        "poll_ms": 700,  # ulak watch
        "protocol_reminder": "short",  # short | full | none
        # Answers, questions and plans as ordinary text, without DONE, ASK
        # and PLAN blocks, and all commands of a reply in one code block.
        "plain_replies": False,
        "escape_angle_brackets": False,  # true when `ulak probe` shows that <...> is dropped
        "clear_after_consume": False,
        "powershell_fallback": True,  # Windows only
        "file": "",  # a file used instead of the system clipboard; --clipboard-file overrides
    }
)


def _factory(config: Config) -> Backend:
    from ulak.backends.clipboard.backend import make_backend

    return make_backend(config)


SPEC = BackendSpec(
    name="clipboard",
    experimental=False,
    unit="chars",
    asynchronous=True,
    reports_usage=False,
    history="none",
    factory=_factory,
)

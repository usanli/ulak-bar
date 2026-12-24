"""Codecs: request rendering and reply parsing (DESIGN.md section 5.5).

`text_protocol.TextProtocolCodec` renders requests with the templates and
parses the `@@` reply grammar of docs/protocol.md. Each backend builds the
codec it needs; the `Codec` protocol is in `ulak.backends.base`.

Codecs may import `ulak.backends.base` and `ulak.core`; they never import
a backend package.
"""

from __future__ import annotations

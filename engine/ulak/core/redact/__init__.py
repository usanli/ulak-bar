"""Secret detection and reversible redaction (DESIGN.md section 11.5).

`rules` holds the content rule table and the never-send file list;
`redactor` holds `Redactor`, which applies the table and keeps the
placeholder map.
"""

from __future__ import annotations

from ulak.core.redact.redactor import Redactor, RedactResult, RestoreResult
from ulak.core.redact.rules import RULES, RULES_VERSION, SECRET_FILE_PATTERNS, Rule

__all__ = [
    "RULES",
    "RULES_VERSION",
    "SECRET_FILE_PATTERNS",
    "RedactResult",
    "Redactor",
    "RestoreResult",
    "Rule",
]

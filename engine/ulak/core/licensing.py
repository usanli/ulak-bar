"""No licence gate: Ulak Bar is open source and everything in it is free to use.

The engine asks a gate before it reads the clipboard. This one always agrees.
"""

from __future__ import annotations

from pathlib import Path

from ulak.core.types import UlakError

__all__ = ["LicenseError", "LicenseGate", "get_license_gate"]


class LicenseError(UlakError):
    """Never raised here."""


class LicenseGate:
    installed_root: Path | None = None

    def require(self, feature: str) -> None:
        """Every feature is allowed."""

    def require_backend(self, backend: str) -> None:
        """Every backend is allowed."""


_GATE = LicenseGate()


def get_license_gate() -> LicenseGate:
    return _GATE

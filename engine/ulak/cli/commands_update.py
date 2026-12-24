"""Nothing to describe: this copy has no update check (ulak/core/update.py)."""

from __future__ import annotations

__all__ = ["describe"]


def describe(release: object, **_details: object) -> str:
    return "run the install command again to update Ulak Bar"

"""No update check: run the install command again for a newer version."""

from __future__ import annotations

from pathlib import Path
from typing import Any, NoReturn

from ulak.core.types import UlakError

__all__ = ["DEFAULT_URL", "Release", "UpdateError"]

DEFAULT_URL = ""
Release = Any


class UpdateError(UlakError):
    """An update was asked for."""


def _none(*args: object, **kwargs: object) -> NoReturn:
    raise UpdateError("run the install command again to update Ulak Bar")


check = download_and_install = install_kind = is_newer = _none

"""The edition of this copy of ulak and the brand it carries (ADR 0047).

One source tree builds editions that never see each other. Everything
that names or draws a brand lives in `ulak/brands/<edition>/`: the shell
themes and mascot, the page's colours and mascot, the words around them
and the update channel. The shared code asks this module and never names
a brand or an edition itself.

A built copy (`tools/build_zipapp.py --edition NAME`) carries only its
own brand folder and a generated `ulak/_edition.py` that names it, so the
other brands are not in the archive at all and no setting can bring them
back. A source tree carries them all; the environment variable
ULAK_EDITION chooses one there, else the first in alphabetical order, for
development and the tests.
"""

from __future__ import annotations

import importlib
import os
import pkgutil
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import cache
from types import ModuleType

__all__ = [
    "Brand",
    "current",
    "edition",
    "editions",
    "load",
    "module",
]

ENV_EDITION = "ULAK_EDITION"


@dataclass(frozen=True)
class Brand:
    """What differs between the editions, apart from the themes and the mascot.

    `byline` stands beside `ulak <version>` in the shell's identity ("" for
    none). `licensing` says whether the installed-edition licence gate of
    ADR 0037 exists in this edition, `updates` whether `ulak update` and
    the page's update buttons do (ADR 0045); `update_url` is the default
    release manifest ("" without updates). `license_contact` is who to ask
    for a licence. `static` lists the page files of
    `ulak/brands/<edition>/web/`, served under `/static/brand/`. `tr` holds
    the Turkish entries of the brand's own words.
    """

    edition: str
    byline: str
    licensing: bool
    updates: bool
    update_url: str
    license_contact: str
    static: tuple[str, ...]
    tr: Mapping[str, str] = field(default_factory=dict)


def _built_edition() -> str | None:
    try:
        built = importlib.import_module("ulak._edition")
    except ImportError:
        return None
    value = getattr(built, "EDITION", None)
    return value if isinstance(value, str) else None


@cache
def editions() -> tuple[str, ...]:
    """The editions whose brand this copy carries, in alphabetical order."""
    import ulak.brands

    found = (info.name for info in pkgutil.iter_modules(ulak.brands.__path__) if info.ispkg)
    return tuple(sorted(found))


@cache
def edition() -> str:
    """The edition of this copy: the built one, else ULAK_EDITION, else the first carried."""
    built = _built_edition()
    if built is not None:
        return built
    wanted = os.environ.get(ENV_EDITION, "").strip().lower()
    carried = editions()
    return wanted if wanted in carried else carried[0]


def module(part: str, name: str | None = None) -> ModuleType:
    """The module `part` (`terminal`, `mascot`) of edition `name` (the current one)."""
    return importlib.import_module(f"ulak.brands.{name or edition()}.{part}")


def load(name: str) -> Brand:
    """The `Brand` of edition `name`."""
    if name not in editions():
        raise ValueError(f"unknown edition: {name!r}")
    brand = importlib.import_module(f"ulak.brands.{name}").BRAND
    if not isinstance(brand, Brand):
        raise TypeError(f"ulak.brands.{name}.BRAND is not a Brand")
    return brand


@cache
def current() -> Brand:
    """The `Brand` of this copy's edition."""
    return load(edition())

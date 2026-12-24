"""The language of ulak's own screens: English or Turkish (owner request I1, ADR 0042).

The English text is the key: `tr("Theme")` gives the text in the
language in effect, and the English text itself when the catalog has no
entry. A text with values names them in braces and passes them to `tr`
(`tr("Theme: {name}", name=label)`); the catalog entry keeps the same
names. Nothing else is translated: protocol lines, file contents, the
model's words, command output, configuration keys and log records stay
as they are.

The language is a display preference like the theme: it is kept in the
`ui` object of `<global config dir>/state.json` (`UiStore`), the first
run asks for it, `/language` in the shell and Settings, Appearance in
`ulak gui` change it. There is no public configuration key for it. The
process keeps one language in effect (`set_language`); English when
nothing usable is stored.
"""

from __future__ import annotations

from typing import Any

from ulak import brand
from ulak.cli.i18n_tr import TR

__all__ = [
    "DEFAULT_LANGUAGE",
    "LANGUAGES",
    "LANGUAGE_NAMES",
    "catalog",
    "language",
    "language_label",
    "set_language",
    "tr",
]

LANGUAGES: tuple[tuple[str, str, str], ...] = (
    ("en", "English", "ulak's screens in English"),
    ("tr", "Türkçe", "ulak'ın ekranları Türkçe"),
)
"""(value, label, description) of each language; each label is in its own language."""

LANGUAGE_NAMES: tuple[str, ...] = tuple(value for value, _, _ in LANGUAGES)
DEFAULT_LANGUAGE = "en"

# The edition's own words (ulak/brands/<edition>, ADR 0047) join the catalog.
_CATALOGS: dict[str, dict[str, str]] = {"en": {}, "tr": {**TR, **brand.current().tr}}
_current = DEFAULT_LANGUAGE


def set_language(value: str) -> None:
    """Use `value` from now on; an unknown name is ignored."""
    global _current
    if value in LANGUAGE_NAMES:
        _current = value


def language() -> str:
    """The language in effect (`en` or `tr`)."""
    return _current


def language_label(value: str) -> str:
    """The label of `value` (`Türkçe`), or the name itself when unknown."""
    for name, label, _ in LANGUAGES:
        if name == value:
            return label
    return value


def catalog(value: str | None = None) -> dict[str, str]:
    """The entries of `value` (the language in effect when None); empty for English."""
    return dict(_CATALOGS.get(value or _current, {}))


def tr(text: str, /, **values: Any) -> str:
    """`text` in the language in effect, with `values` put into its braces."""
    found = _CATALOGS.get(_current, {}).get(text, text)
    if not values:
        return found
    try:
        return found.format(**values)
    except (KeyError, IndexError, ValueError):
        return text.format(**values)

"""What may become a line of memory."""

from __future__ import annotations

import html
import re

from ulak.core import notes
from ulak.core.memory import fmt
from ulak.core.memory.messages import Refusal
from ulak.core.memory.search import STOP, fold
from ulak.core.redact.redactor import PLACEHOLDER_RE, Redactor

SIMILAR = 0.85
MIN_SIMILAR_WORDS = 3
ORIGIN = "/<memory>/"

ENTITY = re.compile(r"&(?:lt|gt|amp|quot|#39|#x27);")
_INVISIBLE = str.maketrans(
    {"\u200b": None, "\u200c": None, "\u200d": None, "\ufeff": None, "\u00a0": " "}
)
_BREAK = re.compile(r"(?:<br\s*/?>|&lt;br\s*/?&gt;)", re.IGNORECASE)
_NUMBERED = re.compile(r"^(?:\d{1,3}[.)]\s+|\u2022\s*)")
_LEADING_DATE = re.compile(r"^\[\d{4}-\d{2}-\d{2}\]\s+")
_SHOWN_DATE = re.compile(r"\s\(\d{2}-\d{2}\)$")
_WITHHELD = ("withheld: it contains a detected secret", "(withheld: it holds something")


def was_escaped(raw: str) -> bool:
    """Whether the chat turned `<` into `&lt;` in the whole reply."""
    return "<" not in raw and ">" not in raw and ENTITY.search(raw) is not None


def unescape(text: str) -> str:
    """The entities a chat makes, one level of them."""
    return ENTITY.sub(lambda match: html.unescape(match.group()), text)


def clean_line(text: str) -> str:
    """A fact as it is kept: one line, without bullet, number, date and what the view adds."""
    text = text.translate(_INVISIBLE).strip()
    if _BREAK.fullmatch(text):
        return ""
    text = _NUMBERED.sub("", notes.one_line(text))
    text = _LEADING_DATE.sub("", text)
    return _SHOWN_DATE.sub("", text).strip()


def check_form(text: str) -> None:
    if text.startswith("#"):
        raise Refusal("R-HEADING")
    if text.startswith("@@"):
        raise Refusal("R-AT")


def check_length(text: str, limit: int) -> None:
    if len(text) > limit:
        raise Refusal("R-LONG", n=limit)


# Secrets


def check_secret(text: str, redactor: Redactor) -> None:
    if PLACEHOLDER_RE.search(text) or any(mark in text for mark in _WITHHELD):
        raise Refusal("R-PLACEHOLDER")
    hits = redactor.redact(text, ORIGIN).hits if redactor.enabled else ()
    rule = hits[0][0] if hits else personal_number(text)
    if rule:
        raise Refusal("R-SECRET", rule=rule)


_TCKN = re.compile(r"(?<!\d)[1-9]\d{10}(?!\d)")
_IBAN = re.compile(r"(?<![A-Z0-9])[A-Z]{2}\d{2}[A-Z0-9]{11,30}")
_IBAN_SPACED = re.compile(r"(?<![A-Z0-9])[A-Z]{2}\d{2}(?: ?[A-Z0-9]{1,4}){3,9}")
_CARD = re.compile(r"(?<!\d)[3-6]\d{14,15}(?!\d)")
_PASSWORD = re.compile(
    r"(?i)\b(?:\u015fifre(?:m|si)?|sifre(?:m|si)?|parola(?:m|s\u0131|si)?|password|passwd)\b"
    r"\s*(?:[:=]|\bis\b|\bolarak\b)?\s*(?=\S*\d)\S{4,}"
)


def personal_number(text: str) -> str:
    """The rule for an identity, account or card number or a password in `text`, or ""."""
    # Numbers are written in groups; blanks between digits do not part them.
    upper = text.upper()
    joined = re.sub(r"(?<=\d) (?=\d)", "", upper)
    for candidate in (upper, joined):
        if any(_is_tckn(match.group()) for match in _TCKN.finditer(candidate)):
            return "tckn"
    for pattern in (_IBAN, _IBAN_SPACED):
        for match in pattern.finditer(upper):
            # Words after the number may have been taken along.
            groups = match.group().split(" ")
            if any(_is_iban("".join(groups[:n])) for n in range(len(groups), 0, -1)):
                return "iban"
    cards = re.sub(r"(?<=\d)[ -](?=\d)", "", upper)
    for candidate in (upper, cards):
        if any(_luhn(match.group()) for match in _CARD.finditer(candidate)):
            return "card"
    return "password_word" if _PASSWORD.search(text) else ""


def _is_tckn(number: str) -> bool:
    d = [int(c) for c in number]
    tenth = (sum(d[0:9:2]) * 7 - sum(d[1:8:2])) % 10
    return d[9] == tenth and d[10] == sum(d[:10]) % 10


def _is_iban(text: str) -> bool:
    if not 15 <= len(text) <= 34:
        return False
    moved = text[4:] + text[:4]
    return int("".join(str(int(c, 36)) for c in moved)) % 97 == 1


def _luhn(number: str) -> bool:
    total = 0
    for at, char in enumerate(reversed(number)):
        digit = int(char) * (2 if at % 2 else 1)
        total += digit - 9 if digit > 9 else digit
    return total % 10 == 0


# Lines that say the same


def same_key(text: str) -> str:
    """Two facts with one key are the same: without case, accents and punctuation."""
    return " ".join(re.sub(r"[^\w\s]|_", " ", fold(text)).split())


def like_it(text: str, lines: list[str]) -> str | None:
    """The line that says nearly the same as `text` (neither holds a date or bullet)."""
    mine = _words(text)
    if len(mine) < MIN_SIMILAR_WORDS:
        return None
    for line in lines:
        other = _words(line)
        if len(other) >= MIN_SIMILAR_WORDS:
            if len(mine & other) / len(mine | other) >= SIMILAR:
                return line
    return None


def _words(text: str) -> frozenset[str]:
    return frozenset(w[:5] for w in re.findall(r"[a-z0-9]+", fold(text)) if w not in STOP)


def texts(doc: fmt.Doc, at: list[int]) -> list[str]:
    return [fmt.split_fact(doc.body[n])[1] for n in at]

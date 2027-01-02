"""Words of memory lines: how they are compared, and the search over them (BM25)."""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

K1, B = 1.2, 0.75
MAX_QUERY = 40
MAX_LINES = 8
MAX_NAMED_FILES = 3
MAX_CHARS = 2_500
PHRASE_BONUS = 5.0

STOP = frozenset(
    """ve ile bir bu su o da de ki mi mu icin gibi daha cok en ama veya ya ne nasil neden hem her
    olan olarak kadar sonra once icinde uzerine diye ise yani bunu buna bunun sey
    the a an of to in on at for and or is are was be it this that with as by from not no do""".split()
)
_WORD = re.compile(r"[a-z0-9]+")


def fold(text: str) -> str:
    """Without case, accents and double blanks; the Turkish i with and without a dot are one."""
    text = text.replace("\u0130", "i").replace("I", "i").lower().replace("\u0131", "i")
    text = unicodedata.normalize("NFKD", text)
    return " ".join("".join(c for c in text if not unicodedata.combining(c)).split())


def tokens(text: str) -> list[str]:
    """The words to search by; `fileOps` is also `file` and `ops`."""
    found = _WORD.findall(fold(text))
    for word in re.findall(r"\w+", text):
        pieces = _camel(word)
        if len(pieces) > 1:
            found += [t for piece in pieces for t in _WORD.findall(fold(piece))]
    return [t for t in found if len(t) > 1 and t not in STOP]


def _camel(word: str) -> list[str]:
    cuts = [n for n in range(1, len(word)) if word[n - 1].islower() and word[n].isupper()]
    return [word[a:b] for a, b in zip([0, *cuts], [*cuts, len(word)], strict=True)]


def same_word(one: str, other: str) -> bool:
    """Whether two words are one, endings aside: by their first five letters."""
    if one.isdigit() or other.isdigit():
        return one == other
    short, long = sorted((one[:5], other[:5]), key=len)
    return short == long or (len(short) >= 3 and long.startswith(short))


@dataclass(frozen=True)
class Line:
    """One line of memory as it is searched."""

    path: str  # relative to the memory folder
    text: str  # as it is in the file
    words: tuple[str, ...]  # its own, its heading's and its file's


@dataclass(frozen=True)
class Hit:
    line: Line
    score: float


def rank(query: str, lines: Sequence[Line], scope: Iterable[Line]) -> tuple[list[Hit], list[str]]:
    """The lines of `scope` that fit `query`, best first, and the words looked for.

    How rare a word is counts over all `lines`. A phrase in double quotes
    that a line holds as it is lifts the line.
    """
    query = query.translate({0x201C: '"', 0x201D: '"', 0x2018: "'", 0x2019: "'"})
    phrases = [f for p in re.findall(r'"([^"]+)"', query) if (f := fold(p))]
    wanted = list(dict.fromkeys(tokens(query)))
    if not wanted:
        return [], []
    vocabulary = {word for line in lines for word in line.words}
    alike = {w: frozenset(v for v in vocabulary if same_word(w, v)) for w in wanted}
    counts = {id(line): Counter(line.words) for line in lines}
    total = len(lines)
    idf: dict[str, float] = {}
    for word in wanted:
        n = sum(1 for line in lines if not alike[word].isdisjoint(line.words))
        idf[word] = math.log(1 + (total - n + 0.5) / (n + 0.5))
    wanted = sorted(wanted, key=lambda w: -idf[w])[:MAX_QUERY]
    average = sum(len(line.words) for line in lines) / max(total, 1) or 1.0
    hits: list[Hit] = []
    for line in scope:
        count = counts.get(id(line)) or Counter(line.words)
        score = 0.0
        for word in wanted:
            tf = sum(count[v] for v in alike[word])
            if tf:
                long = K1 * (1 - B + B * len(line.words) / average)
                score += idf[word] * tf * (K1 + 1) / (tf + long)
        folded = fold(line.text) if phrases else ""
        score += PHRASE_BONUS * sum(1 for phrase in phrases if phrase in folded)
        if score > 0:
            hits.append(Hit(line, score))
    hits.sort(key=lambda hit: -hit.score)
    return hits, wanted

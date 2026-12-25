"""The parts of a file with their lines: definitions of code, headings, pages, sheets."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from ulak.core import documents
from ulak.core.context.outlines import language_of, located

_LEAD = re.compile(r"\s*(?:@|#|//|/\*|\*|--|<!--)")
_CLOSING = re.compile(r"\s*(?:[)\]}]|end\b)")
_HEADING = re.compile(r"(#{1,6}) ")
_NOT_CODE = frozenset({"markdown", "yaml", "toml"})


@dataclass(frozen=True)
class Part:
    start: int  # 1-based, inclusive
    end: int
    entry: str  # "def add", "## Payment", "page 3: Payment"

    @property
    def name(self) -> str:
        """What a READ calls it by."""
        head = _HEADING.match(self.entry)
        if head is not None:
            return self.entry[head.end() :]
        return self.entry.split(" ", 1)[-1].strip("[]") if " " in self.entry else self.entry


def parts(rel: str, lines: Sequence[str]) -> list[Part]:
    """Every part in the order of the file; a part holds those below it."""
    if documents.is_document(rel):
        found, code = documents.headings(lines), False
    else:
        found = list(located(rel, lines))
        code = is_code(rel, lines)
    ends = _code_ends(lines, found) if code else _heading_ends(found, len(lines))
    return [Part(at, end, entry) for (at, entry), end in zip(found, ends, strict=True)]


def is_code(rel: str, lines: Sequence[str]) -> bool:
    if documents.is_document(rel):
        return False
    language = language_of(rel, lines[0] if lines else "")
    return language is not None and language not in _NOT_CODE


def _level(entry: str) -> int:
    if entry.startswith(("page ", "slide ")):
        return 0
    heading = _HEADING.match(entry)
    return len(heading[1]) if heading is not None else 1


def _heading_ends(found: Sequence[tuple[int, str]], total: int) -> list[int]:
    """Up to the next heading of the same level or above; a page up to the next page."""
    ends: list[int] = []
    pages = any(_level(entry) == 0 for _, entry in found)
    for index, (_, entry) in enumerate(found):
        level = _level(entry)
        later = (
            at - 1
            for at, other in found[index + 1 :]
            if _level(other) <= level and not (pages and level and _level(other) == 0)
        )
        ends.append(next(later, total))
    return ends


def _code_ends(lines: Sequence[str], found: Sequence[tuple[int, str]]) -> list[int]:
    """By indentation: down to the next line that is not further in, closing brackets aside."""
    ends = []
    for at, _ in found:
        indent = _indent(lines[at - 1])
        end = at
        for number in range(at + 1, len(lines) + 1):
            line = lines[number - 1]
            if not line.strip():
                continue
            if _indent(line) <= indent:
                if _CLOSING.match(line):
                    end = number
                    if _opens(line):
                        continue
                    if line.strip().rstrip(";,") in ("}", ")", "]", "end", "})"):
                        break
                    continue
                if line.strip() == "{":
                    end = number
                    continue
                break
            end = number
        ends.append(end)
    return ends


def _opens(line: str) -> bool:
    return line.rstrip().endswith(("{", "(", "[", ":"))


def _indent(line: str) -> int:
    return len(line.expandtabs(4)) - len(line.expandtabs(4).lstrip())


def named(rel: str, lines: Sequence[str], name: str) -> list[Part]:
    """The parts called `name`, with the comments and decorators right above them.

    `Class.method` finds a method of that class. A heading may be given by
    a piece of its title when no title is exactly that.
    """
    every = parts(rel, lines)
    wanted = " ".join(name.split()).strip("`'\"").removesuffix("()")
    exact = [p for p in every if wanted in (p.name, p.entry)]
    if not exact:
        exact = [p for p in every if _fold(wanted) in (_fold(p.name), _fold(p.entry))]
    code = is_code(rel, lines)
    if not exact and code and re.search(r"\.|::|#", wanted):
        outer, inner = re.split(r"\.|::|#", wanted)[-2:]
        around = [p for p in every if p.name == outer]
        exact = [
            p for p in every if p.name == inner
            and any(a.start < p.start and p.end <= a.end for a in around)
        ]  # fmt: skip
    if not exact and not code:
        exact = [p for p in every if _fold(wanted) in _fold(p.entry)]
    return [_with_lead(lines, p) for p in exact] if code else exact


def _fold(text: str) -> str:
    """For comparing titles; the dotted and dotless i of Turkish count as one."""
    return " ".join(text.casefold().replace("i\u0307", "i").replace("\u0131", "i").split())


def _with_lead(lines: Sequence[str], part: Part) -> Part:
    start = part.start
    while start > 1 and _LEAD.match(lines[start - 2]):
        start -= 1
    return Part(start, part.end, part.entry)

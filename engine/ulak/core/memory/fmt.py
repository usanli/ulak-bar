"""The format of a memory file: a short header, headings and facts, one per line.

    ---
    description: Review habits of the team
    created: 2027-01-02
    updated: 2027-01-02
    ---
    ## Reviews
    - [2027-01-02] Small commits, messages in English.

What a user wrote in another way is kept as it is.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date

from ulak.core.memory.search import fold

# key -> the heading as it is written. Everything ulak does goes by the key.
SECTIONS = {
    "who": "Who", "work": "Work", "preferences": "Preferences",
    "status": "Status", "commands": "Commands", "decisions": "Decisions",
    "about": "About", "notes": "Notes",
}  # fmt: skip
PROFILE_SECTIONS = ("who", "work", "preferences")
PROJECT_SECTIONS = ("status", "commands", "decisions", "about", "notes")
# Sections whose lines show their date to the model.
DATED = ("status", "decisions")
STATUS_LINES = 3
MAX_DESCRIPTION = 160
DERIVED_DESCRIPTION = 80

_HEADER_LINES = 20
_DATE = re.compile(r"\[(\d{4}-\d{2}-\d{2})\]\s+")
_FIELD = re.compile(r"([A-Za-z_]+)\s*:\s*(.*)")


def today() -> str:
    return date.today().isoformat()


def is_heading(line: str) -> bool:
    return line.startswith("## ")


def is_fact(line: str) -> bool:
    return line.startswith("- ")


def split_fact(line: str) -> tuple[str, str]:
    """(date or "", text) of a line, without its bullet."""
    text = line.strip()
    text = text[2:].strip() if text.startswith(("- ", "* ")) else text
    found = _DATE.match(text)
    return (found[1], text[found.end() :]) if found else ("", text)


def fact(text: str, day: str) -> str:
    return f"- [{day}] {text}"


def heading_key(name: str) -> str:
    """A heading as it is compared: `#Test Commands` and `test-commands` are one."""
    return re.sub(r"-+", "-", re.sub(r"[^a-z0-9-]", "-", fold(name))).strip("-")


def section_of(heading: str) -> str | None:
    """The key in SECTIONS of a heading of a file."""
    key = heading_key(heading)
    return next((k for k, name in SECTIONS.items() if heading_key(name) == key), None) or (
        key if key in SECTIONS else None
    )


@dataclass(frozen=True)
class Section:
    heading: str | None  # None before the first heading
    start: int  # the first line below the heading
    end: int  # one past its last line


@dataclass
class Doc:
    """A file: the lines of its header (None without one) and of its body."""

    header: list[str] | None = None
    body: list[str] = field(default_factory=list)
    broken: bool = False  # a header that does not end

    @classmethod
    def parse(cls, data: bytes) -> Doc:
        text = data.decode("utf-8-sig", errors="replace")
        lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        if lines and lines[-1] == "":
            lines.pop()
        if not lines or lines[0] != "---":
            return cls(None, lines)
        for at in range(1, min(len(lines), _HEADER_LINES)):
            if lines[at] == "---":
                return cls(lines[1:at], lines[at + 1 :])
        return cls(None, lines, broken=True)

    def encode(self) -> bytes:
        head = [] if self.header is None else ["---", *self.header, "---"]
        return ("\n".join([*head, *self.body]).rstrip("\n") + "\n").encode("utf-8")

    def copy(self) -> Doc:
        header = None if self.header is None else list(self.header)
        return Doc(header, list(self.body), self.broken)

    # The header

    def get(self, name: str) -> str:
        for line in self.header or ():
            found = _FIELD.fullmatch(line.strip())
            if found and found[1].lower() == name:
                return found[2].strip()
        return ""

    def set(self, name: str, value: str) -> None:
        if self.header is None:
            self.header = []
        for at, line in enumerate(self.header):
            found = _FIELD.fullmatch(line.strip())
            if found and found[1].lower() == name:
                self.header[at] = f"{name}: {value}"
                return
        order = ("description", "created", "updated")
        before = order[: order.index(name)]
        at = 0
        for n, line in enumerate(self.header):
            found = _FIELD.fullmatch(line.strip())
            if found and found[1].lower() in before:
                at = n + 1
        self.header.insert(at, f"{name}: {value}")

    def touch(self) -> None:
        """The header as it has to be after a change."""
        if not self.get("description"):
            self.set("description", self.described())
        if not self.get("created"):
            self.set("created", today())
        self.set("updated", today())

    def described(self) -> str:
        """What the file is about: its description, or its first fact."""
        given = self.get("description")
        if given:
            return given
        first = next((line for line in self.body if is_fact(line)), "")
        return short(split_fact(first)[1], DERIVED_DESCRIPTION) or "no description"

    # The body

    def sections(self) -> list[Section]:
        heads = [n for n, line in enumerate(self.body) if is_heading(line)]
        out = [Section(None, 0, heads[0] if heads else len(self.body))]
        for at, head in enumerate(heads):
            end = heads[at + 1] if at + 1 < len(heads) else len(self.body)
            out.append(Section(self.body[head][3:].strip(), head + 1, end))
        return out

    def section(self, name: str) -> Section | None:
        """The section a command names: by its key in SECTIONS or as it reads."""
        key = heading_key(name)
        shown = heading_key(SECTIONS[key]) if key in SECTIONS else key
        for section in self.sections():
            if section.heading is not None and heading_key(section.heading) in (key, shown):
                return section
        return None

    def lines(self, section: Section | None = None) -> list[int]:
        """Where the lines with text are that are no headings."""
        start, end = (section.start, section.end) if section else (0, len(self.body))
        return [
            n for n in range(start, end) if self.body[n].strip() and not is_heading(self.body[n])
        ]

    def add(self, line: str, section: str = "", *, as_is: bool = False) -> None:
        """Put a fact below the last one of its section; the section is made when missing.

        `as_is`: a new heading is the name itself, as the slugs in inbox.md.
        """
        if not section:
            while self.body and not self.body[-1].strip():
                self.body.pop()
            self.body.append(line)
            return
        found = self.section(section)
        if found is None:
            while self.body and not self.body[-1].strip():
                self.body.pop()
            self.body += [f"## {section if as_is else new_heading(section)}", line]
            return
        filled = self.lines(found)
        self.body.insert(filled[-1] + 1 if filled else found.start, line)

    def trim_status(self) -> list[str]:
        """Drop the oldest lines of Status beyond its three."""
        gone: list[str] = []
        for section in self.sections():
            if section.heading is None or section_of(section.heading) != "status":
                continue
            at = self.lines(section)
            gone += [self.body.pop(n) for n in reversed(at[: max(len(at) - STATUS_LINES, 0)])]
            break
        return gone[::-1]


def new_heading(name: str) -> str:
    key = heading_key(name)
    if key in SECTIONS:
        return SECTIONS[key]
    text = key.replace("-", " ")
    return text[:1].upper() + text[1:]


def view(doc: Doc) -> list[str]:
    """The body as every chat starts with it: short, without what the model needs not see."""
    out: list[str] = []
    for section in doc.sections():
        lines = doc.lines(section)
        if not lines:
            continue
        if section.heading is not None:
            out.append(f"#### {section.heading}")
        dated = section.heading is not None and section_of(section.heading) in DATED
        for n in lines:
            line = doc.body[n].rstrip()
            day, text = split_fact(line)
            if is_fact(line) and day:
                line = f"- {text} ({day[5:]})" if dated else f"- {text}"
            out.append(line)
    return out


def short(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."


def template(description: str, sections: Sequence[str] = ()) -> bytes:
    body: list[str] = []
    for key in sections:
        body += [f"## {SECTIONS[key]}", ""]
    doc = Doc([], body[:-1])
    doc.set("description", description)
    doc.touch()
    return doc.encode()

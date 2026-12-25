"""Regular-expression outlines for the repository map.

`outline(rel, lines)` returns one short entry per definition found, such as
`def main`, `class App` or `## Install`, in file order. `language_of(rel,
first_line)` names the language a file is outlined as, or None when the file
has no outline (the map then prints `outline: none`).

The language is chosen by file extension, compared in lower case. A file
whose last path component has no extension (a dotfile such as `.bashrc`
counts as having none) is sniffed for a shebang line instead.

Every rule is a regular expression applied to one line, anchored at the
start of the line, with the named groups `name` and, when the rule matches
several kinds, `kind`. The first rule of a language that matches a line
decides that line; a line produces at most one entry. The tables below are
data: adding a language is adding a row to `EXTENSIONS` and an entry to
`_RULES`.

Limits that keep a pass over a large file cheap and the result small:
lines longer than `MAX_LINE_CHARS` are skipped (minified code), an entry is
shortened to `MAX_ENTRY_CHARS`, and at most `MAX_ENTRIES` entries are
returned. Patterns use `[ \\t]` instead of `\\s` where whitespace runs are
repeated, so that no pattern backtracks badly on a line of spaces.

Four languages have more than a flat rule table. Markdown skips headings
inside fenced code blocks. TOML reports root keys only before the first
table header, because every later key belongs to a table. YAML reports
top-level keys only. C and C++ drop control-flow keywords that look like
function definitions.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass

MAX_ENTRIES = 500
MAX_ENTRY_CHARS = 80
MAX_LINE_CHARS = 1000

EXTENSIONS: dict[str, str] = {
    "py": "python",
    "pyi": "python",
    "pyw": "python",
    "js": "javascript",
    "jsx": "javascript",
    "mjs": "javascript",
    "cjs": "javascript",
    "ts": "typescript",
    "tsx": "typescript",
    "mts": "typescript",
    "cts": "typescript",
    "go": "go",
    "java": "java",
    "kt": "kotlin",
    "kts": "kotlin",
    "cs": "csharp",
    "scala": "scala",
    "rs": "rust",
    "rb": "ruby",
    "php": "php",
    "c": "c",
    "h": "c",
    "cpp": "cpp",
    "hpp": "cpp",
    "cc": "cpp",
    "cxx": "cpp",
    "hh": "cpp",
    "hxx": "cpp",
    "swift": "swift",
    "lua": "lua",
    "sh": "shell",
    "bash": "shell",
    "zsh": "shell",
    "ps1": "powershell",
    "sql": "sql",
    "md": "markdown",
    "markdown": "markdown",
    "yaml": "yaml",
    "yml": "yaml",
    "toml": "toml",
}

# Interpreter name (version digits and dots removed) to language, for shebangs.
INTERPRETERS: dict[str, str] = {
    "python": "python",
    "pypy": "python",
    "node": "javascript",
    "nodejs": "javascript",
    "ruby": "ruby",
    "php": "php",
    "lua": "lua",
    "luajit": "lua",
    "bash": "shell",
    "sh": "shell",
    "zsh": "shell",
    "dash": "shell",
    "ksh": "shell",
    "ash": "shell",
    "pwsh": "powershell",
    "powershell": "powershell",
}

_C_KEYWORDS = frozenset(
    {"if", "for", "while", "switch", "return", "sizeof", "else", "do", "case", "catch"}
    | {"defined", "typedef", "throw", "new", "delete", "using", "alignof", "typeof"}
)
_CODE_KEYWORDS = frozenset({"if", "for", "while", "switch", "catch", "return", "new", "throw"})


@dataclass(frozen=True)
class Rule:
    """One line pattern. `kind` is fixed text, or None to take the `kind` group."""

    pattern: re.Pattern[str]
    kind: str | None = None
    exclude: frozenset[str] = frozenset()
    strip: str = ""


def _rule(
    pattern: str,
    kind: str | None = None,
    *,
    exclude: frozenset[str] = frozenset(),
    strip: str = "",
    ignore_case: bool = False,
) -> Rule:
    flags = re.IGNORECASE if ignore_case else 0
    return Rule(re.compile(pattern, flags), kind, exclude, strip)


# Modifier words that may precede a type or function keyword in the JVM, .NET
# and Swift families. A closed list: an open word list would match prose.
_MODS = (
    r"(?:(?:public|private|protected|internal|static|final|abstract|sealed|open|data"
    r"|enum|inner|partial|readonly|unsafe|override|virtual|async|case|implicit|lazy"
    r"|value|annotation|companion|expect|actual|suspend|tailrec|inline|operator"
    r"|infix|external|synchronized|native|default|const|lateinit|new)[ \t]+)*"
)

_METHOD_MODS = (
    r"(?:(?:public|private|protected|internal|static|final|abstract|override|virtual"
    r"|async|synchronized|native|default|sealed|new|extern|unsafe|partial)[ \t]+)+"
)


def _type_rule(kinds: str) -> Rule:
    return _rule(rf"^[ \t]*{_MODS}(?P<kind>{kinds})[ \t]+(?P<name>\w+)")


def _method_rule() -> Rule:
    return _rule(
        rf"^[ \t]*{_METHOD_MODS}[\w<>\[\],.?][\w<>\[\],.? ]*?[ \t]+(?P<name>\w+)[ \t]*\(",
        "method",
        exclude=_CODE_KEYWORDS,
    )


_JS_FUNCTION = _rule(
    r"^[ \t]*(?:export[ \t]+)?(?:default[ \t]+)?(?:declare[ \t]+)?(?:abstract[ \t]+)?"
    r"(?:async[ \t]+)?(?P<kind>function|class)\*?[ \t]+(?P<name>[\w$]+)"
)
_JS_BINDING = _rule(
    r"^[ \t]*(?:export[ \t]+)?(?P<kind>const|let|var)[ \t]+(?P<name>[\w$]+)"
    r"(?:[ \t]*:[^=]+)?[ \t]*=[ \t]*(?:async[ \t]*)?(?:\(|function\b|[\w$]+[ \t]*=>)"
)
_TS_DECLARATION = _rule(
    r"^[ \t]*(?:export[ \t]+)?(?:default[ \t]+)?(?:declare[ \t]+)?(?:const[ \t]+)?"
    r"(?P<kind>interface|type|enum|namespace|module)[ \t]+(?P<name>[\w$]+)"
)

_CLASS_LIKE_C = _rule(
    r"^[ \t]*(?:typedef[ \t]+)?(?P<kind>class|struct|namespace|enum|union)[ \t]+"
    r"(?:(?:class|struct)[ \t]+)?(?P<name>[\w:]+)"
    r"(?=[ \t]*(?:$|[:{<]|final\b|//|/\*))"
)
_C_FUNCTION = _rule(
    r"^[A-Za-z_][\w \t\*&:<>,~]*[ \t][*&]*(?P<name>[\w:~]+)[ \t]*\([^;{]*(?:\{.*)?$",
    "function",
    exclude=_C_KEYWORDS,
)
_CPP_QUALIFIED = _rule(
    r"^(?P<name>[A-Za-z_]\w*(?:<[^>]*>)?::~?\w+)[ \t]*\([^;{]*(?:\{.*)?$",
    "function",
    exclude=_C_KEYWORDS,
)

_SWIFT_MODS = (
    r"(?:(?:public|private|fileprivate|internal|open|final|static|class|override"
    r"|mutating|nonmutating|indirect|@\w+(?:\([^)]*\))?)[ \t]+)*"
)

_RULES: dict[str, tuple[Rule, ...]] = {
    "python": (_rule(r"^[ \t]*(?:async[ \t]+)?(?P<kind>def|class)[ \t]+(?P<name>\w+)"),),
    "javascript": (_JS_FUNCTION, _JS_BINDING),
    "typescript": (_TS_DECLARATION, _JS_FUNCTION, _JS_BINDING),
    "go": (
        _rule(
            r"^func[ \t]+(?:\((?:\w+[ \t]+)?\*?[\w.\[\], ]+\)[ \t]+)?(?P<name>\w+)",
            "func",
        ),
        _rule(r"^type[ \t]+(?P<name>\w+)", "type"),
    ),
    "java": (_type_rule("class|interface|enum|record"), _method_rule()),
    "kotlin": (
        _type_rule("class|interface|object"),
        _rule(
            rf"^[ \t]*{_MODS}(?P<kind>fun)[ \t]+(?!interface\b)(?:<[^>]*>[ \t]+)?"
            r"(?:[\w<>?,]+\.)?(?P<name>\w+)"
        ),
    ),
    "csharp": (
        _rule(r"^[ \t]*(?P<kind>namespace)[ \t]+(?P<name>[\w.]+)"),
        _type_rule("class|interface|enum|record|struct"),
        _method_rule(),
    ),
    "scala": (
        _type_rule("class|trait|object"),
        _rule(rf"^[ \t]*{_MODS}(?P<kind>def)[ \t]+(?P<name>\w+)"),
    ),
    "rust": (
        _rule(
            r"^[ \t]*(?:unsafe[ \t]+)?(?P<kind>impl)(?:<[^{]*?>(?=[ \t]))?[ \t]+"
            r"(?P<name>[^{]+?)[ \t]*(?:\{|where\b|$)"
        ),
        _rule(
            r"^[ \t]*(?:pub(?:\([^)]*\))?[ \t]+)?"
            r'(?:(?:const|async|unsafe|extern(?:[ \t]+"[^"]*")?)[ \t]+)*'
            r"(?P<kind>fn|struct|enum|trait|mod|type|union)[ \t]+(?P<name>\w+)"
        ),
    ),
    "ruby": (_rule(r"^[ \t]*(?P<kind>class|module|def)[ \t]+(?P<name>[\w.?!:]+)"),),
    "php": (
        _rule(
            r"^[ \t]*(?:(?:abstract|final|public|private|protected|static|readonly)[ \t]+)*"
            r"(?P<kind>class|interface|trait|enum|function)[ \t]+&?(?P<name>\w+)"
        ),
    ),
    "c": (_CLASS_LIKE_C, _C_FUNCTION, _CPP_QUALIFIED),
    "cpp": (_CLASS_LIKE_C, _C_FUNCTION, _CPP_QUALIFIED),
    "swift": (
        _rule(
            rf"^[ \t]*{_SWIFT_MODS}(?P<kind>func|class|struct|enum|protocol|extension|actor)"
            r"[ \t]+(?P<name>[\w.]+)"
        ),
    ),
    "lua": (
        _rule(r"^[ \t]*(?:local[ \t]+)?function[ \t]+(?P<name>[\w.:]+)", "function"),
        _rule(r"^[ \t]*(?:local[ \t]+)?(?P<name>[\w.:]+)[ \t]*=[ \t]*function\b", "function"),
    ),
    "shell": (
        _rule(r"^[ \t]*(?:function[ \t]+)?(?P<name>[\w-]+)[ \t]*\(\)", "function"),
        _rule(r"^[ \t]*function[ \t]+(?P<name>[\w-]+)", "function"),
    ),
    "powershell": (
        _rule(
            r"^[ \t]*(?P<kind>function|filter)[ \t]+(?:(?:global|script|local|private):)?"
            r"(?P<name>[\w-]+)",
            ignore_case=True,
        ),
    ),
    "sql": (
        _rule(
            r"^[ \t]*create[ \t]+(?:or[ \t]+(?:replace|alter)[ \t]+)?"
            r"(?:(?:unique|materialized|temp|temporary|global|local|clustered|nonclustered)"
            r"[ \t]+)*"
            r"(?P<kind>table|view|function|procedure|index|trigger|type|schema|sequence)[ \t]+"
            r"(?:if[ \t]+not[ \t]+exists[ \t]+)?(?P<name>[\w.\"`\[\]]+)",
            strip='"`[]',
            ignore_case=True,
        ),
    ),
}

_MD_HEADING = re.compile(r"^(#{1,3})[ \t]+(.+?)[ \t]*$")
_MD_CLOSING_HASHES = re.compile(r"[ \t]+#+$")
_MD_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_YAML_KEY = re.compile(r"^(?P<name>[\w.-]+)[ \t]*:(?:[ \t]|$)")
_TOML_ARRAY_TABLE = re.compile(r"^\[\[(?P<name>[\w.-]+)\]\]")
_TOML_TABLE = re.compile(r"^\[(?P<name>[\w.-]+)\]")
_TOML_KEY = re.compile(r"^(?P<name>[\w.-]+)[ \t]*=")
_INTERPRETER_NAME = re.compile(r"^([a-z]+)[\d.]*$")


def language_of(rel: str, first_line: str) -> str | None:
    """Name the language `rel` is outlined as, or None when it has no outline.

    `rel` may use either path separator. `first_line` is only read when the
    file name has no extension; a leading BOM and a trailing line ending are
    ignored.
    """
    base = rel.replace("\\", "/").rsplit("/", 1)[-1]
    dot = base.rfind(".")
    if dot > 0:
        return EXTENSIONS.get(base[dot + 1 :].lower())
    return _sniff_shebang(first_line)


def _sniff_shebang(first_line: str) -> str | None:
    line = first_line.lstrip("\ufeff").strip()
    if not line.startswith("#!"):
        return None
    parts = line[2:].split()
    if not parts:
        return None
    program = _program_name(parts[0])
    if program == "env":
        for word in parts[1:]:
            if word.startswith("-") or "=" in word:
                continue
            program = _program_name(word)
            break
        else:
            return None
    match = _INTERPRETER_NAME.match(program)
    if match is None:
        return None
    return INTERPRETERS.get(match.group(1))


def _program_name(path: str) -> str:
    return path.replace("\\", "/").rsplit("/", 1)[-1].lower()


def outline(rel: str, lines: Sequence[str]) -> tuple[str, ...]:
    """The definitions found in `lines`, as `located` gives them, without their lines."""
    return tuple(entry for _, entry in located(rel, lines)[:MAX_ENTRIES])


def located(rel: str, lines: Sequence[str]) -> tuple[tuple[int, str], ...]:
    """Return the definitions found in `lines`: line number and one short entry each.

    The result is empty both for a language without an outline and for a
    file of a known language that defines nothing; callers that need to
    tell the two apart ask `language_of`.
    """
    language = language_of(rel, lines[0] if lines else "")
    if language is None:
        return ()
    handler = _SPECIAL.get(language)
    if handler is not None:
        entries = handler(lines)
    else:
        entries = _apply_rules(_RULES.get(language, ()), lines)
    return tuple((number, _shorten(entry)) for number, entry in entries)


def _clean_lines(lines: Sequence[str]) -> list[tuple[int, str]]:
    cleaned = []
    for number, raw in enumerate(lines, 1):
        line = raw.rstrip("\r\n")
        if len(line) <= MAX_LINE_CHARS:
            cleaned.append((number, line))
    return cleaned


def _apply_rules(rules: tuple[Rule, ...], lines: Sequence[str]) -> list[tuple[int, str]]:
    entries: list[tuple[int, str]] = []
    for number, line in _clean_lines(lines):
        entry = _match_rules(rules, line)
        if entry is not None:
            entries.append((number, entry))
    return entries


def _match_rules(rules: tuple[Rule, ...], line: str) -> str | None:
    for rule in rules:
        match = rule.pattern.match(line)
        if match is None:
            continue
        name = match.group("name")
        if rule.strip:
            name = name.translate({ord(ch): None for ch in rule.strip})
        if not name or name in rule.exclude:
            continue
        kind = rule.kind if rule.kind is not None else match.group("kind").lower()
        return f"{kind} {name}"
    return None


def _shorten(entry: str) -> str:
    entry = " ".join(entry.split())
    if len(entry) > MAX_ENTRY_CHARS:
        return entry[: MAX_ENTRY_CHARS - 3] + "..."
    return entry


def _markdown(lines: Sequence[str]) -> list[tuple[int, str]]:
    entries: list[tuple[int, str]] = []
    fence = ""
    for number, line in _clean_lines(lines):
        opening = _MD_FENCE.match(line)
        if opening is not None:
            marker = opening.group(1)
            if not fence:
                fence = marker[0] * len(marker)
            elif marker[0] == fence[0] and len(marker) >= len(fence):
                fence = ""
            continue
        if fence:
            continue
        heading = _MD_HEADING.match(line)
        if heading is None:
            continue
        text = _MD_CLOSING_HASHES.sub("", heading.group(2)).strip()
        if text:
            entries.append((number, f"{heading.group(1)} {text}"))
    return entries


def _yaml(lines: Sequence[str]) -> list[tuple[int, str]]:
    entries: list[tuple[int, str]] = []
    for number, line in _clean_lines(lines):
        match = _YAML_KEY.match(line)
        if match is not None:
            entries.append((number, match.group("name")))
    return entries


def _toml(lines: Sequence[str]) -> list[tuple[int, str]]:
    entries: list[tuple[int, str]] = []
    in_table = False
    for number, line in _clean_lines(lines):
        array_table = _TOML_ARRAY_TABLE.match(line)
        if array_table is not None:
            in_table = True
            entries.append((number, f"[[{array_table.group('name')}]]"))
        else:
            table = _TOML_TABLE.match(line)
            if table is not None:
                in_table = True
                entries.append((number, f"[{table.group('name')}]"))
            elif not in_table:
                key = _TOML_KEY.match(line)
                if key is not None:
                    entries.append((number, key.group("name")))
    return entries


_SPECIAL: dict[str, Callable[[Sequence[str]], list[tuple[int, str]]]] = {
    "markdown": _markdown,
    "yaml": _yaml,
    "toml": _toml,
}

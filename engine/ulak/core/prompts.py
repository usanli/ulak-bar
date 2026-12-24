"""Prompt templates: lookup, rendering, export and the protocol section.

DESIGN.md section 13. Templates are Markdown files with `${name}`
placeholders, rendered with `string.Template.safe_substitute`, so an unknown
placeholder stays in the text as written. The defaults ship in the package
`ulak.prompts` and are read through `importlib.resources`, which also works
inside the zipapp (DESIGN.md section 3.5).

Lookup order for a template `turn.md` and the backend `clipboard`:

1. `<project>/.ulak/prompts/clipboard/turn.md`
2. `<project>/.ulak/prompts/turn.md`
3. `<global config dir>/prompts/clipboard/turn.md`
4. `<global config dir>/prompts/turn.md`
5. the packaged default; with plain replies (`[backends.clipboard]
   plain_replies`) the one in `plain/`, where there is one

`project_dir` is the repository root and `global_dir` the global configuration
directory; the `.ulak/prompts` and `prompts` parts are added here.

A project template comes with the repository, so a clone could commit
`.ulak/prompts/system.md` as a link to a file elsewhere on the machine. Once
its links are followed, a project template has to stay inside
`<project>/.ulak/prompts`, or `resolve` raises ConfigError (DESIGN.md section
9.2: no file outside the root reaches the backend). Templates in the global
directory are the user's own and their links are followed.
"""

from __future__ import annotations

import errno
import os
import re
import stat
import string
from collections.abc import Iterator
from importlib import resources
from pathlib import Path
from typing import TYPE_CHECKING

from ulak.core.policy import _real, _Unresolvable, _within
from ulak.core.types import ConfigError, ToolSpec
from ulak.platform import fileops
from ulak.platform.paths import long_path

if TYPE_CHECKING:
    from ulak.tools import ToolRegistry

__all__ = [
    "PACKAGED",
    "Templates",
    "protocol_examples",
    "protocol_section",
    "protocol_verbs",
]

PACKAGED = "packaged"  # the origin reported for a packaged default

_PACKAGE = "ulak.prompts"
_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*\.md")
_BACKEND = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
_MAX_BYTES = 1 << 20  # a template larger than this is a mistake, not a prompt


def _reason(exc: OSError) -> str:
    return exc.strerror or type(exc).__name__


def _user_file(path: Path) -> bool:
    """True for a regular file, False when nothing usable is there.

    `os.stat` is used instead of `Path.is_file`, which on Python 3.11 raises
    PermissionError and on 3.12 and later returns False for the same file;
    any error other than "not there" becomes ConfigError on every version.
    A directory named like a template is skipped; a dangling link is not
    there.
    """
    try:
        info = os.stat(long_path(path))
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.ENOTDIR):
            return False
        raise ConfigError(f"cannot read template {path}: {_reason(exc)}") from exc
    except ValueError as exc:  # a NUL or an invalid name in the directory
        raise ConfigError(f"cannot read template {path}: {exc}") from exc
    if stat.S_ISDIR(info.st_mode):
        return False
    if not stat.S_ISREG(info.st_mode):
        raise ConfigError(f"template {path} is not a regular file")
    return True


def _decode(data: bytes, *, user_file: bool) -> str:
    """Text with LF line ends; a user file may carry a BOM and CRLF (Notepad)."""
    text = data.decode("utf-8-sig" if user_file else "utf-8")
    return text.replace("\r\n", "\n").replace("\r", "\n")


class Templates:
    """Template lookup with project and global overrides (DESIGN.md section 13)."""

    def __init__(
        self,
        project_dir: Path | None,
        global_dir: Path | None,
        backend: str,
        *,
        plain: bool = False,
    ) -> None:
        if backend and (_BACKEND.fullmatch(backend) is None or backend in {".", ".."}):
            raise ConfigError(
                f"backend name {backend!r} cannot be used as a prompts directory name"
            )
        self._backend = backend
        self._plain = plain
        self._project_dir = None if project_dir is None else Path(project_dir)
        self.project_prompts: Path | None = (
            None if project_dir is None else Path(project_dir) / ".ulak" / "prompts"
        )
        self.global_prompts: Path | None = (
            None if global_dir is None else Path(global_dir) / "prompts"
        )

    def names(self) -> tuple[str, ...]:
        """The packaged template names, sorted."""
        root = resources.files(_PACKAGE)
        return tuple(
            sorted(
                item.name for item in root.iterdir() if item.name.endswith(".md") and item.is_file()
            )
        )

    def resolve(self, name: str) -> tuple[str, str]:
        """The template text and its origin: a file path, or "packaged"."""
        if _NAME.fullmatch(name) is None:
            raise ConfigError(
                f"template name {name!r} must be a plain file name ending in .md, "
                "without directories"
            )
        for path, in_project in self._candidates(name):
            if not _user_file(path):
                continue
            source = self._contained(path) if in_project else path
            return self._read_user_file(source, path), str(path)
        packaged = resources.files(_PACKAGE).joinpath(name)
        if self._plain:
            variant = resources.files(_PACKAGE).joinpath("plain").joinpath(name)
            packaged = variant if variant.is_file() else packaged
        if not packaged.is_file():
            raise ConfigError(
                f"unknown template {name}; packaged templates are {', '.join(self.names())}"
            )
        return _decode(packaged.read_bytes(), user_file=False), PACKAGED

    def render(self, name: str, /, **values: str) -> str:
        """Resolve `name` and fill its placeholders; unknown ones stay as written.

        Values are converted with `str` and are not substituted again, so a
        file that contains `${task}` cannot inject anything.
        """
        text, _origin = self.resolve(name)
        mapping = {
            key: value if isinstance(value, str) else str(value) for key, value in values.items()
        }
        return string.Template(text).safe_substitute(mapping)

    def render_protocol(self, registry: ToolRegistry, *, full: bool = True) -> str:
        """`protocol.md` with `${verbs}` and `${examples}` generated from the registry.

        With `full` False the examples, and their "Examples:" lead-in, are
        left out. Trailing blank lines are removed in both cases, so the text
        ends with one line end.
        """
        text = self.render(
            "protocol.md",
            verbs=protocol_verbs(registry),
            examples=protocol_examples(registry) if full else "",
        )
        return text.rstrip() + "\n"

    def export(self, target_dir: Path, overwrite: bool) -> list[Path]:
        """Copy the packaged defaults into `target_dir`; return the files written.

        An existing file is kept unless `overwrite` is true. The files are
        written as UTF-8 with LF line ends, whatever the platform. A link in
        place of a template is replaced, not followed.

        Errors raise ConfigError naming the path, a failed write included
        (fileops.FileOpError is turned into ConfigError and its hint is kept
        in the message). Every destination is checked before the first file
        is written, so a directory in the way stops the export before it
        starts; an error during the writes (a full disk, say) leaves the
        files written before it in place.
        """
        target = Path(target_dir)
        try:
            target.mkdir(parents=True, exist_ok=True)
        except FileExistsError as exc:
            raise ConfigError(f"cannot export templates to {target}: not a directory") from exc
        except OSError as exc:
            raise ConfigError(f"cannot export templates to {target}: {_reason(exc)}") from exc
        root = resources.files(_PACKAGE)
        pending: list[tuple[str, Path]] = []
        for name in self.names():
            destination = target / name
            try:
                info: os.stat_result | None = os.lstat(destination)
            except FileNotFoundError:
                info = None
            except OSError as exc:
                raise ConfigError(f"cannot export {destination}: {_reason(exc)}") from exc
            if info is not None and not overwrite:
                continue
            if info is not None and stat.S_ISDIR(info.st_mode):
                raise ConfigError(
                    f"cannot export {destination}: a directory is in the way; nothing was written"
                )
            pending.append((name, destination))
        written: list[Path] = []
        for name, destination in pending:
            text = _decode(root.joinpath(name).read_bytes(), user_file=False)
            try:
                fileops.atomic_write_bytes(destination, text.encode("utf-8"))
            except fileops.FileOpError as exc:
                # A read-only or locked target, or a directory that refuses the
                # temporary file: same error type as the other export failures.
                hint = f" {exc.hint}" if exc.hint else ""
                raise ConfigError(f"cannot export {destination}: {exc}.{hint}") from exc
            except OSError as exc:
                raise ConfigError(f"cannot export {destination}: {_reason(exc)}") from exc
            written.append(destination)
        return written

    def _candidates(self, name: str) -> Iterator[tuple[Path, bool]]:
        """Each candidate path and whether it lies in the project directory."""
        for base, in_project in ((self.project_prompts, True), (self.global_prompts, False)):
            if base is None:
                continue
            if self._backend:
                yield base / self._backend / name, in_project
            yield base / name, in_project

    def _contained(self, path: Path) -> Path:
        """The real path of a project template, which has to stay in `.ulak/prompts`.

        The allowed directory is built from the real repository root, so a
        linked `.ulak` or `.ulak/prompts` that points elsewhere is refused too.
        """
        assert self._project_dir is not None
        try:
            allowed = _real(self._project_dir) / ".ulak" / "prompts"
            real = _real(path)
        except _Unresolvable as exc:
            raise ConfigError(f"cannot resolve template {path}: {exc}") from None
        if not _within(real, allowed):
            raise ConfigError(
                f"template {path} is a link to a file outside {self.project_prompts}; "
                "a project template has to be a file in that directory"
            )
        return real

    @staticmethod
    def _read_user_file(source: Path, path: Path) -> str:
        """Read `source` (the file itself) and report errors under `path`."""
        try:
            with open(long_path(source), "rb") as handle:
                data = handle.read(_MAX_BYTES + 1)
        except OSError as exc:
            raise ConfigError(f"cannot read template {path}: {_reason(exc)}") from exc
        if len(data) > _MAX_BYTES:
            raise ConfigError(f"template {path} is larger than {_MAX_BYTES} bytes")
        try:
            return _decode(data, user_file=True)
        except UnicodeDecodeError as exc:
            raise ConfigError(f"template {path} is not valid UTF-8: {exc.reason}") from exc


# The protocol section is built from the registry, so a new tool needs no
# template change (DESIGN.md section 13).

_KIND_NOTE = {
    "single_line": "one line",
    "body": "body lines follow, closed by `@@ END`",
    "edit": "one or more `@@ SEARCH` and `@@ REPLACE` sections, closed by `@@ END`",
}


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _verb_line(spec: ToolSpec) -> str:
    description = _one_line(spec.description).rstrip(".")
    note = _KIND_NOTE.get(spec.kind, "")
    head = f"- `@@ {spec.verb}`" + (f" ({note})" if note else "")
    return f"{head}: {description}." if description else head


def _fence(text: str) -> str:
    """A backtick fence longer than any run of backticks in `text`, at least four."""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    return "`" * max(4, longest + 1)


def protocol_verbs(registry: ToolRegistry) -> str:
    """One line per verb: the sentinel, how the block ends, and the description."""
    return "\n".join(_verb_line(spec) for spec in registry.all())


def protocol_examples(registry: ToolRegistry) -> str:
    """An "Examples:" line, then each verb's example in a fence longer than anything in it.

    Empty when no verb has an example, so a template never shows the lead-in
    alone.
    """
    parts: list[str] = []
    for spec in registry.all():
        example = spec.example.strip("\n")
        if not example.strip():
            continue
        fence = _fence(example)
        parts.append(f"Example of `@@ {spec.verb}`:\n\n{fence}\n{example}\n{fence}")
    return "\n\n".join(["Examples:", *parts]) if parts else ""


def protocol_section(registry: ToolRegistry, full: bool) -> str:
    """The verb lines and, when `full`, the examples after them.

    For a mode, pass `ToolRegistry(registry.for_mode(mode))`.
    """
    verbs = protocol_verbs(registry)
    if not full:
        return verbs
    examples = protocol_examples(registry)
    return f"{verbs}\n\n{examples}" if examples else verbs

"""Repository text files: encoding, line endings and BOM.

This module is the only one that reads and writes repository text. A file
is read as bytes and classified:

- a UTF-16 or UTF-32 byte order mark: `unsupported`;
- a NUL byte in the first 8 KiB: `binary`;
- a UTF-8 BOM: encoding `utf-8-sig` with `bom` set; the rest must be strict
  UTF-8, else `unsupported`;
- otherwise strict UTF-8, then the configured fallback encoding (strict,
  and only when it decodes and encodes back to the same bytes), else
  `unsupported`;
- a decoded text longer than `max_chars` characters: `too_large`, with the
  lines still available for outlines and ranged reads.

Lines are split on "\\r\\n", "\\n" and a lone "\\r", keeping each line's
terminator. The dominant terminator is "\\r\\n" when CRLF terminators
outnumber the others ("\\n" and lone "\\r" together), else "\\n".

`TextFileStore.write` rebuilds the bytes of an edited file so that kept
lines keep their terminators, new lines get the dominant one, the final
newline state, the BOM and the encoding of the original stay as they were,
and writes them atomically through `ulak.platform.fileops`.
"""

from __future__ import annotations

import codecs
import functools
import hashlib
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, Literal, TypeAlias

from ulak.core import documents
from ulak.core.policy import PathPolicy
from ulak.core.types import ConfigError, UlakError
from ulak.platform import fileops
from ulak.platform.fileops import FileOpError, atomic_write_bytes

TextKind: TypeAlias = Literal["text", "binary", "unsupported", "too_large"]
Eol: TypeAlias = Literal["\n", "\r\n"]
TextFileReason: TypeAlias = Literal["encoding_error", "file_in_use", "read_only", "access_denied"]

# A NUL byte in this many leading bytes makes a file binary.
BINARY_SNIFF_BYTES = 8192

# UTF-32 marks first: the UTF-32 LE mark starts with the UTF-16 LE mark.
_UNSUPPORTED_BOMS = (
    codecs.BOM_UTF32_LE,
    codecs.BOM_UTF32_BE,
    codecs.BOM_UTF16_LE,
    codecs.BOM_UTF16_BE,
)

_EOL_RE = re.compile(r"\r\n|\r|\n")

# Windows error codes for a file another process holds open:
# ERROR_SHARING_VIOLATION and ERROR_LOCK_VIOLATION.
_IN_USE_WINERRORS = (32, 33)

# classify() decodes the part after the first BINARY_SNIFF_BYTES in chunks
# of this size, so a large file is never held in memory at once.
_CLASSIFY_CHUNK = 1 << 20

_READ_DENIED_HINT = "Check that your user may read the file."


# A larger file is classified in chunks and never read whole.
MAX_WHOLE_READ_BYTES = 8 * 1024 * 1024


class TextFileError(UlakError):
    """A text file could not be read or written; `.reason` names why.

    Reasons: `encoding_error` (the new text has a character the file's
    encoding cannot represent; nothing was written), `file_in_use` (another
    program holds the file open; a write or delete gave up after the
    retries, a read does not retry), `read_only` (FILE_ATTRIBUTE_READONLY
    on Windows), `access_denied` (the file could not be read or deleted, or
    the temporary file could not be created). `.hint` says what the user
    can do.
    """

    def __init__(self, message: str, *, reason: TextFileReason, hint: str | None = None) -> None:
        super().__init__(message)
        self.reason: TextFileReason = reason
        self.hint = hint

    def __reduce__(self) -> tuple[Any, ...]:
        # Keyword-only arguments are not in self.args; rebuild like FileOpError.
        return (
            functools.partial(type(self), reason=self.reason, hint=self.hint),
            self.args,
            self.__dict__,
        )


@dataclass(frozen=True)
class TextFile:
    """One file as read: its bytes and, for text, its lines and how to rebuild them.

    For `binary` and `unsupported` files `encoding` is "", `bom` is False,
    `eol` is "\\n" and `lines` and `terminators` are empty; `raw` and
    `sha256` are always those of the bytes on disk.
    """

    path: str  # normalised relative path with "/"
    raw: bytes
    encoding: str  # "utf-8", "utf-8-sig" (BOM), or the fallback
    bom: bool
    eol: Eol  # dominant
    lines: tuple[str, ...]  # content without terminators
    terminators: tuple[str, ...]  # per line; "" for a last line without newline
    kind: TextKind
    sha256: str


def _open_binary(path: Path) -> BinaryIO:
    return open(path, "rb")


def split_lines(text: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Split `text` into lines and their terminators ("\\r\\n", "\\n", "\\r" or "")."""
    lines: list[str] = []
    terminators: list[str] = []
    start = 0
    for match in _EOL_RE.finditer(text):
        lines.append(text[start : match.start()])
        terminators.append(match.group())
        start = match.end()
    if start < len(text):
        lines.append(text[start:])
        terminators.append("")
    return tuple(lines), tuple(terminators)


def dominant_eol(terminators: Sequence[str]) -> Eol:
    """CRLF when CRLF terminators outnumber LF and lone CR together, else LF."""
    crlf = sum(1 for t in terminators if t == "\r\n")
    other = sum(1 for t in terminators if t in ("\n", "\r"))
    return "\r\n" if crlf > other else "\n"


def _codec(encoding: str) -> str:
    # The BOM is written separately, so "utf-8-sig" encodes as plain UTF-8.
    return "utf-8" if encoding == "utf-8-sig" else encoding


def _decode_fallback(body: bytes, fallback: str) -> str | None:
    """`body` decoded with `fallback`, or None when it does not round-trip exactly."""
    try:
        text = body.decode(fallback)
        if text.encode(fallback) != body:
            return None
    except (UnicodeError, LookupError):
        return None
    return text


def _fallback_chars(handle: BinaryIO, fallback: str) -> int | None:
    """Characters in the rest of `handle` decoded with `fallback`, read in chunks.

    None when the bytes do not decode, or do not encode back to the same
    bytes, which is the round-trip rule of `_decode_fallback` applied piece
    by piece: the encoded text must match the bytes read so far, and what
    the decoder still holds is compared once the input ends.
    """
    try:
        decoder = codecs.getincrementaldecoder(fallback)("strict")
        encoder = codecs.getincrementalencoder(fallback)("strict")
        chars = 0
        raw = bytearray()  # bytes read and not yet matched by encoded text
        while True:
            chunk = handle.read(_CLASSIFY_CHUNK)
            final = not chunk
            text = decoder.decode(chunk, final)
            chars += len(text)
            raw += chunk
            encoded = encoder.encode(text, final)
            if raw[: len(encoded)] != encoded:
                return None
            del raw[: len(encoded)]
            if final:
                return None if raw else chars
    except (UnicodeError, LookupError):
        return None


def _classify(rel: str, raw: bytes, fallback: str, max_chars: int) -> TextFile:
    digest = hashlib.sha256(raw).hexdigest()

    def opaque(kind: TextKind) -> TextFile:
        return TextFile(rel, raw, "", False, "\n", (), (), kind, digest)

    if raw.startswith(_UNSUPPORTED_BOMS):
        return opaque("unsupported")
    if b"\x00" in raw[:BINARY_SNIFF_BYTES]:
        return opaque("binary")
    bom = raw.startswith(codecs.BOM_UTF8)
    text: str | None
    if bom:
        encoding = "utf-8-sig"
        try:
            text = raw[len(codecs.BOM_UTF8) :].decode("utf-8")
        except UnicodeDecodeError:
            return opaque("unsupported")
    else:
        encoding = "utf-8"
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = _decode_fallback(raw, fallback) if fallback else None
            if text is None:
                return opaque("unsupported")
            encoding = fallback
    lines, terminators = split_lines(text)
    kind: TextKind = "too_large" if len(text) > max_chars else "text"
    return TextFile(
        rel, raw, encoding, bom, dominant_eol(terminators), lines, terminators, kind, digest
    )


def _join(new_lines: Sequence[str], template: TextFile, line_map: Sequence[int | None]) -> str:
    """The new text: kept terminators, dominant EOL, final newline state."""
    if len(new_lines) != len(line_map):
        raise ValueError(
            f"line_map has {len(line_map)} entries for {len(new_lines)} lines; they must match"
        )
    original = template.terminators
    # An empty original has no final newline state; it gets one, as CREATE does.
    final_newline = not original or original[-1] != ""
    last = len(new_lines) - 1
    parts: list[str] = []
    for index, (line, source) in enumerate(zip(new_lines, line_map)):
        if "\n" in line or "\r" in line:
            raise ValueError(f"new line {index + 1} contains a line terminator")
        terminator: str = template.eol
        if source is not None:
            if isinstance(source, bool) or not 0 <= source < len(original):
                raise ValueError(
                    f"line_map entry {source!r} for new line {index + 1} is not an index"
                    f" of the {len(original)} original lines"
                )
            # The original last line may have no terminator; elsewhere it needs one.
            terminator = original[source] or template.eol
        if index == last and not final_newline:
            terminator = ""
        parts.append(line + terminator)
    return "".join(parts)


def _encode(rel: str, text: str, encoding: str, bom: bool) -> bytes:
    try:
        body = text.encode(_codec(encoding))
    except UnicodeEncodeError as error:
        char = error.object[error.start]
        line = len(_EOL_RE.findall(error.object, 0, error.start)) + 1
        raise TextFileError(
            f"cannot write {rel}: line {line} has the character U+{ord(char):04X}, which"
            f" the file's encoding {encoding} cannot represent; nothing was written",
            reason="encoding_error",
            hint=f"Keep the text within what {encoding} can represent.",
        ) from error
    return codecs.BOM_UTF8 + body if bom else body


def _store_error(rel: str, target: Path, error: FileOpError, action: str) -> TextFileError:
    """Translate a fileops failure of a write or delete into the reasons of this module."""
    if error.reason == "read_only":
        return TextFileError(
            f"cannot {action} {rel}: the file is read-only", reason="read_only", hint=error.hint
        )
    # The move is the step that names two paths; the temporary file names one.
    # Access stays denied on the move of a file that exists, while creating the
    # temporary file next to it worked, when another program holds it open.
    moving = getattr(error.__cause__, "filename2", None) is not None
    if error.reason == "locked" or (moving and target.exists()):
        return _in_use(rel, action)
    return TextFileError(
        f"cannot {action} {rel}: access denied", reason="access_denied", hint=error.hint
    )


def _in_use(rel: str, action: str) -> TextFileError:
    return TextFileError(
        f"cannot {action} {rel}: the file is in use by another program",
        reason="file_in_use",
        hint=fileops.LOCKED_HINT,
    )


def _read_error(rel: str, path: Path, error: PermissionError) -> TextFileError:
    """`file_in_use` when Windows names a sharing or lock violation, else `access_denied`.

    `open()` on Windows reports a sharing violation as errno EACCES without
    a winerror, so the reason is asked of Windows (`fileops.read_open_error`).
    """
    code = getattr(error, "winerror", None)
    if code is None:
        code = fileops.read_open_error(path)
    if code in _IN_USE_WINERRORS:
        return _in_use(rel, "read")
    return TextFileError(
        f"cannot read {rel}: access denied", reason="access_denied", hint=_READ_DENIED_HINT
    )


class TextFileStore:
    """Reads, writes and deletes repository text files, every path through the policy."""

    def __init__(
        self, root: Path, policy: PathPolicy, fallback_encoding: str, max_chars: int
    ) -> None:
        self.root = Path(root)
        self.policy = policy
        self.max_chars = max_chars
        if fallback_encoding:
            try:
                # Not b"": decoding empty input skips the text-encoding check.
                b"a".decode(fallback_encoding)
            except UnicodeDecodeError:
                pass
            except LookupError as error:
                raise ConfigError(
                    f"[files] fallback_encoding {fallback_encoding!r} is not a known text encoding"
                ) from error
        self.fallback_encoding = fallback_encoding

    def _read_bytes(self, rel: str, path: Path) -> bytes:
        try:
            with _open_binary(path) as handle:
                return handle.read()
        except PermissionError as error:
            if os.path.isdir(path):
                raise
            raise _read_error(rel, path, error) from error

    def _parse(self, rel: str, raw: bytes) -> TextFile:
        return _classify(rel, raw, self.fallback_encoding, self.max_chars)

    def read(self, rel: str) -> TextFile:
        """Read and classify `rel`; the policy resolves it first (PolicyRefusal on refusal).

        A missing file raises FileNotFoundError.
        """
        resolved = self.policy.resolve(rel)
        return self._parse(resolved.rel, self._read_bytes(resolved.rel, resolved.abs))

    def read_shown(self, rel: str) -> TextFile:
        """`rel` as the model sees it: a document as Markdown, any other file as `read` does.

        Never for editing: the lines of a document are not those of the file.
        """
        resolved = self.policy.resolve(rel)
        if not documents.is_document(resolved.rel):
            return self.read(rel)
        raw = self._read_bytes(resolved.rel, resolved.abs)
        digest = hashlib.sha256(raw).hexdigest()
        lines = documents.read(resolved.abs, digest)
        size = sum(len(line) + 1 for line in lines)
        kind: TextKind = "too_large" if size > self.max_chars else "text"
        ends = ("\n",) * len(lines)
        return TextFile(resolved.rel, raw, "", False, "\n", lines, ends, kind, digest)

    def classify(self, rel: str) -> TextKind:
        """The kind of `rel`: text, binary, unsupported or too_large, as `read` gives it.

        Only the first BINARY_SNIFF_BYTES are read when they decide the kind
        (a UTF-16 or UTF-32 BOM, a NUL byte), and nothing is hashed. Other
        files are decoded as UTF-8 in chunks to count characters. A file
        that is not UTF-8 while a fallback encoding is set is decoded again
        from the start with that encoding, also in chunks, and each decoded
        piece must encode back to the bytes it came from (`_fallback_chars`),
        so the file is never held in memory whole.
        """
        resolved = self.policy.resolve(rel)
        try:
            with _open_binary(resolved.abs) as handle:
                head = handle.read(BINARY_SNIFF_BYTES)
                if head.startswith(_UNSUPPORTED_BOMS):
                    return "unsupported"
                if b"\x00" in head:
                    return "binary"
                bom = head.startswith(codecs.BOM_UTF8)
                decoder = codecs.getincrementaldecoder("utf-8")("strict")
                chars = 0
                chunk = head[len(codecs.BOM_UTF8) :] if bom else head
                try:
                    while chunk:
                        chars += len(decoder.decode(chunk))
                        chunk = handle.read(_CLASSIFY_CHUNK)
                    chars += len(decoder.decode(b"", True))
                except UnicodeDecodeError:
                    if bom or not self.fallback_encoding:
                        return "unsupported"
                    handle.seek(0)
                    fallback_chars = _fallback_chars(handle, self.fallback_encoding)
                    if fallback_chars is None:
                        return "unsupported"
                    chars = fallback_chars
        except PermissionError as error:
            if os.path.isdir(resolved.abs):
                raise
            raise _read_error(resolved.rel, resolved.abs, error) from error
        return "too_large" if chars > self.max_chars else "text"

    def sha256_of(self, rel: str) -> str | None:
        """SHA-256 of the bytes of `rel` in hex, or None when the file does not exist."""
        resolved = self.policy.resolve(rel)
        try:
            raw = self._read_bytes(resolved.rel, resolved.abs)
        except FileNotFoundError:
            return None
        return hashlib.sha256(raw).hexdigest()

    def _store(self, rel: str, target: Path, data: bytes) -> TextFile:
        try:
            atomic_write_bytes(target, data)
        except FileOpError as error:
            raise _store_error(rel, target, error, "write") from error
        return self._parse(rel, data)

    def write(
        self,
        rel: str,
        new_lines: Sequence[str],
        template: TextFile,
        line_map: Sequence[int | None],
    ) -> TextFile:
        """Write `new_lines` over `rel` with the encoding, BOM and terminators of `template`.

        `line_map[i]` is the index of the original line whose terminator new
        line i keeps, or None for a replaced or inserted line, which gets
        `template.eol`. The final newline state of the original is kept.
        Raises TextFileError (`encoding_error`, `file_in_use`, `read_only`,
        `access_denied`) with the file unchanged, and ValueError for
        arguments that do not fit the template.
        """
        if template.kind not in ("text", "too_large"):
            raise ValueError(f"cannot write {rel} from a template of kind {template.kind}")
        text = _join(new_lines, template, line_map)
        resolved = self.policy.resolve(rel, for_write=True)
        data = _encode(resolved.rel, text, template.encoding, template.bom)
        return self._store(resolved.rel, resolved.abs, data)

    def write_new(self, rel: str, text: str, newline: Eol) -> TextFile:
        """Write `text` to `rel` as UTF-8 without BOM, every line ended with `newline`.

        Missing parent directories are created. Whether `rel` may already
        exist is the caller's decision; an existing file is replaced.
        """
        if newline not in ("\n", "\r\n"):
            raise ValueError(f"newline must be '\\n' or '\\r\\n', not {newline!r}")
        resolved = self.policy.resolve(rel, for_write=True)
        lines, _ = split_lines(text)
        data = _encode(resolved.rel, "".join(line + newline for line in lines), "utf-8", False)
        resolved.abs.parent.mkdir(parents=True, exist_ok=True)
        return self._store(resolved.rel, resolved.abs, data)

    def delete(self, rel: str) -> None:
        """Delete `rel`, retrying while Windows reports it in use (`fileops.retry_while_busy`).

        Raises TextFileError (`file_in_use`, `read_only`, `access_denied`)
        with the file still there. A missing file raises FileNotFoundError;
        a directory raises the error the platform gives.
        """
        resolved = self.policy.resolve(rel, for_write=True)
        path = resolved.abs
        try:
            fileops.retry_while_busy(lambda: os.unlink(path), path, "delete")
        except FileOpError as error:
            raise _store_error(resolved.rel, path, error, "delete") from error
        except PermissionError as error:
            # Not retried: POSIX (no winerror) or a Windows code other than 32 and 5.
            if os.path.isdir(path):
                raise
            raise TextFileError(
                f"cannot delete {resolved.rel}: access denied",
                reason="access_denied",
                hint=fileops.ACCESS_DENIED_HINT,
            ) from error

"""Images attached to a user message (ADR 0034).

The shell attaches an image from the clipboard (Alt+V) or from a file
path pasted or dragged into the composer. This module checks it, names
it and turns it into what the API backends send:

- `sniff(data)`: the media type from the first bytes (PNG, JPEG, GIF,
  WebP); anything else is no image ulak sends.
- `dimensions(data)`: width and height read from the header, when the
  format says them early (PNG, GIF, WebP, JPEG SOF); None otherwise.
- `load(path)` / `from_bytes(data, name)`: an `ImageAttachment`, or
  `ImageError` with the reason (not an image, larger than
  `MAX_IMAGE_BYTES`, unreadable).
- `content(text, images)`: the user message content of an OpenAI-style
  chat request: the text alone without images, else a list of a text
  part and one `image_url` part per image with a base64 data URL.
- `content_size(measure, content)`: the size a content counts in the
  backend's unit: the text, plus `IMAGE_CHARS` characters per image.

Images are sent as they are: redaction works on text and cannot look
into an image. The shell says so whenever one is attached.
"""

from __future__ import annotations

import base64
import struct
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from ulak.core.types import ImageAttachment, UlakError

__all__ = [
    "IMAGE_CHARS",
    "IMAGE_SUFFIXES",
    "MAX_IMAGE_BYTES",
    "ImageError",
    "content",
    "content_size",
    "describe",
    "dimensions",
    "from_bytes",
    "load",
    "looks_like_image_path",
    "sniff",
]

# The largest image ulak attaches (the owner's choice, ADR 0034).
MAX_IMAGE_BYTES = 5 * 1024 * 1024
# What one image counts as in a request's size, in characters of text.
# Assumption: about 850 tokens, the order of a 1024 by 1024 image at
# OpenAI's high detail; providers count images differently.
IMAGE_CHARS = 3000
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp")


class ImageError(UlakError):
    """The file or clipboard content cannot be attached; the message says why."""


def sniff(data: bytes) -> str | None:
    """The media type of `data` from its signature, or None."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def dimensions(data: bytes) -> tuple[int, int] | None:
    """(width, height) from the image header, or None when it is not found."""
    kind = sniff(data)
    try:
        if kind == "image/png" and len(data) >= 24:
            width, height = struct.unpack(">II", data[16:24])
            return int(width), int(height)
        if kind == "image/gif" and len(data) >= 10:
            width, height = struct.unpack("<HH", data[6:10])
            return int(width), int(height)
        if kind == "image/webp" and len(data) >= 30:
            chunk = data[12:16]
            if chunk == b"VP8X":
                width = 1 + int.from_bytes(data[24:27], "little")
                height = 1 + int.from_bytes(data[27:30], "little")
                return width, height
            if chunk == b"VP8 " and len(data) >= 30:
                width, height = struct.unpack("<HH", data[26:30])
                return int(width) & 0x3FFF, int(height) & 0x3FFF
            if chunk == b"VP8L" and len(data) >= 25:
                bits = int.from_bytes(data[21:25], "little")
                return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
        if kind == "image/jpeg":
            return _jpeg_size(data)
    except struct.error:
        return None
    return None


def _jpeg_size(data: bytes) -> tuple[int, int] | None:
    index = 2
    end = len(data)
    while index + 9 < end:
        if data[index] != 0xFF:
            index += 1
            continue
        marker = data[index + 1]
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            index += 2
            continue
        length = int.from_bytes(data[index + 2 : index + 4], "big")
        # Start of frame markers carry the size (not DHT, JPG or DAC).
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            height = int.from_bytes(data[index + 5 : index + 7], "big")
            width = int.from_bytes(data[index + 7 : index + 9], "big")
            return width, height
        if length < 2:
            return None
        index += 2 + length
    return None


def from_bytes(data: bytes, name: str) -> ImageAttachment:
    """`data` as an attachment named `name`; ImageError when it cannot be one."""
    if not data:
        raise ImageError(f"{name}: empty")
    if len(data) > MAX_IMAGE_BYTES:
        raise ImageError(
            f"{name}: {_megabytes(len(data))} is larger than the "
            f"{_megabytes(MAX_IMAGE_BYTES)} limit"
        )
    kind = sniff(data)
    if kind is None:
        raise ImageError(f"{name}: not a PNG, JPEG, GIF or WebP image")
    size = dimensions(data)
    return ImageAttachment(
        name=name,
        media_type=kind,
        data=data,
        width=size[0] if size else None,
        height=size[1] if size else None,
    )


def load(path: Path) -> ImageAttachment:
    """The image file at `path`; ImageError when it is no image ulak sends."""
    try:
        size = path.stat().st_size
    except OSError as error:
        raise ImageError(f"{path.name}: cannot read it ({error.strerror})") from None
    if size > MAX_IMAGE_BYTES:
        raise ImageError(
            f"{path.name}: {_megabytes(size)} is larger than the "
            f"{_megabytes(MAX_IMAGE_BYTES)} limit"
        )
    try:
        data = path.read_bytes()
    except OSError as error:
        raise ImageError(f"{path.name}: cannot read it ({error.strerror})") from None
    return from_bytes(data, path.name)


def looks_like_image_path(text: str) -> Path | None:
    """The file `text` names when it is one existing image path (pasted or dragged), else None.

    Surrounding quotes (Windows Terminal adds them for a path with
    spaces) and a `file://` prefix are removed; the text must be a single
    line ending in an image suffix.
    """
    candidate = text.strip()
    if not candidate or "\n" in candidate:
        return None
    if len(candidate) >= 2 and candidate[0] == candidate[-1] and candidate[0] in "\"'":
        candidate = candidate[1:-1]
    if candidate.lower().startswith("file://"):
        candidate = candidate[len("file://") :]
        if len(candidate) > 3 and candidate[0] == "/" and candidate[2] == ":":
            candidate = candidate[1:]  # file:///C:/x.png
    if not candidate.lower().endswith(IMAGE_SUFFIXES):
        return None
    path = Path(candidate).expanduser()
    try:
        return path if path.is_file() else None
    except OSError:
        return None


def describe(image: ImageAttachment) -> str:
    """`1280x720 PNG, 240 KB` for a chip or a log line."""
    kind = image.media_type.split("/")[-1].upper()
    parts = []
    if image.width and image.height:
        parts.append(f"{image.width}x{image.height}")
    parts.append(kind)
    size = f"{_kilobytes(len(image.data))}"
    return f"{' '.join(parts)}, {size}"


def content(text: str, images: Sequence[ImageAttachment]) -> str | list[dict[str, Any]]:
    """The content of a chat user message: `text`, with the images as parts after it."""
    if not images:
        return text
    parts: list[dict[str, Any]] = [{"type": "text", "text": text}]
    for image in images:
        encoded = base64.b64encode(image.data).decode("ascii")
        parts.append(
            {"type": "image_url", "image_url": {"url": f"data:{image.media_type};base64,{encoded}"}}
        )
    return parts


def content_size(measure: Callable[[str], int], value: object) -> int:
    """The size of a message content in the backend's unit; an image counts IMAGE_CHARS."""
    if isinstance(value, list):
        total = 0
        for part in value:
            if isinstance(part, dict) and part.get("type") == "text":
                total += measure(str(part.get("text", "")))
            elif isinstance(part, dict) and part.get("type") == "image_url":
                total += measure(" " * IMAGE_CHARS)
            else:
                total += measure(str(part))
        return total
    return measure(str(value))


def _megabytes(size: int) -> str:
    return f"{size / (1024 * 1024):.1f} MB"


def _kilobytes(size: int) -> str:
    if size >= 1024 * 1024:
        return _megabytes(size)
    return f"{max(round(size / 1024), 1)} KB"

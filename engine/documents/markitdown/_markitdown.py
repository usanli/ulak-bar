"""Local documents to Markdown. See engine/documents/README.md for what differs
from Microsoft's MarkItDown, from which this comes."""

import codecs
import io
import mimetypes
import os
import re
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, Dict, List, Optional, Union

import charset_normalizer

from ._archive import ArchiveLimits, archive_context
from ._base_converter import DocumentConverter, DocumentConverterResult
from ._exceptions import (
    FailedConversionAttempt,
    FileConversionException,
    ResourceLimitExceeded,
    UnsupportedFormatException,
)
from ._pdf_limits import PdfLimits, pdf_context
from ._stream_info import StreamInfo
from .converters import (
    CsvConverter,
    DocxConverter,
    EpubConverter,
    HtmlConverter,
    IpynbConverter,
    OutlookMsgConverter,
    PdfConverter,
    PlainTextConverter,
    PptxConverter,
    XlsConverter,
    XlsxConverter,
    ZipConverter,
)


def _read_charset_sample(file_stream: BinaryIO) -> bytes:
    """Read a 64 KiB sample, completing a trailing split UTF-8 character."""
    sample = file_stream.read(65536)
    if len(sample) < 65536:
        return sample

    decoder = codecs.getincrementaldecoder("utf-8")(errors="strict")
    try:
        decoder.decode(sample, final=False)
        if not decoder.getstate()[0]:
            return sample

        suffix = b""
        for _ in range(3):
            chunk = file_stream.read(1)
            if not chunk:
                break
            suffix += chunk
            decoder.decode(chunk, final=False)
            if not decoder.getstate()[0]:
                return sample + suffix
    except UnicodeDecodeError:
        # Leave invalid UTF-8 unchanged for the existing charset detector.
        pass

    return sample


# Lower priority values are tried first.
PRIORITY_SPECIFIC_FILE_FORMAT = 0.0
PRIORITY_GENERIC_FILE_FORMAT = 10.0

# What an Office file or an e-book has inside its ZIP container.
_ZIP_PARTS = (
    ("word/document", ".docx"),
    ("xl/workbook.xml", ".xlsx"),
    ("ppt/presentation.xml", ".pptx"),
    ("META-INF/container.xml", ".epub"),
)
_OLE_SIGNATURE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


def signature(stream: BinaryIO) -> Optional[str]:
    """The extension that belongs to the first bytes of a document, or None."""
    position = stream.tell()
    try:
        head = stream.read(1024)
        if head.startswith(b"PK\x03\x04"):
            stream.seek(position)
            try:
                with zipfile.ZipFile(stream) as archive:
                    names = archive.namelist()
            except (zipfile.BadZipFile, ValueError, OSError):
                return None
            for part, extension in _ZIP_PARTS:
                if any(name.lower().startswith(part.lower()) for name in names):
                    return extension
            return ".zip"
        if head.startswith(_OLE_SIGNATURE):
            import olefile

            stream.seek(position)
            ole = olefile.OleFileIO(io.BytesIO(stream.read()))
            try:
                if ole.exists("Workbook") or ole.exists("Book"):
                    return ".xls"
                if ole.exists("EncryptedPackage"):
                    raise FileConversionException("the document is encrypted")
                if ole.exists("__properties_version1.0"):
                    return ".msg"
            finally:
                ole.close()
            return None
        if b"%PDF-" in head:
            return ".pdf"
        return None
    finally:
        stream.seek(position)


@dataclass(kw_only=True, frozen=True)
class ConverterRegistration:
    """A registration of a converter with its priority and other metadata."""

    converter: DocumentConverter
    priority: float


class MarkItDown:
    """Converts a local document to Markdown."""

    def __init__(
        self,
        *,
        archive_limits: Optional[ArchiveLimits] = None,
        pdf_limits: Optional[PdfLimits] = None,
    ):
        self._archive_limits = archive_limits or ArchiveLimits()
        self._pdf_limits = pdf_limits or PdfLimits()
        self._converters: List[ConverterRegistration] = []
        for generic in (PlainTextConverter(), ZipConverter(markitdown=self), HtmlConverter()):
            self.register_converter(generic, priority=PRIORITY_GENERIC_FILE_FORMAT)
        for specific in (
            DocxConverter(),
            XlsxConverter(),
            XlsConverter(),
            PptxConverter(),
            IpynbConverter(),
            PdfConverter(),
            OutlookMsgConverter(),
            EpubConverter(),
            CsvConverter(),
        ):
            self.register_converter(specific)

    def convert_local(self, path: Union[str, Path], **kwargs: Any) -> DocumentConverterResult:
        path = str(path)
        info = StreamInfo(
            local_path=path,
            extension=os.path.splitext(path)[1],
            filename=os.path.basename(path),
        )
        with open(path, "rb") as stream:
            return self.convert_stream(stream, stream_info=info, **kwargs)

    def convert_stream(
        self, stream: BinaryIO, *, stream_info: Optional[StreamInfo] = None, **kwargs: Any
    ) -> DocumentConverterResult:
        guesses = self._get_stream_info_guesses(stream, stream_info or StreamInfo())
        return self._convert(file_stream=stream, stream_info_guesses=guesses, **kwargs)

    def _pdf_limits_for(self, kwargs: Dict[str, Any]) -> PdfLimits:
        limits = kwargs.get("pdf_limits")
        if limits is None:
            return self._pdf_limits
        if not isinstance(limits, PdfLimits):
            raise TypeError("pdf_limits must be a PdfLimits instance")
        return limits

    def _convert(
        self, *, file_stream: BinaryIO, stream_info_guesses: List[StreamInfo], **kwargs
    ) -> DocumentConverterResult:
        limits = kwargs.pop("archive_limits", None)
        pdf_limits = self._pdf_limits_for(kwargs)
        kwargs.pop("pdf_limits", None)
        with archive_context(
            self._archive_limits if limits is None else limits
        ), pdf_context(pdf_limits):
            return self._convert_with_context(
                file_stream=file_stream,
                stream_info_guesses=stream_info_guesses,
                **kwargs,
            )

    def _convert_with_context(
        self, *, file_stream: BinaryIO, stream_info_guesses: List[StreamInfo], **kwargs
    ) -> DocumentConverterResult:
        res: Union[None, DocumentConverterResult] = None

        # Keep track of which converters throw exceptions
        failed_attempts: List[FailedConversionAttempt] = []

        # Create a copy of the page_converters list, sorted by priority.
        # We do this with each call to _convert because the priority of converters may change between calls.
        # The sort is guaranteed to be stable, so converters with the same priority will remain in the same order.
        sorted_registrations = sorted(self._converters, key=lambda x: x.priority)

        # Remember the initial stream position so that we can return to it
        cur_pos = file_stream.tell()

        for stream_info in stream_info_guesses + [StreamInfo()]:
            for converter_registration in sorted_registrations:
                converter = converter_registration.converter
                # Sanity check -- make sure the cur_pos is still the same
                assert (
                    cur_pos == file_stream.tell()
                ), "File stream position should NOT change between guess iterations"

                _kwargs = {k: v for k, v in kwargs.items()}

                # Add the list of converters for nested processing
                _kwargs["_parent_converters"] = self._converters

                # Add legacy kwargs
                if stream_info is not None:
                    if stream_info.extension is not None:
                        _kwargs["file_extension"] = stream_info.extension

                    if stream_info.url is not None:
                        _kwargs["url"] = stream_info.url

                # Check if the converter will accept the file, and if so, try to convert it
                _accepts = False
                try:
                    _accepts = converter.accepts(file_stream, stream_info, **_kwargs)
                except NotImplementedError:
                    pass

                # accept() should not have changed the file stream position
                assert (
                    cur_pos == file_stream.tell()
                ), f"{type(converter).__name__}.accept() should NOT change the file_stream position"

                # Attempt the conversion
                if _accepts:
                    try:
                        res = converter.convert(file_stream, stream_info, **_kwargs)
                    except ResourceLimitExceeded:
                        raise
                    except Exception:
                        failed_attempts.append(
                            FailedConversionAttempt(
                                converter=converter, exc_info=sys.exc_info()
                            )
                        )
                    finally:
                        file_stream.seek(cur_pos)

                if res is not None:
                    # Normalize the content
                    res.text_content = "\n".join(
                        [line.rstrip() for line in re.split(r"\r?\n", res.text_content)]
                    )
                    res.text_content = re.sub(r"\n{3,}", "\n\n", res.text_content)
                    return res

        # If we got this far without success, report any exceptions
        if len(failed_attempts) > 0:
            raise FileConversionException(attempts=failed_attempts)

        # Nothing can handle it!
        raise UnsupportedFormatException(
            "Could not convert stream to Markdown. No converter attempted a conversion, suggesting that the filetype is simply not supported."
        )

    def register_converter(
        self, converter: DocumentConverter, *, priority: float = PRIORITY_SPECIFIC_FILE_FORMAT
    ) -> None:
        """The latest registration of the lowest priority value is tried first."""
        self._converters.insert(0, ConverterRegistration(converter=converter, priority=priority))

    def _get_stream_info_guesses(
        self, file_stream: BinaryIO, base_guess: StreamInfo
    ) -> List[StreamInfo]:
        """What the file is: by its first bytes, then by its name."""
        found = signature(file_stream)
        if found is not None:
            # The content decides: a .xlsm is read as .xlsx, a renamed file as what it is.
            mimetype, _ = mimetypes.guess_type("placeholder" + found, strict=False)
            return [base_guess.copy_and_update(extension=found, mimetype=mimetype)]
        guess = base_guess
        if guess.mimetype is None and guess.extension:
            mimetype, _ = mimetypes.guess_type("placeholder" + guess.extension, strict=False)
            guess = guess.copy_and_update(mimetype=mimetype)
        position = file_stream.tell()
        try:
            sample = _read_charset_sample(file_stream)
        finally:
            file_stream.seek(position)
        if guess.charset is None and b"\0" not in sample:
            best = charset_normalizer.from_bytes(sample).best()
            if best is not None:
                guess = guess.copy_and_update(charset=self._normalize_charset(best.encoding))
        return [guess]

    def _normalize_charset(self, charset: str | None) -> str | None:
        """
        Normalize a charset string to a canonical form.
        """
        if charset is None:
            return None
        try:
            return codecs.lookup(charset).name
        except LookupError:
            return charset

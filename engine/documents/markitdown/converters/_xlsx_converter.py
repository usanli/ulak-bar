"""Workbooks, each sheet as one Markdown table. Reads the cells with openpyxl
and xlrd directly, where MarkItDown goes through pandas."""

import datetime
import io
import re
import zipfile
from typing import Any, BinaryIO, Iterable, Optional

from .._archive import ArchiveLimits, archive_context, open_archive
from .._base_converter import DocumentConverter, DocumentConverterResult
from .._stream_info import StreamInfo

# Some producers write the legacy attribute "showZeroes" on <sheetView>, where the
# schema calls it "showZeros". openpyxl rejects the unknown attribute outright, so the
# workbook is repaired by renaming it. The rename is confined to <sheetView> start tags.
_SHEET_VIEW_START_TAG = re.compile(rb"<sheetView(?=[\s/>])[^>]*>")
_SHOW_ZEROES_ATTRIBUTE = re.compile(rb"(?<=[\s])showZeroes(\s*=)")



def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float) and value.is_integer() and abs(value) < 1e15:
        return str(int(value))
    if isinstance(value, datetime.datetime):
        if value.time() == datetime.time():
            return value.date().isoformat()
        return value.isoformat(sep=" ", timespec="seconds")
    text = str(value).strip().replace("|", "\\|")
    return re.sub(r"\s*[\r\n]+\s*", "<br>", text)


def _table(rows: Iterable[Iterable[Any]]) -> str:
    """The rows as a table, without the empty rows and columns around them."""
    cells = [[_cell(value) for value in row] for row in rows]
    while cells and not any(cells[-1]):
        cells.pop()
    while cells and not any(cells[0]):
        cells.pop(0)
    used = [n for row in cells for n, value in enumerate(row) if value]
    if not used:
        return "(empty)"
    first, last = min(used), max(used) + 1
    lines = []
    for row in cells:
        if lines and not any(row):
            continue
        row = row[first:last] + [""] * (last - len(row))
        lines.append("| " + " | ".join(row[: last - first]) + " |")
        if len(lines) == 1:
            lines.append("|" + " --- |" * (last - first))
    return "\n".join(lines)


def _rename_show_zeroes_attribute(data: bytes) -> bytes:
    return _SHEET_VIEW_START_TAG.sub(
        lambda match: _SHOW_ZEROES_ATTRIBUTE.sub(rb"showZeros\1", match.group(0)),
        data,
    )


def _repair_sheetview_show_zeroes(
    file_stream: BinaryIO, start_pos: int = 0
) -> io.BytesIO:
    file_stream.seek(start_pos)
    repaired_stream = io.BytesIO()

    with open_archive(file_stream) as source:
        with zipfile.ZipFile(repaired_stream, "w", zipfile.ZIP_DEFLATED) as target:
            for item in source.infolist():
                data = source.read_bytes(item)
                if (
                    item.filename.startswith("xl/worksheets/")
                    and item.filename.endswith(".xml")
                    and b"showZeroes" in data
                ):
                    data = _rename_show_zeroes_attribute(data)
                target.writestr(item, data)

    repaired_stream.seek(0)
    return repaired_stream


class XlsxConverter(DocumentConverter):
    """.xlsx, .xlsm and .xltx: the values as last calculated."""

    def accepts(self, file_stream: BinaryIO, stream_info: StreamInfo, **kwargs: Any) -> bool:
        return (stream_info.extension or "").lower() == ".xlsx"

    def convert(
        self, file_stream: BinaryIO, stream_info: StreamInfo, **kwargs: Any
    ) -> DocumentConverterResult:
        limits: Optional[ArchiveLimits] = kwargs.pop("archive_limits", None)
        with archive_context(limits):
            start = file_stream.tell()
            try:
                return self._convert(file_stream)
            except TypeError as error:
                if "showZeroes" not in str(error):
                    raise
                with _repair_sheetview_show_zeroes(file_stream, start) as repaired:
                    return self._convert(repaired)

    def _convert(self, stream: BinaryIO) -> DocumentConverterResult:
        import openpyxl

        start = stream.tell()
        workbook = openpyxl.load_workbook(stream, read_only=True, data_only=True)
        formulas = None
        parts = []
        for sheet in workbook.worksheets:
            sheet.reset_dimensions()
            rows = list(sheet.iter_rows(values_only=True))
            if not any(value is not None for row in rows for value in row):
                # A program wrote the formulas and nothing has calculated them yet.
                if formulas is None:
                    stream.seek(start)
                    formulas = openpyxl.load_workbook(stream, read_only=True)
                other = formulas[sheet.title]
                other.reset_dimensions()
                rows = list(other.iter_rows(values_only=True))
            hidden = "" if sheet.sheet_state == "visible" else " (hidden)"
            parts.append(f"## {sheet.title}{hidden}\n{_table(rows)}")
        return DocumentConverterResult(markdown="\n\n".join(parts))


class XlsConverter(DocumentConverter):
    """.xls, the format before Excel 2007."""

    def accepts(self, file_stream: BinaryIO, stream_info: StreamInfo, **kwargs: Any) -> bool:
        return (stream_info.extension or "").lower() == ".xls"

    def convert(
        self, file_stream: BinaryIO, stream_info: StreamInfo, **kwargs: Any
    ) -> DocumentConverterResult:
        import xlrd

        book = xlrd.open_workbook(file_contents=file_stream.read())

        def value(cell: Any) -> Any:
            if cell.ctype == xlrd.XL_CELL_DATE:
                try:
                    return xlrd.xldate_as_datetime(cell.value, book.datemode)
                except (xlrd.XLDateError, OverflowError, ValueError):
                    return cell.value
            if cell.ctype == xlrd.XL_CELL_BOOLEAN:
                return bool(cell.value)
            if cell.ctype == xlrd.XL_CELL_ERROR:
                return xlrd.error_text_from_code.get(cell.value, "#ERROR")
            return cell.value

        parts = []
        for sheet in book.sheets():
            rows = ([value(cell) for cell in sheet.row(n)] for n in range(sheet.nrows))
            hidden = " (hidden)" if sheet.visibility else ""
            parts.append(f"## {sheet.name}{hidden}\n{_table(rows)}")
        return DocumentConverterResult(markdown="\n\n".join(parts))

"""Read XLSX, XLS and CSV files into plain rows."""

import csv
import io
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime, time
from pathlib import Path

import xlrd
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from app.config import Settings
from app.errors import DocumentError
from app.processing.types import FileKind, PageContent, PageSource

MAX_UNZIPPED_BYTES = 1_000_000_000
MAX_COMPRESSION_RATIO = 250
ROWS_PER_PAGE = 100

Cell = str | int | float | bool | date | None


@dataclass(slots=True)
class Sheet:
    name: str
    rows: list[list[Cell]]


def read_sheets(path: Path, kind: FileKind, settings: Settings) -> list[Sheet]:
    readers = {FileKind.XLSX: _read_xlsx, FileKind.XLS: _read_xls, FileKind.CSV: _read_csv}
    sheets = []
    total = 0
    for name, rows in readers[kind](path):
        kept = []
        for row in rows:
            cells = [_clean(cell) for cell in row]
            while cells and cells[-1] is None:
                cells.pop()
            kept.append(cells)
            total += 1
            if total > settings.max_sheet_rows:
                raise DocumentError(
                    "file_too_large",
                    f"Spreadsheets are limited to {settings.max_sheet_rows:,} rows.",
                )
        while kept and not kept[-1]:
            kept.pop()
        if kept:
            sheets.append(Sheet(name, kept))
    if not sheets:
        raise DocumentError("empty_file", "The spreadsheet has no data.")
    return sheets


def sheet_pages(sheets: list[Sheet]) -> Iterator[PageContent]:
    """Store sheets as text pages so they can be searched and shown like any other document."""
    number = 0
    for sheet in sheets:
        for start in range(0, len(sheet.rows), ROWS_PER_PAGE):
            number += 1
            text = rows_to_text(sheet.rows[start : start + ROWS_PER_PAGE])
            yield PageContent(number, text, PageSource.SHEET, sheet=sheet.name)


def page_of_row(sheets: list[Sheet], sheet: Sheet, row: int) -> int:
    """Return the page number that `sheet_pages` gives to a row."""
    page = 1
    for other in sheets:
        if other is sheet:
            return page + row // ROWS_PER_PAGE
        page += -(-len(other.rows) // ROWS_PER_PAGE)
    raise ValueError("The sheet does not belong to this workbook.")


def rows_to_text(rows: list[list[Cell]]) -> str:
    """Align cells in columns, the same shape that PDF pages have."""
    texts = [[cell_text(cell) for cell in row] for row in rows]
    count = max((len(row) for row in texts), default=0)
    widths = [0] * count
    for row in texts:
        for i, cell in enumerate(row):
            widths[i] = min(max(widths[i], len(cell)), 60)
    lines = []
    for row in texts:
        padded = (cell.ljust(widths[i]) for i, cell in enumerate(row))
        lines.append("  ".join(padded).rstrip())
    return "\n".join(lines)


def cell_text(cell: Cell) -> str:
    if cell is None:
        return ""
    if isinstance(cell, date):
        return cell.strftime("%Y-%m-%d")
    if isinstance(cell, float):
        return f"{cell:.10f}".rstrip("0").rstrip(".")
    return " ".join(str(cell).split())


def _clean(cell: object) -> Cell:
    if isinstance(cell, str):
        return cell.strip() or None
    if isinstance(cell, datetime):
        return cell.date()
    if cell is None or isinstance(cell, bool | int | float | date):
        return cell
    return str(cell) if not isinstance(cell, time) else cell.isoformat()


def _read_xlsx(path: Path) -> Iterator[tuple[str, Iterator[tuple]]]:
    _check_zip(path)
    try:
        # openpyxl refuses paths without an .xlsx extension, but accepts an open file.
        with path.open("rb") as handle:
            book = load_workbook(handle, read_only=True, data_only=True)
            for sheet in book.worksheets:
                if sheet.sheet_state == "visible":
                    sheet.reset_dimensions()  # Some exports declare the wrong size.
                    yield sheet.title, sheet.iter_rows(values_only=True)
            book.close()
    except (InvalidFileException, zipfile.BadZipFile, KeyError, ValueError, SyntaxError) as exc:
        raise DocumentError("corrupted_file", "The workbook is damaged.") from exc


def _read_xls(path: Path) -> Iterator[tuple[str, Iterator[list]]]:
    try:
        book = xlrd.open_workbook(path)
    except (xlrd.XLRDError, xlrd.compdoc.CompDocError, IndexError, AssertionError) as exc:
        raise DocumentError("corrupted_file", "The workbook is damaged.") from exc
    for sheet in book.sheets():
        if sheet.visibility == 0:
            yield sheet.name, (_xls_row(book, sheet, i) for i in range(sheet.nrows))


def _xls_row(book: xlrd.Book, sheet: xlrd.sheet.Sheet, index: int) -> list:
    values = []
    for cell in sheet.row(index):
        if cell.ctype == xlrd.XL_CELL_DATE:
            values.append(xlrd.xldate_as_datetime(cell.value, book.datemode))
        elif cell.ctype == xlrd.XL_CELL_NUMBER and cell.value == int(cell.value):
            values.append(int(cell.value))  # XLS stores every number as a float.
        elif cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK, xlrd.XL_CELL_ERROR):
            values.append(None)
        else:
            values.append(cell.value)
    return values


def _read_csv(path: Path) -> Iterator[tuple[str, Iterator[list[str]]]]:
    raw = path.read_bytes()
    text = _decode(raw)
    sample = "\n".join(text.splitlines()[:20])
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    try:
        yield "Sheet1", iter(list(csv.reader(io.StringIO(text), dialect)))
    except csv.Error as exc:
        raise DocumentError("corrupted_file", f"The CSV file cannot be read: {exc}.") from exc


def _decode(raw: bytes) -> str:
    """Try the encodings that spreadsheet programs write, strictest first."""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="replace")
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1")


def _check_zip(path: Path) -> None:
    """Refuse small archives that would expand to an unreasonable size."""
    try:
        with zipfile.ZipFile(path) as archive:
            unzipped = sum(item.file_size for item in archive.infolist())
    except zipfile.BadZipFile as exc:
        raise DocumentError("corrupted_file", "The workbook is damaged.") from exc
    packed = max(path.stat().st_size, 1)
    too_dense = unzipped / packed > MAX_COMPRESSION_RATIO and unzipped > 50_000_000
    if unzipped > MAX_UNZIPPED_BYTES or too_dense:
        raise DocumentError("file_too_large", "The workbook expands to an unsafe size.")

"""Data passed between the readers and the extraction step."""

from dataclasses import dataclass
from enum import StrEnum


class FileKind(StrEnum):
    PDF = "pdf"
    IMAGE = "image"
    XLSX = "xlsx"
    XLS = "xls"
    CSV = "csv"

    @property
    def is_spreadsheet(self) -> bool:
        return self in {FileKind.XLSX, FileKind.XLS, FileKind.CSV}


class PageSource(StrEnum):
    TEXT = "text"
    OCR = "ocr"
    SHEET = "sheet"
    BLANK = "blank"


@dataclass(frozen=True, slots=True)
class Word:
    """One piece of text and its position, measured from the top left of the page."""

    text: str
    x0: float
    y0: float
    x1: float
    y1: float


@dataclass(slots=True)
class PageContent:
    number: int
    text: str
    source: PageSource
    confidence: float = 1.0
    sheet: str | None = None
    error: str | None = None

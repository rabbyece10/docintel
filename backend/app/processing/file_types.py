"""Identify files by their content. The extension alone is never trusted."""

import zipfile
from pathlib import Path

from app.errors import DocumentError
from app.processing.types import FileKind

OLE_SIGNATURE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
IMAGE_SIGNATURES = (b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n", b"II*\x00", b"MM\x00*")
MEDIA_TYPES = {
    FileKind.PDF: "application/pdf",
    FileKind.XLSX: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    FileKind.XLS: "application/vnd.ms-excel",
    FileKind.CSV: "text/csv",
}


def detect_kind(path: Path, filename: str) -> FileKind:
    """Return the real type of a file or raise DocumentError when it is not supported."""
    with path.open("rb") as handle:
        head = handle.read(4096)
    if not head:
        raise DocumentError("empty_file", "The file is empty.")

    if b"%PDF-" in head[:1024]:
        return FileKind.PDF
    if head.startswith(IMAGE_SIGNATURES):
        return FileKind.IMAGE
    if head.startswith(b"PK\x03\x04") and _is_workbook(path):
        return FileKind.XLSX
    if head.startswith(OLE_SIGNATURE) and filename.lower().endswith(".xls"):
        return FileKind.XLS
    if filename.lower().endswith((".csv", ".tsv")) and _looks_like_text(head):
        return FileKind.CSV

    raise DocumentError(
        "unsupported_type",
        "The content is not a supported PDF, JPG, PNG, TIFF, XLSX, XLS or CSV file.",
    )


def media_type(path: Path, kind: FileKind) -> str:
    if kind is not FileKind.IMAGE:
        return MEDIA_TYPES[kind]
    with path.open("rb") as handle:
        head = handle.read(4)
    if head.startswith(b"\xff\xd8"):
        return "image/jpeg"
    return "image/png" if head.startswith(b"\x89PNG") else "image/tiff"


def _is_workbook(path: Path) -> bool:
    try:
        with zipfile.ZipFile(path) as archive:
            return "xl/workbook.xml" in archive.namelist()
    except zipfile.BadZipFile:
        return False


def _looks_like_text(head: bytes) -> bool:
    if head.startswith((b"\xff\xfe", b"\xfe\xff")):  # UTF-16 exports from Excel
        return True
    return b"\x00" not in head

"""Reading PDFs, scans, images and spreadsheets."""

import random
import shutil
import zipfile
from pathlib import Path

import numpy as np
import pytest
from pypdf import PdfReader, PdfWriter

from app.config import Settings
from app.errors import DocumentError
from app.processing.file_types import detect_kind
from app.processing.images import read_image_file
from app.processing.layout import words_to_text
from app.processing.ocr import invert_dark_areas
from app.processing.pdf import read_pdf
from app.processing.spreadsheets import page_of_row, read_sheets, sheet_pages
from app.processing.types import FileKind, PageSource, Word
from evaluation import scans, sheets
from evaluation.invoices import make_invoice
from evaluation.templates import compact

needs_tesseract = pytest.mark.skipif(shutil.which("tesseract") is None, reason="Tesseract is not installed")


@pytest.fixture
def options() -> Settings:
    return Settings(ocr_workers=2)


# --- File types --------------------------------------------------------------------------------


def test_type_comes_from_the_content_not_the_name(tmp_path: Path, make_pdf, invoice) -> None:
    disguised = tmp_path / "photo.jpg"
    disguised.write_bytes(make_pdf(invoice).read_bytes())
    assert detect_kind(disguised, disguised.name) is FileKind.PDF


@pytest.mark.parametrize(
    ("name", "content", "code"),
    [
        ("empty.pdf", b"", "empty_file"),
        ("program.pdf", b"MZ\x90\x00" + b"\x00" * 100, "unsupported_type"),
        ("notes.txt", b"just text", "unsupported_type"),
        ("archive.xlsx", b"PK\x03\x04 not a workbook", "unsupported_type"),
        ("binary.csv", b"a,b\x00\x01\x02", "unsupported_type"),
    ],
)
def test_unsupported_files_are_refused(tmp_path: Path, name: str, content: bytes, code: str) -> None:
    path = tmp_path / name
    path.write_bytes(content)
    with pytest.raises(DocumentError) as error:
        detect_kind(path, name)
    assert error.value.code == code


# --- Layout ------------------------------------------------------------------------------------


def test_columns_stay_apart_and_words_stay_together() -> None:
    words = [
        Word("Unit", 100, 10, 124, 20),
        Word("Price", 128, 11, 158, 21),
        Word("Amount", 300, 10, 336, 20),
        Word("9.50", 130, 30, 154, 40),
    ]
    first, second = words_to_text(words, 600).splitlines()
    assert "Unit Price" in first
    assert "Unit Price  " in first  # At least two spaces before the next column.
    assert first.index("Price") <= second.index("9.50") <= first.index("Price") + 5


# --- PDF ---------------------------------------------------------------------------------------


def test_digital_pdf_is_read_without_ocr(make_pdf, invoice, options: Settings) -> None:
    pages = list(read_pdf(make_pdf(invoice), options))
    assert [p.source for p in pages] == [PageSource.TEXT]
    assert invoice.supplier_name in pages[0].text
    assert invoice.invoice_number in pages[0].text


def test_multi_page_pdf_keeps_page_numbers_and_skips_finished_pages(make_pdf, rng, options) -> None:
    path = make_pdf(*[make_invoice(rng) for _ in range(5)])
    assert [p.number for p in read_pdf(path, options)] == [1, 2, 3, 4, 5]
    assert [p.number for p in read_pdf(path, options, done={1, 2, 4})] == [3, 5]


def test_damaged_and_locked_pdfs_are_reported(tmp_path: Path, make_pdf, invoice, options: Settings) -> None:
    damaged = tmp_path / "damaged.pdf"
    damaged.write_bytes(b"%PDF-1.7\n" + b"garbage" * 50)
    with pytest.raises(DocumentError) as error:
        list(read_pdf(damaged, options))
    assert error.value.code == "corrupted_file"

    writer = PdfWriter()
    writer.append(PdfReader(make_pdf(invoice)))
    writer.encrypt("secret", algorithm="RC4-128")
    locked = tmp_path / "locked.pdf"
    writer.write(locked)
    with pytest.raises(DocumentError) as error:
        list(read_pdf(locked, options))
    assert error.value.code == "encrypted_pdf"


# --- OCR ---------------------------------------------------------------------------------------


@needs_tesseract
@pytest.mark.ocr
@pytest.mark.parametrize("quality", scans.QUALITIES)
@pytest.mark.parametrize("suffix", [".pdf", ".jpg", ".png", ".tiff"])
def test_scans_of_every_format_and_quality(
    tmp_path: Path, make_pdf, invoice, options: Settings, quality: str, suffix: str
) -> None:
    rng = random.Random(3)
    pages = [scans.degrade(p, quality, rng) for p in scans.render_pages(make_pdf(invoice), 200)]
    path = tmp_path / f"scan{suffix}"
    scans.save_scan(pages, path)

    read = read_pdf if suffix == ".pdf" else read_image_file
    page = next(iter(read(path, options)))
    assert page.source is PageSource.OCR
    assert page.confidence > 0.7
    assert invoice.supplier_name in page.text
    assert f"{invoice.total:,.2f}" in page.text


@needs_tesseract
@pytest.mark.ocr
def test_sideways_page_is_turned(tmp_path: Path, make_pdf, invoice, options: Settings) -> None:
    page = next(scans.render_pages(make_pdf(invoice), 200))
    path = tmp_path / "sideways.png"
    scans.save_scan([np.rot90(page)], path)
    assert invoice.supplier_name in next(iter(read_image_file(path, options))).text


@needs_tesseract
@pytest.mark.ocr
def test_white_text_on_a_dark_band_is_read(tmp_path: Path, make_pdf, invoice, options: Settings) -> None:
    path = tmp_path / "band.png"
    scans.save_scan(list(scans.render_pages(make_pdf(invoice, template=compact), 200)), path)
    assert invoice.supplier_name in next(iter(read_image_file(path, options))).text


def test_only_dark_bands_are_inverted() -> None:
    page = np.full((800, 1600), 255, np.uint8)
    page[80:200] = 40
    result = invert_dark_areas(page)
    assert result[140, 800] == 215
    assert result[600, 800] == 255


@needs_tesseract
@pytest.mark.ocr
def test_every_frame_of_a_tiff_is_read(tmp_path: Path, make_pdf, rng, options: Settings) -> None:
    pair = [make_invoice(rng), make_invoice(rng)]
    path = tmp_path / "two.tiff"
    scans.save_scan(list(scans.render_pages(make_pdf(*pair), 200)), path)
    pages = list(read_image_file(path, options))
    assert [p.number for p in pages] == [1, 2]
    assert all(inv.supplier_name in page.text for inv, page in zip(pair, pages, strict=True))


def test_damaged_and_oversized_images_are_reported(tmp_path: Path, options: Settings) -> None:
    damaged = tmp_path / "damaged.png"
    damaged.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 100)
    with pytest.raises(DocumentError) as error:
        list(read_image_file(damaged, options))
    assert error.value.code == "corrupted_file"

    large = tmp_path / "large.png"
    scans.save_scan([np.zeros((1500, 1500), np.uint8)], large)
    with pytest.raises(DocumentError) as error:
        list(read_image_file(large, Settings(max_image_megapixels=1)))
    assert error.value.code == "file_too_large"


# --- Spreadsheets ------------------------------------------------------------------------------


def test_workbook_with_several_sheets(tmp_path: Path, rng, options: Settings) -> None:
    path = tmp_path / "register.xlsx"
    sheets.write_register(path, [make_invoice(rng) for _ in range(14)])
    found = read_sheets(path, FileKind.XLSX, options)
    assert [s.name for s in found] == ["Purchases 1", "Purchases 2"]
    assert [len(s.rows) for s in found] == [10, 10]  # Title, blank row, header and 7 invoices.


def test_old_xls_keeps_dates_and_whole_numbers(tmp_path: Path, invoice, options: Settings) -> None:
    path = tmp_path / "register.xls"
    sheets.write_register(path, [invoice])
    row = read_sheets(path, FileKind.XLS, options)[0].rows[1]
    assert row[0] == invoice.invoice_number
    assert row[1] == invoice.invoice_date


@pytest.mark.parametrize("style", ["comma", "semicolon", "tab"])
def test_csv_dialects_and_encodings(tmp_path: Path, invoice, options: Settings, style: str) -> None:
    invoice.customer_name = "Müller & Søn"
    path = tmp_path / "export.csv"
    sheets.write_csv(path, [invoice], style)
    rows = read_sheets(path, FileKind.CSV, options)[0].rows
    assert rows[0][0] == "Invoice No"
    assert rows[1][3] == "Müller & Søn"


def test_rows_map_to_the_page_that_shows_them(tmp_path: Path, options: Settings) -> None:
    path = tmp_path / "long.csv"
    path.write_text("a,b\n" + "\n".join(f"{i},x" for i in range(250)), encoding="utf-8")
    found = read_sheets(path, FileKind.CSV, options)
    pages = list(sheet_pages(found))
    assert len(pages) == 3
    assert "205" in pages[page_of_row(found, found[0], 206) - 1].text


def test_bad_workbooks_are_reported(tmp_path: Path, options: Settings) -> None:
    broken = tmp_path / "broken.xlsx"
    with zipfile.ZipFile(broken, "w") as archive:
        archive.writestr("xl/workbook.xml", "<not really a workbook")
    with pytest.raises(DocumentError) as error:
        read_sheets(broken, FileKind.XLSX, options)
    assert error.value.code == "corrupted_file"

    bomb = tmp_path / "bomb.xlsx"
    with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("xl/workbook.xml", b"0" * 60_000_000)
    with pytest.raises(DocumentError) as error:
        read_sheets(bomb, FileKind.XLSX, options)
    assert error.value.code == "file_too_large"


def test_row_limit(tmp_path: Path) -> None:
    path = tmp_path / "rows.csv"
    path.write_text("\n".join("a,b" for _ in range(20)), encoding="utf-8")
    with pytest.raises(DocumentError) as error:
        read_sheets(path, FileKind.CSV, Settings(max_sheet_rows=10))
    assert error.value.code == "file_too_large"

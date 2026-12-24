"""Read PDFs page by page, using OCR only for the pages that need it."""

import threading
from collections import deque
from collections.abc import Collection, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

from app.config import Settings
from app.errors import DocumentError
from app.processing.layout import words_to_text
from app.processing.ocr import ocr_page
from app.processing.types import PageContent, PageSource, Word

MIN_TEXT_CHARS = 30
SCAN_COVERAGE = 0.6
SCAN_MAX_TEXT = 200

# PDFium is not thread-safe, so every call into it goes through this lock.
_pdfium_lock = threading.Lock()


class PdfFile:
    def __init__(self, path: Path) -> None:
        with _pdfium_lock:
            try:
                self._pdf = pdfium.PdfDocument(path)
                self.page_count = len(self._pdf)
            except pdfium.PdfiumError as exc:
                if "password" in str(exc).lower():
                    raise DocumentError(
                        "encrypted_pdf", "The PDF is password protected. Upload an unlocked copy."
                    ) from exc
                raise DocumentError("corrupted_file", "The PDF is damaged and cannot be opened.") from exc
        if self.page_count == 0:
            raise DocumentError("corrupted_file", "The PDF has no pages.")

    def __enter__(self) -> "PdfFile":
        return self

    def __exit__(self, *_: object) -> None:
        with _pdfium_lock:
            self._pdf.close()

    def read_text(self, index: int) -> tuple[str, bool]:
        """Return the page's own text and whether the page has to be read with OCR."""
        with _pdfium_lock:
            page = self._pdf[index]
            text_page = page.get_textpage()
            try:
                width, height = page.get_size()
                words = []
                for i in range(text_page.count_rects()):
                    left, bottom, right, top = text_page.get_rect(i)
                    text = text_page.get_text_bounded(left, bottom, right, top)
                    text = " ".join(text.split())
                    if text:
                        words.append(Word(text, left, height - top, right, height - bottom))
                coverage, has_objects = _image_coverage(page, width * height)
            finally:
                text_page.close()
                page.close()

        chars = sum(len(w.text) for w in words)
        if chars >= SCAN_MAX_TEXT and _is_readable(words):
            return words_to_text(words, width), False
        is_scan = coverage >= SCAN_COVERAGE
        if chars >= MIN_TEXT_CHARS and _is_readable(words) and not is_scan:
            return words_to_text(words, width), False
        return "", has_objects

    def render(self, index: int, dpi: int) -> np.ndarray:
        """Draw a page as a greyscale image."""
        with _pdfium_lock:
            page = self._pdf[index]
            try:
                scale = min(dpi / 72, 6000 / max(page.get_size()))
                return page.render(scale=scale, grayscale=True).to_numpy().squeeze().copy()
            finally:
                page.close()


def read_pdf(path: Path, settings: Settings, done: Collection[int] = ()) -> Iterator[PageContent]:
    """Yield every page that is not in `done`.

    Text pages are read straight away. Scanned pages go to a small pool, and at most two pages
    per worker wait in memory, so a 1,000-page file uses about as much memory as a 10-page one.
    """
    with PdfFile(path) as pdf, ThreadPoolExecutor(settings.ocr_workers) as pool:
        waiting: deque[Future[PageContent]] = deque()
        for index in range(pdf.page_count):
            number = index + 1
            if number in done:
                continue
            try:
                text, needs_ocr = pdf.read_text(index)
                image = pdf.render(index, settings.ocr_dpi) if needs_ocr else None
            except pdfium.PdfiumError as exc:
                yield PageContent(number, "", PageSource.TEXT, 0.0, error=f"Unreadable page: {exc}")
                continue
            if image is not None:
                waiting.append(pool.submit(ocr_page, image, number, settings))
                if len(waiting) >= settings.ocr_workers * 2:
                    yield waiting.popleft().result()
            else:
                yield PageContent(number, text, PageSource.TEXT if text else PageSource.BLANK)
        while waiting:
            yield waiting.popleft().result()


def _image_coverage(page: pdfium.PdfPage, page_area: float) -> tuple[float, bool]:
    """Return the share of the page covered by its largest image, and whether it has content."""
    largest, has_objects = 0.0, False
    for item in page.get_objects(max_depth=2):
        has_objects = True
        if item.type == pdfium_c.FPDF_PAGEOBJ_IMAGE:
            left, bottom, right, top = item.get_bounds()
            largest = max(largest, (right - left) * (top - bottom))
    return (largest / page_area if page_area else 0.0), has_objects


def _is_readable(words: list[Word]) -> bool:
    """Some PDFs carry a broken text layer. Those pages are better read with OCR."""
    text = "".join(w.text for w in words)
    if not text:
        return False
    broken = sum(c == "\ufffd" or "\ue000" <= c <= "\uf8ff" or not c.isprintable() for c in text)
    return broken / len(text) < 0.1

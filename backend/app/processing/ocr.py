"""OCR with Tesseract, including clean-up for skewed, faint or noisy scans."""

import os
from dataclasses import dataclass

import cv2
import numpy as np
import pytesseract
from pytesseract import Output, TesseractError, TesseractNotFoundError

from app.config import Settings
from app.errors import TransientError
from app.processing.layout import words_to_text
from app.processing.types import PageContent, PageSource, Word

# Pages are processed in parallel, so each Tesseract process should stay on one core.
os.environ.setdefault("OMP_THREAD_LIMIT", "1")

MIN_WIDTH = 1600
MAX_SIDE = 5000


@dataclass(slots=True)
class OcrResult:
    text: str
    confidence: float


def ocr_page(image: np.ndarray, number: int, settings: Settings) -> PageContent:
    """Read one page. A page that cannot be read is reported, not raised."""
    try:
        result = read_image(image, settings)
    except (TesseractError, RuntimeError, cv2.error) as exc:
        return PageContent(number, "", PageSource.OCR, 0.0, error=f"OCR failed: {exc}"[:300])
    if not result.text:
        return PageContent(number, "", PageSource.BLANK)
    return PageContent(number, result.text, PageSource.OCR, result.confidence)


def read_image(image: np.ndarray, settings: Settings) -> OcrResult:
    """Run OCR and try again with stronger clean-up when the first pass is unsure."""
    grey = invert_dark_areas(deskew(resize(to_grey(image))))
    best = _run(flatten_background(grey), settings)
    if best.confidence >= settings.ocr_retry_below:
        return best

    candidates = [denoise(grey)]
    if best.confidence < 0.5:  # The page may be sideways or upside down.
        candidates += [flatten_background(np.rot90(grey, turns)) for turns in (1, 2, 3)]
    for candidate in candidates:
        result = _run(candidate, settings)
        if result.confidence > best.confidence:
            best = result
    return best


def _run(image: np.ndarray, settings: Settings) -> OcrResult:
    if settings.tesseract_cmd:
        pytesseract.pytesseract.tesseract_cmd = settings.tesseract_cmd
    try:
        data = pytesseract.image_to_data(
            np.ascontiguousarray(image),
            lang=settings.ocr_languages,
            config="--oem 1 --psm 4 --dpi 200",
            output_type=Output.DICT,
            timeout=settings.ocr_timeout_seconds,
        )
    except TesseractNotFoundError as exc:
        raise TransientError("Tesseract is not installed or TESSERACT_CMD is wrong.") from exc

    words, weights = [], []
    for i, text in enumerate(data["text"]):
        confidence = float(data["conf"][i])
        if not text.strip() or confidence < 0:
            continue
        x, y, w, h = (data[key][i] for key in ("left", "top", "width", "height"))
        words.append(Word(text, x, y, x + w, y + h))
        weights.append((confidence / 100, len(text)))
    if not words:
        return OcrResult("", 0.0)
    confidence = sum(c * n for c, n in weights) / sum(n for _, n in weights)
    return OcrResult(words_to_text(words, image.shape[1]), round(confidence, 3))


def to_grey(image: np.ndarray) -> np.ndarray:
    return image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)


def resize(grey: np.ndarray) -> np.ndarray:
    """Small photos are enlarged and huge scans are reduced to a size Tesseract handles well."""
    height, width = grey.shape
    scale = 1.0
    if width < MIN_WIDTH:
        scale = min(MIN_WIDTH / width, 3.0)
    if max(height, width) * scale > MAX_SIDE:
        scale = MAX_SIDE / max(height, width)
    if abs(scale - 1) < 0.05:
        return grey
    method = cv2.INTER_CUBIC if scale > 1 else cv2.INTER_AREA
    return cv2.resize(grey, None, fx=scale, fy=scale, interpolation=method)


def deskew(grey: np.ndarray) -> np.ndarray:
    """Straighten a page that was scanned a few degrees off."""
    angle = _skew_angle(grey)
    if abs(angle) < 0.2:
        return grey
    height, width = grey.shape
    matrix = cv2.getRotationMatrix2D((width / 2, height / 2), angle, 1.0)
    return cv2.warpAffine(
        grey, matrix, (width, height), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE
    )


def _skew_angle(grey: np.ndarray, limit: float = 5.0) -> float:
    """Find the rotation that makes text rows sharpest in a horizontal projection."""
    scale = 700 / max(grey.shape)
    small = cv2.resize(grey, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    _, ink = cv2.threshold(small, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    height, width = ink.shape

    def sharpness(angle: float) -> float:
        matrix = cv2.getRotationMatrix2D((width / 2, height / 2), angle, 1.0)
        rows = cv2.warpAffine(ink, matrix, (width, height)).sum(axis=1, dtype=np.float64)
        return float(np.square(np.diff(rows)).sum())

    coarse = max(np.arange(-limit, limit + 0.1, 1.0), key=sharpness)
    return float(max(np.arange(coarse - 0.8, coarse + 0.81, 0.2), key=sharpness))


def flatten_background(grey: np.ndarray) -> np.ndarray:
    """Even out shadows and faint print by dividing by the page's own background."""
    background = cv2.medianBlur(cv2.dilate(grey, np.ones((7, 7), np.uint8)), 21)
    return cv2.divide(grey, background, scale=255)


def invert_dark_areas(grey: np.ndarray) -> np.ndarray:
    """Turn white text on a coloured band into dark text on white, which Tesseract expects."""
    scale = 8
    small = cv2.resize(grey, None, fx=1 / scale, fy=1 / scale, interpolation=cv2.INTER_AREA)
    # Compare with the paper around each spot, because scans are often darker on one side.
    reach = small.shape[1] // 6 | 1
    paper = cv2.dilate(cv2.medianBlur(small, 5), np.ones((reach * 2 + 1, reach), np.uint8))
    dark = (small < paper * 0.72).astype(np.uint8)
    dark = cv2.morphologyEx(dark, cv2.MORPH_CLOSE, np.ones((3, 15), np.uint8))
    dark = cv2.morphologyEx(dark, cv2.MORPH_OPEN, np.ones((3, 9), np.uint8))

    result = grey.copy()
    count, _, areas, _ = cv2.connectedComponentsWithStats(dark)
    for x, y, width, height, _area in areas[1:count]:
        box = np.s_[y * scale : (y + height) * scale, x * scale : (x + width) * scale]
        # Bold text also looks dark from a distance, but most of its area is still paper.
        around = float(paper[y : y + height, x : x + width].mean())
        if width >= small.shape[1] * 0.1 and np.median(grey[box]) < around * 0.72:
            result[box] = 255 - grey[box]
    return result


def denoise(grey: np.ndarray) -> np.ndarray:
    smooth = cv2.fastNlMeansDenoising(flatten_background(grey), h=18, searchWindowSize=15)
    _, binary = cv2.threshold(smooth, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
    return binary


def tesseract_version(settings: Settings) -> str | None:
    if settings.tesseract_cmd:
        pytesseract.pytesseract.tesseract_cmd = settings.tesseract_cmd
    try:
        return str(pytesseract.get_tesseract_version())
    except TesseractNotFoundError:
        return None

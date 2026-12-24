"""Turn clean PDF pages into scans of different quality."""

import random
from collections.abc import Iterator
from pathlib import Path

import cv2
import numpy as np
import pypdfium2 as pdfium
from PIL import Image

QUALITIES = ("good", "medium", "poor")


def render_pages(pdf: Path, dpi: int) -> Iterator[np.ndarray]:
    with pdfium.PdfDocument(pdf) as document:
        for page in document:
            yield page.render(scale=dpi / 72, grayscale=True).to_numpy().squeeze().copy()


def degrade(page: np.ndarray, quality: str, rng: random.Random) -> np.ndarray:
    """Add the usual scanner problems: skew, noise, blur, shadows and low contrast."""
    if quality == "good":
        return _noise(_rotate(page, rng.uniform(-0.4, 0.4)), 4, rng)

    page = _rotate(page, rng.choice([-1, 1]) * rng.uniform(0.8, 2.2))
    height, width = page.shape
    if quality == "medium":
        page = cv2.GaussianBlur(page, (3, 3), 0.7)
        return _noise(_contrast(page, 0.75, 45), 9, rng)

    page = cv2.GaussianBlur(page, (3, 3), 0.9)
    page = _contrast(page, 0.5, 85)
    shade = np.linspace(rng.uniform(0.62, 0.75), 1.0, width, dtype=np.float32)[None, :]
    page = np.clip(page * shade, 0, 255).astype(np.uint8)
    page = _noise(page, 14, rng)
    small = cv2.resize(page, (int(width * 0.72), int(height * 0.72)), interpolation=cv2.INTER_AREA)
    _, jpeg = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 45])
    return cv2.imdecode(jpeg, cv2.IMREAD_GRAYSCALE)


def save_scan(pages: list[np.ndarray], path: Path) -> None:
    images = [Image.fromarray(page) for page in pages]
    first, rest = images[0], images[1:]
    match path.suffix:
        case ".jpg":
            first.save(path, quality=85, dpi=(200, 200))
        case ".png":
            first.save(path, dpi=(200, 200))
        case ".tiff":
            first.save(path, save_all=True, append_images=rest, compression="tiff_lzw", dpi=(200, 200))
        case ".pdf":
            first.save(path, save_all=True, append_images=rest, resolution=200)
        case _:
            raise ValueError(f"Unsupported scan format: {path.suffix}")


def _rotate(page: np.ndarray, angle: float) -> np.ndarray:
    height, width = page.shape
    matrix = cv2.getRotationMatrix2D((width / 2, height / 2), angle, 1.0)
    return cv2.warpAffine(page, matrix, (width, height), flags=cv2.INTER_LINEAR, borderValue=255)


def _contrast(page: np.ndarray, scale: float, offset: float) -> np.ndarray:
    return cv2.convertScaleAbs(page, alpha=scale, beta=offset)


def _noise(page: np.ndarray, strength: float, rng: random.Random) -> np.ndarray:
    generator = np.random.default_rng(rng.randrange(2**32))
    noise = generator.normal(0, strength, page.shape).astype(np.int16)
    return np.clip(page.astype(np.int16) + noise, 0, 255).astype(np.uint8)

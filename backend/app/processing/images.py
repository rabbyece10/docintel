"""Read JPG, PNG and TIFF files, including multi-page TIFFs."""

import warnings
from collections.abc import Collection, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError

from app.config import Settings
from app.errors import DocumentError
from app.processing.ocr import ocr_page
from app.processing.types import PageContent


def frame_count(path: Path, settings: Settings) -> int:
    with _open(path, settings) as image:
        return getattr(image, "n_frames", 1)


def load_frame(path: Path, index: int, settings: Settings) -> np.ndarray:
    """Load one frame as an upright greyscale array."""
    with _open(path, settings) as image:
        try:
            image.seek(index)
            upright = ImageOps.exif_transpose(image)
            if upright.mode in {"RGBA", "LA", "P"}:  # Put transparent areas on white paper.
                upright = upright.convert("RGBA")
                paper = Image.new("RGBA", upright.size, "white")
                upright = Image.alpha_composite(paper, upright)
            return np.asarray(upright.convert("L"))
        except (OSError, SyntaxError, EOFError, ValueError) as exc:
            raise DocumentError("corrupted_file", "The image is damaged or incomplete.") from exc


def read_image_file(path: Path, settings: Settings, done: Collection[int] = ()) -> Iterator[PageContent]:
    todo = [n for n in range(1, frame_count(path, settings) + 1) if n not in done]
    with ThreadPoolExecutor(settings.ocr_workers) as pool:
        for start in range(0, len(todo), settings.ocr_workers):
            batch = todo[start : start + settings.ocr_workers]
            frames = [load_frame(path, number - 1, settings) for number in batch]
            yield from pool.map(ocr_page, frames, batch, [settings] * len(batch))


def _open(path: Path, settings: Settings) -> Image.Image:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", Image.DecompressionBombWarning)
            image = Image.open(path, formats=("JPEG", "PNG", "TIFF"))
    except (UnidentifiedImageError, OSError, SyntaxError) as exc:
        raise DocumentError("corrupted_file", "The image is damaged and cannot be opened.") from exc
    except Image.DecompressionBombError as exc:
        raise DocumentError("file_too_large", "The image has too many pixels.") from exc
    if image.width * image.height > settings.max_image_megapixels * 1_000_000:
        image.close()
        raise DocumentError(
            "file_too_large", f"Images are limited to {settings.max_image_megapixels} megapixels."
        )
    return image

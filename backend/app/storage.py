"""Save uploaded files under random names, checking size and type on the way."""

import hashlib
import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from app.config import Settings
from app.errors import DocumentError
from app.processing.file_types import detect_kind, media_type
from app.processing.types import FileKind

CHUNK = 1024 * 1024


@dataclass(slots=True)
class StoredFile:
    name: str
    sha256: str
    size: int
    kind: FileKind
    media_type: str


def save_upload(source: BinaryIO, filename: str, settings: Settings) -> StoredFile:
    """Stream the upload to disk so large files never sit in memory."""
    name = uuid.uuid4().hex
    path = file_path(name, settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    digest, size, limit = hashlib.sha256(), 0, settings.max_upload_mb * CHUNK
    try:
        with path.open("wb") as target:
            while chunk := source.read(CHUNK):
                size += len(chunk)
                if size > limit:
                    raise DocumentError(
                        "file_too_large", f"Files are limited to {settings.max_upload_mb} MB."
                    )
                digest.update(chunk)
                target.write(chunk)
        kind = detect_kind(path, filename)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return StoredFile(name, digest.hexdigest(), size, kind, media_type(path, kind))


def file_path(name: str, settings: Settings) -> Path:
    return settings.storage_dir / name[:2] / name


def delete_file(name: str, settings: Settings) -> None:
    file_path(name, settings).unlink(missing_ok=True)


def clean_filename(name: str | None) -> str:
    """Keep only the last part of the name and remove characters that could cause trouble."""
    base = re.split(r"[\\/]", name or "")[-1]
    base = "".join(c for c in base if c.isprintable() and c not in '<>:"|?*').strip(". ")
    if len(base) > 200:
        stem, dot, extension = base.rpartition(".")
        base = f"{stem[:180]}{dot}{extension[:10]}"
    return base or "document"

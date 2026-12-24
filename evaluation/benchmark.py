"""Time one very large PDF, with text and as a scan, and record the peak memory.

python -m evaluation.benchmark --pages 1000
"""

import argparse
import json
import os
import random
import sys
import tempfile
import threading
import time
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from PIL import Image

from evaluation import scans, templates
from evaluation.invoices import make_invoice


def build_pdf(path: Path, pages: int, scanned: bool) -> None:
    """Create a bundle of invoices with exactly `pages` pages."""
    rng = random.Random(7)
    invoices = [make_invoice(rng, items=rng.randint(1, 8)) for _ in range(pages)]
    layouts = list(templates.DEVELOPMENT.values())
    from reportlab.pdfgen.canvas import Canvas

    source = path.with_name("source.pdf") if scanned else path
    canvas = Canvas(str(source), pageCompression=1)
    for index, invoice in enumerate(invoices):
        layouts[index % len(layouts)](canvas, invoice)
        canvas.showPage()
    canvas.save()
    if scanned:
        images = (Image.fromarray(scans.degrade(p, "good", rng)) for p in scans.render_pages(source, 150))
        first = next(images)
        first.save(path, "PDF", save_all=True, append_images=images, resolution=150)


class MemoryWatch:
    """Record the highest memory use of this process, OCR child processes included."""

    def __enter__(self) -> "MemoryWatch":
        import psutil

        self.peak = 0
        self._stop = threading.Event()
        process = psutil.Process()

        def watch() -> None:
            while not self._stop.wait(0.25):
                total = process.memory_info().rss
                for child in process.children(recursive=True):
                    try:
                        total += child.memory_info().rss
                    except psutil.Error:
                        continue
                self.peak = max(self.peak, total)

        self._thread = threading.Thread(target=watch, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        self._thread.join()


def measure(folder: Path, pages: int, scanned: bool) -> dict:
    from sqlalchemy import func, select

    from app.config import get_settings
    from app.db import get_session_factory
    from app.models import Document, Invoice, ProcessingEvent
    from app.pipeline import Pipeline
    from app.storage import save_upload

    path = folder / f"{'scanned' if scanned else 'digital'}_{pages}.pdf"
    # Build the file in another process, so that its memory does not count as ours.
    with ProcessPoolExecutor(1, mp_context=get_context("spawn")) as builder:
        builder.submit(build_pdf, path, pages, scanned).result()
    settings, sessions = get_settings(), get_session_factory()
    with path.open("rb") as handle:
        stored = save_upload(handle, path.name, settings)
    with sessions() as session:
        document = Document(
            filename=path.name,
            stored_name=stored.name,
            sha256=stored.sha256,
            size_bytes=stored.size,
            kind=stored.kind,
            media_type=stored.media_type,
            uploaded_by="benchmark",
        )
        session.add(document)
        session.commit()
    started = time.perf_counter()
    with MemoryWatch() as memory:
        Pipeline(sessions, settings).run(document.id)
    seconds = time.perf_counter() - started
    with sessions() as session:
        document = session.get_one(Document, document.id)
        invoices = session.scalar(select(func.count()).where(Invoice.document_id == document.id))
        steps = session.execute(
            select(ProcessingEvent.stage, ProcessingEvent.duration_ms).where(
                ProcessingEvent.document_id == document.id
            )
        )
        return {
            "type": "scanned" if scanned else "digital",
            "pages": pages,
            "file_mb": round(stored.size / 1_048_576, 1),
            "status": document.status,
            "invoices_found": invoices,
            "seconds": round(seconds, 1),
            "pages_per_second": round(pages / seconds, 1),
            "peak_memory_mb": round(memory.peak / 1_048_576),
            "step_seconds": {stage: round((ms or 0) / 1000, 1) for stage, ms in steps},
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pages", type=int, default=1000)
    parser.add_argument("--skip-scan", action="store_true")
    parser.add_argument("--output", type=Path, default=Path(__file__).parent / "results")
    options = parser.parse_args()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as work:
        os.environ["DATABASE_URL"] = f"sqlite:///{Path(work, 'benchmark.db').as_posix()}"
        os.environ["STORAGE_DIR"] = str(Path(work, "files"))
        from app.db import get_engine, migrate

        migrate()
        results = [measure(Path(work), options.pages, scanned=False)]
        if not options.skip_scan:
            results.append(measure(Path(work), options.pages, scanned=True))
        get_engine().dispose()
    options.output.mkdir(parents=True, exist_ok=True)
    (options.output / "benchmark.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()

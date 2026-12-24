"""Create the labelled dataset.

    python -m evaluation.generate --output evaluation/dataset

The same seed always gives the same documents. `labels.json` holds the true values.
"""

import argparse
import json
import random
import shutil
from pathlib import Path

from pypdf import PdfReader, PdfWriter

from evaluation import scans, sheets, templates
from evaluation.invoices import Invoice, make_invoice

DEFECTS = [
    "missing_number",
    "missing_date",
    "missing_customer",
    "missing_tax_lines",
    "wrong_total",
    "wrong_line",
]
DEFECT_SHARE = 0.3


class Dataset:
    def __init__(self, folder: Path, seed: int) -> None:
        self.folder = folder
        self.rng = random.Random(seed)
        self.labels: list[dict] = []

    def invoice(self, items: int | None = None, clean: bool = False, tabular: bool = False) -> Invoice:
        options = [d for d in DEFECTS if not (tabular and d in ("missing_number", "wrong_line"))]
        broken = not clean and self.rng.random() < DEFECT_SHARE
        return make_invoice(self.rng, items=items, defect=self.rng.choice(options) if broken else None)

    def add(self, name: str, category: str, split: str, invoices: list[Invoice], **extra: object) -> Path:
        self.labels.append(
            {
                "file": name,
                "category": category,
                "split": split,
                "expected": "processed",
                "invoices": [i.labels() for i in invoices],
                **extra,
            }
        )
        return self.folder / name

    def add_broken(self, name: str, content: bytes, code: str) -> None:
        (self.folder / name).write_bytes(content)
        self.labels.append(
            {"file": name, "category": "broken", "split": "failures", "expected": code, "invoices": []}
        )


def build(folder: Path, seed: int = 2026) -> list[dict]:
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    data = Dataset(folder, seed)
    for split, layouts in (("development", templates.DEVELOPMENT), ("holdout", templates.HOLDOUT)):
        _pdfs(data, split, layouts)
        _scans(data, split, layouts)
    _spreadsheets(data)
    _broken(data)
    (folder / "labels.json").write_text(json.dumps(data.labels, indent=1), encoding="utf-8")
    return data.labels


def _pdfs(data: Dataset, split: str, layouts: dict) -> None:
    for name, template in layouts.items():
        for index in range(12):
            invoice = data.invoice()
            path = data.add(f"{split}_{name}_{index:02d}.pdf", "pdf_digital", split, [invoice], layout=name)
            templates.draw(path, [invoice], template)
        invoice = data.invoice(items=60, clean=True)
        path = data.add(f"{split}_{name}_long.pdf", "pdf_multi_page", split, [invoice], layout=name)
        templates.draw(path, [invoice], template)
        invoices = [data.invoice() for _ in range(10)]
        path = data.add(f"{split}_{name}_bundle.pdf", "pdf_bundle", split, invoices, layout=name)
        templates.draw(path, invoices, template, cover=True)


def _scans(data: Dataset, split: str, layouts: dict) -> None:
    kinds = [(".pdf", "pdf_scanned"), (".jpg", "image"), (".png", "image"), (".tiff", "image")]
    source = data.folder / "_source.pdf"
    for name, template in layouts.items():
        for quality in scans.QUALITIES:
            for suffix, category in kinds:
                # A TIFF holds two invoices to cover files with several frames.
                invoices = [data.invoice() for _ in range(2 if suffix == ".tiff" else 1)]
                file = f"{split}_{name}_{quality}{suffix}"
                path = data.add(file, category, split, invoices, layout=name, quality=quality)
                templates.draw(source, invoices, template)
                pages = [scans.degrade(p, quality, data.rng) for p in scans.render_pages(source, 200)]
                scans.save_scan(pages if suffix in (".tiff", ".pdf") else pages[:1], path)
    source.unlink(missing_ok=True)


def _spreadsheets(data: Dataset) -> None:
    def many(count: int) -> list[Invoice]:
        return [data.invoice(tabular=True) for _ in range(count)]

    for index in range(4):
        for suffix, count in ((".xlsx", 25), (".xls", 15)):
            invoices = many(count)
            path = data.add(f"register_{index}{suffix}", suffix[1:], "spreadsheets", invoices, items=False)
            sheets.write_register(path, invoices)
        invoices = many(12)
        path = data.add(f"lines_{index}.xlsx", "xlsx", "spreadsheets", invoices, extras=False)
        sheets.write_items(path, invoices)
        invoice = data.invoice()
        sheets.write_form(data.add(f"form_{index}.xlsx", "xlsx", "spreadsheets", [invoice]), invoice)
    for style in ("comma", "semicolon", "tab"):
        for index in range(2):
            invoices = many(20)
            path = data.add(f"export_{style}_{index}.csv", "csv", "spreadsheets", invoices, items=False)
            sheets.write_csv(path, invoices, style)


def _broken(data: Dataset) -> None:
    valid = data.folder / "development_classic_00.pdf"
    photo = data.folder / "development_classic_good.jpg"
    workbook = data.folder / "register_0.xlsx"
    writer = PdfWriter()
    writer.append(PdfReader(valid))
    writer.encrypt("secret", algorithm="RC4-128")
    locked = data.folder / "locked.pdf"
    writer.write(locked)

    data.add_broken("locked.pdf", locked.read_bytes(), "encrypted_pdf")
    data.add_broken("damaged.pdf", b"%PDF-1.7\n" + bytes(range(256)) * 20, "corrupted_file")
    data.add_broken("truncated.jpg", photo.read_bytes()[:20_000], "corrupted_file")
    data.add_broken("damaged.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 400, "corrupted_file")
    data.add_broken("truncated.xlsx", workbook.read_bytes()[:3000], "unsupported_type")
    data.add_broken("renamed_program.pdf", b"MZ\x90\x00" + b"\x00" * 500, "unsupported_type")
    data.add_broken("empty.csv", b"", "empty_file")
    data.add_broken("blank_rows.csv", b",,,\n,,,\n", "empty_file")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path(__file__).parent / "dataset")
    parser.add_argument("--seed", type=int, default=2026)
    options = parser.parse_args()
    created = build(options.output, options.seed)
    total = sum(len(item["invoices"]) for item in created)
    print(f"Created {len(created)} files with {total} labelled invoices in {options.output}")

"""Measure the system on a labelled dataset and write a report.

    python -m evaluation.evaluate --dataset evaluation/dataset --output evaluation/results

Every file goes through the same pipeline that the API uses. Nothing is estimated: the report
only contains numbers from this run.
"""

import argparse
import json
import os
import platform
import statistics
import sys
import tempfile
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from rapidfuzz import fuzz

FIELDS = (
    "invoice_number",
    "invoice_date",
    "supplier_name",
    "customer_name",
    "currency",
    "subtotal",
    "tax",
    "total",
)
EXPECTED_ISSUES = {
    "missing_number": {("missing_field", "invoice_number")},
    "missing_date": {("missing_field", "invoice_date")},
    "missing_customer": {("missing_field", "customer_name")},
    "missing_tax_lines": {("missing_field", "subtotal"), ("missing_field", "tax")},
    "wrong_total": {("total_mismatch", "total")},
    "wrong_line": {("line_item_mismatch", "line_items"), ("subtotal_mismatch", "subtotal")},
}


@dataclass
class Tally:
    """Counts for one group of documents."""

    fields: dict[str, Counter] = field(default_factory=lambda: defaultdict(Counter))
    items: Counter = field(default_factory=Counter)
    invoices: Counter = field(default_factory=Counter)

    def accuracy(self, name: str) -> float | None:
        counts = self.fields[name]
        total = sum(counts.values())
        return (counts["correct"] + counts["correctly_empty"]) / total if total else None

    def overall(self) -> float | None:
        counts = sum(self.fields.values(), Counter())
        total = sum(counts.values())
        return (counts["correct"] + counts["correctly_empty"]) / total if total else None

    def items_f1(self) -> float | None:
        found, expected, right = (self.items[k] for k in ("found", "expected", "right"))
        return 2 * right / (found + expected) if found + expected else None


def compare_field(name: str, expected: str | None, found: object) -> str:
    from app.extraction.normalize import name_key

    if expected is None:
        return "correctly_empty" if found is None else "invented"
    if found is None:
        return "missed"
    if name in ("subtotal", "tax", "total"):
        same = Decimal(expected) == found
    elif name in ("supplier_name", "customer_name"):
        same = name_key(expected) == name_key(str(found))
    else:
        same = expected.casefold() == str(found).casefold()
    return "correct" if same else "wrong"


def pair_invoices(labels: list[dict], records: list) -> list[tuple[dict, object | None]]:
    """Pair by invoice number, then pair what is left in document order."""
    from app.extraction.normalize import number_key

    left = list(records)
    pairs: dict[int, object] = {}
    for index, label in enumerate(labels):
        key = number_key(label["invoice_number"])
        match = next((r for r in left if key and r.number_key == key), None)
        if match:
            pairs[index] = match
            left.remove(match)
    for index, label in enumerate(labels):
        if index in pairs or not left:
            continue
        total = Decimal(label["total"])
        pairs[index] = next((r for r in left if r.total == total), left[0])
        left.remove(pairs[index])
    return [(label, pairs.get(index)) for index, label in enumerate(labels)]


def compare_items(expected: list[dict], found: list) -> int:
    """Count rows where the description and all three numbers are right."""
    left = list(found)
    right = 0
    for row in expected:
        values = tuple(Decimal(row[k]) for k in ("quantity", "unit_price", "amount"))
        for item in left:
            same_numbers = (item.quantity, item.unit_price, item.amount) == values
            if (
                same_numbers
                and fuzz.ratio(row["description"].lower(), (item.description or "").lower()) >= 90
            ):
                right += 1
                left.remove(item)
                break
    return right


def run(dataset: Path) -> tuple[list[dict], dict]:
    """Process every file and return one result per file."""
    from app.config import get_settings
    from app.db import get_session_factory, migrate
    from app.errors import DocumentError
    from app.extraction.llm import create_client
    from app.models import Document
    from app.pipeline import Pipeline
    from app.storage import save_upload

    settings = get_settings()
    migrate()
    sessions = get_session_factory()
    pipeline = Pipeline(sessions, settings, create_client(settings))
    results = []
    labels = json.loads((dataset / "labels.json").read_text(encoding="utf-8"))
    for number, entry in enumerate(labels, start=1):
        started = time.perf_counter()
        result = {**entry, "status": "failed", "code": None, "records": [], "pages": 0}
        try:
            with (dataset / entry["file"]).open("rb") as handle:
                stored = save_upload(handle, entry["file"], settings)
        except DocumentError as exc:
            result["code"] = exc.code
        else:
            with sessions() as session:
                document = Document(
                    filename=entry["file"],
                    stored_name=stored.name,
                    sha256=stored.sha256,
                    size_bytes=stored.size,
                    kind=stored.kind,
                    media_type=stored.media_type,
                    uploaded_by="evaluation",
                )
                session.add(document)
                session.commit()
            pipeline.run(document.id)
            with sessions() as session:
                document = session.get_one(Document, document.id)
                result["status"] = document.status
                result["code"] = document.error_code
                result["pages"] = document.page_count
                for invoice in document.invoices:  # Load everything before the session closes.
                    _ = (invoice.line_items, invoice.issues)
                result["records"] = list(document.invoices)
        result["seconds"] = time.perf_counter() - started
        results.append(result)
        if number % 25 == 0 or number == len(labels):
            print(f"Processed {number} of {len(labels)} files")
    environment = {
        "date": datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"),
        "python": platform.python_version(),
        "system": f"{platform.system()} {platform.machine()}, {os.cpu_count()} CPU cores",
        "ocr": _tesseract(settings),
        "extraction_mode": settings.extraction_mode if settings.llm_provider != "none" else "rules",
        "llm": f"{settings.llm_provider} {settings.llm_model}".strip(),
    }
    return results, environment


def score(results: list[dict]) -> dict:
    """Turn raw results into the numbers of the report."""
    groups: dict[str, Tally] = defaultdict(Tally)
    defects: dict[str, Counter] = defaultdict(Counter)
    trust = Counter()
    mistakes = []

    for result in results:
        if result["expected"] != "processed":
            continue
        names = [f"category:{result['category']}", f"split:{result['split']}", "all"]
        if "quality" in result:
            names += [f"scan:{result['quality']}", f"scan:{result['split']}:{result['quality']}"]
        elif result["category"].startswith("pdf"):
            names.append(f"digital:{result['split']}")
        tallies = [groups[name] for name in names]
        for tally in tallies:
            tally.invoices["expected"] += len(result["invoices"])
            tally.invoices["found"] += len(result["records"])

        for label, record in pair_invoices(result["invoices"], result["records"]):
            outcomes = {
                name: compare_field(name, label[name], getattr(record, name, None)) for name in FIELDS
            }
            for name, outcome in outcomes.items():
                for tally in tallies:
                    tally.fields[name][outcome] += 1
                if outcome not in ("correct", "correctly_empty"):
                    found = getattr(record, name, None)
                    mistakes.append(
                        {
                            "file": result["file"],
                            "field": name,
                            "outcome": outcome,
                            "expected": label[name],
                            "found": None if found is None else str(found),
                            "flagged": bool(record) and record.status == "needs_review",
                        }
                    )
            has_items = result.get("items", True)
            rows_right = True
            if has_items:
                found_items = record.line_items if record else []
                right = compare_items(label["line_items"], found_items)
                rows_right = right == len(label["line_items"]) == len(found_items)
                for tally in tallies:
                    tally.items["expected"] += len(label["line_items"])
                    tally.items["found"] += len(found_items)
                    tally.items["right"] += right
                if record and not rows_right:
                    mistakes.append(
                        {
                            "file": result["file"],
                            "field": "line_items",
                            "outcome": "wrong",
                            "expected": f"{len(label['line_items'])} rows",
                            "found": f"{len(found_items)} rows, {right} fully correct",
                            "flagged": record.status == "needs_review",
                        }
                    )
            if record is None:
                continue

            correct = rows_right and all(o in ("correct", "correctly_empty") for o in outcomes.values())
            accepted = record.status == "valid"
            trust["accepted" if accepted else "flagged"] += 1
            trust["accepted_correct"] += accepted and correct
            if not label["defects"] and correct:
                trust["good"] += 1
                trust["good_but_flagged"] += not accepted
            issues = {(i.code, i.field) for i in record.issues}
            for defect in label["defects"]:
                defects[defect]["total"] += 1
                defects[defect]["caught"] += bool(EXPECTED_ISSUES[defect] & issues)

    return {
        "groups": {name: _summary(tally) for name, tally in sorted(groups.items())},
        "fields": {
            name: {
                "accuracy": groups["all"].accuracy(name),
                **dict(groups["all"].fields[name]),
            }
            for name in FIELDS
        },
        "documents": _documents(results),
        "timing": _timing(results),
        "review": dict(trust),
        "defects": {name: dict(counts) for name, counts in sorted(defects.items())},
        "mistakes": mistakes,
    }


def _summary(tally: Tally) -> dict:
    counts = sum(tally.fields.values(), Counter())
    return {
        "invoices_expected": tally.invoices["expected"],
        "invoices_found": tally.invoices["found"],
        "field_accuracy": tally.overall(),
        "line_item_f1": tally.items_f1(),
        "invented_values": counts["invented"],
        "wrong_values": counts["wrong"],
        "missed_values": counts["missed"],
        "values_checked": sum(counts.values()),
    }


def _documents(results: list[dict]) -> dict:
    valid = [r for r in results if r["expected"] == "processed"]
    broken = [r for r in results if r["expected"] != "processed"]
    failed = [r for r in valid if r["status"] == "failed"]
    return {
        "readable": len(valid),
        "succeeded": len(valid) - len(failed),
        "failed": len(failed),
        "success_rate": (len(valid) - len(failed)) / len(valid) if valid else None,
        "failure_rate": len(failed) / len(valid) if valid else None,
        "failed_files": [{"file": r["file"], "code": r["code"]} for r in failed],
        "broken": len(broken),
        "broken_reported_correctly": sum(r["code"] == r["expected"] for r in broken),
        "broken_files": [{"file": r["file"], "expected": r["expected"], "code": r["code"]} for r in broken],
    }


def _timing(results: list[dict]) -> dict:
    groups = defaultdict(list)
    for result in results:
        if result["expected"] == "processed":
            groups[result["category"]].append(result)
    timing = {}
    for name, members in sorted(groups.items()):
        seconds = sorted(m["seconds"] for m in members)
        pages = sum(m["pages"] for m in members)
        timing[name] = {
            "files": len(members),
            "pages": pages,
            "median_seconds": statistics.median(seconds),
            "p95_seconds": seconds[min(round(len(seconds) * 0.95), len(seconds) - 1)],
            "pages_per_second": pages / sum(seconds),
        }
    return timing


def _tesseract(settings) -> str:
    from app.processing.ocr import tesseract_version

    return f"Tesseract {tesseract_version(settings)}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    folder = Path(__file__).parent
    parser.add_argument("--dataset", type=Path, default=folder / "dataset")
    parser.add_argument("--output", type=Path, default=folder / "results")
    options = parser.parse_args()

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as work:
        os.environ["DATABASE_URL"] = f"sqlite:///{Path(work, 'evaluation.db').as_posix()}"
        os.environ["STORAGE_DIR"] = str(Path(work, "files"))
        results, environment = run(options.dataset)
        report = {"environment": environment, **score(results)}
        from app.db import get_engine

        get_engine().dispose()

    from evaluation.report import write_report

    write_report(report, options.output)
    print(f"Report written to {options.output}")


if __name__ == "__main__":
    main()

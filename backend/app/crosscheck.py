"""Compare invoices between documents: PDF with PDF, or PDF with Excel."""

import uuid
from collections import Counter, defaultdict
from collections.abc import Sequence
from decimal import Decimal

from rapidfuzz import fuzz
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.config import Settings
from app.extraction.normalize import name_key
from app.formatting import to_text
from app.models import Invoice

COMPARED = ("invoice_date", "supplier_name", "customer_name", "currency", "subtotal", "tax", "total")
NAMES = ("supplier_name", "customer_name")
SAME_NAME = 88


def load_invoices(session: Session, document_ids: list[uuid.UUID]) -> list[Invoice]:
    statement = (
        select(Invoice)
        .options(joinedload(Invoice.document))
        .where(Invoice.document_id.in_(document_ids))
        .order_by(Invoice.document_id, Invoice.position)
    )
    return list(session.scalars(statement))


def compare(left: Sequence[Invoice], right: Sequence[Invoice], settings: Settings) -> tuple[dict, list[dict]]:
    """Pair the invoices of both sides and list every field that differs."""
    pairs, only_left, only_right = pair_up(left, right)
    results = []
    for a, b, matched_by in pairs:
        fields = [_compare_field(name, a, b, settings.amount_tolerance) for name in COMPARED]
        if matched_by != "invoice_number":
            fields.insert(0, _entry("invoice_number", a, b, "different"))
        differs = any(f["result"] == "different" for f in fields)
        results.append(_row("mismatch" if differs else "match", a, b, matched_by, fields))
    results += [_row("only_left", a, None) for a in only_left]
    results += [_row("only_right", None, b) for b in only_right]

    order = {"mismatch": 0, "only_left": 1, "only_right": 2, "match": 3}
    results.sort(key=lambda r: (order[r["status"]], r["invoice_number"] or ""))
    counts = Counter(r["status"] for r in results)
    summary = {status: counts.get(status, 0) for status in order}
    summary |= {"left_total": len(left), "right_total": len(right)}
    return summary, results


def pair_up(
    left: Sequence[Invoice], right: Sequence[Invoice]
) -> tuple[list[tuple[Invoice, Invoice, str]], list[Invoice], list[Invoice]]:
    """Match by invoice number first, then by supplier, date and total."""
    pairs: list[tuple[Invoice, Invoice, str]] = []
    left_open, right_open = list(left), list(right)
    for matched_by, key in (("invoice_number", _by_number), ("supplier_date_total", _by_content)):
        index: dict[object, list[Invoice]] = defaultdict(list)
        for invoice in right_open:
            if key(invoice):
                index[key(invoice)].append(invoice)
        remaining, used = [], set()
        for invoice in left_open:
            options = [o for o in index.get(key(invoice), []) if o.id not in used]
            if not options:
                remaining.append(invoice)
                continue
            best = max(options, key=lambda o: _similarity(invoice, o))
            used.add(best.id)
            pairs.append((invoice, best, matched_by))
        left_open = remaining
        right_open = [invoice for invoice in right_open if invoice.id not in used]
    return pairs, left_open, right_open


def _by_number(invoice: Invoice) -> str:
    return invoice.number_key


def _by_content(invoice: Invoice) -> tuple | None:
    if not invoice.supplier_key or invoice.total is None or invoice.invoice_date is None:
        return None
    return invoice.supplier_key, invoice.invoice_date, invoice.total


def _similarity(a: Invoice, b: Invoice) -> tuple[float, bool]:
    return fuzz.token_sort_ratio(a.supplier_key, b.supplier_key), a.total == b.total


def _compare_field(name: str, a: Invoice, b: Invoice, tolerance: Decimal) -> dict:
    x, y = getattr(a, name), getattr(b, name)
    if x is None or y is None:  # A value that one side does not have is not a contradiction.
        return _entry(name, a, b, "not_compared")
    if name in NAMES:
        same = fuzz.token_sort_ratio(name_key(x), name_key(y)) >= SAME_NAME
    elif isinstance(x, Decimal):
        same = abs(x - y) <= tolerance
    else:
        same = x == y
    return _entry(name, a, b, "same" if same else "different")


def _entry(name: str, a: Invoice, b: Invoice, result: str) -> dict:
    return {
        "field": name,
        "left": to_text(getattr(a, name)),
        "right": to_text(getattr(b, name)),
        "result": result,
    }


def _row(
    status: str, a: Invoice | None, b: Invoice | None, matched_by: str | None = None, fields: Sequence = ()
) -> dict:
    known = a or b
    return {
        "status": status,
        "invoice_number": known.invoice_number,
        "supplier_name": known.supplier_name,
        "matched_by": matched_by,
        "left": _reference(a),
        "right": _reference(b),
        "fields": list(fields),
    }


def _reference(invoice: Invoice | None) -> dict | None:
    if invoice is None:
        return None
    return {
        "invoice_id": str(invoice.id),
        "document_id": str(invoice.document_id),
        "filename": invoice.document.filename,
        "page": invoice.page_start,
        "total": to_text(invoice.total),
    }

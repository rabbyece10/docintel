"""Business rules that decide whether an invoice can be trusted or needs a person."""

import uuid
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from rapidfuzz import fuzz
from sqlalchemy import select, tuple_
from sqlalchemy.orm import Session, contains_eager

from app.config import Settings
from app.models import Document, Invoice, InvoiceStatus, Severity, ValidationIssue
from app.processing.types import FileKind

REQUIRED = {
    "invoice_number": ("Invoice number", Severity.ERROR),
    "invoice_date": ("Invoice date", Severity.ERROR),
    "supplier_name": ("Supplier name", Severity.ERROR),
    "total": ("Total", Severity.ERROR),
    "customer_name": ("Customer name", Severity.WARNING),
    "currency": ("Currency", Severity.WARNING),
    "subtotal": ("Subtotal", Severity.WARNING),
    "tax": ("Tax", Severity.WARNING),
}
NOTE_SEVERITY = {"llm_unavailable": Severity.INFO}
MAX_TAX_SHARE = Decimal("0.40")
SAME_SUPPLIER = 85
QUERY_BATCH = 500


@dataclass(slots=True)
class Issue:
    code: str
    severity: Severity
    message: str
    field: str | None = None
    expected: str | None = None
    actual: str | None = None
    related_document_id: uuid.UUID | None = None


def validate(invoice: Invoice, settings: Settings, today: date | None = None) -> list[Issue]:
    """Check one invoice on its own. Duplicates need the database, see `find_duplicates`."""
    return [
        *_missing_fields(invoice),
        *_uncertain_fields(invoice, settings),
        *_date_range(invoice, today or date.today()),
        *_line_items(invoice, settings.amount_tolerance),
        *_totals(invoice, settings.amount_tolerance),
    ]


def apply_issues(invoice: Invoice, issues: list[Issue]) -> None:
    """Replace the stored issues and update the review status."""
    invoice.issues = [
        ValidationIssue(
            code=i.code,
            severity=i.severity,
            field=i.field,
            message=i.message,
            expected=i.expected,
            actual=i.actual,
            related_document_id=i.related_document_id,
        )
        for i in issues
    ]
    needs_review = any(i.severity is not Severity.INFO for i in issues)
    invoice.status = InvoiceStatus.NEEDS_REVIEW if needs_review else InvoiceStatus.VALID


def _missing_fields(invoice: Invoice) -> list[Issue]:
    issues = [
        Issue("missing_field", severity, f"{label} was not found in the document.", name)
        for name, (label, severity) in REQUIRED.items()
        if getattr(invoice, name) in (None, "")
    ]
    if not invoice.line_items:
        from_register = invoice.field_meta.get("total", {}).get("source") == "sheet"
        severity = Severity.INFO if from_register else Severity.WARNING
        issues.append(Issue("missing_field", severity, "No line items were found.", "line_items"))
    return issues


def _uncertain_fields(invoice: Invoice, settings: Settings) -> list[Issue]:
    issues = []
    explained = set()
    for note in invoice.notes:
        meta = invoice.field_meta.get(note.get("field") or "", {})
        if meta.get("source") == "manual":  # A person has already dealt with it.
            continue
        severity = NOTE_SEVERITY.get(note["code"], Severity.WARNING)
        issues.append(Issue(note["code"], severity, note["message"], note.get("field")))
        explained.add(note.get("field"))
    for name, meta in invoice.field_meta.items():
        confidence = meta.get("confidence", 1.0)
        if confidence < settings.review_confidence and name not in explained:
            message = f"This value was read with low confidence ({confidence:.0%})."
            issues.append(Issue("low_confidence", Severity.WARNING, message, name))
    return issues


def _date_range(invoice: Invoice, today: date) -> list[Issue]:
    found = invoice.invoice_date
    if found is None:
        return []
    if found > today + timedelta(days=1):
        message = "The invoice date is in the future."
        return [Issue("date_in_future", Severity.WARNING, message, "invoice_date", actual=str(found))]
    if found < today - timedelta(days=365 * 10):
        message = "The invoice is more than ten years old."
        return [Issue("date_too_old", Severity.WARNING, message, "invoice_date", actual=str(found))]
    return []


def _line_items(invoice: Invoice, tolerance: Decimal) -> list[Issue]:
    issues = []
    for number, item in enumerate(invoice.line_items, start=1):
        if None not in (item.quantity, item.unit_price, item.amount):
            expected = item.quantity * item.unit_price
            # Printed unit prices are rounded, so large quantities may differ by a little more.
            allowed = max(tolerance, abs(item.quantity) * Decimal("0.005"))
            if abs(expected - item.amount) > allowed:
                issues.append(
                    _mismatch(
                        "line_item_mismatch",
                        f"Line {number}: quantity x unit price does not match the amount.",
                        "line_items",
                        expected,
                        item.amount,
                    )
                )
        elif item.amount is None or (item.quantity is None) != (item.unit_price is None):
            message = f"Line {number}: a quantity, price or amount could not be read."
            issues.append(Issue("incomplete_line", Severity.WARNING, message, "line_items"))
    return issues


def _totals(invoice: Invoice, tolerance: Decimal) -> list[Issue]:
    issues = []
    subtotal, tax, total = invoice.subtotal, invoice.tax, invoice.total
    discount, shipping = invoice.discount or Decimal(0), invoice.shipping or Decimal(0)

    for name in ("subtotal", "tax", "total"):
        value = getattr(invoice, name)
        if value is not None and value < 0:
            message = f"{REQUIRED[name][0]} is negative. Check whether this is a credit note."
            issues.append(Issue("negative_amount", Severity.WARNING, message, name, actual=str(value)))

    amounts = [item.amount for item in invoice.line_items]
    if amounts and None not in amounts and subtotal is not None:
        rows = sum(amounts, Decimal(0))
        # Some suppliers print the subtotal after discount, or show rows with tax included.
        accepted = [subtotal, subtotal + discount]
        if total is not None:
            accepted.append(total - shipping + discount)
        if all(abs(rows - value) > tolerance for value in accepted):
            message = "The line items do not add up to the subtotal."
            issues.append(_mismatch("subtotal_mismatch", message, "subtotal", rows, subtotal))

    if None not in (subtotal, tax, total):
        expected = subtotal - discount + shipping + tax
        already_discounted = expected + discount
        if min(abs(expected - total), abs(already_discounted - total)) > tolerance:
            message = "Subtotal, discount, shipping and tax do not add up to the total."
            issues.append(_mismatch("total_mismatch", message, "total", expected, total))
    elif subtotal is not None and total is not None and subtotal - discount > total + tolerance:
        message = "The subtotal is higher than the total."
        issues.append(_mismatch("total_mismatch", message, "total", subtotal, total))

    if subtotal and tax and subtotal > 0 and tax / subtotal > MAX_TAX_SHARE:
        message = f"Tax is {tax / subtotal:.0%} of the subtotal, which is unusually high."
        issues.append(Issue("unusual_tax", Severity.WARNING, message, "tax", actual=f"{tax:.2f}"))
    return issues


def _mismatch(code: str, message: str, field: str, expected: Decimal, actual: Decimal) -> Issue:
    return Issue(code, Severity.ERROR, message, field, f"{expected:.2f}", f"{actual:.2f}")


def find_duplicates(session: Session, invoices: Sequence[Invoice]) -> dict[uuid.UUID, list[Issue]]:
    """Compare invoices with every earlier one, using a few queries for the whole batch.

    A row in an Excel register and the PDF it describes are the same purchase, not a duplicate.
    Spreadsheets are therefore only compared with spreadsheets. Use a cross-check for the rest.
    """
    if not invoices:
        return {}
    numbers = {i.number_key for i in invoices if i.number_key}
    amounts = {(i.supplier_key, i.total) for i in invoices if i.supplier_key and i.total is not None}
    known: dict[uuid.UUID, Invoice] = {}
    spreadsheets = [kind for kind in FileKind if kind.is_spreadsheet]
    kind = session.scalar(select(Document.kind).where(Document.id == invoices[0].document_id))
    is_spreadsheet = Document.kind.in_(spreadsheets)
    query = (
        select(Invoice)
        .join(Invoice.document)
        .options(contains_eager(Invoice.document))
        .where(is_spreadsheet if kind in spreadsheets else ~is_spreadsheet)
    )
    for batch in _batches(numbers):
        known.update((i.id, i) for i in session.scalars(query.where(Invoice.number_key.in_(batch))))
    for batch in _batches(amounts):
        pair = tuple_(Invoice.supplier_key, Invoice.total)
        known.update((i.id, i) for i in session.scalars(query.where(pair.in_(batch))))

    by_number, by_amount = defaultdict(list), defaultdict(list)
    for other in known.values():
        by_number[other.number_key].append(other)
        by_amount[(other.supplier_key, other.total)].append(other)

    found: dict[uuid.UUID, list[Issue]] = {}
    for invoice in invoices:
        order = (invoice.created_at, invoice.position)
        same_number = by_number[invoice.number_key] if invoice.number_key else []
        same_amount = by_amount[(invoice.supplier_key, invoice.total)] if invoice.supplier_key else []
        issue = _exact_duplicate(invoice, order, same_number) or _likely_duplicate(
            invoice, order, same_amount
        )
        if issue:
            found[invoice.id] = [issue]
    return found


def _exact_duplicate(invoice: Invoice, order: tuple, others: list[Invoice]) -> Issue | None:
    for other in others:
        if other.id == invoice.id or (other.created_at, other.position) >= order:
            continue
        same = not (invoice.supplier_key and other.supplier_key) or (
            fuzz.token_sort_ratio(invoice.supplier_key, other.supplier_key) >= SAME_SUPPLIER
        )
        if same:
            message = f"This invoice was already received in {_where(other, invoice)}."
            return Issue(
                "duplicate_invoice",
                Severity.ERROR,
                message,
                "invoice_number",
                related_document_id=other.document_id,
            )
    return None


def _likely_duplicate(invoice: Invoice, order: tuple, others: list[Invoice]) -> Issue | None:
    if invoice.total is None or invoice.invoice_date is None:
        return None
    for other in others:
        earlier = other.id != invoice.id and (other.created_at, other.position) < order
        if earlier and other.invoice_date == invoice.invoice_date:
            message = (
                f"Same supplier, date and total as invoice {other.invoice_number or 'without a number'} "
                f"in {_where(other, invoice)}."
            )
            return Issue(
                "possible_duplicate",
                Severity.WARNING,
                message,
                "invoice_number",
                related_document_id=other.document_id,
            )
    return None


def _where(other: Invoice, invoice: Invoice) -> str:
    place = "this document" if other.document_id == invoice.document_id else other.document.filename
    return f"{place} (page {other.page_start})"


def _batches(values: set) -> list[list]:
    ordered = list(values)
    return [ordered[i : i + QUERY_BATCH] for i in range(0, len(ordered), QUERY_BATCH)]

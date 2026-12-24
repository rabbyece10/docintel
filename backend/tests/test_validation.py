from datetime import date
from decimal import Decimal

import pytest

from app.config import Settings
from app.models import Invoice, InvoiceStatus, LineItem, Severity
from app.validation import apply_issues, validate

TODAY = date(2026, 12, 1)


def make(**changes: object) -> Invoice:
    """A correct invoice: two rows, 100.00 + 15.00 tax = 115.00."""
    values = {
        "invoice_number": "A-1",
        "invoice_date": date(2026, 11, 2),
        "supplier_name": "Acme Ltd",
        "customer_name": "Globex Ltd",
        "currency": "USD",
        "subtotal": Decimal("100.00"),
        "tax": Decimal("15.00"),
        "total": Decimal("115.00"),
        "line_items": [row("2", "30.00", "60.00"), row("1", "40.00", "40.00")],
        "field_meta": {},
        "notes": [],
        **changes,
    }
    return Invoice(**values)


def row(quantity: str | None, price: str | None, amount: str | None) -> LineItem:
    numbers = [None if v is None else Decimal(v) for v in (quantity, price, amount)]
    return LineItem(description="Item", quantity=numbers[0], unit_price=numbers[1], amount=numbers[2])


def codes(invoice: Invoice) -> list[tuple[str, str | None]]:
    return [(i.code, i.field) for i in validate(invoice, Settings(), TODAY)]


def test_correct_invoice_has_no_issues() -> None:
    invoice = make()
    apply_issues(invoice, validate(invoice, Settings(), TODAY))
    assert invoice.issues == []
    assert invoice.status == InvoiceStatus.VALID


@pytest.mark.parametrize(
    ("field", "severity"),
    [
        ("invoice_number", Severity.ERROR),
        ("invoice_date", Severity.ERROR),
        ("supplier_name", Severity.ERROR),
        ("total", Severity.ERROR),
        ("customer_name", Severity.WARNING),
        ("currency", Severity.WARNING),
        ("subtotal", Severity.WARNING),
        ("tax", Severity.WARNING),
    ],
)
def test_missing_fields_are_reported(field: str, severity: Severity) -> None:
    invoice = make(**{field: None})
    issues = validate(invoice, Settings(), TODAY)
    assert ("missing_field", field, severity) in [(i.code, i.field, i.severity) for i in issues]
    apply_issues(invoice, issues)
    assert invoice.status == InvoiceStatus.NEEDS_REVIEW


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"total": Decimal("120.00")}, ("total_mismatch", "total")),
        ({"tax": Decimal("51.00"), "total": Decimal("151.00")}, ("unusual_tax", "tax")),
        ({"line_items": [row("1", "10.00", "10.00")]}, ("subtotal_mismatch", "subtotal")),
        ({"line_items": [row("2", "30.00", "60.00"), row("3", "40.00", "40.00")]},
         ("line_item_mismatch", "line_items")),
        ({"line_items": [row(None, "60.00", "60.00"), row("1", "40.00", "40.00")]},
         ("incomplete_line", "line_items")),
        ({"invoice_date": date(2027, 5, 1)}, ("date_in_future", "invoice_date")),
        ({"invoice_date": date(2009, 5, 1)}, ("date_too_old", "invoice_date")),
        ({"field_meta": {"total": {"confidence": 0.4, "source": "rules"}}}, ("low_confidence", "total")),
    ],
)  # fmt: skip
def test_each_rule(changes: dict, expected: tuple) -> None:
    assert codes(make(**changes)) == [expected]


@pytest.mark.parametrize(
    "changes",
    [
        {"discount": Decimal("10.00"), "shipping": Decimal("5.00"), "total": Decimal("110.00")},
        {"total": Decimal("115.01")},  # One cent of rounding.
        {"line_items": [row("3", "33.333", "100.00")]},
        {"line_items": [row("1", "115.00", "115.00")]},  # Rows that already include tax.
        {"line_items": [row(None, None, "100.00")]},  # The table has no quantity column.
    ],
)
def test_correct_variations_are_accepted(changes: dict) -> None:
    assert codes(make(**changes)) == []


def test_expected_and_actual_values_are_shown() -> None:
    issue = validate(make(total=Decimal("120.00")), Settings(), TODAY)[0]
    assert (issue.expected, issue.actual) == ("115.00", "120.00")


def test_manual_values_are_not_questioned_again() -> None:
    note = {"code": "ambiguous_date", "message": "Two readings", "field": "invoice_date"}
    unsure = {"invoice_date": {"confidence": 0.5, "source": "rules"}}
    confirmed = {"invoice_date": {"confidence": 1.0, "source": "manual"}}
    assert codes(make(notes=[note], field_meta=unsure)) == [("ambiguous_date", "invoice_date")]
    assert codes(make(notes=[note], field_meta=confirmed)) == []

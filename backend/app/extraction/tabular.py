"""Map spreadsheet columns to invoice fields.

Two shapes are common: a register with one row per invoice, and an export with one row per
line item. Both have a header row, so the columns can be mapped by name.
"""

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from app.extraction.normalize import NumberStyle, find_currency, number_key, parse_amount, parse_date
from app.extraction.schema import MONEY_FIELDS, ExtractedInvoice, FieldValue, LineItem, Note
from app.processing.spreadsheets import Cell, Sheet, cell_text, page_of_row

HEADER_SEARCH_ROWS = 25
HEADERS = {
    "invoice_number": r"(invoice|inv|bill|document|doc|receipt|voucher) ?(number|no|num|nr|id|ref)?",
    "invoice_date": r"((invoice|inv|bill|document|issue|posting) )?date|date of issue|dated",
    "supplier_name": r"(supplier|vendor|seller|payee)( name)?|company",
    "customer_name": r"(customer|client|buyer|bill to|billed to)( name)?",
    "currency": r"currency( code)?|curr|ccy",
    "subtotal": r"sub ?total|net( amount| total| value)?|taxable( amount| value)?|amount excl.*",
    "discount": r"(total )?discount( amount)?",
    "shipping": r"shipping( cost)?|freight|delivery( charge)?",
    "tax": r"(total )?(tax|vat|gst|sales tax)( amount)?",
    "total": r"(grand|invoice|gross) (total|amount)|total( amount| due| incl.*)?|amount due|amount incl.*",
    "description": r"(item |line )?description|item( name)?|product( name)?|service|particulars|details",
    "quantity": r"qty|quantity|units?|hours",
    "unit_price": r"(unit )?(price|cost|rate)( per unit)?",
    "amount": r"(line|item) (total|amount|value)|amount|ext(ended)? price",
}
_PATTERNS = {name: re.compile(pattern) for name, pattern in HEADERS.items()}
ITEM_COLUMNS = ("description", "quantity", "unit_price", "amount")


@dataclass(slots=True)
class Header:
    row: int
    columns: dict[str, int]


def find_header(sheet: Sheet) -> Header | None:
    """Return the header row, or None when the sheet is not a list of invoices."""
    for index, row in enumerate(sheet.rows[:HEADER_SEARCH_ROWS]):
        columns: dict[str, int] = {}
        for position, cell in enumerate(row):
            if not isinstance(cell, str):
                continue
            title = " ".join(re.sub(r"[^a-z ]", " ", cell.lower()).split())
            name = next((n for n, p in _PATTERNS.items() if p.fullmatch(title)), None)
            if name and name not in columns:
                columns[name] = position
        # A register with one row per invoice often calls the total simply "Amount".
        if "amount" in columns and "total" not in columns and "unit_price" not in columns:
            columns["total"] = columns.pop("amount")
        if "invoice_number" in columns and len(columns) >= 3 and index + 1 < len(sheet.rows):
            return Header(index, columns)
    return None


def extract_from_table(sheets: list[Sheet], sheet: Sheet, header: Header) -> list[ExtractedInvoice]:
    """Build one invoice per number. Rows with item columns become its line items."""
    has_items = "description" in header.columns or "unit_price" in header.columns
    style = NumberStyle.detect(" ".join(cell_text(c) for r in sheet.rows[:200] for c in r))
    month_first = _uses_month_first(sheet, header)

    invoices: list[ExtractedInvoice] = []
    open_invoices: dict[tuple[str, str], ExtractedInvoice] = {}
    for index in range(header.row + 1, len(sheet.rows)):
        row = sheet.rows[index]
        page = page_of_row(sheets, sheet, index)
        fields = _read_fields(row, header, style, month_first, page)
        number = fields.get("invoice_number")
        if _is_footer(row) or (number is None and len(fields) < 2):
            continue

        supplier = fields.get("supplier_name")
        key = (number_key(str(number.value)) if number else "", str(supplier.value) if supplier else "")
        invoice = open_invoices.get(key) if has_items and number else None
        if invoice is None:
            invoice = ExtractedInvoice(page, page, fields)
            invoice.notes.extend(_ambiguity_notes(fields))
            invoices.append(invoice)
            open_invoices[key] = invoice
        else:
            _merge_row(invoice, fields, index + 1)
            invoice.page_end = max(invoice.page_end, page)
        if has_items:
            item = _read_item(row, header, style, page)
            if item:
                invoice.line_items.append(item)
    return invoices


def _read_fields(
    row: list[Cell], header: Header, style: NumberStyle, month_first: bool, page: int
) -> dict[str, FieldValue]:
    fields: dict[str, FieldValue] = {}
    for name, position in header.columns.items():
        cell = row[position] if position < len(row) else None
        if cell is None or name in ITEM_COLUMNS:
            continue
        confidence = 0.98
        value: object
        if name in MONEY_FIELDS:
            value = _to_decimal(cell, style)
        elif name == "invoice_date":
            parsed = None if isinstance(cell, date) else parse_date(cell_text(cell), month_first)
            value = cell if isinstance(cell, date) else parsed.value if parsed else None
            confidence = 0.5 if parsed and parsed.ambiguous else confidence
        elif name == "currency":
            value = (find_currency(cell_text(cell).upper()) or find_currency(cell_text(cell)) or [None])[0]
        else:
            value = cell_text(cell)
        if value not in (None, ""):
            fields[name] = FieldValue(value, confidence, "sheet", page, cell_text(cell)[:200])
    return fields


def _read_item(row: list[Cell], header: Header, style: NumberStyle, page: int) -> LineItem | None:
    def cell(name: str) -> Cell:
        position = header.columns.get(name)
        return row[position] if position is not None and position < len(row) else None

    item = LineItem(
        description=cell_text(cell("description")) or None,
        quantity=_to_decimal(cell("quantity"), style),
        unit_price=_to_decimal(cell("unit_price"), style),
        amount=_to_decimal(cell("amount"), style),
        page=page,
    )
    return item if item.description or item.amount is not None else None


def _merge_row(invoice: ExtractedInvoice, fields: dict[str, FieldValue], row_number: int) -> None:
    """Item rows repeat the invoice values. A row that disagrees is reported."""
    for name, value in fields.items():
        known = invoice.fields.setdefault(name, value)
        if known.value != value.value:
            known.confidence = min(known.confidence, 0.5)
            invoice.notes.append(
                Note("conflicting_rows", f"Row {row_number} has a different value: {value.evidence}.", name)
            )


def _uses_month_first(sheet: Sheet, header: Header) -> bool:
    """One unmistakable date, such as 12/25/2026, settles the order for the whole column."""
    position = header.columns.get("invoice_date")
    if position is None:
        return False
    for row in sheet.rows[header.row + 1 :]:
        cell = row[position] if position < len(row) else None
        match = re.match(r"(\d{1,2})[/-](\d{1,2})[/-]\d{2,4}", cell) if isinstance(cell, str) else None
        if match and int(match.group(1)) != int(match.group(2)):
            if int(match.group(1)) > 12:
                return False
            if int(match.group(2)) > 12:
                return True
    return False


def _ambiguity_notes(fields: dict[str, FieldValue]) -> list[Note]:
    found = fields.get("invoice_date")
    if found and found.confidence < 0.6:
        return [
            Note("ambiguous_date", "The date can be read two ways. It was read day first.", "invoice_date")
        ]
    return []


def _is_footer(row: list[Cell]) -> bool:
    """Empty rows and sums at the end of a list are not invoices."""
    first = next((cell_text(cell).lower() for cell in row if cell is not None), "")
    return not first or bool(re.match(r"(?:grand |sub ?)?total\b|sum\b", first))


def _to_decimal(cell: Cell, style: NumberStyle) -> Decimal | None:
    if cell is None or isinstance(cell, bool | date):
        return None
    if isinstance(cell, int | float):
        return Decimal(cell_text(cell)).quantize(Decimal("0.0001")).normalize() + Decimal(0)
    return parse_amount(cell, style)

"""Spreadsheet versions of the generated invoices."""

import csv
from decimal import Decimal
from pathlib import Path

import xlwt
from openpyxl import Workbook

from evaluation.invoices import Invoice
from evaluation.templates import european

REGISTER = "Invoice No,Invoice Date,Supplier,Customer,Currency,Subtotal,Discount,Shipping,Tax,Total".split(
    ","
)
ITEMS = (
    "Invoice Number,Date,Vendor Name,Client,Currency,Description,Qty,Unit Price,Line Total,"
    "Net Amount,VAT,Grand Total".split(",")
)


def number(value: Decimal | None) -> float | None:
    return None if value is None else float(value)


def register_row(inv: Invoice) -> list:
    amounts = (inv.subtotal, inv.discount, inv.shipping, inv.tax, inv.total)
    return [
        inv.invoice_number, inv.invoice_date, inv.supplier_name, inv.customer_name, inv.currency,
        *map(number, amounts),
    ]  # fmt: skip


def item_rows(inv: Invoice) -> list[list]:
    head = [inv.invoice_number, inv.invoice_date, inv.supplier_name, inv.customer_name, inv.currency]
    tail = [number(inv.subtotal), number(inv.tax), number(inv.total)]
    return [
        [*head, i.description, number(i.quantity), number(i.unit_price), number(i.amount), *tail]
        for i in inv.line_items
    ]


def write_register(path: Path, invoices: list[Invoice]) -> None:
    """One row per invoice, below a report title. Two sheets when there are enough rows."""
    half = (len(invoices) + 1) // 2 if len(invoices) > 10 else len(invoices)
    parts = [invoices[:half], invoices[half:]]
    if path.suffix == ".xls":
        _write_xls(path, parts)
        return
    book = Workbook()
    book.remove(book.active)
    for index, part in enumerate(filter(None, parts), start=1):
        sheet = book.create_sheet(f"Purchases {index}")
        sheet.append(["Purchase register"])
        sheet.append([])
        sheet.append(REGISTER)
        for inv in part:
            sheet.append(register_row(inv))
    book.save(path)


def write_items(path: Path, invoices: list[Invoice]) -> None:
    """One row per line item, with the invoice values repeated on every row."""
    book = Workbook()
    sheet = book.active
    sheet.title = "Lines"
    sheet.append(ITEMS)
    for inv in invoices:
        for row in item_rows(inv):
            sheet.append(row)
    book.save(path)


def write_form(path: Path, inv: Invoice) -> None:
    """A single invoice laid out like a printed page, plus an unrelated notes sheet."""
    book = Workbook()
    sheet = book.active
    sheet.title = "Invoice"
    rows: list[list] = [[inv.supplier_name], ["INVOICE"], []]
    if inv.invoice_number:
        rows.append(["Invoice Number", inv.invoice_number])
    if inv.invoice_date:
        rows.append(["Invoice Date", inv.invoice_date])
    if inv.customer_name:
        rows.append(["Bill To", inv.customer_name])
    rows += [["Currency", inv.currency], [], ["Description", "Quantity", "Unit Price", "Amount"]]
    rows += [
        [i.description, number(i.quantity), number(i.unit_price), number(i.amount)] for i in inv.line_items
    ]
    rows.append([])
    labels = {
        "Subtotal": inv.subtotal,
        "Discount": inv.discount,
        "Shipping": inv.shipping,
        "Tax": inv.tax,
        "Total": inv.total,
    }
    rows += [[None, None, label, number(value)] for label, value in labels.items() if value is not None]
    for row in rows:
        sheet.append(row)
    notes = book.create_sheet("Notes")
    notes.append(["Checked by the warehouse team before filing."])
    book.save(path)


def write_csv(path: Path, invoices: list[Invoice], style: str) -> None:
    """`style` picks the delimiter, number format and encoding of a typical export."""
    options = {
        "comma": (",", "utf-8", "%Y-%m-%d", str),
        "semicolon": (";", "cp1252", "%d.%m.%Y", european),
        "tab": ("\t", "utf-16", "%d %b %Y", str),
    }
    delimiter, encoding, pattern, amount = options[style]
    with path.open("w", newline="", encoding=encoding) as handle:
        writer = csv.writer(handle, delimiter=delimiter)
        writer.writerow(REGISTER)
        for inv in invoices:
            row = register_row(inv)[:5]
            row[1] = inv.invoice_date.strftime(pattern) if inv.invoice_date else ""
            amounts = (inv.subtotal, inv.discount, inv.shipping, inv.tax, inv.total)
            writer.writerow([*row, *(amount(v) if v is not None else "" for v in amounts)])


def _write_xls(path: Path, parts: list[list[Invoice]]) -> None:
    book = xlwt.Workbook()
    dates = xlwt.easyxf(num_format_str="yyyy-mm-dd")
    for index, part in enumerate(filter(None, parts), start=1):
        sheet = book.add_sheet(f"Purchases {index}")
        for column, title in enumerate(REGISTER):
            sheet.write(0, column, title)
        for row, inv in enumerate(part, start=1):
            for column, value in enumerate(register_row(inv)):
                if value is not None:
                    sheet.write(row, column, value, *([dates] if column == 1 else []))
    book.save(str(path))

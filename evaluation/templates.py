"""PDF layouts used in the labelled dataset."""

from collections.abc import Callable
from decimal import Decimal
from pathlib import Path

from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4, LETTER
from reportlab.pdfgen.canvas import Canvas

from evaluation.invoices import Invoice

SYMBOLS = {"USD": "$", "EUR": "€", "GBP": "£", "BDT": "Tk ", "INR": "Rs. "}


def us(value: Decimal) -> str:
    return f"{value:,.2f}"


def european(value: Decimal) -> str:
    return us(value).translate(str.maketrans(",.", ".,"))


def plain(value: Decimal) -> str:
    return f"{value:f}"


def quantity(value: Decimal) -> str:
    return f"{value.normalize():f}"


class Page:
    """Small helper that keeps track of the vertical position and starts new pages."""

    def __init__(self, canvas: Canvas, size: tuple[float, float]) -> None:
        self.c, self.size = canvas, size
        canvas.setPageSize(size)
        self.width, self.y = size[0], size[1] - 60

    def text(self, x: float, value: str, size: float = 10, bold: bool = False, right: bool = False) -> None:
        self.c.setFont("Helvetica-Bold" if bold else "Helvetica", size)
        (self.c.drawRightString if right else self.c.drawString)(x, self.y, value)

    def down(self, points: float) -> None:
        self.y -= points

    def rule(self, x0: float = 50, x1: float | None = None) -> None:
        self.c.setLineWidth(0.6)
        self.c.line(x0, self.y, x1 or self.width - 50, self.y)

    def ensure(self, space: float) -> bool:
        if self.y >= space:
            return False
        self.c.showPage()
        self.c.setPageSize(self.size)
        self.y = self.size[1] - 60
        return True


def _items(p: Page, inv: Invoice, heads: list[str], xs: list[float], fmt: Callable) -> None:
    def header() -> None:
        for i, (head, x) in enumerate(zip(heads, xs, strict=True)):
            p.text(x, head, 9.5, bold=True, right=i > 0)
        p.down(6)
        p.rule()
        p.down(15)

    header()
    for item in inv.line_items:
        if p.ensure(110):
            header()
        cells = [item.description, quantity(item.quantity), fmt(item.unit_price), fmt(item.amount)]
        for i, (cell, x) in enumerate(zip(cells, xs, strict=True)):
            p.text(x, cell, 9.5, right=i > 0)
        p.down(17)
    p.rule()
    p.down(20)


def classic(c: Canvas, inv: Invoice) -> None:
    """Company name on top, customer on the left and invoice details on the right."""
    p, symbol = Page(c, A4), SYMBOLS[inv.currency]
    p.text(50, inv.supplier_name, 17, bold=True)
    p.text(545, "INVOICE", 20, bold=True, right=True)
    p.down(16)
    p.text(50, "14 Station Road, Unit 6", 9)
    p.down(12)
    p.text(50, "Tel: +44 20 5550 0142", 9)
    p.down(38)
    details = [
        ("Invoice Number:", inv.invoice_number),
        ("Invoice Date:", inv.invoice_date and inv.invoice_date.strftime("%d %B %Y")),
        ("Payment Terms:", "30 days"),
    ]
    left = ["Bill To:", inv.customer_name, "Accounts Payable"] if inv.customer_name else [""] * 3
    for (label, value), line in zip(details, left, strict=True):
        p.text(50, line, 10, bold=line == "Bill To:")
        if value:
            p.text(350, label, 10)
            p.text(545, value, 10, right=True)
        p.down(15)
    p.down(22)
    _items(p, inv, ["Description", "Qty", "Unit Price", "Amount"], [50, 340, 440, 545], us)
    rows = [
        ("Subtotal", inv.subtotal),
        ("Discount", inv.discount and -inv.discount),
        ("Shipping", inv.shipping),
    ]
    rows.append((f"{inv.tax_label} ({inv.tax_rate}%)", inv.tax))
    for label, value in rows:
        if value is not None:
            p.text(380, label, 10)
            p.text(545, us(value), 10, right=True)
            p.down(15)
    p.text(380, "Total Due", 11, bold=True)
    p.text(545, f"{symbol}{us(inv.total)}", 11, bold=True, right=True)
    p.down(30)
    p.text(50, f"All amounts are in {inv.currency}. Thank you for your business.", 8.5)


def labelled(c: Canvas, inv: Invoice) -> None:
    """Every value sits under a small heading, with European number formatting."""
    p = Page(c, A4)
    p.text(50, "Tax Invoice", 22, bold=True)
    p.down(40)
    p.text(50, "From", 8.5)
    p.text(310, "Invoice to" if inv.customer_name else "", 8.5)
    p.down(14)
    p.text(50, inv.supplier_name, 11, bold=True)
    p.text(310, inv.customer_name or "", 11, bold=True)
    p.down(13)
    p.text(50, "Hauptstrasse 22, 10115", 9)
    p.text(310, "Finance Department", 9)
    p.down(34)
    heads = [
        ("Invoice no.", inv.invoice_number),
        ("Date of issue", inv.invoice_date and inv.invoice_date.strftime("%d.%m.%Y")),
        ("Currency", inv.currency),
    ]
    shown = [(h, v) for h, v in heads if v]
    for i, (head, _) in enumerate(shown):
        p.text(50 + i * 170, head, 8.5)
    p.down(14)
    for i, (_, value) in enumerate(shown):
        p.text(50 + i * 170, value, 10.5, bold=True)
    p.down(36)
    _items(p, inv, ["Item", "Quantity", "Price", "Total"], [50, 330, 435, 545], european)
    rows = [
        ("Net amount", inv.subtotal),
        ("Discount", inv.discount and -inv.discount),
        ("Delivery", inv.shipping),
        (f"{inv.tax_label} {inv.tax_rate}%", inv.tax),
    ]
    for label, value in rows:
        if value is not None:
            p.text(350, label, 10)
            p.text(545, european(value), 10, right=True)
            p.down(15)
    p.rule(350)
    p.down(16)
    p.text(350, "Grand total", 11, bold=True)
    p.text(545, f"{european(inv.total)} {inv.currency}", 11, bold=True, right=True)


def compact(c: Canvas, inv: Invoice) -> None:
    """Details in one header band, ISO dates and currency codes in front of the totals."""
    p = Page(c, LETTER)
    c.setFillColor(HexColor("#1f3a5f"))
    c.rect(0, p.size[1] - 74, p.width, 74, fill=1, stroke=0)
    c.setFillColor(HexColor("#ffffff"))
    p.y = p.size[1] - 44
    p.text(40, inv.supplier_name, 15, bold=True)
    if inv.invoice_number:
        p.text(572, f"Invoice # {inv.invoice_number}", 11, right=True)
    c.setFillColor(HexColor("#000000"))
    p.y = p.size[1] - 104
    if inv.invoice_date:
        p.text(40, f"Date: {inv.invoice_date.isoformat()}", 10)
    p.text(572, "PO Number: 77120", 10, right=True)
    p.down(18)
    if inv.customer_name:
        p.text(40, f"Customer: {inv.customer_name}", 10)
    p.down(34)
    _items(p, inv, ["Product / Service", "Units", "Rate", "Line Total"], [50, 350, 455, 560], us)
    rows = [
        ("Sub-total", inv.subtotal),
        ("Less discount", inv.discount and -inv.discount),
        ("Freight", inv.shipping),
        (inv.tax_label, inv.tax),
    ]
    for label, value in rows:
        if value is not None:
            p.text(400, f"{label}:", 10)
            p.text(562, f"{inv.currency} {us(value)}", 10, right=True)
            p.down(15)
    p.text(400, "TOTAL:", 11, bold=True)
    p.text(562, f"{inv.currency} {us(inv.total)}", 11, bold=True, right=True)


# The layouts below are held out. They were written after the extraction rules, so they show how
# the system copes with suppliers it has never seen.


def ledger(c: Canvas, inv: Invoice) -> None:
    """Numbered rows with an article code, details stacked on the right, supplier at the bottom."""
    p = Page(c, A4)
    p.text(50, "COMMERCIAL INVOICE", 15, bold=True)
    p.down(34)
    details = [
        ("Invoice Nr.", inv.invoice_number),
        ("Issued on", inv.invoice_date and inv.invoice_date.strftime("%b %d, %Y")),
        ("Due date", "On receipt"),
        ("Order ref.", "PO-55120"),
    ]
    left = ["Sold to", inv.customer_name, "Warehouse 4, Gate B", ""] if inv.customer_name else [""] * 4
    for (label, value), line in zip(details, left, strict=True):
        p.text(50, line, 10, bold=line == inv.customer_name)
        if value:
            p.text(370, label, 9.5)
            p.text(450, value, 9.5, bold=True)
        p.down(16)
    p.down(24)
    heads = ["No.", "Code", "Particulars", "Qty", "Unit", "Unit Cost", "Value"]
    xs = [50, 80, 135, 345, 375, 465, 545]

    def row(cells: list[str], bold: bool = False) -> None:
        for i, (cell, x) in enumerate(zip(cells, xs, strict=True)):
            p.text(x, cell, 9, bold=bold, right=i in (3, 5, 6))

    row(heads, bold=True)
    p.down(5)
    p.rule()
    p.down(14)
    for index, item in enumerate(inv.line_items, start=1):
        if p.ensure(130):
            row(heads, bold=True)
            p.down(18)
        amounts = [us(item.unit_price), us(item.amount)]
        row([str(index), f"A{100 + index}", item.description, quantity(item.quantity), "pcs", *amounts])
        p.down(15)
    p.down(12)
    rows = [("Total before tax", inv.subtotal), ("Rebate", inv.discount and -inv.discount)]
    rows += [("Carriage", inv.shipping), (f"{inv.tax_label} @ {inv.tax_rate}%", inv.tax)]
    for label, value in rows:
        if value is not None:
            p.text(370, label, 9.5)
            p.text(545, us(value), 9.5, right=True)
            p.down(14)
    p.text(370, f"Amount payable ({inv.currency})", 10, bold=True)
    p.text(545, us(inv.total), 10, bold=True, right=True)
    p.down(40)
    p.text(50, f"Supplier: {inv.supplier_name}", 9)
    p.down(12)
    p.text(50, "Registered office: 3 Mill Lane. Bank transfer only.", 8)


def studio(c: Canvas, inv: Invoice) -> None:
    """The number sits in the title, and labels are kept to a minimum."""
    p = Page(c, LETTER)
    p.text(562, inv.supplier_name, 13, bold=True, right=True)
    p.down(14)
    p.text(562, "hello@example.com", 9, right=True)
    p.down(40)
    p.text(50, f"Invoice {inv.invoice_number}" if inv.invoice_number else "Invoice", 24, bold=True)
    p.down(22)
    if inv.invoice_date:
        p.text(50, f"Issued {inv.invoice_date.strftime('%d %b %Y')}", 10)
    p.down(30)
    if inv.customer_name:
        p.text(50, "Client", 8.5)
        p.down(13)
        p.text(50, inv.customer_name, 11)
    p.down(36)
    _items(p, inv, ["Details", "Hours", "Rate", "Amount"], [50, 360, 460, 562], us)
    symbol = SYMBOLS[inv.currency]
    rows = [("Net total", inv.subtotal), ("Discount", inv.discount and -inv.discount)]
    rows += [("Postage", inv.shipping), (f"{inv.tax_label} at {inv.tax_rate}%", inv.tax)]
    for label, value in rows:
        if value is not None:
            p.text(562, f"{label}   {symbol}{us(value)}", 10, right=True)
            p.down(15)
    p.down(6)
    p.text(562, f"Total to pay   {symbol}{us(inv.total)}", 13, bold=True, right=True)
    p.down(40)
    p.text(50, f"Prices are in {inv.currency}. Payment within 14 days.", 8.5)


def receipt(c: Canvas, inv: Invoice) -> None:
    """A till receipt on narrow paper, with quantity and price below each product."""
    height = 330 + 30 * len(inv.line_items)
    p = Page(c, (290, height))
    p.y = height - 34

    def centred(text: str, size: float = 9, bold: bool = False) -> None:
        c.setFont("Helvetica-Bold" if bold else "Helvetica", size)
        c.drawCentredString(145, p.y, text)
        p.down(size + 5)

    centred(inv.supplier_name, 12, bold=True)
    centred("RECEIPT", 10)
    p.down(4)
    details = [("Receipt no", inv.invoice_number), ("Customer", inv.customer_name)]
    details.insert(1, ("Date", inv.invoice_date and inv.invoice_date.strftime("%d-%m-%Y")))
    for label, value in details:
        if value:
            p.text(20, f"{label}: {value}", 9)
            p.down(13)
    p.rule(20, 270)
    p.down(14)
    for item in inv.line_items:
        p.text(20, item.description, 9)
        p.down(12)
        p.text(30, f"{quantity(item.quantity)} x {us(item.unit_price)}", 9)
        p.text(270, us(item.amount), 9, right=True)
        p.down(16)
    p.rule(20, 270)
    p.down(14)
    rows = [("Subtotal", inv.subtotal), ("Discount", inv.discount and -inv.discount)]
    rows += [("Delivery", inv.shipping), (f"{inv.tax_label} {inv.tax_rate}%", inv.tax)]
    for label, value in rows:
        if value is not None:
            p.text(20, label, 9)
            p.text(270, us(value), 9, right=True)
            p.down(13)
    p.text(20, f"TOTAL {inv.currency}", 11, bold=True)
    p.text(270, us(inv.total), 11, bold=True, right=True)
    p.down(28)
    centred("Thank you, please come again")


def draw(path: Path, invoices: list[Invoice], template: Callable, cover: bool = False) -> None:
    """Write one or more invoices to a single PDF."""
    canvas = Canvas(str(path), pageCompression=1, invariant=1)
    if cover:
        canvas.setPageSize(A4)
        canvas.setFont("Helvetica-Bold", 18)
        canvas.drawString(50, 780, "Monthly supplier document pack")
        canvas.setFont("Helvetica", 10)
        canvas.drawString(50, 755, "Prepared by the accounts team for internal circulation only.")
        canvas.showPage()
    for invoice in invoices:
        template(canvas, invoice)
        canvas.showPage()
    canvas.save()


DEVELOPMENT = {"classic": classic, "labelled": labelled, "compact": compact}
HOLDOUT = {"ledger": ledger, "studio": studio, "receipt": receipt}

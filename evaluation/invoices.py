"""Random but realistic invoices. Each one is the ground truth for a generated document."""

import random
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

CENT = Decimal("0.01")

SUPPLIERS = [
    ("Northwind Office Supplies Ltd", "office"),
    ("Blue River Logistics Ltd", "freight"),
    ("ByteForge Software GmbH", "software"),
    ("Greenleaf Catering Services", "catering"),
    ("Padma Textile Mills Ltd", "textile"),
    ("Harbour Electrical Contractors", "electrical"),
    ("Clearview Print & Media", "print"),
    ("Summit Medical Equipment Inc", "medical"),
    ("Karnaphuli Steel Works", "steel"),
    ("Orchard Facility Management", "cleaning"),
    ("Delta Agro Traders", "agro"),
    ("Pixel & Co Design Studio", "design"),
]
CUSTOMERS = [
    "Meridian Holdings Ltd",
    "Dhaka Retail Group",
    "Fjordtech AS",
    "Castlegate Partners LLP",
    "Sunrise Pharmaceuticals Ltd",
    "Oakwood Primary School",
    "Bay City Hospital",
    "Lakeshore Hotels Inc",
    "Anwar Brothers Trading",
    "Westbrook Construction Ltd",
    "Nordic Trade House",
    "Evergreen Foods PLC",
]
CATALOGUE = {
    "office": [
        "A4 copier paper (box of 5)",
        "Ergonomic office chair",
        "Black toner cartridge",
        "Lever arch files",
        "Whiteboard markers, set of 12",
    ],
    "freight": [
        "Ocean freight 40ft container",
        "Customs clearance fee",
        "Inland haulage",
        "Warehouse storage, per week",
        "Cargo insurance",
    ],
    "software": [
        "Cloud hosting, monthly",
        "API licence, 5 seats",
        "Data migration services",
        "Priority support plan",
        "SSL certificate renewal",
    ],
    "catering": [
        "Buffet lunch per person",
        "Coffee and pastries",
        "Event staff, hourly",
        "Dessert platter",
        "Table linen hire",
    ],
    "textile": [
        "Cotton fabric, per metre",
        "Dyed polyester roll",
        "Sewing thread cones",
        "Denim fabric 12oz",
        "Zip fasteners, pack of 100",
    ],
    "electrical": [
        "Consumer unit replacement",
        "LED panel light 600x600",
        "Cable 2.5mm twin and earth",
        "Electrician labour, hourly",
        "Emergency lighting test",
    ],
    "print": [
        "Business cards, 500 pack",
        "Roll-up banner",
        "A3 poster printing",
        "Brochure design and print",
        "Vinyl lettering",
    ],
    "medical": [
        "Digital blood pressure monitor",
        "Nitrile gloves, box of 100",
        "Examination couch",
        "Pulse oximeter",
        "Sterile dressing pack",
    ],
    "steel": [
        "Deformed bar 12mm",
        "Steel plate 6mm",
        "Cutting and bending service",
        "Angle section 50x50",
        "Welding electrodes",
    ],
    "cleaning": [
        "Office cleaning, weekly",
        "Window cleaning",
        "Carpet deep clean",
        "Waste collection",
        "Hand soap refill 5L",
    ],
    "agro": [
        "Basmati rice 25kg",
        "Organic fertiliser 50kg",
        "Maize seed",
        "Drip irrigation kit",
        "Jute sacks",
    ],
    "design": [
        "Logo design package",
        "Website mock-up",
        "Photo retouching, per image",
        "Brand guidelines document",
        "Social media templates",
    ],
}
CURRENCIES = {
    "USD": ("Sales tax", ["0", "6", "8.25"]),
    "EUR": ("VAT", ["19", "21", "7"]),
    "GBP": ("VAT", ["20", "5"]),
    "BDT": ("VAT", ["15", "7.5"]),
    "INR": ("GST", ["18", "12"]),
}  # fmt: skip


@dataclass
class Item:
    description: str
    quantity: Decimal
    unit_price: Decimal
    amount: Decimal


@dataclass
class Invoice:
    invoice_number: str | None
    invoice_date: date | None
    supplier_name: str
    customer_name: str | None
    currency: str
    subtotal: Decimal | None
    tax: Decimal | None
    total: Decimal
    line_items: list[Item]
    tax_label: str = "VAT"
    tax_rate: Decimal = Decimal(0)
    shipping: Decimal | None = None
    discount: Decimal | None = None
    defects: list[str] = field(default_factory=list)

    def labels(self) -> dict:
        """The ground truth in the format that the evaluator reads."""

        def text(value: object) -> str | None:
            return None if value is None else str(value)

        return {
            "invoice_number": self.invoice_number,
            "invoice_date": self.invoice_date.isoformat() if self.invoice_date else None,
            "supplier_name": self.supplier_name,
            "customer_name": self.customer_name,
            "currency": self.currency,
            "subtotal": text(self.subtotal),
            "tax": text(self.tax),
            "total": text(self.total),
            "line_items": [
                {
                    "description": i.description,
                    "quantity": text(i.quantity),
                    "unit_price": text(i.unit_price),
                    "amount": text(i.amount),
                }
                for i in self.line_items
            ],
            "defects": self.defects,
        }


def money(value: Decimal) -> Decimal:
    return value.quantize(CENT, ROUND_HALF_UP)


def make_invoice(rng: random.Random, *, items: int | None = None, defect: str | None = None) -> Invoice:
    """Build one invoice. `defect` removes a field or breaks the arithmetic on purpose."""
    supplier, trade = rng.choice(SUPPLIERS)
    currency = rng.choice(list(CURRENCIES))
    tax_label, rates = CURRENCIES[currency]
    rate = Decimal(rng.choice(rates))

    lines = []
    for _ in range(items or rng.randint(1, 6)):
        quantity = Decimal(rng.choice([1, 1, 2, 3, 5, 8, 10, 12, 25, 40, 100]))
        price = money(Decimal(rng.randint(150, 95_000)) / 100)
        lines.append(Item(rng.choice(CATALOGUE[trade]), quantity, price, money(quantity * price)))

    subtotal = money(sum((i.amount for i in lines), Decimal(0)))
    discount = money(subtotal * Decimal("0.05")) if rng.random() < 0.15 else None
    shipping = money(Decimal(rng.randint(500, 9000)) / 100) if rng.random() < 0.2 else None
    tax = money((subtotal - (discount or 0)) * rate / 100)
    total = subtotal - (discount or 0) + (shipping or 0) + tax

    year = rng.choice([2025, 2026])
    number = rng.choice(
        [
            f"INV-{year}-{rng.randint(1, 9999):04d}",
            f"{rng.randint(10_000, 999_999)}",
            f"SI/{year % 100}/{rng.randint(100, 9999)}",
            f"{supplier[:3].upper()}{rng.randint(1000, 99_999)}",
        ]
    )
    invoice = Invoice(
        invoice_number=number,
        invoice_date=date(year, 1, 1) + timedelta(days=rng.randint(0, 330)),
        supplier_name=supplier,
        customer_name=rng.choice(CUSTOMERS),
        currency=currency,
        subtotal=subtotal,
        tax=tax,
        total=total,
        line_items=lines,
        tax_label=tax_label,
        tax_rate=rate,
        shipping=shipping,
        discount=discount,
    )
    _apply_defect(invoice, defect, rng)
    return invoice


def _apply_defect(invoice: Invoice, defect: str | None, rng: random.Random) -> None:
    if defect is None:
        return
    invoice.defects.append(defect)
    match defect:
        case "missing_number":
            invoice.invoice_number = None
        case "missing_date":
            invoice.invoice_date = None
        case "missing_customer":
            invoice.customer_name = None
        case "missing_tax_lines":
            invoice.subtotal = invoice.tax = None
        case "wrong_total":
            invoice.total += money(Decimal(rng.randint(500, 20_000)) / 100)
        case "wrong_line":
            line = rng.choice(invoice.line_items)
            line.amount += money(Decimal(rng.randint(500, 20_000)) / 100)
        case _:
            raise ValueError(f"Unknown defect: {defect}")

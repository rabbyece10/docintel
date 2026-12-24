"""The structured result produced by every extractor."""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Literal

Source = Literal["rules", "llm", "both", "sheet", "manual"]
Value = str | date | Decimal

FIELDS = (
    "invoice_number",
    "invoice_date",
    "supplier_name",
    "customer_name",
    "currency",
    "subtotal",
    "discount",
    "shipping",
    "tax",
    "total",
)
MONEY_FIELDS = ("subtotal", "discount", "shipping", "tax", "total")


@dataclass(slots=True)
class FieldValue:
    """A value together with where it came from and how sure the extractor is."""

    value: Value
    confidence: float
    source: Source
    page: int | None = None
    evidence: str | None = None


@dataclass(slots=True)
class LineItem:
    description: str | None = None
    quantity: Decimal | None = None
    unit_price: Decimal | None = None
    amount: Decimal | None = None
    page: int | None = None

    def adds_up(self, tolerance: Decimal = Decimal("0.02")) -> bool:
        if self.quantity is None or self.unit_price is None or self.amount is None:
            return False
        return abs(self.quantity * self.unit_price - self.amount) <= tolerance


@dataclass(slots=True)
class Note:
    """Something the reviewer should know, for example that a date can be read two ways."""

    code: str
    message: str
    field: str | None = None


@dataclass(slots=True)
class ExtractedInvoice:
    page_start: int
    page_end: int
    fields: dict[str, FieldValue] = field(default_factory=dict)
    line_items: list[LineItem] = field(default_factory=list)
    notes: list[Note] = field(default_factory=list)

    def get(self, name: str) -> Value | None:
        found = self.fields.get(name)
        return found.value if found else None

    def confidence(self, name: str) -> float:
        found = self.fields.get(name)
        return found.confidence if found else 0.0

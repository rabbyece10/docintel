"""Write values as text, the same way in the API, the audit trail and exports."""

from datetime import date
from decimal import Decimal


def amount_text(value: Decimal) -> str:
    """Two decimals as usual, more only when the document has them."""
    text = f"{value:.4f}"
    return text[:-2] if text.endswith("00") else text.rstrip("0")


def quantity_text(value: Decimal) -> str:
    return f"{value:.4f}".rstrip("0").rstrip(".")


def to_text(value: str | date | Decimal | None) -> str | None:
    if isinstance(value, Decimal):
        return amount_text(value)
    return None if value is None else str(value)

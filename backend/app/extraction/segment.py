"""Split a document into invoices. One 1,000-page PDF often holds hundreds of them."""

import re
from dataclasses import dataclass

from app.extraction import rules
from app.extraction.normalize import NumberStyle, number_key
from app.processing.types import PageContent

STRONG_NUMBER_LABELS = [item for item in rules.NUMBER_LABELS if item[1] > 0.8]


@dataclass(slots=True)
class PageSignals:
    number: str | None
    has_total: bool
    has_table: bool
    has_heading: bool
    starts_over: bool

    @property
    def is_invoice(self) -> bool:
        return bool(self.number) or self.has_total or self.has_table


def split_into_invoices(pages: list[PageContent]) -> list[list[PageContent]]:
    """Group consecutive pages that belong to the same invoice. Other pages are left out."""
    groups: list[list[PageContent]] = []
    current_number: str | None = None
    complete = False  # True once the current invoice has printed its grand total.

    for page in pages:
        if not page.text.strip():
            continue
        signals = _read_signals(page)
        if not groups or _starts_new_invoice(signals, current_number, complete):
            if not signals.is_invoice:
                continue  # Cover sheets, letters and other pages without invoice data.
            groups.append([page])
            current_number, complete = signals.number, signals.has_total
        else:
            groups[-1].append(page)
            current_number = current_number or signals.number
            complete = complete or signals.has_total
    return groups


def _starts_new_invoice(signals: PageSignals, current: str | None, complete: bool) -> bool:
    if signals.number and current and number_key(signals.number) != number_key(current):
        return True
    if signals.starts_over:
        return True
    # A second full invoice with the same number, or with no number, is a separate record.
    return complete and signals.is_invoice and signals.has_heading


def _read_signals(page: PageContent) -> PageSignals:
    lines = rules.to_lines([page])
    number = rules.find_value(lines, STRONG_NUMBER_LABELS, rules.read_number)
    total = rules.find_amount(
        lines, rules.MONEY_LABELS["total"], NumberStyle.detect(page.text), rules.NOT_A_TOTAL, add_up=False
    )
    heading = any(
        pattern.match(cell.text)
        for line in lines[:20]
        for cell in line.cells
        for pattern, _ in (*rules.CUSTOMER_LABELS, *rules.DATE_LABELS)
    )
    marker = re.search(rules.PAGE_MARKER, page.text)
    return PageSignals(
        number=str(number.value) if number else None,
        has_total=total is not None,
        has_table=rules.find_table(lines) is not None,
        has_heading=heading,
        starts_over=bool(marker and marker.group(1) == "1"),
    )

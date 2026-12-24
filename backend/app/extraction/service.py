"""Choose the right extractor for a document and combine the results."""

import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

from rapidfuzz import fuzz

from app.config import Settings
from app.extraction.llm import LlmClient, UnusableAnswer, extract_with_llm
from app.extraction.normalize import name_key, number_key
from app.extraction.rules import extract_with_rules
from app.extraction.schema import FIELDS, ExtractedInvoice, FieldValue, Note
from app.extraction.segment import split_into_invoices
from app.extraction.tabular import extract_from_table, find_header
from app.processing.spreadsheets import Sheet, page_of_row, rows_to_text
from app.processing.types import PageContent, PageSource

logger = logging.getLogger(__name__)

KEY_FIELDS = ("invoice_number", "invoice_date", "supplier_name", "total")


def extract_from_pages(
    pages: list[PageContent],
    settings: Settings,
    client: LlmClient | None,
    on_progress: Callable[[], None] = lambda: None,
) -> list[ExtractedInvoice]:
    """Extract every invoice in a document. LLM calls run in parallel because they mostly wait."""

    def extract(group: list[PageContent]) -> ExtractedInvoice:
        invoice = extract_one(group, settings, client)
        on_progress()
        return invoice

    groups = split_into_invoices(pages)
    if client is None or len(groups) < 2:
        return [extract(group) for group in groups]
    with ThreadPoolExecutor(settings.llm_concurrency) as pool:
        return list(pool.map(extract, groups))


def extract_from_sheets(
    sheets: list[Sheet], settings: Settings, client: LlmClient | None
) -> list[ExtractedInvoice]:
    invoices = []
    for sheet in sheets:
        header = find_header(sheet)
        if header:
            invoices.extend(extract_from_table(sheets, sheet, header))
        else:  # The sheet is laid out like a printed invoice.
            page = page_of_row(sheets, sheet, 0)
            content = PageContent(page, rows_to_text(sheet.rows), PageSource.SHEET, sheet=sheet.name)
            invoices.extend(extract_from_pages([content], settings, client))
    return invoices


def extract_one(pages: list[PageContent], settings: Settings, client: LlmClient | None) -> ExtractedInvoice:
    by_rules = extract_with_rules(pages)
    if client is None:
        return by_rules
    if settings.extraction_mode == "hybrid" and is_reliable(by_rules, settings):
        return by_rules
    try:
        by_llm = extract_with_llm(pages, client, settings.llm_max_chars)
    except UnusableAnswer as exc:
        logger.warning("LLM answer not used: %s", exc)
        by_rules.notes.append(Note("llm_unavailable", "The AI check could not be completed."))
        return by_rules
    return combine(by_rules, by_llm)


def is_reliable(invoice: ExtractedInvoice, settings: Settings) -> bool:
    """True when the rules found every key field and the amounts confirm each other."""
    if any(invoice.confidence(name) < 0.8 for name in KEY_FIELDS) or not invoice.line_items:
        return False
    if any(value.confidence < settings.review_confidence for value in invoice.fields.values()):
        return False
    rows = sum((item.amount or Decimal(0) for item in invoice.line_items), Decimal(0))
    subtotal = invoice.get("subtotal")
    return subtotal is not None and abs(rows - subtotal) <= settings.amount_tolerance


def combine(rules: ExtractedInvoice, llm: ExtractedInvoice) -> ExtractedInvoice:
    """Merge two readings. Agreement raises confidence and disagreement asks for a review."""
    merged = ExtractedInvoice(rules.page_start, rules.page_end)
    merged.notes = [*rules.notes, *(n for n in llm.notes if n.code != "ambiguous_date")]
    for name in FIELDS:
        a, b = rules.fields.get(name), llm.fields.get(name)
        if a is None or b is None:
            if found := a or b:
                merged.fields[name] = found
        elif _same(name, a.value, b.value):
            confidence = 0.5 if min(a.confidence, b.confidence) <= 0.5 and name == "invoice_date" else 0.97
            merged.fields[name] = FieldValue(a.value, confidence, "both", a.page, a.evidence)
        else:
            best = a if a.confidence > b.confidence else b
            other = b if best is a else a
            merged.fields[name] = FieldValue(best.value, 0.55, best.source, best.page, best.evidence)
            merged.notes.append(
                Note("extractors_disagree", f"The other reading of this field was {other.value}.", name)
            )
    merged.line_items = max(rules.line_items, llm.line_items, key=_table_score)
    return merged


def _same(name: str, a: object, b: object) -> bool:
    if name == "invoice_number":
        return number_key(str(a)) == number_key(str(b))
    if name in ("supplier_name", "customer_name"):
        return fuzz.token_sort_ratio(name_key(str(a)), name_key(str(b))) >= 90
    return a == b


def _table_score(items: list) -> tuple[int, int]:
    return sum(item.adds_up() for item in items), len(items)

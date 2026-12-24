"""Keyword, semantic and combined search over pages and invoices."""

import uuid
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Literal

import numpy as np
from sqlalchemy import ColumnElement, Select, and_, delete, func, or_, select
from sqlalchemy.orm import Session, joinedload

from app.embeddings import embed
from app.extraction.normalize import name_key, number_key
from app.models import Document, Invoice, Page, SearchChunk

SearchMode = Literal["keyword", "semantic", "hybrid"]

MIN_SIMILARITY = 0.2
CANDIDATES = 200
RRF_K = 60  # The usual constant for reciprocal rank fusion.
CHUNK_CHARS = 20_000


@dataclass(slots=True)
class InvoiceFilters:
    supplier: str | None = None
    customer: str | None = None
    invoice_number: str | None = None
    currency: str | None = None
    status: str | None = None
    date_from: date | None = None
    date_to: date | None = None
    min_total: Decimal | None = None
    max_total: Decimal | None = None

    def conditions(self) -> list[ColumnElement[bool]]:
        found: list[ColumnElement[bool]] = []
        if self.supplier:
            found.append(Invoice.supplier_name.icontains(self.supplier, autoescape=True))
        if self.customer:
            found.append(Invoice.customer_name.icontains(self.customer, autoescape=True))
        if self.invoice_number:
            found.append(Invoice.invoice_number.icontains(self.invoice_number, autoescape=True))
        if self.currency:
            found.append(Invoice.currency == self.currency.upper())
        if self.status:
            found.append(Invoice.status == self.status)
        if self.date_from:
            found.append(Invoice.invoice_date >= self.date_from)
        if self.date_to:
            found.append(Invoice.invoice_date <= self.date_to)
        if self.min_total is not None:
            found.append(Invoice.total >= self.min_total)
        if self.max_total is not None:
            found.append(Invoice.total <= self.max_total)
        return found


@dataclass(slots=True)
class Hit:
    document: Document
    invoice: Invoice | None
    page_number: int | None
    snippet: str
    score: float
    matched_by: list[str] = field(default_factory=list)


def index_document(session: Session, document_id: uuid.UUID, invoices: list[Invoice]) -> None:
    """Rebuild the search entries of a document."""
    session.execute(delete(SearchChunk).where(SearchChunk.document_id == document_id))
    entries = [(_invoice_chunk(invoice), _topic(invoice)) for invoice in invoices]
    owner: dict[int, uuid.UUID | None] = {}
    for invoice in invoices:
        for number in range(invoice.page_start, invoice.page_end + 1):
            # A spreadsheet page can hold many invoices. It then belongs to none of them.
            owner[number] = None if number in owner else invoice.id
    pages = session.execute(
        select(Page.number, Page.text).where(Page.document_id == document_id, Page.text != "")
    )
    for number, text in pages:
        content = " ".join(text.split())[:CHUNK_CHARS]
        chunk = SearchChunk(
            document_id=document_id,
            invoice_id=owner.get(number),
            kind="page",
            page_number=number,
            content=content,
        )
        entries.append((chunk, "" if number in owner else content))
    session.add_all(chunk for chunk, _ in entries)
    with_topic = [(chunk, topic) for chunk, topic in entries if topic]
    vectors = embed([topic for _, topic in with_topic])
    for (chunk, _), vector in zip(with_topic, vectors, strict=True):
        chunk.embedding = vector


def reindex_invoice(session: Session, invoice: Invoice) -> None:
    session.execute(
        delete(SearchChunk).where(SearchChunk.invoice_id == invoice.id, SearchChunk.kind == "invoice")
    )
    chunk = _invoice_chunk(invoice)
    if topic := _topic(invoice):
        chunk.embedding = embed([topic])[0]
    session.add(chunk)


def search(
    session: Session, query: str, mode: SearchMode, filters: InvoiceFilters, limit: int, offset: int = 0
) -> tuple[list[Hit], int]:
    """Return one hit per invoice (or page without an invoice), best match first."""
    rankings: dict[str, list[tuple[SearchChunk, float]]] = {}
    if mode in ("keyword", "hybrid"):
        rankings["keyword"] = _keyword(session, query, filters)
    if mode in ("semantic", "hybrid"):
        rankings["semantic"] = _semantic(session, query, filters)

    hits: dict[tuple, Hit] = {}
    chunks: dict[tuple, SearchChunk] = {}
    for name, ranking in rankings.items():
        seen: set[tuple] = set()
        for chunk, score in ranking:
            key = (chunk.document_id, chunk.invoice_id or chunk.page_number)
            if key in seen:
                continue
            seen.add(key)
            value = 1 / (RRF_K + len(seen)) if mode == "hybrid" else score
            if key not in hits:
                hits[key] = Hit(None, None, chunk.page_number, "", 0.0)  # type: ignore[arg-type]
                chunks[key] = chunk
            hits[key].score += value
            hits[key].matched_by.append(name)
    order = sorted(hits, key=lambda k: hits[k].score, reverse=True)
    page = order[offset : offset + limit]
    _attach(session, [(hits[k], chunks[k]) for k in page], query)
    return [hits[k] for k in page], len(order)


def _keyword(session: Session, query: str, filters: InvoiceFilters) -> list[tuple[SearchChunk, float]]:
    number, supplier = number_key(query), name_key(query)
    exact = [Invoice.supplier_key.contains(supplier, autoescape=True)] if supplier else []
    if any(c.isdigit() for c in query) and len(number) >= 3:
        exact.append(Invoice.number_key.contains(number, autoescape=True))
    on_invoice = (SearchChunk.kind == "invoice") & or_(*exact) if exact else None

    if session.get_bind().dialect.name == "postgresql":
        document = func.to_tsvector("simple", SearchChunk.content)
        terms = func.websearch_to_tsquery("simple", query)
        rank = func.ts_rank_cd(document, terms)
        text_match = document.op("@@")(terms)
    else:
        text_match = and_(*[SearchChunk.content.icontains(w, autoescape=True) for w in query.split()])
        rank = 1 - func.length(SearchChunk.content) * 0.0001  # Shorter texts are more specific.

    condition = text_match if on_invoice is None else or_(text_match, on_invoice)
    statement = _filtered(select(SearchChunk, rank.label("rank")), filters).where(condition)
    rows = session.execute(statement.order_by(rank.desc(), SearchChunk.id).limit(CANDIDATES)).all()
    return [(chunk, float(score)) for chunk, score in rows]


def _semantic(session: Session, query: str, filters: InvoiceFilters) -> list[tuple[SearchChunk, float]]:
    vector = embed([query])[0]
    has_embedding = SearchChunk.embedding.is_not(None)
    if session.get_bind().dialect.name == "postgresql":
        distance = SearchChunk.embedding.cosine_distance(vector)
        statement = _filtered(select(SearchChunk, distance.label("distance")), filters).where(has_embedding)
        rows = session.execute(statement.order_by(distance).limit(CANDIDATES)).all()
        found = [(chunk, 1 - float(value)) for chunk, value in rows]
    else:
        chunks = session.scalars(_filtered(select(SearchChunk), filters).where(has_embedding)).all()
        if not chunks:
            return []
        scores = np.array([c.embedding for c in chunks], dtype=np.float32) @ np.array(vector, np.float32)
        order = np.argsort(-scores)[:CANDIDATES]
        found = [(chunks[i], float(scores[i])) for i in order]
    return [(chunk, round(score, 4)) for chunk, score in found if score >= MIN_SIMILARITY]


def _filtered(statement: Select, filters: InvoiceFilters) -> Select:
    """Join the invoice so that its columns can be used. Filters leave only pages of invoices."""
    return statement.outerjoin(Invoice, SearchChunk.invoice_id == Invoice.id).where(*filters.conditions())


def _attach(session: Session, found: list[tuple[Hit, SearchChunk]], query: str) -> None:
    document_ids = {chunk.document_id for _, chunk in found}
    invoice_ids = {chunk.invoice_id for _, chunk in found if chunk.invoice_id}
    documents = {d.id: d for d in session.scalars(select(Document).where(Document.id.in_(document_ids)))}
    invoices = {
        i.id: i
        for i in session.scalars(
            select(Invoice).options(joinedload(Invoice.document)).where(Invoice.id.in_(invoice_ids))
        )
    }
    for hit, chunk in found:
        hit.document = documents[chunk.document_id]
        hit.invoice = invoices.get(chunk.invoice_id) if chunk.invoice_id else None
        hit.snippet = _snippet(chunk.content, query)


def _snippet(content: str, query: str, size: int = 220) -> str:
    lowered = content.lower()
    places = [lowered.find(word) for word in query.lower().split() if len(word) > 2]
    start = max(min((p for p in places if p >= 0), default=0) - 60, 0)
    text = content[start : start + size].strip()
    return f"{'... ' if start else ''}{text}{' ...' if start + size < len(content) else ''}"


def _invoice_chunk(invoice: Invoice) -> SearchChunk:
    """One readable sentence with everything that people search for."""
    items = "; ".join(i.description for i in invoice.line_items if i.description)
    parts = [
        f"Invoice {invoice.invoice_number or ''} from {invoice.supplier_name or 'unknown supplier'}",
        f"to {invoice.customer_name}" if invoice.customer_name else "",
        f"for {items}" if items else "",
        f"dated {invoice.invoice_date}" if invoice.invoice_date else "",
        f"total {invoice.total:.2f} {invoice.currency or ''}" if invoice.total is not None else "",
    ]
    return SearchChunk(
        document_id=invoice.document_id,
        invoice_id=invoice.id,
        kind="invoice",
        page_number=invoice.page_start,
        content=" ".join(" ".join(parts).split())[:CHUNK_CHARS],
    )


def _topic(invoice: Invoice) -> str:
    """What the invoice is about. Numbers and dates would only blur the embedding."""
    items = dict.fromkeys(i.description for i in invoice.line_items if i.description)
    return ". ".join(filter(None, [invoice.supplier_name, *items]))

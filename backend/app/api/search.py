"""Search over everything that has been processed."""

from typing import Annotated

from fastapi import APIRouter, Query

from app.api.common import DbSession, Offset
from app.api.invoices import Filters
from app.schemas import InvoiceSummary, Paged, SearchHit
from app.search import SearchMode, search
from app.security import CurrentUser

router = APIRouter(tags=["search"])


@router.get("/search")
def search_documents(
    session: DbSession,
    filters: Filters,
    _: CurrentUser,
    q: Annotated[str, Query(min_length=2, max_length=300, description="Words, a number or a question")],
    mode: SearchMode = "hybrid",
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Offset = 0,
) -> Paged[SearchHit]:
    """`keyword` matches words, `semantic` matches meaning, `hybrid` combines both rankings."""
    hits, total = search(session, q.strip(), mode, filters, limit, offset)
    items = [
        SearchHit(
            document_id=hit.document.id,
            filename=hit.document.filename,
            page_number=hit.page_number,
            invoice=InvoiceSummary.model_validate(hit.invoice) if hit.invoice else None,
            snippet=hit.snippet,
            score=round(hit.score, 4),
            matched_by=hit.matched_by,
        )
        for hit in hits
    ]
    return Paged(items=items, total=total, limit=limit, offset=offset)

"""Verify documents against each other."""

import uuid

from fastapi import APIRouter, HTTPException, status
from sqlalchemy import func, select

from app.api.common import AppSettings, DbSession, Limit, Offset, get_or_404
from app.crosscheck import compare, load_invoices
from app.models import CrossCheck, Document, DocumentStatus
from app.schemas import CrossCheckDetail, CrossCheckIn, CrossCheckSummary, Paged
from app.security import CurrentUser

router = APIRouter(prefix="/cross-checks", tags=["cross-checks"])


@router.post("", status_code=status.HTTP_201_CREATED)
def create_cross_check(
    request: CrossCheckIn, session: DbSession, settings: AppSettings, user: CurrentUser
) -> CrossCheckDetail:
    """Compare two sets of documents, for example a PDF bundle with an Excel register."""
    left_ids, right_ids = set(request.left_document_ids), set(request.right_document_ids)
    if left_ids & right_ids:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "A document cannot be on both sides.")
    documents = {
        d.id: d for d in session.scalars(select(Document).where(Document.id.in_(left_ids | right_ids)))
    }
    if len(documents) != len(left_ids | right_ids):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found.")
    finished = (DocumentStatus.COMPLETED, DocumentStatus.NEEDS_REVIEW)
    if any(d.status not in finished for d in documents.values()):
        raise HTTPException(status.HTTP_409_CONFLICT, "Wait until every document has been processed.")

    left, right = load_invoices(session, list(left_ids)), load_invoices(session, list(right_ids))
    summary, results = compare(left, right, settings)

    def names(ids: list[uuid.UUID]) -> list[dict]:
        return [{"id": str(i), "filename": documents[i].filename} for i in dict.fromkeys(ids)]

    record = CrossCheck(
        left_documents=names(request.left_document_ids),
        right_documents=names(request.right_document_ids),
        summary=summary,
        results=results,
        created_by=user,
    )
    session.add(record)
    session.commit()
    return CrossCheckDetail.model_validate(record)


@router.get("")
def list_cross_checks(
    session: DbSession, _: CurrentUser, limit: Limit = 20, offset: Offset = 0
) -> Paged[CrossCheckSummary]:
    total = session.scalar(select(func.count()).select_from(CrossCheck)) or 0
    records = session.scalars(
        select(CrossCheck).order_by(CrossCheck.created_at.desc()).limit(limit).offset(offset)
    )
    items = [CrossCheckSummary.model_validate(r) for r in records]
    return Paged(items=items, total=total, limit=limit, offset=offset)


@router.get("/{check_id}")
def get_cross_check(check_id: uuid.UUID, session: DbSession, _: CurrentUser) -> CrossCheckDetail:
    return CrossCheckDetail.model_validate(get_or_404(session, CrossCheck, check_id))

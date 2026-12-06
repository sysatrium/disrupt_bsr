from datetime import UTC, date, datetime

from fastapi import HTTPException
from pydantic import BaseModel, Field, StrictInt
from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import Document, MinutesAction, MinutesReview, MinutesShare
from .minutes import MinutesView
from .reviews import review_view
from .schemas import DecisionEvidence


class MinutesFinalize(BaseModel):
    version: StrictInt = Field(ge=1)


class PublishedCitation(BaseModel):
    document_name: str
    line_from: int
    line_to: int
    quote: str


class PublishedLine(BaseModel):
    number: int
    text: str
    citation: PublishedCitation | None


class PublishedMinutes(BaseModel):
    finalized_at: datetime
    meeting_date: date | None
    version: int
    lines: list[PublishedLine]


class MinutesDelivery(BaseModel):
    minutes: PublishedMinutes
    share_active: bool


class MinutesShareToken(BaseModel):
    token: str


def finalize_minutes(db: Session, review: MinutesReview, version: int) -> MinutesView:
    view = review_view(db, review)
    if view.version != version:
        raise HTTPException(409, "Протокол изменился. Откройте свежую версию.")
    if view.finalized_at is not None:
        return view
    if view.check.status != "complete" or not any(line.strip() for line in (view.draft or [])):
        raise HTTPException(409, "Сначала завершите сверку протокола.")
    if len(view.changes) != len(view.actions):
        raise HTTPException(409, "Примите или отклоните все предложенные правки.")
    review.finalized_at = datetime.now(UTC)
    db.commit()
    return view.model_copy(update={"finalized_at": review.finalized_at})


def published_citations(db: Session, review: MinutesReview, view: MinutesView) -> dict[int, DecisionEvidence]:
    disputed_lines = {change.target_line for change in view.changes}
    original_lines = view.generated.lines if view.generated else []
    citations = {number: line.evidence for number, line in enumerate(original_lines, 1) if number not in disputed_lines}
    accepted = db.scalars(select(MinutesAction).where(
        MinutesAction.review_id == review.id, MinutesAction.decision == "accepted",
    ).order_by(MinutesAction.version))
    for action in accepted:
        change = view.changes[action.change_index]
        number = change.target_line if change.target_line is not None else len(action.revision or [])
        citations[number] = change.evidence
    return citations


def require_finalized(review: MinutesReview) -> datetime:
    if review.finalized_at is None:
        raise HTTPException(409, "Сначала согласуйте протокол.")
    return review.finalized_at


def build_publication(db: Session, review: MinutesReview) -> PublishedMinutes:
    finalized_at = require_finalized(review)
    transcript = db.get(Document, review.transcript_id)
    if transcript is None:
        raise HTTPException(404, "Расшифровка удалена.")
    meeting_date = transcript.meeting_date
    if meeting_date is None and review.draft_document_id:
        draft = db.get(Document, review.draft_document_id)
        meeting_date = draft.meeting_date if draft else None
    view = review_view(db, review)
    citations = published_citations(db, review, view)
    return PublishedMinutes(
        finalized_at=finalized_at, meeting_date=meeting_date, version=review.version,
        lines=[PublishedLine(
            number=number, text=line,
            citation=PublishedCitation.model_validate(evidence.model_dump()) if (evidence := citations.get(number)) else None,
        ) for number, line in enumerate(review.draft or [], 1) if line.strip()],
    )

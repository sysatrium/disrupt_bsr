from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import AnalysisJob, Document, MinutesAction, MinutesReview
from .minutes import MinutesActionView, MinutesChecked, MinutesStep, MinutesSummary, MinutesView, MinutesVote


def review_summary(review: MinutesReview) -> MinutesSummary:
    return MinutesSummary(
        id=review.id, transcript_id=review.transcript_id, draft_document_id=review.draft_document_id,
        created_at=review.created_at,
    )


def review_jobs(db: Session, review_id: UUID) -> dict[str, AnalysisJob]:
    return {job.step: job for job in db.scalars(select(AnalysisJob).where(AnalysisJob.review_id == review_id))}


def review_view(db: Session, review: MinutesReview) -> MinutesView:
    jobs = review_jobs(db, review.id)
    generate = jobs.get("minutes_generate")
    check = jobs["minutes_check"]
    actions = db.scalars(select(MinutesAction).where(MinutesAction.review_id == review.id).order_by(MinutesAction.created_at))
    check_status = check.status
    if check_status == "queued" and review.draft is None:
        check_status = "skipped" if generate and generate.status == "failed" else "waiting"
    return MinutesView(
        **review_summary(review).model_dump(), version=review.version, draft=review.draft, finalized_at=review.finalized_at,
        generation=MinutesStep(id=generate.id, status=generate.status) if generate else None,
        check=MinutesStep(id=check.id, status=check_status), generated=generate.result if generate else None,
        changes=check.result["changes"] if check.result else [],
        actions=[MinutesActionView(change_index=item.change_index, decision=item.decision,
                                   version=item.version, created_at=item.created_at) for item in actions],
    )


def find_review(db: Session, project_id: UUID, review_id: UUID, *, lock: bool = False) -> MinutesReview:
    statement = select(MinutesReview).where(MinutesReview.project_id == project_id, MinutesReview.id == review_id)
    review = db.scalar(statement.with_for_update() if lock else statement)
    if review is None:
        raise HTTPException(404, "Разбор протокола не найден.")
    return review


def draft_input(db: Session, project_id: UUID, document_id: UUID, *kinds: str) -> Document:
    document = db.scalar(select(Document).where(
        Document.id == document_id, Document.project_id == project_id, Document.kind.in_(kinds),
    ))
    if document is None:
        raise HTTPException(404, "Подходящий источник в этом проекте не найден.")
    return document


def apply_change(db: Session, review: MinutesReview, index: int, vote: MinutesVote) -> MinutesView:
    if review.finalized_at is not None:
        raise HTTPException(409, "Протокол уже согласован.")
    check = review_jobs(db, review.id)["minutes_check"]
    if check.status != "complete" or review.draft is None or not check.result:
        raise HTTPException(409, "Сверка протокола ещё не завершена.")
    changes = MinutesChecked.model_validate(check.result).changes
    if not 0 <= index < len(changes):
        raise HTTPException(404, "Правка не найдена.")
    previous = db.get(MinutesAction, (review.id, index))
    if previous:
        if previous.decision != vote.decision:
            raise HTTPException(409, "По этой правке уже сохранено другое решение.")
        return review_view(db, review)
    if vote.version != review.version:
        raise HTTPException(409, "Черновик уже изменился. Откройте свежую версию и повторите решение.")
    revision = None
    if vote.decision == "accepted":
        change = changes[index]
        revision = list(review.draft)
        if change.target_line is None:
            revision.append(change.replacement)
        else:
            revision[change.target_line - 1] = change.replacement
        review.draft = revision
        review.version += 1
    db.add(MinutesAction(review_id=review.id, change_index=index, decision=vote.decision,
                         version=review.version, revision=revision))
    db.commit()
    return review_view(db, review)

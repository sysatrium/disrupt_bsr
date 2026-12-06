from datetime import UTC, date, datetime, timedelta
from typing import Literal
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import delete, insert, literal, or_, select
from sqlalchemy.orm import Session

from .claim_checks import BoardClaim
from .db import AnalysisJob, Document, MinutesReview, Project, ProjectClaim, ProjectQuestion, ProjectTask, ResetAnalysisUsage
from .history import CLAIM_SOURCES, HISTORY_KINDS, REPEAT_KINDS, snapshot_ids, snapshot_jobs
from .project_boards import TASK_SOURCES, VerdictEvent, registry_for, task_rows, task_snapshot
from .questions import Answer, Question, question_rows
from .task_checks import MatchedAction, quoted_value


RebuildStep = Literal["history", "repeats", "tasks", "claims", "claim_board", "questions"]


class RebuildRun(BaseModel):
    id: UUID
    step: RebuildStep


class SourceDeletion(BaseModel):
    id: UUID
    rebuilds: list[RebuildRun]
    invalidated_reviews: int


def remove_task_evidence(db: Session, project_id: UUID, document_id: UUID, days: dict[UUID, date | None]) -> set[UUID]:
    linked = set(db.scalars(select(ProjectQuestion.task_id).where(
        ProjectQuestion.project_id == project_id, ProjectQuestion.task_id.is_not(None),
    )))
    affected = set()
    for row in task_rows(db, project_id):
        task = MatchedAction.model_validate(row.data)
        refs = task.references()
        remaining = [ref for ref in refs if ref.document_id != document_id]
        card_removed = task.card and task.card.evidence.document_id == document_id
        if refs == remaining and not card_removed:
            continue
        affected.add(row.id)
        updates = {"card": None} if card_removed else {}
        if refs != remaining:
            if not remaining:
                if row.state == "new" and not row.member_id and row.id not in linked and task.origin != "question":
                    db.delete(row)
                    continue
                updates.update(evidence=None, mentions=[], date=None, assignee=None, due_quote=None, card=None, requires_review=True)
            else:
                primary = remaining[0]
                updates.update(
                    evidence=primary, mentions=remaining[1:],
                    date=days.get(primary.document_id) if primary != task.evidence else task.date,
                    assignee=quoted_value(task.assignee, remaining),
                    due_quote=quoted_value(task.due_quote, remaining),
                )
        row.data = task.model_copy(update=updates).model_dump(mode="json")
    return affected


def remove_question_evidence(db: Session, project_id: UUID, document_id: UUID) -> None:
    for row in question_rows(db, project_id):
        question = Question.model_validate(row.data)
        mentions = [ref for ref in question.mentions if ref.document_id != document_id]
        suggestion = question.suggested_answer
        suggestion_removed = bool(suggestion and suggestion.evidence and suggestion.evidence.document_id == document_id)
        confirmed = Answer.model_validate(row.confirmed_answer) if row.confirmed_answer else None
        answer_removed = bool(confirmed and confirmed.evidence and confirmed.evidence.document_id == document_id)
        if mentions == question.mentions and not suggestion_removed and not answer_removed:
            continue
        if not mentions and not row.task_id and not confirmed and not question.requires_review:
            db.delete(row)
            continue
        if answer_removed:
            row.confirmed_answer = None
        row.data = question.model_copy(update={
            "mentions": mentions,
            "suggested_answer": None if suggestion_removed else suggestion,
            "requires_review": question.requires_review or not mentions or answer_removed,
        }).model_dump(mode="json")


def remove_claim_evidence(db: Session, project_id: UUID, document_id: UUID, invalidated_jobs: set[UUID]) -> None:
    rows = db.scalars(select(ProjectClaim).where(ProjectClaim.project_id == project_id))
    for row in rows:
        claim = BoardClaim.model_validate(row.data)
        refs = claim.references()
        remaining = [ref for ref in refs if ref.document_id != document_id]
        related = [ref for ref in claim.related if ref.document_id != document_id]
        row.history = [item for item in row.history if (event := VerdictEvent.model_validate(item)).run_id not in invalidated_jobs
                       and not any(ref.document_id == document_id for ref in event.evidence)]
        if refs == remaining and related == claim.related:
            continue
        if not remaining:
            db.delete(row)
            continue
        primary = remaining[0]
        updates = {
            "evidence": primary, "mentions": remaining[1:], "related": related,
            "mention_dates": {key: value for key, value in claim.mention_dates.items() if key != document_id},
        }
        if primary != claim.evidence:
            updates.update(assertion=primary.quote,
                           stated_on=claim.mention_dates.get(primary.document_id),
                           related=[])
        if not updates["related"]:
            updates.update(verdict="insufficient_evidence",
                           explanation="Предыдущее основание удалено. Утверждение проверяется по оставшимся источникам.")
        elif related != claim.related:
            updates["explanation"] = "Часть оснований удалена. Сохранившиеся свидетельства проверяются повторно."
        row.data = claim.model_copy(update=updates).model_dump(mode="json")


def enqueue_rebuild(db: Session, project: Project, step: RebuildStep, snapshot: list[str], minimum: int = 1) -> AnalysisJob | None:
    if len(snapshot) < minimum:
        return None
    latest = db.scalar(snapshot_jobs(project, step).limit(1))
    job = AnalysisJob(project_id=project.id, step=step, history_version=latest.history_version + 1 if latest else 1,
                      snapshot=snapshot)
    db.add(job)
    return job


def delete_project_source(db: Session, project: Project, document: Document) -> SourceDeletion:
    """Remove evidence and replace affected jobs in the same project write transaction."""
    document_id, kind, name = document.id, document.kind, document.name
    review_ids = list(db.scalars(select(MinutesReview.id).where(
        MinutesReview.project_id == project.id,
        or_(MinutesReview.transcript_id == document_id, MinutesReview.draft_document_id == document_id),
    )))
    affected_jobs = db.execute(select(AnalysisJob.id, AnalysisJob.step, AnalysisJob.snapshot).where(
        AnalysisJob.project_id == project.id,
        or_(AnalysisJob.snapshot.has_key(str(document_id)), AnalysisJob.review_id.in_(review_ids)),
    )).all()
    job_ids = {row.id for row in affected_jobs}
    removed_jobs = or_(AnalysisJob.document_id == document_id, AnalysisJob.id.in_(job_ids))
    now = datetime.now(UTC)
    accounting = select(AnalysisJob.id, literal(project.owner_id), AnalysisJob.created_at).where(
        removed_jobs, AnalysisJob.created_at > now - timedelta(hours=1),
    )
    db.execute(insert(ResetAnalysisUsage).from_select(["id", "owner_id", "created_at"], accounting))
    db.execute(delete(AnalysisJob).where(removed_jobs))
    db.delete(document)
    db.flush()

    days = dict(db.execute(select(Document.id, Document.meeting_date).where(Document.project_id == project.id)).all())
    affected_tasks = remove_task_evidence(db, project.id, document_id, days)
    remove_question_evidence(db, project.id, document_id)
    remove_claim_evidence(db, project.id, document_id, job_ids)
    if affected_tasks:
        db.execute(delete(AnalysisJob).where(
            AnalysisJob.project_id == project.id, AnalysisJob.step == "task_schedule",
            AnalysisJob.status.in_(["queued", "running"]),
        ))

    rebuilds = []
    kinds_snapshot = snapshot_ids(db, project.id, HISTORY_KINDS) if kind in HISTORY_KINDS else []
    if kind in HISTORY_KINDS:
        for step in ("history", "claim_board", "questions"):
            rebuilds.append(enqueue_rebuild(db, project, step, kinds_snapshot))
    if kind in TASK_SOURCES or kind == "task_register" or affected_tasks:
        rebuilds.append(enqueue_rebuild(db, project, "tasks", task_snapshot(db, project.id, registry_for(db, project.id))))
    if any(row.step == "repeats" for row in affected_jobs):
        rebuilds.append(enqueue_rebuild(db, project, "repeats", snapshot_ids(db, project.id, REPEAT_KINDS), minimum=2))
    subjects = {row.snapshot[0] for row in affected_jobs if row.step == "claims" and str(document_id) != row.snapshot[0]}
    if subjects:
        support = snapshot_ids(db, project.id, CLAIM_SOURCES)
        for subject in sorted(subjects):
            if UUID(subject) in days:
                rebuilds.append(enqueue_rebuild(db, project, "claims", [subject, *support]))

    latest = db.scalar(snapshot_jobs(project, "source_delete").limit(1))
    db.add(AnalysisJob(
        project_id=project.id, step="source_delete", history_version=latest.history_version + 1 if latest else 1,
        snapshot=[], status="complete", started_at=now, finished_at=now,
        result={"source_name": name, "invalidated_reviews": len(review_ids)},
    ))
    db.flush()
    return SourceDeletion(id=document_id, invalidated_reviews=len(review_ids),
                          rebuilds=[RebuildRun(id=job.id, step=job.step) for job in rebuilds if job])

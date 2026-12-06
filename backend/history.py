from datetime import date, datetime
import re
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .db import AnalysisJob, Document, Project
from .schemas import DecisionEvidence, DecisionHistory, DecisionHistoryView

HISTORY_KINDS = {"note", "document", "minutes", "transcript", "decision", "correspondence"}
REPEAT_KINDS = {"note", "minutes", "transcript"}
CLAIM_SOURCES = HISTORY_KINDS - {"transcript"}
MONTHS = dict(zip(
    ("января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября", "ноября", "декабря"),
    range(1, 13), strict=True,
))


def source_date(content: str) -> date | None:
    for line in content.split("\n", 6)[:6]:
        if not (match := re.fullmatch(r"\s*Дата\s*:\s*(.*?)\s*", line, re.IGNORECASE)):
            continue
        value = match[1]
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
        if words := re.fullmatch(r"(\d{1,2})\s+([а-яё]+)\s+(\d{4})(?:\s+года)?\.?", value.lower()):
            day, month, year = words.groups()
            try:
                return date(int(year), MONTHS[month], int(day))
            except (KeyError, ValueError):
                return None
    return None


def snapshot_ids(db: Session, project_id: UUID, kinds: set[str]) -> list[str]:
    return [str(item) for item in db.scalars(
        select(Document.id).where(Document.project_id == project_id, Document.kind.in_(kinds))
        .order_by(func.coalesce(Document.meeting_date, func.date(Document.created_at)), Document.created_at, Document.id)
    )]


def source_upload_times(db: Session, project_id: UUID) -> dict[UUID, datetime]:
    return dict(db.execute(select(Document.id, Document.created_at).where(Document.project_id == project_id)).all())


def first_source_upload(references: list[DecisionEvidence], uploads: dict[UUID, datetime]) -> datetime | None:
    return min((uploads[ref.document_id] for ref in references if ref.document_id in uploads), default=None)


def snapshot_jobs(project: Project, step: str, subject: UUID | None = None):
    jobs = select(AnalysisJob).where(
        AnalysisJob.project_id == project.id, AnalysisJob.step == step,
    )
    if subject is not None:
        jobs = jobs.where(AnalysisJob.snapshot[0].astext == str(subject))
    return jobs.order_by(AnalysisJob.history_version.desc())


def snapshot_results(db: Session, project: Project, step: str, subject: UUID | None = None):
    jobs = snapshot_jobs(project, step, subject)
    latest = db.scalar(jobs.limit(1))
    if latest is None:
        return None, None
    ready = latest if latest.status == "complete" else db.scalar(jobs.where(AnalysisJob.status == "complete").limit(1))
    return latest, ready


def queue_history(db: Session, project: Project) -> None:
    """Capture immutable source IDs while the upload transaction holds its write lock."""
    ids = snapshot_ids(db, project.id, HISTORY_KINDS)
    if not ids:
        return
    previous = db.scalar(snapshot_jobs(project, "history").limit(1))
    version = previous.history_version + 1 if previous else 1
    db.add(AnalysisJob(project_id=project.id, step="history", history_version=version, snapshot=ids))


def history_view(db: Session, project: Project) -> DecisionHistoryView:
    latest, published = snapshot_results(db, project, "history")
    if not latest:
        return DecisionHistoryView(status="idle")
    history = DecisionHistory.model_validate(published.result) if published else None
    if history:
        uploads = source_upload_times(db, project.id)
        for topic in history.topics:
            for event in [*topic.events, *([topic.current] if topic.current else [])]:
                if event.date is None:
                    event.source_uploaded_at = uploads.get(event.evidence.document_id)
    return DecisionHistoryView(
        status=latest.status,
        history=history,
        from_previous_snapshot=bool(published and published.id != latest.id),
    )

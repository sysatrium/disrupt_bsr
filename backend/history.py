from datetime import date
import re

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .db import AnalysisJob, Document, Project
from .schemas import DecisionHistoryView

HISTORY_KINDS = {"note", "minutes", "transcript", "decision", "correspondence"}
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


def queue_history(db: Session, project: Project) -> None:
    """Capture immutable source IDs while the upload transaction holds its write lock."""
    ids = list(db.scalars(
        select(Document.id).where(Document.project_id == project.id, Document.kind.in_(HISTORY_KINDS))
        .order_by(func.coalesce(Document.meeting_date, func.date(Document.created_at)), Document.created_at, Document.id)
    ))
    if not ids:
        return
    version = db.scalar(select(func.max(AnalysisJob.history_version)).where(AnalysisJob.project_id == project.id)) or 0
    db.add(AnalysisJob(project_id=project.id, history_version=version + 1, snapshot=[str(item) for item in ids]))


def history_view(db: Session, project: Project) -> DecisionHistoryView:
    jobs = select(AnalysisJob).where(AnalysisJob.project_id == project.id).order_by(AnalysisJob.history_version.desc())
    latest = db.scalar(jobs.limit(1))
    if not latest:
        return DecisionHistoryView(status="idle")
    published = latest if latest.status == "complete" else db.scalar(jobs.where(AnalysisJob.status == "complete").limit(1))
    return DecisionHistoryView(
        status=latest.status,
        history=published.result if published else None,
        from_previous_snapshot=bool(published and published.id != latest.id),
    )

from datetime import UTC, date, datetime, timedelta
import re
from typing import Literal
from uuid import UUID, uuid5
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .claim_checks import CLAIM_BOARD_VERSION, BoardClaim, BoardClaimsResult, Verdict, claim_fact_key, is_current_action
from .db import AnalysisJob, Document, Project, ProjectClaim, ProjectQuestion, ProjectTask, TeamMember
from .decisions import overlaps
from .history import HISTORY_KINDS, MONTHS, first_source_upload, snapshot_ids, snapshot_jobs, snapshot_results, source_upload_times
from .questions import Question, QuestionsResult, question_rows
from .schemas import DecisionEvidence, Status, TaskMark
from .task_checks import TASK_RESULT_VERSION, MatchedAction, ReviewedAction, TaskReport, TaskResult, action_key, distinct_evidence, is_actionable
from .task_registry import task_issues


TASK_SOURCES = HISTORY_KINDS
TaskState = Literal["new", "in_progress", "done", "cancelled"]
OPEN_STATES = {"new", "in_progress"}


class TeamMemberCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)


class TeamMemberView(BaseModel):
    id: UUID
    name: str
    joined: bool
    invited: bool = False


class InvitationView(TeamMemberView):
    token: str


class InvitationAccept(BaseModel):
    token: str = Field(min_length=43, max_length=43)


class TaskUpdate(BaseModel):
    state: TaskState | None = None
    member_id: UUID | None = None


class AssignedTask(BaseModel):
    id: UUID
    project: str
    action: str
    state: TaskState
    due_on: date | None
    overdue: bool
    created_at: datetime | None = None
    source_uploaded_at: datetime | None = None
    requires_review: bool = False


class ProjectRun(BaseModel):
    id: UUID
    step: str
    status: Status
    attempts: int
    created_at: datetime
    finished_at: datetime | None
    overdue_count: int | None = None
    source_name: str | None = None
    invalidated_reviews: int | None = None


class VerdictEvent(BaseModel):
    run_id: UUID
    checked_at: datetime
    verdict: Verdict
    explanation: str
    evidence: list[DecisionEvidence]


class BoardClaimView(BoardClaim):
    id: UUID
    history: list[VerdictEvent]


class ClaimBoardReport(BaseModel):
    claims: list[BoardClaimView]
    partial: bool
    unchecked: list[DecisionEvidence] = Field(default_factory=list)


class ClaimBoardView(BaseModel):
    status: Status | Literal["idle"]
    run_id: UUID | None = None
    result: ClaimBoardReport | None = None
    outdated: bool = False


def registry_for(db: Session, project_id: UUID) -> Document | None:
    return db.scalar(select(Document).where(Document.project_id == project_id, Document.kind == "task_register")
                     .order_by(Document.created_at.desc(), Document.id.desc()).limit(1))


def task_snapshot(db: Session, project_id: UUID, registry: Document | None) -> list[str]:
    sources = snapshot_ids(db, project_id, TASK_SOURCES)
    return [*sources, str(registry.id)] if sources and registry else sources


def queue_board_snapshot(db: Session, project: Project, step: str, ids: list[str], *, automatic: bool) -> None:
    if not ids:
        return
    latest = db.scalar(snapshot_jobs(project, step).limit(1).with_for_update())
    if latest and latest.snapshot == ids and latest.status != "failed":
        version = {"tasks": TASK_RESULT_VERSION, "claim_board": CLAIM_BOARD_VERSION}.get(step, 1)
        data = latest.result or {}
        retry_unchecked = step == "claim_board" and not automatic and bool(data.get("unchecked"))
        if latest.status != "complete" or (data.get("schema_version", 1) >= version and not retry_unchecked):
            return
    if automatic and latest and latest.status == "queued" and latest.attempts == 0:
        latest.snapshot = ids
        return
    db.add(AnalysisJob(project_id=project.id, step=step, history_version=latest.history_version + 1 if latest else 1,
                       snapshot=ids))


def queue_upload_boards(db: Session, project: Project, kind: str) -> None:
    if kind in TASK_SOURCES or kind == "task_register":
        queue_board_snapshot(db, project, "tasks", task_snapshot(db, project.id, registry_for(db, project.id)), automatic=True)
    if kind in HISTORY_KINDS:
        snapshot = snapshot_ids(db, project.id, HISTORY_KINDS)
        queue_board_snapshot(db, project, "claim_board", snapshot, automatic=True)
        queue_board_snapshot(db, project, "questions", snapshot, automatic=True)


def task_rows(db: Session, project_id: UUID) -> list[ProjectTask]:
    return list(db.scalars(select(ProjectTask).where(ProjectTask.project_id == project_id).order_by(ProjectTask.id)))


def visible_task_rows(db: Session, project_id: UUID) -> list[ProjectTask]:
    rows = task_rows(db, project_id)
    indexed = [(row, MatchedAction.model_validate(row.data)) for row in rows]
    if not any(action.origin == "source_finding" or not is_actionable(action) for _, action in indexed):
        return rows
    linked = set(db.scalars(select(ProjectQuestion.task_id).where(ProjectQuestion.project_id == project_id)))
    full = [ref for _, action in indexed if action.origin == "source" and is_actionable(action) for ref in action.references()]
    return [row for row, action in indexed
            if action.requires_review or row.state != "new" or row.member_id or row.id in linked or (
                is_actionable(action) and (action.origin != "source_finding"
                or not any(overlaps(mention, action.evidence) for mention in full)))]


def claim_rows(db: Session, project_id: UUID) -> list[ProjectClaim]:
    rows = db.scalars(select(ProjectClaim).where(ProjectClaim.project_id == project_id).order_by(ProjectClaim.id))
    return [row for row in rows if not is_current_action(row.data["assertion"])]


def find_existing(candidate, available, fingerprint):
    candidate_refs = {(ref.document_id, ref.line_from, ref.line_to) for ref in candidate.references()}
    matches = []
    for row, stored in available:
        stored_refs = {(ref.document_id, ref.line_from, ref.line_to) for ref in stored.references()}
        common = len(stored_refs & candidate_refs)
        candidate_key = fingerprint(candidate)
        same = candidate_key is not None and candidate_key == fingerprint(stored)
        if common or same:
            matches.append(((bool(common), same, common), row, stored))
    matches.sort(key=lambda hit: hit[0], reverse=True)
    return matches[0][1:] if matches and (len(matches) == 1 or matches[0][0] > matches[1][0]) else None


def task_fingerprint(task: MatchedAction):
    if task.assignee and task.due_quote:
        return (action_key(task.action), action_key(task.assignee), action_key(task.due_quote))
    return None


def store_tasks(db: Session, project_id: UUID, result: TaskResult) -> None:
    available = [(row, MatchedAction.model_validate(row.data)) for row in task_rows(db, project_id)
                 if row.data.get("origin") != "question"]
    used = set()
    for action in result.actions:
        if not is_actionable(action):
            continue
        if action.origin == "source_finding" and any(
            previous.origin == "source" and any(overlaps(action.evidence, ref) for ref in previous.references())
            for _, previous in available
        ):
            continue
        matched = find_existing(action, [(row, stored) for row, stored in available if row.id not in used], task_fingerprint)
        if matched:
            row, previous = matched
            used.add(row.id)
            references = distinct_evidence([*previous.references(), *action.references()])
            action = action.model_copy(update={
                "evidence": references[0], "mentions": references[1:], "date": previous.date if previous.evidence else action.date,
                "assignee": action.assignee or previous.assignee, "due_quote": action.due_quote or previous.due_quote,
            })
            row.data = action.model_dump(mode="json")
        else:
            db.add(ProjectTask(id=action.action_id(), project_id=project_id, data=action.model_dump(mode="json")))
    for row, previous in available:
        if row.id not in used and previous.card and previous.card.evidence.document_id != result.registry_id:
            row.data = previous.model_copy(update={"card": None}).model_dump(mode="json")


def store_questions(db: Session, project_id: UUID, result: QuestionsResult) -> None:
    available = [(row, Question.model_validate(row.data)) for row in question_rows(db, project_id)]
    for question in result.questions:
        matched = find_existing(question, available, lambda item: action_key(item.question))
        if matched:
            row, previous = matched
            available.remove(matched)
            question = question.model_copy(update={
                "question": previous.question,
                "mentions": distinct_evidence([*previous.mentions, *question.mentions]),
                "suggested_answer": question.suggested_answer or previous.suggested_answer,
                "requires_review": previous.requires_review,
            })
            row.data = question.model_dump(mode="json")
        else:
            db.add(ProjectQuestion(project_id=project_id, data=question.model_dump(mode="json")))


def store_claims(db: Session, project_id: UUID, run_id: UUID, now: datetime, result: BoardClaimsResult) -> None:
    available = [(row, BoardClaim.model_validate(row.data)) for row in claim_rows(db, project_id)]
    used = set()
    for claim in result.claims:
        matched = find_existing(claim, [(row, stored) for row, stored in available if row.id not in used], claim_fact_key)
        if matched:
            row, previous = matched
            used.add(row.id)
            refs = distinct_evidence([*previous.references(), *claim.references()])
            verified = {
                "evidence": previous.evidence, "assertion": previous.assertion, "stated_on": previous.stated_on,
                "mentions": refs[1:], "mention_dates": {**previous.mention_dates, **claim.mention_dates},
            }
            if result.partial and claim.verdict == "insufficient_evidence" and previous.verdict != claim.verdict:
                verified.update(verdict=previous.verdict, related=previous.related, explanation=previous.explanation)
            claim = claim.model_copy(update=verified)
        else:
            row = ProjectClaim(project_id=project_id, history=[])
            db.add(row)
        if not matched or not row.history or previous.verdict != claim.verdict or previous.related != claim.related:
            row.history = [*row.history, VerdictEvent(
                run_id=run_id, checked_at=now, verdict=claim.verdict, explanation=claim.explanation,
                evidence=claim.related,
            ).model_dump(mode="json")]
        row.data = claim.model_dump(mode="json")


def deadline(task: MatchedAction) -> date | None:
    value = (task.due_quote or "").casefold()
    if iso := re.search(r"\b\d{4}-\d{2}-\d{2}\b", value):
        try:
            return date.fromisoformat(iso[0])
        except ValueError:
            return None
    if words := re.search(r"\b(\d{1,2})\s+([а-яё]+)(?:\s+(\d{4}))?\b", value):
        day, month, year = words.groups()
        if month in MONTHS and (year or task.date):
            try:
                due = date(int(year) if year else task.date.year, MONTHS[month], int(day))
                if not year and due < task.date:
                    due = due.replace(year=due.year + 1)
                return due
            except ValueError:
                return None
    if task.date:
        if re.search(r"\bзавтра\b", value):
            return task.date + timedelta(days=1)
        if re.search(r"\bсегодня\b", value):
            return task.date
    return None


def is_overdue(due_on: date | None, state: str, today: date) -> bool:
    return bool(due_on and state in OPEN_STATES and due_on < today)


def project_task_report(db: Session, project: Project, result: TaskResult, checked_at: datetime) -> TaskReport:
    timezone = ZoneInfo(project.timezone)
    now = datetime.now(UTC)
    names = {member.id: member.name for member in db.scalars(select(TeamMember).where(TeamMember.project_id == project.id))}
    uploads = source_upload_times(db, project.id)
    actions = []
    for row in visible_task_rows(db, project.id):
        data = MatchedAction.model_validate(row.data)
        due_on = deadline(data)
        actions.append(ReviewedAction(
            **data.model_dump(), id=row.id, state=row.state, member_id=row.member_id, member_name=names.get(row.member_id),
            created_at=row.created_at, source_uploaded_at=first_source_upload(data.references(), uploads),
            due_on=due_on, overdue=is_overdue(due_on, row.state, now.astimezone(timezone).date()),
            issues=task_issues(data.card, now, timezone, project.stale_after_days) if result.registry_id and data.origin == "source" else [],
        ))
    return TaskReport(actions=actions, registry_id=result.registry_id, registry_name=result.registry_name,
                      partial=result.partial, checked_at=checked_at)


def project_claim_board(db: Session, project: Project) -> ClaimBoardView:
    current, published = snapshot_results(db, project, "claim_board")
    if not current:
        return ClaimBoardView(status="idle")
    claims = [BoardClaimView(**row.data, id=row.id, history=row.history) for row in claim_rows(db, project.id)]
    data = published.result if published else None
    report = ClaimBoardReport(claims=claims, partial=bool(data and data.get("partial")),
                              unchecked=data.get("unchecked", []) if data else []) if data or claims else None
    outdated = published and (published.id != current.id or data.get("schema_version", 1) < CLAIM_BOARD_VERSION)
    return ClaimBoardView(status=current.status, run_id=current.id, outdated=bool(outdated),
                          result=report)


def source_marks(db: Session, project_id: UUID, document_id: UUID, *, claims: bool) -> list[TaskMark]:
    rows = claim_rows(db, project_id) if claims else visible_task_rows(db, project_id)
    marks = []
    for row in rows:
        item = BoardClaim.model_validate(row.data) if claims else MatchedAction.model_validate(row.data)
        for ref in item.references():
            if ref.document_id == document_id:
                marks.append(TaskMark(action_id=row.id, title=item.assertion if claims else item.action,
                                      line_from=ref.line_from, line_to=ref.line_to))
    return marks


def queue_scheduled_tasks(db: Session, now: datetime) -> None:
    db.execute(select(func.pg_advisory_xact_lock(3701692)))
    for project in db.scalars(select(Project).where(select(ProjectTask.id).where(ProjectTask.project_id == Project.id).exists())):
        today = now.astimezone(ZoneInfo(project.timezone)).date()
        latest = db.scalar(snapshot_jobs(project, "task_schedule").limit(1))
        if latest and latest.history_version >= today.toordinal():
            continue
        ids = [str(row.id) for row in visible_task_rows(db, project.id) if row.state in OPEN_STATES]
        if ids:
            db.add(AnalysisJob(project_id=project.id, step="task_schedule", history_version=today.toordinal(), snapshot=ids))


class ScheduledTasksResult(BaseModel):
    overdue_ids: list[UUID]


def scheduled_tasks(db: Session, project_id: UUID, ids: list[str], now: datetime) -> ScheduledTasksResult:
    project = db.get(Project, project_id)
    today = now.astimezone(ZoneInfo(project.timezone)).date() if project else now.date()
    targets = set(ids)
    overdue = [row.id for row in visible_task_rows(db, project_id) if str(row.id) in targets
               and is_overdue(deadline(MatchedAction.model_validate(row.data)), row.state, today)]
    return ScheduledTasksResult(overdue_ids=overdue)

from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
import hashlib
from pathlib import PurePosixPath
import secrets
from typing import Annotated, Literal
from uuid import UUID, uuid5
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from sqlalchemy import delete, func, insert, literal, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from demo.load_package import DemoPackage, load_demo_package

from . import config
from .claim_checks import ClaimsView
from .db import AnalysisJob, Document, GuestSession, MinutesReview, MinutesShare, Project, ProjectClaim, ProjectQuestion, ProjectTask, ResetAnalysisUsage, SessionFactory, TeamMember
from .documents import SourceError, extract_text, source_extension, upload_limit
from .history import CLAIM_SOURCES, HISTORY_KINDS, REPEAT_KINDS, first_source_upload, history_view, queue_history, snapshot_ids, snapshot_jobs, snapshot_results, source_date, source_upload_times
from .minutes import MinutesBatch, MinutesCreate, MinutesListItem, MinutesSummary, MinutesView, MinutesVote
from .minutes_delivery import MinutesDelivery, MinutesFinalize, MinutesShareToken, PublishedMinutes, build_publication, finalize_minutes, require_finalized
from .project_boards import (
    TASK_SOURCES, AssignedTask, ClaimBoardView, InvitationAccept, InvitationView, ProjectRun, TaskUpdate, TeamMemberCreate,
    TeamMemberView, deadline, is_overdue, project_claim_board, project_task_report, queue_board_snapshot,
    queue_upload_boards, registry_for, source_marks, store_tasks, task_rows, task_snapshot, visible_task_rows,
)
from .questions import Answer, Question, QuestionConfirm, QuestionTaskCreate, QuestionsView, question_rows, questions_view
from .repeats import RepeatView
from .reviews import apply_change, draft_input, find_review, list_review_summaries, review_jobs, review_summary, review_view
from .schemas import AnalysisResult, DecisionHistoryView, DemoReset, DocumentDetail, DocumentView, ProjectCreate, ProjectView, SourceKind, TaskMark
from .source_lifecycle import SourceDeletion, delete_project_source
from .task_checks import TASK_RESULT_VERSION, MatchedAction, TaskResult, TasksView, evaluate_tasks, mark_task_mentions
from .task_registry import read_registry
from .utterances import is_reported_outcome

NON_ANALYSIS_STEPS = ("task_schedule", "source_delete")

app = FastAPI(title="Meeting Intelligence")


def db_session():
    with SessionFactory() as db:
        yield db


Database = Annotated[Session, Depends(db_session)]


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def current_guest(request: Request, db: Session) -> GuestSession | None:
    token = request.cookies.get(config.COOKIE_NAME)
    if not token or len(token) != 43:
        return None
    return db.scalar(select(GuestSession).where(
        GuestSession.token_hash == token_hash(token), GuestSession.expires_at > func.now(),
    ))


def require_guest(request: Request, db: Database) -> GuestSession:
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, "Запрос из другого сайта отклонён.")
    guest = current_guest(request, db)
    if not guest:
        raise HTTPException(401, "Сеанс завершился. Откройте список проектов заново.")
    return guest


Guest = Annotated[GuestSession, Depends(require_guest)]


def owned_project(db: Session, owner: GuestSession, project_id: UUID) -> Project:
    project = db.scalar(select(Project).where(Project.id == project_id, Project.owner_id == owner.id))
    if not project:
        raise HTTPException(404, "Проект не найден.")
    return project


def project_view(project: Project) -> ProjectView:
    return ProjectView(
        id=project.id, title=project.title, created_at=project.created_at,
        demo_package=project.demo_package, demo_version=project.demo_version, generation=project.generation,
    )


def document_view(document: Document, job: AnalysisJob) -> DocumentView:
    return DocumentView(
        id=document.id, name=document.name, created_at=document.created_at, status=job.status,
        kind=document.kind, meeting_date=document.meeting_date,
    )


@app.middleware("http")
async def no_cache(request: Request, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/api/health")
def health(db: Database):
    db.execute(select(1))
    return {"status": "ok"}


@app.get("/api/projects", response_model=list[ProjectView])
def list_projects(request: Request, response: Response, db: Database):
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, "Запрос из другого сайта отклонён.")
    guest = current_guest(request, db)
    if not guest:
        db.execute(select(func.pg_advisory_xact_lock(3701691)))
        recent = db.scalar(select(func.count()).select_from(GuestSession).where(
            GuestSession.created_at > datetime.now(UTC) - timedelta(hours=1),
        ))
        if recent >= config.HOURLY_SESSIONS:
            raise HTTPException(429, "Сейчас много новых сеансов. Попробуйте позже.")
        token = secrets.token_urlsafe(32)
        guest = GuestSession(token_hash=token_hash(token), expires_at=datetime.now(UTC) + timedelta(days=config.SESSION_DAYS))
        db.add(guest)
        db.commit()
        response.set_cookie(
            config.COOKIE_NAME, token, max_age=config.SESSION_DAYS * 86400,
            httponly=True, secure=config.COOKIE_SECURE, samesite="strict",
        )
        return []
    projects = db.scalars(select(Project).where(Project.owner_id == guest.id).order_by(Project.created_at.desc()))
    return [project_view(project) for project in projects]


def check_project_quota(db: Session, guest: GuestSession) -> None:
    count = db.scalar(select(func.count()).select_from(Project).where(Project.owner_id == guest.id))
    if count >= config.MAX_PROJECTS:
        raise HTTPException(429, "Достигнут лимит проектов в сеансе.")


@app.post("/api/projects", response_model=ProjectView, status_code=201)
def create_project(body: ProjectCreate, db: Database, guest: Guest):
    title = body.title.strip()
    if not title:
        raise HTTPException(422, "Введите название проекта.")
    db.execute(select(GuestSession.id).where(GuestSession.id == guest.id).with_for_update())
    check_project_quota(db, guest)
    project = Project(owner_id=guest.id, title=title)
    db.add(project)
    db.commit()
    return project_view(project)


@lru_cache(maxsize=1)
def demo_package() -> DemoPackage:
    return load_demo_package()


def seed_demo(db: Session, project: Project, package: DemoPackage) -> None:
    includes_history = any(entry.kind in HISTORY_KINDS for entry in package.seed)
    if len(package.seed) > config.MAX_DOCUMENTS_PER_PROJECT:
        raise HTTPException(503, "Демокомплект превышает лимит источников в проекте.")
    check_analysis_quota(db, project.owner_id, len(package.seed) + int(includes_history))
    for entry in package.seed:
        enqueue_document(
            db, project, uuid5(project.id, entry.path), PurePosixPath(entry.path).name,
            entry.content, entry.kind, entry.meeting_date or source_date(entry.content),
        )
    if package.owner_name:
        db.add(TeamMember(project_id=project.id, name=package.owner_name, guest_id=project.owner_id))
    db.add_all(TeamMember(project_id=project.id, name=name) for name in package.participants)
    if includes_history:
        queue_history(db, project)
    queue_upload_boards(db, project, "note")
    check_analysis_quota(db, project.owner_id, 0)


@app.post("/api/projects/demo", response_model=ProjectView, status_code=201)
def create_demo(db: Database, guest: Guest, request_key: Annotated[UUID, Header(alias="Idempotency-Key")]):
    db.execute(select(GuestSession.id).where(GuestSession.id == guest.id).with_for_update())
    existing = db.scalar(select(Project).where(Project.owner_id == guest.id, Project.demo_request_key == request_key))
    if existing:
        return project_view(existing)
    check_project_quota(db, guest)
    package = demo_package()
    db.execute(select(func.pg_advisory_xact_lock(3701692)))
    project = Project(
        owner_id=guest.id, title=package.title, demo_package=package.package_id, demo_version=package.version,
        demo_request_key=request_key, timezone=package.timezone, stale_after_days=package.stale_after_days,
    )
    db.add(project)
    db.flush()
    seed_demo(db, project, package)
    db.commit()
    return project_view(project)


@app.post("/api/projects/{project_id}/demo-reset", response_model=ProjectView)
def reset_demo(project_id: UUID, body: DemoReset, db: Database, guest: Guest):
    db.execute(select(GuestSession.id).where(GuestSession.id == guest.id).with_for_update())
    db.execute(select(func.pg_advisory_xact_lock(3701692)))
    project = db.scalar(select(Project).where(Project.id == project_id, Project.owner_id == guest.id).with_for_update())
    if not project or not project.demo_package:
        raise HTTPException(404, "Демопроект не найден.")
    package = demo_package()
    if (project.demo_package, project.demo_version) != (package.package_id, package.version):
        raise HTTPException(409, "Версия учебного комплекта больше недоступна.")
    if project.generation == body.generation + 1:
        return project_view(project)
    if project.generation != body.generation:
        raise HTTPException(409, "Демопроект уже обновлён. Перезагрузите страницу.")

    # Keep accounting for recent analysis after its source data and results are deleted.
    cutoff = datetime.now(UTC) - timedelta(hours=1)
    usage = select(AnalysisJob.id, literal(project.owner_id), AnalysisJob.created_at).outerjoin(
        Document, Document.id == AnalysisJob.document_id,
    ).where(func.coalesce(AnalysisJob.project_id, Document.project_id) == project.id,
            AnalysisJob.created_at > cutoff, AnalysisJob.step.not_in(NON_ANALYSIS_STEPS))
    db.execute(insert(ResetAnalysisUsage).from_select(["id", "owner_id", "created_at"], usage))
    # New documents and jobs get fresh IDs so a worker holding old inputs cannot publish.
    for table in (AnalysisJob, MinutesReview, ProjectQuestion, ProjectTask, ProjectClaim, TeamMember, Document):
        db.execute(delete(table).where(table.project_id == project.id))
    project.generation += 1
    seed_demo(db, project, package)
    db.commit()
    return project_view(project)


@app.get("/api/projects/{project_id}/decisions", response_model=DecisionHistoryView)
def read_history(project_id: UUID, db: Database, guest: Guest):
    return history_view(db, owned_project(db, guest, project_id))


@app.post("/api/projects/{project_id}/decisions", response_model=DecisionHistoryView, status_code=202)
def retry_history(project_id: UUID, db: Database, guest: Guest):
    project = owned_project(db, guest, project_id)
    db.execute(select(func.pg_advisory_xact_lock(3701692)))
    snapshot = snapshot_ids(db, project.id, HISTORY_KINDS)
    if snapshot:
        queue_project_check(db, project, "history", snapshot)
    return history_view(db, project)


@app.get("/api/projects/{project_id}/repeats", response_model=RepeatView)
def read_repeats(project_id: UUID, db: Database, guest: Guest):
    project = owned_project(db, guest, project_id)
    current, published = snapshot_results(db, project, "repeats")
    if current is None:
        return RepeatView(status="idle")
    return RepeatView(
        run_id=current.id, status=current.status, result=published.result if published else None,
        outdated=bool(published and published.snapshot != snapshot_ids(db, project.id, REPEAT_KINDS)),
    )


@app.post("/api/projects/{project_id}/repeats", response_model=RepeatView, status_code=202)
def start_repeats(project_id: UUID, db: Database, guest: Guest):
    project = owned_project(db, guest, project_id)
    db.execute(select(func.pg_advisory_xact_lock(3701692)))
    snapshot = snapshot_ids(db, project.id, REPEAT_KINDS)
    if len(snapshot) < 2:
        raise HTTPException(422, "Добавьте хотя бы два протокола, расшифровки или заметки.")
    latest = db.scalar(snapshot_jobs(project, "repeats").limit(1))
    if latest and latest.snapshot == snapshot and latest.status != "failed":
        return read_repeats(project_id, db, guest)
    check_analysis_quota(db, guest.id, 1)
    job = AnalysisJob(
        project_id=project.id, step="repeats", history_version=latest.history_version + 1 if latest else 1,
        snapshot=snapshot,
    )
    db.add(job)
    db.commit()
    return read_repeats(project_id, db, guest)


def tasks_view(db: Session, project: Project, registry: Document | None) -> TasksView:
    current, published = snapshot_results(db, project, "tasks")
    snapshot = task_snapshot(db, project.id, registry)
    data = TaskResult.model_validate(published.result) if published else None
    now = datetime.now(UTC)
    result = project_task_report(db, project, data or TaskResult(actions=[]),
                                 published.finished_at or published.created_at if published else now)
    if data and data.actions and not any(action.origin != "question" for action in result.actions):
        legacy = evaluate_tasks(data, now, project.timezone, project.stale_after_days).actions
        uploads = source_upload_times(db, project.id)
        for action in legacy:
            action.source_uploaded_at = first_source_upload(action.references(), uploads)
        result.actions.extend(legacy)
    return TasksView(
        status=current.status if current else "idle", run_id=current.id if current else None,
        result=result if published or result.actions else None, registry_name=registry.name if registry else None,
        outdated=bool(published and data and (published.snapshot != snapshot or data.schema_version < TASK_RESULT_VERSION)),
    )


def queue_project_check(
    db: Session, project: Project, step: str, snapshot: list[str], subject: UUID | None = None,
    *, schema_version: int = 1,
):
    latest = db.scalar(snapshot_jobs(project, step).limit(1))
    scoped = latest if subject is None else db.scalar(snapshot_jobs(project, step, subject).limit(1))
    if scoped and scoped.snapshot == snapshot and scoped.status != "failed":
        if scoped.status != "complete" or (scoped.result or {}).get("schema_version", 1) >= schema_version:
            return
    check_analysis_quota(db, project.owner_id, 1)
    db.add(AnalysisJob(project_id=project.id, step=step,
                       history_version=latest.history_version + 1 if latest else 1, snapshot=snapshot))
    db.commit()


@app.get("/api/projects/{project_id}/tasks", response_model=TasksView)
def read_tasks(project_id: UUID, db: Database, guest: Guest):
    project = owned_project(db, guest, project_id)
    return tasks_view(db, project, registry_for(db, project.id))


@app.post("/api/projects/{project_id}/tasks", response_model=TasksView, status_code=202)
def start_tasks(project_id: UUID, db: Database, guest: Guest):
    project = owned_project(db, guest, project_id)
    db.execute(select(func.pg_advisory_xact_lock(3701692)))
    registry = registry_for(db, project.id)
    snapshot = task_snapshot(db, project.id, registry)
    if not snapshot:
        raise HTTPException(422, "Добавьте расшифровку, протокол, заметку или другой источник с поручениями.")
    queue_project_check(db, project, "tasks", snapshot, schema_version=TASK_RESULT_VERSION)
    return tasks_view(db, project, registry)


@app.patch("/api/projects/{project_id}/tasks/{task_id}", response_model=TasksView)
def update_task(project_id: UUID, task_id: UUID, body: TaskUpdate, db: Database, guest: Guest):
    project = owned_project(db, guest, project_id)
    db.execute(select(func.pg_advisory_xact_lock(3701692)))
    hydrate_legacy_tasks(db, project)
    task = next((row for row in visible_task_rows(db, project.id) if row.id == task_id), None)
    if not task:
        raise HTTPException(404, "Поручение не найдено.")
    if body.state is not None:
        task.state = body.state
    if "member_id" in body.model_fields_set:
        if body.member_id and not db.scalar(select(TeamMember.id).where(
            TeamMember.project_id == project.id, TeamMember.id == body.member_id,
        )):
            raise HTTPException(404, "Участник команды не найден.")
        task.member_id = body.member_id
    db.commit()
    return tasks_view(db, project, registry_for(db, project.id))


def hydrate_legacy_tasks(db: Session, project: Project) -> None:
    if not any(row.data.get("origin") != "question" for row in task_rows(db, project.id)):
        _, published = snapshot_results(db, project, "tasks")
        if published:
            store_tasks(db, project.id, TaskResult.model_validate(published.result))
            db.flush()


def question_board(db: Session, project: Project) -> QuestionsView:
    return questions_view(db, project, tasks_view(db, project, registry_for(db, project.id)).result)


def owned_question(db: Session, project: Project, question_id: UUID) -> ProjectQuestion:
    row = db.scalar(select(ProjectQuestion).where(ProjectQuestion.project_id == project.id, ProjectQuestion.id == question_id))
    if row is None:
        raise HTTPException(404, "Вопрос не найден.")
    return row


@app.get("/api/projects/{project_id}/questions", response_model=QuestionsView)
def read_questions(project_id: UUID, db: Database, guest: Guest):
    return question_board(db, owned_project(db, guest, project_id))


@app.post("/api/projects/{project_id}/questions", response_model=QuestionsView, status_code=202)
def start_questions(project_id: UUID, db: Database, guest: Guest):
    project = owned_project(db, guest, project_id)
    db.execute(select(func.pg_advisory_xact_lock(3701692)))
    snapshot = snapshot_ids(db, project.id, HISTORY_KINDS)
    if not snapshot:
        raise HTTPException(422, "Добавьте источник для сбора вопросов.")
    queue_project_check(db, project, "questions", snapshot)
    return question_board(db, project)


@app.post("/api/projects/{project_id}/questions/{question_id}/task", response_model=QuestionsView)
def set_question_task(project_id: UUID, question_id: UUID, body: QuestionTaskCreate, db: Database, guest: Guest):
    project = owned_project(db, guest, project_id)
    db.execute(select(func.pg_advisory_xact_lock(3701692)))
    row = owned_question(db, project, question_id)
    if row.task_id:
        if body.task_id is None or body.task_id == row.task_id:
            return question_board(db, project)
        raise HTTPException(409, "У вопроса уже есть связанное поручение.")
    if row.confirmed_answer:
        raise HTTPException(409, "Ответ на этот вопрос уже подтверждён.")
    if body.task_id:
        hydrate_legacy_tasks(db, project)
        task = next((task for task in visible_task_rows(db, project.id) if task.id == body.task_id), None)
        if task is None:
            raise HTTPException(404, "Поручение не найдено.")
    else:
        question = Question.model_validate(row.data)
        title = (body.title or "").strip() or f"Уточнить: {question.question}"[:280]
        primary = question.mentions[0] if question.mentions else None
        data = MatchedAction(action=title, assignee=None, due_quote=None, date=None, evidence=primary,
                             mentions=question.mentions[1:], card=None, origin="question", requires_review=primary is None)
        task = ProjectTask(project_id=project.id, data=data.model_dump(mode="json"))
        db.add(task)
        db.flush()
    row.task_id = task.id
    db.commit()
    return question_board(db, project)


@app.post("/api/projects/{project_id}/questions/{question_id}/confirm", response_model=QuestionsView)
def confirm_question(project_id: UUID, question_id: UUID, body: QuestionConfirm, db: Database, guest: Guest):
    project = owned_project(db, guest, project_id)
    db.execute(select(func.pg_advisory_xact_lock(3701692)))
    row = owned_question(db, project, question_id)
    if row.confirmed_answer:
        return question_board(db, project)
    question = Question.model_validate(row.data)
    if body.suggestion:
        answer = question.suggested_answer
        if answer != body.suggestion:
            raise HTTPException(409, "Предложенный ответ изменился. Откройте свежий результат.")
    else:
        answer = Answer(text=body.text.strip())
    if question.requires_review and question.mentions:
        row.data = question.model_copy(update={"requires_review": False}).model_dump(mode="json")
    row.confirmed_answer = answer.model_copy(update={"confirmed_at": datetime.now(UTC)}).model_dump(mode="json")
    db.commit()
    return question_board(db, project)


def team_view(member: TeamMember) -> TeamMemberView:
    invited = bool(member.invitation_hash and member.invitation_expires_at and member.invitation_expires_at > datetime.now(UTC))
    return TeamMemberView(id=member.id, name=member.name, joined=member.guest_id is not None, invited=invited)


def invite_member(member: TeamMember) -> InvitationView:
    token = secrets.token_urlsafe(32)
    member.invitation_hash = token_hash(token)
    member.invitation_expires_at = datetime.now(UTC) + timedelta(days=7)
    return InvitationView(**team_view(member).model_dump(), token=token)


@app.get("/api/projects/{project_id}/team", response_model=list[TeamMemberView])
def read_team(project_id: UUID, db: Database, guest: Guest):
    owned_project(db, guest, project_id)
    return [team_view(member) for member in db.scalars(select(TeamMember).where(
        TeamMember.project_id == project_id,
    ).order_by(TeamMember.name))]


@app.post("/api/projects/{project_id}/team", response_model=InvitationView, status_code=201)
def add_team_member(project_id: UUID, body: TeamMemberCreate, db: Database, guest: Guest):
    project = owned_project(db, guest, project_id)
    if not (name := body.name.strip()):
        raise HTTPException(422, "Введите имя участника.")
    db.execute(select(Project.id).where(Project.id == project.id).with_for_update())
    count = db.scalar(select(func.count()).select_from(TeamMember).where(TeamMember.project_id == project.id))
    if count >= 50:
        raise HTTPException(422, "В проекте может быть до 50 участников.")
    member = TeamMember(project_id=project_id, name=name)
    db.add(member)
    db.flush()
    invitation = invite_member(member)
    db.commit()
    return invitation


@app.post("/api/projects/{project_id}/team/{member_id}/invitation", response_model=InvitationView)
def replace_invitation(project_id: UUID, member_id: UUID, db: Database, guest: Guest):
    owned_project(db, guest, project_id)
    member = db.scalar(select(TeamMember).where(
        TeamMember.project_id == project_id, TeamMember.id == member_id,
    ).with_for_update())
    if not member:
        raise HTTPException(404, "Участник команды не найден.")
    if member.guest_id:
        raise HTTPException(409, "Участник уже принял приглашение.")
    invitation = invite_member(member)
    db.commit()
    return invitation


@app.post("/api/team/accept", response_model=TeamMemberView)
def accept_invitation(body: InvitationAccept, db: Database, guest: Guest):
    db.execute(select(GuestSession.id).where(GuestSession.id == guest.id).with_for_update())
    member = db.scalar(select(TeamMember).where(
        TeamMember.invitation_hash == token_hash(body.token), TeamMember.invitation_expires_at > func.now(),
    ).with_for_update())
    if not member:
        raise HTTPException(404, "Приглашение истекло или уже использовано.")
    if db.scalar(select(TeamMember.id).where(TeamMember.project_id == member.project_id, TeamMember.guest_id == guest.id)):
        raise HTTPException(409, "Этот сеанс уже подключён к команде проекта.")
    member.guest_id = guest.id
    member.invitation_hash = None
    member.invitation_expires_at = None
    db.commit()
    return team_view(member)


@app.get("/api/my-tasks", response_model=list[AssignedTask])
def my_tasks(db: Database, guest: Guest):
    rows = db.execute(select(ProjectTask, Project).join(Project, ProjectTask.project_id == Project.id).join(
        TeamMember, (TeamMember.id == ProjectTask.member_id) & (TeamMember.project_id == Project.id),
    ).where(TeamMember.guest_id == guest.id)).all()
    project_ids = {project.id for _, project in rows}
    uploads = dict(db.execute(select(Document.id, Document.created_at).where(Document.project_id.in_(project_ids))).all()) if project_ids else {}
    tasks = []
    now = datetime.now(UTC)
    for row, project in rows:
        action = MatchedAction.model_validate(row.data)
        due_on = deadline(action)
        tasks.append(AssignedTask(id=row.id, project=project.title, action=action.action, state=row.state, due_on=due_on,
                                  created_at=row.created_at, source_uploaded_at=first_source_upload(action.references(), uploads),
                                  requires_review=action.requires_review,
                                  overdue=is_overdue(due_on, row.state, now.astimezone(ZoneInfo(project.timezone)).date())))
    return sorted(tasks, key=lambda task: (not task.overdue, task.due_on or date.max, task.action))


@app.get("/api/projects/{project_id}/claim-board", response_model=ClaimBoardView)
def read_claim_board(project_id: UUID, db: Database, guest: Guest):
    return project_claim_board(db, owned_project(db, guest, project_id))


@app.get("/api/projects/{project_id}/runs", response_model=list[ProjectRun])
def project_runs(project_id: UUID, db: Database, guest: Guest):
    owned_project(db, guest, project_id)
    jobs = db.scalars(select(AnalysisJob).outerjoin(Document, Document.id == AnalysisJob.document_id).where(
        func.coalesce(AnalysisJob.project_id, Document.project_id) == project_id,
    ).order_by(AnalysisJob.created_at.desc(), AnalysisJob.id.desc()).limit(35))
    return [ProjectRun(
        id=job.id, step=job.step, status=job.status, attempts=job.attempts, created_at=job.created_at,
        finished_at=job.finished_at, overdue_count=len(job.result["overdue_ids"]) if job.step == "task_schedule" and job.result else None,
        source_name=job.result.get("source_name") if job.step == "source_delete" and job.result else None,
        invalidated_reviews=job.result.get("invalidated_reviews") if job.step == "source_delete" and job.result else None,
    ) for job in jobs]


@app.post("/api/projects/{project_id}/claim-board", response_model=ClaimBoardView, status_code=202)
def start_claim_board(project_id: UUID, db: Database, guest: Guest):
    project = owned_project(db, guest, project_id)
    db.execute(select(func.pg_advisory_xact_lock(3701692)))
    snapshot = snapshot_ids(db, project.id, HISTORY_KINDS)
    if not snapshot:
        raise HTTPException(422, "Добавьте источник для проверки утверждений.")
    check_analysis_quota(db, guest.id, 1)
    queue_board_snapshot(db, project, "claim_board", snapshot, automatic=False)
    db.commit()
    return project_claim_board(db, project)


def claims_view(db: Session, project: Project, transcript_id: UUID) -> ClaimsView:
    current, published = snapshot_results(db, project, "claims", transcript_id)
    if current is None:
        return ClaimsView(status="idle")
    snapshot = [str(transcript_id), *snapshot_ids(db, project.id, CLAIM_SOURCES)]
    return ClaimsView(
        status=current.status, run_id=current.id, result=published.result if published else None,
        outdated=bool(published and published.snapshot != snapshot),
    )


@app.get("/api/projects/{project_id}/claims", response_model=ClaimsView)
def read_claims(project_id: UUID, transcript_id: UUID, db: Database, guest: Guest):
    project = owned_project(db, guest, project_id)
    draft_input(db, project.id, transcript_id, "transcript")
    return claims_view(db, project, transcript_id)


@app.post("/api/projects/{project_id}/claims", response_model=ClaimsView, status_code=202)
def start_claims(project_id: UUID, transcript_id: UUID, db: Database, guest: Guest):
    project = owned_project(db, guest, project_id)
    db.execute(select(func.pg_advisory_xact_lock(3701692)))
    draft_input(db, project.id, transcript_id, "transcript")
    snapshot = [str(transcript_id), *snapshot_ids(db, project.id, CLAIM_SOURCES)]
    queue_project_check(db, project, "claims", snapshot, transcript_id)
    return claims_view(db, project, transcript_id)


@app.get("/api/projects/{project_id}/minutes", response_model=list[MinutesListItem])
def list_minutes(project_id: UUID, db: Database, guest: Guest):
    owned_project(db, guest, project_id)
    return list_review_summaries(db, project_id)


def queue_minutes_generation_retry(db: Session, project: Project, review: MinutesReview, generation: AnalysisJob) -> None:
    if generation.status != "failed":
        return
    if review.draft is not None:
        raise HTTPException(409, "В этом разборе уже есть черновик.")
    check_analysis_quota(db, project.owner_id, 1)
    if generation.created_at > datetime.now(UTC) - timedelta(hours=1):
        db.add(ResetAnalysisUsage(id=generation.id, owner_id=project.owner_id, created_at=generation.created_at))
    # A new job ID prevents a late worker from publishing over the new attempt.
    db.delete(generation)
    db.flush()
    db.add(AnalysisJob(project_id=project.id, review_id=review.id, step="minutes_generate"))
    db.flush()


def prepare_minutes(db: Session, project: Project, body: MinutesCreate) -> MinutesReview:
    transcript_kinds = ("transcript", "note", "document") if body.use_source_as_transcript else ("transcript",)
    transcript = draft_input(db, project.id, body.transcript_id, *transcript_kinds)
    draft = draft_input(db, project.id, body.draft_document_id, "minutes_draft") if body.draft_document_id else None
    if draft and draft.meeting_date and transcript.meeting_date and draft.meeting_date != transcript.meeting_date:
        raise HTTPException(422, "У расшифровки и черновика указаны разные даты встречи.")
    previous = db.scalar(select(MinutesReview).where(
        MinutesReview.project_id == project.id, MinutesReview.transcript_id == transcript.id,
        MinutesReview.draft_document_id == body.draft_document_id,
    ).order_by(MinutesReview.created_at.desc()).limit(1))
    if previous:
        jobs = review_jobs(db, previous.id)
        generator = jobs.get("minutes_generate")
        if generator and generator.status == "failed" and previous.draft is None:
            queue_minutes_generation_retry(db, project, previous, generator)
            return previous
        if all(job.status != "failed" for job in jobs.values()):
            return previous
    check_analysis_quota(db, project.owner_id, 1 if draft else 2)
    review = MinutesReview(
        project_id=project.id, transcript_id=transcript.id, draft_document_id=body.draft_document_id,
        version=1 if draft else 0, draft=draft.content.split("\n") if draft else None,
    )
    db.add(review)
    db.flush()
    if draft is None:
        db.add(AnalysisJob(project_id=project.id, review_id=review.id, step="minutes_generate"))
    db.add(AnalysisJob(project_id=project.id, review_id=review.id, step="minutes_check"))
    db.flush()
    return review


@app.post("/api/projects/{project_id}/minutes", response_model=MinutesView, status_code=202)
def start_minutes(project_id: UUID, body: MinutesCreate, db: Database, guest: Guest):
    project = owned_project(db, guest, project_id)
    db.execute(select(func.pg_advisory_xact_lock(3701692)))
    review = prepare_minutes(db, project, body)
    db.commit()
    return review_view(db, review)


@app.post("/api/projects/{project_id}/minutes/batch", response_model=list[MinutesSummary], status_code=202)
def start_minutes_batch(project_id: UUID, body: MinutesBatch, db: Database, guest: Guest):
    project = owned_project(db, guest, project_id)
    if len({item.transcript_id for item in body.items}) != len(body.items):
        raise HTTPException(422, "Выберите каждую расшифровку один раз.")
    db.execute(select(func.pg_advisory_xact_lock(3701692)))
    reviews = [prepare_minutes(db, project, item) for item in body.items]
    db.commit()
    return [review_summary(review) for review in reviews]


@app.get("/api/projects/{project_id}/minutes/{review_id}", response_model=MinutesView)
def get_minutes(project_id: UUID, review_id: UUID, db: Database, guest: Guest):
    owned_project(db, guest, project_id)
    return review_view(db, find_review(db, project_id, review_id))


@app.post("/api/projects/{project_id}/minutes/{review_id}/retry-generation", response_model=MinutesView, status_code=202)
def retry_minutes_generation(project_id: UUID, review_id: UUID, db: Database, guest: Guest):
    project = owned_project(db, guest, project_id)
    db.execute(select(func.pg_advisory_xact_lock(3701692)))
    review = find_review(db, project_id, review_id, lock=True)
    generation = review_jobs(db, review.id).get("minutes_generate")
    if generation is None:
        raise HTTPException(409, "Разбор запущен с загруженным черновиком.")
    queue_minutes_generation_retry(db, project, review, generation)
    db.commit()
    return review_view(db, review)


@app.post("/api/projects/{project_id}/minutes/{review_id}/changes/{index}", response_model=MinutesView)
def vote_minutes(project_id: UUID, review_id: UUID, index: int, body: MinutesVote, db: Database, guest: Guest):
    owned_project(db, guest, project_id)
    return apply_change(db, find_review(db, project_id, review_id, lock=True), index, body)


@app.post("/api/projects/{project_id}/minutes/{review_id}/finalize", response_model=MinutesView)
def approve_minutes(project_id: UUID, review_id: UUID, body: MinutesFinalize, db: Database, guest: Guest):
    owned_project(db, guest, project_id)
    return finalize_minutes(db, find_review(db, project_id, review_id, lock=True), body.version)


@app.get("/api/projects/{project_id}/minutes/{review_id}/delivery", response_model=MinutesDelivery)
def minutes_delivery(project_id: UUID, review_id: UUID, db: Database, guest: Guest):
    owned_project(db, guest, project_id)
    review = find_review(db, project_id, review_id, lock=True)
    return MinutesDelivery(minutes=build_publication(db, review), share_active=db.get(MinutesShare, review.id) is not None)


@app.post("/api/projects/{project_id}/minutes/{review_id}/share", response_model=MinutesShareToken, status_code=201)
def issue_minutes_share(project_id: UUID, review_id: UUID, db: Database, guest: Guest):
    owned_project(db, guest, project_id)
    review = find_review(db, project_id, review_id, lock=True)
    require_finalized(review)
    token = secrets.token_urlsafe(32)
    share = db.get(MinutesShare, review.id)
    if share:
        share.token_hash = token_hash(token)
    else:
        db.add(MinutesShare(review_id=review.id, token_hash=token_hash(token)))
    db.commit()
    return MinutesShareToken(token=token)


@app.delete("/api/projects/{project_id}/minutes/{review_id}/share", status_code=204)
def revoke_minutes_share(project_id: UUID, review_id: UUID, db: Database, guest: Guest):
    owned_project(db, guest, project_id)
    review = find_review(db, project_id, review_id, lock=True)
    db.execute(delete(MinutesShare).where(MinutesShare.review_id == review.id))
    db.commit()
    return Response(status_code=204)


@app.get("/api/public/minutes", response_model=PublishedMinutes)
def read_shared_minutes(db: Database, authorization: Annotated[str, Header()] = ""):
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() == "bearer" and len(token) == 43 and token.isascii():
        # A request already in progress sees one snapshot even if a link or its source is removed concurrently.
        db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        review = db.scalar(select(MinutesReview).join(MinutesShare).where(
            MinutesShare.token_hash == token_hash(token), MinutesReview.finalized_at.is_not(None),
        ))
        if review:
            return build_publication(db, review)
    raise HTTPException(404, "Ссылка на протокол недоступна.")


@app.post("/api/projects/{project_id}/demo-materials/{kind}", response_model=DocumentView, status_code=202)
def add_demo_material(project_id: UUID, kind: Literal["transcript", "minutes_draft"], db: Database, guest: Guest):
    project = owned_project(db, guest, project_id)
    package = demo_package()
    if (project.demo_package, project.demo_version) != (package.package_id, package.version):
        raise HTTPException(404, "Учебный материал недоступен для этого проекта.")
    entry = next((entry for entry in package.manual_upload if entry.kind == kind), None)
    if not entry:
        raise HTTPException(404, "Учебный материал не найден.")
    return store_upload(
        db, project, uuid5(project.id, entry.path), PurePosixPath(entry.path).name,
        entry.content, entry.kind, entry.meeting_date,
    )


@app.get("/api/projects/{project_id}/documents", response_model=list[DocumentView])
def list_documents(project_id: UUID, db: Database, guest: Guest):
    owned_project(db, guest, project_id)
    rows = db.execute(select(Document, AnalysisJob).join(AnalysisJob).where(
        Document.project_id == project_id,
    ).order_by(Document.created_at.desc()))
    return [document_view(document, job) for document, job in rows]


def check_analysis_quota(db: Session, owner: UUID, added: int) -> None:
    global_limit = config.HOURLY_ANALYSES
    session_limit = config.HOURLY_ANALYSES_PER_SESSION
    if not (global_limit or session_limit):
        return
    cutoff = datetime.now(UTC) - timedelta(hours=1)
    recent = select(func.count()).select_from(AnalysisJob).where(
        AnalysisJob.created_at > cutoff, AnalysisJob.step.not_in(NON_ANALYSIS_STEPS),
    )
    retired = select(func.count()).select_from(ResetAnalysisUsage).where(ResetAnalysisUsage.created_at > cutoff)
    owner_recent = recent.outerjoin(Document, Document.id == AnalysisJob.document_id).join(
        Project, Project.id == func.coalesce(AnalysisJob.project_id, Document.project_id),
    ).where(
        Project.owner_id == owner,
    )
    global_full = global_limit and db.scalar(recent) + db.scalar(retired) + added > global_limit
    session_full = session_limit and db.scalar(owner_recent) + db.scalar(retired.where(ResetAnalysisUsage.owner_id == owner)) + added > session_limit
    if global_full or session_full:
        raise HTTPException(429, "Достигнут часовой лимит анализа. Попробуйте позже.")


def enqueue_document(
    db: Session, project: Project, upload_key: UUID, name: str, content: str, kind: str, meeting_date: date | None,
) -> tuple[Document, AnalysisJob]:
    document = Document(project_id=project.id, upload_key=upload_key, name=name, content=content, kind=kind, meeting_date=meeting_date)
    db.add(document)
    db.flush()
    job = AnalysisJob(document_id=document.id)
    db.add(job)
    return document, job


def store_upload(
    db: Session, project: Project, upload_key: UUID, name: str, content: str,
    kind: str = "note", meeting_date: date | None = None,
) -> DocumentView:
    # One lock covers quota checks and idempotent writes across concurrent API instances.
    db.execute(select(func.pg_advisory_xact_lock(3701692)))
    generation = db.scalar(select(Project.generation).where(Project.id == project.id))
    if generation != project.generation:
        raise HTTPException(409, "Проект обновился во время загрузки. Откройте его заново.")
    existing = db.execute(select(Document, AnalysisJob).join(AnalysisJob).where(
        Document.project_id == project.id, Document.upload_key == upload_key,
    )).first()
    if existing:
        saved = existing.Document
        if (saved.name, saved.content, saved.kind, saved.meeting_date) != (name, content, kind, meeting_date):
            raise HTTPException(409, "Этот запрос уже использован для другого файла.")
        return document_view(*existing)
    document_count = db.scalar(select(func.count()).select_from(Document).where(Document.project_id == project.id))
    if document_count >= config.MAX_DOCUMENTS_PER_PROJECT:
        raise HTTPException(429, "Достигнут лимит источников в проекте.")
    includes_history = kind in HISTORY_KINDS
    check_analysis_quota(db, project.owner_id, 1 + int(includes_history))
    document, job = enqueue_document(db, project, upload_key, name, content, kind, meeting_date)
    if includes_history:
        queue_history(db, project)
    queue_upload_boards(db, project, kind)
    check_analysis_quota(db, project.owner_id, 0)
    db.commit()
    return document_view(document, job)


@app.post("/api/projects/{project_id}/documents", response_model=DocumentView, status_code=202)
async def upload(
    project_id: UUID, request: Request, db: Database, guest: Guest,
    name: Annotated[str, Query(min_length=4, max_length=180)],
    upload_key: Annotated[UUID, Header(alias="Idempotency-Key")],
    kind: SourceKind | None = None,
    meeting_date: date | None = None,
):
    project = await run_in_threadpool(owned_project, db, guest, project_id)
    try:
        extension = source_extension(name)
    except SourceError as error:
        raise HTTPException(error.status, str(error)) from error
    limit, label = upload_limit(extension)
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > limit:
            raise HTTPException(413, f"Файл {extension} должен быть не больше {label}.")
        body.extend(chunk)
    try:
        content = await run_in_threadpool(extract_text, bytes(body), extension)
    except SourceError as error:
        raise HTTPException(error.status, str(error)) from error
    source_kind = kind or ("note" if extension == ".txt" else "document")
    if source_kind == "task_register":
        if extension != ".csv":
            raise HTTPException(415, "Для типа «Реестр задач» выберите файл CSV.")
        try:
            await run_in_threadpool(read_registry, content, upload_key, name)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
    return await run_in_threadpool(
        store_upload, db, project, upload_key, name, content, source_kind, meeting_date or source_date(content),
    )


@app.delete("/api/projects/{project_id}/documents/{document_id}", response_model=SourceDeletion, status_code=202)
def remove_document(project_id: UUID, document_id: UUID, db: Database, guest: Guest):
    db.execute(select(func.pg_advisory_xact_lock(3701692)))
    project = owned_project(db, guest, project_id)
    document = db.scalar(select(Document).where(Document.project_id == project.id, Document.id == document_id))
    if document is None:
        raise HTTPException(404, "Источник не найден в этом проекте.")
    result = delete_project_source(db, project, document)
    db.commit()
    return result


@app.get("/api/projects/{project_id}/documents/{document_id}", response_model=DocumentDetail)
def get_document(project_id: UUID, document_id: UUID, db: Database, guest: Guest):
    project = owned_project(db, guest, project_id)
    row = db.execute(select(Document, AnalysisJob).join(AnalysisJob).where(
        Document.id == document_id, Document.project_id == project_id,
    )).first()
    if not row:
        raise HTTPException(404, "Источник не найден в этом проекте.")
    document, job = row
    _, checked = snapshot_results(db, project, "tasks") if document.kind in TASK_SOURCES else (None, None)
    marks = source_marks(db, project.id, document.id, claims=False) if checked else []
    if checked and not marks and not task_rows(db, project.id):
        marks = mark_task_mentions(TaskResult.model_validate(checked.result), document.id)
    current_task, _ = snapshot_results(db, project, "tasks")
    current_claim, _ = snapshot_results(db, project, "claim_board")
    current_history, _ = snapshot_results(db, project, "history")
    current_questions, _ = snapshot_results(db, project, "questions")
    question_marks = [TaskMark(action_id=question.id, title=question.data["question"], line_from=ref.line_from, line_to=ref.line_to)
                      for question in question_rows(db, project.id) for ref in Question.model_validate(question.data).mentions
                      if ref.document_id == document.id]
    analysis = AnalysisResult.model_validate(job.result) if job.result else None
    if analysis:
        analysis.findings = [item.model_copy(update={"kind": "fact"})
                             if item.kind == "action" and is_reported_outcome(item.quote) else item
                             for item in analysis.findings]
    return DocumentDetail(
        **document_view(document, job).model_dump(), content=document.content, run_id=job.id,
        model=job.model, failure=job.failure, result=analysis, finished_at=job.finished_at,
        task_marks=marks, claim_marks=source_marks(db, project.id, document.id, claims=True), question_marks=question_marks,
        boards_pending=any(item and item.status in {"queued", "running"} and str(document.id) in (item.snapshot or [])
                           for item in (current_task, current_claim, current_history, current_questions)),
    )

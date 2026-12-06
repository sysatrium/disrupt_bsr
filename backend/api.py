from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
import hashlib
from pathlib import PurePosixPath
import secrets
from typing import Annotated, Literal
from uuid import UUID, uuid5

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from demo.load_package import DemoPackage, load_demo_package

from . import config
from .claim_checks import ClaimsView
from .db import AnalysisJob, Document, GuestSession, MinutesReview, Project, SessionFactory
from .documents import SourceError, extract_text, source_extension, upload_limit
from .history import HISTORY_KINDS, REPEAT_KINDS, history_view, queue_history, snapshot_ids, snapshot_jobs, snapshot_results, source_date
from .minutes import MinutesCreate, MinutesSummary, MinutesView, MinutesVote
from .repeats import RepeatView
from .reviews import apply_change, draft_input, find_review, review_jobs, review_summary, review_view
from .schemas import DecisionHistoryView, DocumentDetail, DocumentView, ProjectCreate, ProjectView, SourceKind
from .task_checks import TASK_RESULT_VERSION, TaskResult, TasksView, evaluate_tasks, mark_task_mentions
from .task_registry import read_registry

TASK_SOURCES = {"note", "minutes", "transcript", "decision", "correspondence"}
CLAIM_SOURCES = HISTORY_KINDS - {"transcript"}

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
        demo_package=project.demo_package, demo_version=project.demo_version,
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


@app.post("/api/projects/demo", response_model=ProjectView, status_code=201)
def create_demo(db: Database, guest: Guest, request_key: Annotated[UUID, Header(alias="Idempotency-Key")]):
    db.execute(select(GuestSession.id).where(GuestSession.id == guest.id).with_for_update())
    existing = db.scalar(select(Project).where(Project.owner_id == guest.id, Project.demo_request_key == request_key))
    if existing:
        return project_view(existing)
    check_project_quota(db, guest)
    package = demo_package()
    db.execute(select(func.pg_advisory_xact_lock(3701692)))
    includes_history = any(entry.kind in HISTORY_KINDS for entry in package.seed)
    if len(package.seed) > config.MAX_DOCUMENTS_PER_PROJECT:
        raise HTTPException(503, "Демокомплект превышает лимит источников в проекте.")
    check_analysis_quota(db, guest.id, len(package.seed) + int(includes_history))
    project = Project(
        owner_id=guest.id, title=package.title, demo_package=package.package_id, demo_version=package.version,
        demo_request_key=request_key, timezone=package.timezone, stale_after_days=package.stale_after_days,
    )
    db.add(project)
    db.flush()
    for entry in package.seed:
        enqueue_document(
            db, project, uuid5(project.id, entry.path), PurePosixPath(entry.path).name,
            entry.content, entry.kind, entry.meeting_date or source_date(entry.content),
        )
    if includes_history:
        queue_history(db, project)
    db.commit()
    return project_view(project)


@app.get("/api/projects/{project_id}/decisions", response_model=DecisionHistoryView)
def read_history(project_id: UUID, db: Database, guest: Guest):
    return history_view(db, owned_project(db, guest, project_id))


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


def latest_registry(db: Session, project: Project) -> Document | None:
    return db.scalar(select(Document).where(
        Document.project_id == project.id, Document.kind == "task_register",
    ).order_by(Document.created_at.desc(), Document.id.desc()).limit(1))


def tasks_view(db: Session, project: Project, registry: Document | None) -> TasksView:
    current, published = snapshot_results(db, project, "tasks")
    if current is None:
        return TasksView(status="idle", registry_name=registry.name if registry else None)
    snapshot = snapshot_ids(db, project.id, TASK_SOURCES) + ([str(registry.id)] if registry else [])
    data = TaskResult.model_validate(published.result) if published else None
    result = evaluate_tasks(data, datetime.now(UTC), project.timezone, project.stale_after_days) if data else None
    return TasksView(
        status=current.status, run_id=current.id, result=result, registry_name=registry.name if registry else None,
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
    return tasks_view(db, project, latest_registry(db, project))


@app.post("/api/projects/{project_id}/tasks", response_model=TasksView, status_code=202)
def start_tasks(project_id: UUID, db: Database, guest: Guest):
    project = owned_project(db, guest, project_id)
    db.execute(select(func.pg_advisory_xact_lock(3701692)))
    registry = latest_registry(db, project)
    snapshot = snapshot_ids(db, project.id, TASK_SOURCES)
    if not snapshot:
        raise HTTPException(422, "Добавьте расшифровку, заметку, протокол, решение или переписку.")
    if registry:
        snapshot.append(str(registry.id))
    queue_project_check(db, project, "tasks", snapshot, schema_version=TASK_RESULT_VERSION)
    return tasks_view(db, project, registry)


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
    draft_input(db, project.id, transcript_id, "transcript")
    db.execute(select(func.pg_advisory_xact_lock(3701692)))
    snapshot = [str(transcript_id), *snapshot_ids(db, project.id, CLAIM_SOURCES)]
    queue_project_check(db, project, "claims", snapshot, transcript_id)
    return claims_view(db, project, transcript_id)


@app.get("/api/projects/{project_id}/minutes", response_model=list[MinutesSummary])
def list_minutes(project_id: UUID, db: Database, guest: Guest):
    owned_project(db, guest, project_id)
    return [review_summary(review) for review in db.scalars(select(MinutesReview).where(
        MinutesReview.project_id == project_id,
    ).order_by(MinutesReview.created_at.desc(), MinutesReview.id))]


@app.post("/api/projects/{project_id}/minutes", response_model=MinutesView, status_code=202)
def start_minutes(project_id: UUID, body: MinutesCreate, db: Database, guest: Guest):
    project = owned_project(db, guest, project_id)
    transcript = draft_input(db, project.id, body.transcript_id, "transcript")
    draft = draft_input(db, project.id, body.draft_document_id, "minutes_draft") if body.draft_document_id else None
    if draft and draft.meeting_date and transcript.meeting_date and draft.meeting_date != transcript.meeting_date:
        raise HTTPException(422, "У расшифровки и черновика указаны разные даты встречи.")
    db.execute(select(func.pg_advisory_xact_lock(3701692)))
    previous = db.scalar(select(MinutesReview).where(
        MinutesReview.project_id == project.id, MinutesReview.transcript_id == transcript.id,
        MinutesReview.draft_document_id == body.draft_document_id,
    ).order_by(MinutesReview.created_at.desc()).limit(1))
    if previous and all(job.status != "failed" for job in review_jobs(db, previous.id).values()):
        return review_view(db, previous)
    check_analysis_quota(db, guest.id, 1 if draft else 2)
    review = MinutesReview(
        project_id=project.id, transcript_id=transcript.id, draft_document_id=body.draft_document_id,
        version=1 if draft else 0, draft=draft.content.split("\n") if draft else None,
    )
    db.add(review)
    db.flush()
    if draft is None:
        db.add(AnalysisJob(project_id=project.id, review_id=review.id, step="minutes_generate"))
    db.add(AnalysisJob(project_id=project.id, review_id=review.id, step="minutes_check"))
    db.commit()
    return review_view(db, review)


@app.get("/api/projects/{project_id}/minutes/{review_id}", response_model=MinutesView)
def get_minutes(project_id: UUID, review_id: UUID, db: Database, guest: Guest):
    owned_project(db, guest, project_id)
    return review_view(db, find_review(db, project_id, review_id))


@app.post("/api/projects/{project_id}/minutes/{review_id}/changes/{index}", response_model=MinutesView)
def vote_minutes(project_id: UUID, review_id: UUID, index: int, body: MinutesVote, db: Database, guest: Guest):
    owned_project(db, guest, project_id)
    return apply_change(db, find_review(db, project_id, review_id, lock=True), index, body)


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
    recent = select(func.count()).select_from(AnalysisJob).where(
        AnalysisJob.created_at > datetime.now(UTC) - timedelta(hours=1),
    )
    owner_recent = recent.outerjoin(Document, Document.id == AnalysisJob.document_id).join(
        Project, Project.id == func.coalesce(AnalysisJob.project_id, Document.project_id),
    ).where(
        Project.owner_id == owner,
    )
    global_full = global_limit and db.scalar(recent) + added > global_limit
    session_full = session_limit and db.scalar(owner_recent) + added > session_limit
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
    return DocumentDetail(
        **document_view(document, job).model_dump(), content=document.content, run_id=job.id,
        model=job.model, failure=job.failure, result=job.result, finished_at=job.finished_at,
        task_marks=mark_task_mentions(TaskResult.model_validate(checked.result), document.id) if checked else [],
    )

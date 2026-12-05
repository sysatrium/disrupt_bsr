from datetime import UTC, datetime, timedelta
import hashlib
import secrets
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from . import config
from .db import AnalysisJob, Document, GuestSession, Project, SessionFactory
from .schemas import DocumentDetail, DocumentView, ProjectCreate, ProjectView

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
    return ProjectView(id=project.id, title=project.title, created_at=project.created_at)


def document_view(document: Document, job: AnalysisJob) -> DocumentView:
    return DocumentView(id=document.id, name=document.name, created_at=document.created_at, status=job.status)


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


@app.post("/api/projects", response_model=ProjectView, status_code=201)
def create_project(body: ProjectCreate, db: Database, guest: Guest):
    title = body.title.strip()
    if not title:
        raise HTTPException(422, "Введите название проекта.")
    db.execute(select(GuestSession.id).where(GuestSession.id == guest.id).with_for_update())
    count = db.scalar(select(func.count()).select_from(Project).where(Project.owner_id == guest.id))
    if count >= config.MAX_PROJECTS:
        raise HTTPException(429, "Достигнут лимит проектов в сеансе.")
    project = Project(owner_id=guest.id, title=title)
    db.add(project)
    db.commit()
    return project_view(project)


@app.get("/api/projects/{project_id}/documents", response_model=list[DocumentView])
def list_documents(project_id: UUID, db: Database, guest: Guest):
    owned_project(db, guest, project_id)
    rows = db.execute(select(Document, AnalysisJob).join(AnalysisJob).where(
        Document.project_id == project_id,
    ).order_by(Document.created_at.desc()))
    return [document_view(document, job) for document, job in rows]


def store_upload(db: Session, project: Project, upload_key: UUID, name: str, content: str) -> DocumentView:
    # One lock covers quota checks and idempotent writes across concurrent API instances.
    db.execute(select(func.pg_advisory_xact_lock(3701692)))
    existing = db.execute(select(Document, AnalysisJob).join(AnalysisJob).where(
        Document.project_id == project.id, Document.upload_key == upload_key,
    )).first()
    if existing:
        if existing.Document.name != name or existing.Document.content != content:
            raise HTTPException(409, "Этот запрос уже использован для другого файла.")
        return document_view(*existing)
    document_count = db.scalar(select(func.count()).select_from(Document).where(Document.project_id == project.id))
    if document_count >= config.MAX_DOCUMENTS_PER_PROJECT:
        raise HTTPException(429, "Достигнут лимит источников в проекте.")
    recent = select(func.count()).select_from(Document).where(
        Document.created_at > datetime.now(UTC) - timedelta(hours=1),
    )
    owner_recent = recent.join(Project).where(Project.owner_id == project.owner_id)
    if db.scalar(recent) >= config.HOURLY_ANALYSES or db.scalar(owner_recent) >= config.HOURLY_ANALYSES_PER_SESSION:
        raise HTTPException(429, "Достигнут часовой лимит анализа. Попробуйте позже.")
    document = Document(project_id=project.id, upload_key=upload_key, name=name, content=content)
    db.add(document)
    db.flush()
    job = AnalysisJob(document_id=document.id)
    db.add(job)
    db.commit()
    return document_view(document, job)


@app.post("/api/projects/{project_id}/documents", response_model=DocumentView, status_code=202)
async def upload(
    project_id: UUID, request: Request, db: Database, guest: Guest,
    name: Annotated[str, Query(min_length=5, max_length=180)],
    upload_key: Annotated[UUID, Header(alias="Idempotency-Key")],
):
    project = await run_in_threadpool(owned_project, db, guest, project_id)
    if not name.lower().endswith(".txt") or not name.isprintable() or "/" in name or "\\" in name:
        raise HTTPException(415, "Выберите файл .txt с обычным именем.")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > config.MAX_UPLOAD_BYTES:
            raise HTTPException(413, "Файл должен быть не больше 32 КБ.")
        body.extend(chunk)
    try:
        content = body.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    except UnicodeDecodeError as error:
        raise HTTPException(415, "Сохраните файл в кодировке UTF-8.") from error
    if not content.strip() or "\0" in content:
        raise HTTPException(422, "В файле должен быть текст.")
    if len(content.split("\n")) > config.MAX_LINES:
        raise HTTPException(413, "В источнике должно быть не больше 400 строк.")
    return await run_in_threadpool(store_upload, db, project, upload_key, name, content)


@app.get("/api/projects/{project_id}/documents/{document_id}", response_model=DocumentDetail)
def get_document(project_id: UUID, document_id: UUID, db: Database, guest: Guest):
    owned_project(db, guest, project_id)
    row = db.execute(select(Document, AnalysisJob).join(AnalysisJob).where(
        Document.id == document_id, Document.project_id == project_id,
    )).first()
    if not row:
        raise HTTPException(404, "Источник не найден в этом проекте.")
    document, job = row
    return DocumentDetail(
        **document_view(document, job).model_dump(), content=document.content, run_id=job.id,
        model=job.model, failure=job.failure, result=job.result, finished_at=job.finished_at,
    )

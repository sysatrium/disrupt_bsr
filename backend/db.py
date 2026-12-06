from datetime import date, datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, UniqueConstraint, create_engine, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

from . import config


class Base(DeclarativeBase):
    pass


class GuestSession(Base):
    __tablename__ = "guest_sessions"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class Project(Base):
    __tablename__ = "projects"
    __table_args__ = (UniqueConstraint("owner_id", "demo_request_key", name="uq_projects_demo_request"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    owner_id: Mapped[UUID] = mapped_column(ForeignKey("guest_sessions.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(80))
    demo_package: Mapped[str | None] = mapped_column(String(80))
    demo_version: Mapped[str | None] = mapped_column(String(24))
    demo_request_key: Mapped[UUID | None]
    generation: Mapped[int] = mapped_column(server_default="1")
    timezone: Mapped[str] = mapped_column(String(60), server_default="Europe/Moscow")
    stale_after_days: Mapped[int] = mapped_column(server_default="7")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (UniqueConstraint("project_id", "upload_key"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    upload_key: Mapped[UUID]
    name: Mapped[str] = mapped_column(String(180))
    content: Mapped[str]
    kind: Mapped[str] = mapped_column(String(20), server_default="note")
    meeting_date: Mapped[date | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TeamMember(Base):
    __tablename__ = "team_members"
    __table_args__ = (UniqueConstraint("project_id", "guest_id"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    guest_id: Mapped[UUID | None] = mapped_column(ForeignKey("guest_sessions.id", ondelete="SET NULL"))
    invitation_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    invitation_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ProjectTask(Base):
    __tablename__ = "project_tasks"
    __table_args__ = (CheckConstraint("state IN ('new', 'in_progress', 'done', 'cancelled')", name="ck_project_task_state"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    state: Mapped[str] = mapped_column(String(16), server_default="new")
    member_id: Mapped[UUID | None] = mapped_column(ForeignKey("team_members.id", ondelete="SET NULL"), index=True)
    data: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ProjectClaim(Base):
    __tablename__ = "project_claims"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    data: Mapped[dict] = mapped_column(JSONB)
    history: Mapped[list[dict]] = mapped_column(JSONB)


class ProjectQuestion(Base):
    __tablename__ = "project_questions"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    task_id: Mapped[UUID | None] = mapped_column(ForeignKey("project_tasks.id", ondelete="SET NULL"))
    data: Mapped[dict] = mapped_column(JSONB)
    confirmed_answer: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), server_default=func.now())


class MinutesReview(Base):
    __tablename__ = "minutes_reviews"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    transcript_id: Mapped[UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    draft_document_id: Mapped[UUID | None] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    version: Mapped[int] = mapped_column(default=0)
    draft: Mapped[list[str] | None] = mapped_column(JSONB(none_as_null=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finalized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MinutesShare(Base):
    __tablename__ = "minutes_shares"

    review_id: Mapped[UUID] = mapped_column(ForeignKey("minutes_reviews.id", ondelete="CASCADE"), primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)


class MinutesAction(Base):
    __tablename__ = "minutes_actions"

    review_id: Mapped[UUID] = mapped_column(ForeignKey("minutes_reviews.id", ondelete="CASCADE"), primary_key=True)
    change_index: Mapped[int] = mapped_column(primary_key=True)
    decision: Mapped[str] = mapped_column(String(12))
    version: Mapped[int]
    revision: Mapped[list[str] | None] = mapped_column(JSONB(none_as_null=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AnalysisJob(Base):
    __tablename__ = "analysis_jobs"
    __table_args__ = (
        Index("ix_analysis_jobs_queue", "status", "available_at"),
        UniqueConstraint("project_id", "step", "history_version", name="uq_analysis_snapshot_version"),
        UniqueConstraint("review_id", "step", name="uq_analysis_minutes_step"),
        CheckConstraint(
            "(step = 'source' AND document_id IS NOT NULL AND project_id IS NULL AND review_id IS NULL "
            "AND history_version IS NULL AND snapshot IS NULL) OR "
            "(step IN ('history', 'repeats', 'tasks', 'claims', 'claim_board', 'task_schedule', 'questions', 'source_delete') "
            "AND document_id IS NULL AND project_id IS NOT NULL AND review_id IS NULL "
            "AND history_version IS NOT NULL AND snapshot IS NOT NULL) OR "
            "(step IN ('minutes_generate', 'minutes_check') AND document_id IS NULL AND project_id IS NOT NULL "
            "AND review_id IS NOT NULL AND history_version IS NULL AND snapshot IS NULL)",
            name="ck_analysis_job_target",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    document_id: Mapped[UUID | None] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), unique=True)
    project_id: Mapped[UUID | None] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    review_id: Mapped[UUID | None] = mapped_column(ForeignKey("minutes_reviews.id", ondelete="CASCADE"))
    step: Mapped[str] = mapped_column(String(20), server_default="source")
    history_version: Mapped[int | None]
    snapshot: Mapped[list[str] | None] = mapped_column(JSONB(none_as_null=True))
    status: Mapped[str] = mapped_column(String(16), default="queued")
    attempts: Mapped[int] = mapped_column(default=0)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failure: Mapped[str | None] = mapped_column(String(32))
    model: Mapped[str | None] = mapped_column(String(100))
    result: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ResetAnalysisUsage(Base):
    __tablename__ = "reset_analysis_usage"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    owner_id: Mapped[UUID] = mapped_column(ForeignKey("guest_sessions.id", ondelete="CASCADE"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


engine = create_engine(config.DATABASE_URL, pool_pre_ping=True, hide_parameters=True)
SessionFactory = sessionmaker(engine, expire_on_commit=False)

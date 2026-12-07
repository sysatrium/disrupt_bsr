import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import logging
from uuid import UUID

from pydantic_ai import UnexpectedModelBehavior
from pydantic_ai.exceptions import ModelHTTPError
from sqlalchemy import String, and_, cast, delete, func, or_, select, update
from sqlalchemy.orm import aliased

from . import config
from .analysis import analyze, build_agent, recover_analysis
from .claim_checks import BoardClaimsResult, ClaimsResult, analyze_claim_board, analyze_claims, build_claim_board_agent, build_claims_agent
from .db import AnalysisJob, Document, GuestSession, MinutesReview, ResetAnalysisUsage, SessionFactory
from .decisions import HistorySource, analyze_history, build_decision_agent
from .minutes import MinutesChecked, MinutesGenerated, MinutesOutputRejected, build_minutes_agents, check_minutes, generate_minutes
from .project_boards import ScheduledTasksResult, queue_scheduled_tasks, scheduled_tasks, store_claims, store_questions, store_tasks, task_rows
from .questions import QuestionsResult, analyze_questions, build_questions_agent
from .repeats import RepeatResult, analyze_repeats, build_repeat_agent
from .schemas import AnalysisResult, DecisionHistory
from .task_checks import TaskResult, analyze_tasks, build_tasks_agent

log = logging.getLogger("worker")
JobResult = (AnalysisResult | DecisionHistory | RepeatResult | MinutesGenerated | MinutesChecked | TaskResult |
             ClaimsResult | BoardClaimsResult | QuestionsResult | ScheduledTasksResult)


@dataclass(frozen=True)
class ClaimedJob:
    id: UUID
    attempt: int
    content: str | None
    sources: tuple[HistorySource, ...] = ()
    step: str = "source"
    review_id: UUID | None = None
    draft: list[str] | None = None
    failure: str | None = None
    scheduled: ScheduledTasksResult | None = None


def claim() -> ClaimedJob | None:
    now = datetime.now(UTC)
    source_job = aliased(AnalysisJob)
    unfinished_sources = select(source_job.id).where(
        source_job.step == "source", source_job.status.in_(["queued", "running"]),
        AnalysisJob.snapshot.op("?")(cast(source_job.document_id, String)),
    ).correlate(AnalysisJob).exists()
    with SessionFactory.begin() as db:
        db.execute(update(AnalysisJob).where(
            AnalysisJob.status == "running", AnalysisJob.lease_until < now,
            AnalysisJob.attempts >= config.MAX_ATTEMPTS,
        ).values(status="failed", failure="interrupted", finished_at=now, lease_until=None))
        row = db.execute(select(AnalysisJob, Document.content, MinutesReview)
            .outerjoin(Document, Document.id == AnalysisJob.document_id)
            .outerjoin(MinutesReview, and_(MinutesReview.id == AnalysisJob.review_id,
                                          MinutesReview.project_id == AnalysisJob.project_id)).where(
            AnalysisJob.attempts < config.MAX_ATTEMPTS,
            or_(AnalysisJob.step.not_in(["tasks", "history", "questions", "claim_board"]), ~unfinished_sources),
            or_(AnalysisJob.step != "minutes_check", MinutesReview.draft.is_not(None)),
            or_(
                and_(AnalysisJob.status == "queued", AnalysisJob.available_at <= now),
                and_(AnalysisJob.status == "running", AnalysisJob.lease_until < now),
            ),
        ).order_by(AnalysisJob.available_at).limit(1).with_for_update(of=AnalysisJob, skip_locked=True)).first()
        if not row:
            return None
        job, content, review = row
        job.status = "running"
        job.attempts += 1
        job.lease_until = now + timedelta(seconds=140)
        job.started_at = job.started_at or now
        sources = ()
        scheduled = None
        if job.step == "task_schedule" and job.project_id is not None:
            scheduled = scheduled_tasks(db, job.project_id, job.snapshot or [], now)
        elif job.project_id is not None:
            ids = [review.transcript_id] if review else [UUID(item) for item in job.snapshot or []]
            rows = db.execute(select(Document, source_job.result)
                              .outerjoin(source_job, (source_job.document_id == Document.id) & (source_job.status == "complete"))
                              .where(Document.project_id == job.project_id, Document.id.in_(ids)))
            by_id = {document.id: HistorySource(document.id, document.name, document.kind, document.meeting_date,
                                                document.content, tuple(AnalysisResult.model_validate(result).findings) if result else ())
                     for document, result in rows}
            sources = tuple(by_id[item] for item in ids if item in by_id)
        return ClaimedJob(
            job.id, job.attempts, content, sources, job.step, job.review_id,
            review.draft if review else None, job.failure, scheduled,
        )


def publish(claimed: ClaimedJob, result: JobResult | None = None, failure: str | None = None, retry=False):
    now = datetime.now(UTC)
    if retry and claimed.attempt < config.MAX_ATTEMPTS:
        values = {"status": "queued", "available_at": now + timedelta(seconds=8 * claimed.attempt)}
    else:
        values = {"status": "failed" if failure else "complete", "finished_at": now}
    with SessionFactory.begin() as db:
        if isinstance(result, (TaskResult, BoardClaimsResult, QuestionsResult)):
            db.execute(select(func.pg_advisory_xact_lock(3701692)))
        updated = db.execute(update(AnalysisJob).where(
            AnalysisJob.id == claimed.id, AnalysisJob.attempts == claimed.attempt, AnalysisJob.status == "running",
        ).values(
            **values, lease_until=None, failure=failure, model=config.MODEL,
            result=result.model_dump(mode="json") if result else None,
        ).returning(AnalysisJob.project_id, AnalysisJob.history_version)).first()
        if updated and isinstance(result, MinutesGenerated):
            db.execute(update(MinutesReview).where(MinutesReview.id == claimed.review_id).values(
                draft=[line.text for line in result.lines], version=1,
            ))
        if updated and isinstance(result, (TaskResult, BoardClaimsResult, QuestionsResult)):
            project_id, version = updated
            ready = select(AnalysisJob).where(
                AnalysisJob.project_id == project_id, AnalysisJob.step == claimed.step, AnalysisJob.status == "complete",
            )
            if not db.scalar(ready.where(AnalysisJob.history_version > version).limit(1)):
                if isinstance(result, TaskResult):
                    if not any(row.data.get("origin") != "question" for row in task_rows(db, project_id)):
                        previous = db.scalar(ready.where(AnalysisJob.history_version < version)
                                             .order_by(AnalysisJob.history_version.desc()).limit(1))
                        if previous:
                            store_tasks(db, project_id, TaskResult.model_validate(previous.result))
                            db.flush()
                    store_tasks(db, project_id, result)
                elif isinstance(result, BoardClaimsResult):
                    store_claims(db, project_id, claimed.id, now, result)
                else:
                    store_questions(db, project_id, result)
    log.info("run=%s attempt=%d status=%s saved=%s error=%s", claimed.id, claimed.attempt,
             values["status"], updated is not None, failure or "none")


async def run_worker():
    agent = build_agent()
    decision_agent = build_decision_agent()
    repeat_agent = build_repeat_agent()
    generator, checker = build_minutes_agents()
    tasks_agent = build_tasks_agent()
    claims_agent = build_claims_agent()
    claim_board_agent = build_claim_board_agent()
    questions_agent = build_questions_agent()
    next_cleanup = 0.0
    next_schedule = 0.0
    while True:
        loop_time = asyncio.get_running_loop().time()
        if next_cleanup <= loop_time:
            with SessionFactory.begin() as db:
                now = datetime.now(UTC)
                db.execute(delete(GuestSession).where(GuestSession.expires_at <= now))
                db.execute(delete(ResetAnalysisUsage).where(ResetAnalysisUsage.created_at <= now - timedelta(hours=1)))
            next_cleanup = loop_time + 600
        if next_schedule <= loop_time:
            with SessionFactory.begin() as db:
                queue_scheduled_tasks(db, datetime.now(UTC))
            next_schedule = loop_time + 30
        claimed = claim()
        if not claimed:
            await asyncio.sleep(1)
            continue
        try:
            async with asyncio.timeout(100):
                if claimed.step == "source" and claimed.content is not None:
                    extract = recover_analysis if claimed.failure == "invalid_output" else analyze
                    result = await extract(agent, claimed.content)
                elif claimed.step == "history":
                    result = await analyze_history(decision_agent, claimed.sources)
                elif claimed.step == "repeats":
                    result = await analyze_repeats(repeat_agent, claimed.sources)
                elif claimed.step == "tasks" and claimed.sources and claimed.sources[0].kind != "task_register":
                    result = await analyze_tasks(tasks_agent, claimed.sources)
                elif claimed.step == "claims" and claimed.sources and claimed.sources[0].kind == "transcript":
                    result = await analyze_claims(claims_agent, claimed.sources)
                elif claimed.step == "claim_board" and claimed.sources:
                    result = await analyze_claim_board(claim_board_agent, claimed.sources)
                elif claimed.step == "questions" and claimed.sources:
                    result = await analyze_questions(questions_agent, claimed.sources)
                elif claimed.step == "task_schedule" and claimed.scheduled is not None:
                    result = claimed.scheduled
                elif claimed.step == "minutes_generate" and len(claimed.sources) == 1:
                    result = await generate_minutes(generator, claimed.sources[0], recover=claimed.attempt > 1)
                elif claimed.step == "minutes_check" and len(claimed.sources) == 1 and claimed.draft is not None:
                    result = await check_minutes(checker, claimed.sources[0], claimed.draft)
                else:
                    publish(claimed, failure="invalid_input")
                    continue
        except ModelHTTPError as error:
            transient = error.status_code == 429 or error.status_code >= 500
            code = "rate_limit" if error.status_code == 429 else "provider"
            publish(claimed, failure=code, retry=transient)
        except (TimeoutError, ConnectionError):
            publish(claimed, failure="timeout", retry=True)
        except MinutesOutputRejected as error:
            log.info("run=%s step=%s output_error=%s fields=%s", claimed.id, claimed.step, error.code, ",".join(error.fields))
            publish(claimed, failure=error.code, retry=claimed.attempt == 1)
        except UnexpectedModelBehavior as error:
            log.info("run=%s step=%s output_error=%s", claimed.id, claimed.step, type(error.__cause__).__name__)
            publish(claimed, failure="invalid_output", retry=claimed.step in {"source", "claim_board", "tasks", "history", "questions"})
        except Exception as error:
            log.warning("run=%s error_type=%s", claimed.id, type(error).__name__)
            publish(claimed, failure="provider", retry=True)
        else:
            try:
                publish(claimed, result=result)
            except Exception as error:
                log.warning("run=%s publish_error=%s", claimed.id, type(error).__name__)
                publish(claimed, failure="publish_error", retry=True)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    asyncio.run(run_worker())

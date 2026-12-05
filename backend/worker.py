import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import logging
from uuid import UUID

from pydantic_ai import UnexpectedModelBehavior
from pydantic_ai.exceptions import ModelHTTPError
from sqlalchemy import and_, delete, or_, select, update

from . import config
from .analysis import analyze, build_agent, recover_analysis
from .claim_checks import ClaimsResult, analyze_claims, build_claims_agent
from .db import AnalysisJob, Document, GuestSession, MinutesReview, SessionFactory
from .decisions import HistorySource, analyze_history, build_decision_agent
from .minutes import MinutesChecked, MinutesGenerated, build_minutes_agents, check_minutes, generate_minutes
from .repeats import RepeatResult, analyze_repeats, build_repeat_agent
from .schemas import AnalysisResult, DecisionHistory
from .task_checks import TaskResult, analyze_tasks, build_tasks_agent

log = logging.getLogger("worker")
JobResult = AnalysisResult | DecisionHistory | RepeatResult | MinutesGenerated | MinutesChecked | TaskResult | ClaimsResult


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


def claim() -> ClaimedJob | None:
    now = datetime.now(UTC)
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
        if job.project_id is not None:
            ids = [review.transcript_id] if review else [UUID(item) for item in job.snapshot or []]
            rows = db.scalars(select(Document).where(Document.project_id == job.project_id, Document.id.in_(ids)))
            by_id = {document.id: document for document in rows}
            sources = tuple(
                HistorySource(document.id, document.name, document.kind, document.meeting_date, document.content)
                for item in ids if (document := by_id.get(item)) is not None
            )
        return ClaimedJob(
            job.id, job.attempts, content, sources, job.step, job.review_id,
            review.draft if review else None, job.failure,
        )


def publish(claimed: ClaimedJob, result: JobResult | None = None, failure: str | None = None, retry=False):
    now = datetime.now(UTC)
    if retry and claimed.attempt < config.MAX_ATTEMPTS:
        values = {"status": "queued", "available_at": now + timedelta(seconds=8 * claimed.attempt)}
    else:
        values = {"status": "failed" if failure else "complete", "finished_at": now}
    with SessionFactory.begin() as db:
        updated = db.execute(update(AnalysisJob).where(
            AnalysisJob.id == claimed.id, AnalysisJob.attempts == claimed.attempt, AnalysisJob.status == "running",
        ).values(
            **values, lease_until=None, failure=failure, model=config.MODEL,
            result=result.model_dump(mode="json") if result else None,
        ))
        if updated.rowcount and isinstance(result, MinutesGenerated):
            db.execute(update(MinutesReview).where(MinutesReview.id == claimed.review_id).values(
                draft=[line.text for line in result.lines], version=1,
            ))
    log.info("run=%s attempt=%d status=%s saved=%s error=%s", claimed.id, claimed.attempt,
             values["status"], bool(updated.rowcount), failure or "none")


async def run_worker():
    agent = build_agent()
    decision_agent = build_decision_agent()
    repeat_agent = build_repeat_agent()
    generator, checker = build_minutes_agents()
    tasks_agent = build_tasks_agent()
    claims_agent = build_claims_agent()
    next_cleanup = 0.0
    while True:
        loop_time = asyncio.get_running_loop().time()
        if next_cleanup <= loop_time:
            with SessionFactory.begin() as db:
                db.execute(delete(GuestSession).where(GuestSession.expires_at <= datetime.now(UTC)))
            next_cleanup = loop_time + 600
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
                elif claimed.step == "tasks" and len(claimed.sources) > 1 and claimed.sources[-1].kind == "task_register":
                    result = await analyze_tasks(tasks_agent, claimed.sources)
                elif claimed.step == "claims" and claimed.sources and claimed.sources[0].kind == "transcript":
                    result = await analyze_claims(claims_agent, claimed.sources)
                elif claimed.step == "minutes_generate" and len(claimed.sources) == 1:
                    result = await generate_minutes(generator, claimed.sources[0])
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
        except UnexpectedModelBehavior as error:
            log.info("run=%s step=%s output_error=%s", claimed.id, claimed.step, type(error.__cause__).__name__)
            publish(claimed, failure="invalid_output", retry=claimed.step == "source")
        except Exception as error:
            log.warning("run=%s error_type=%s", claimed.id, type(error).__name__)
            publish(claimed, failure="provider", retry=True)
        else:
            publish(claimed, result=result)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    asyncio.run(run_worker())

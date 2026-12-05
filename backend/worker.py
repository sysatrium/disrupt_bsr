import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import logging
from uuid import UUID

from pydantic_ai import UnexpectedModelBehavior
from pydantic_ai.exceptions import ModelHTTPError
from sqlalchemy import and_, delete, or_, select, update

from . import config
from .analysis import analyze, build_agent
from .db import AnalysisJob, Document, GuestSession, SessionFactory
from .decisions import HistorySource, analyze_history, build_decision_agent
from .schemas import AnalysisResult, DecisionHistory

log = logging.getLogger("worker")


@dataclass(frozen=True)
class ClaimedJob:
    id: UUID
    attempt: int
    content: str | None
    sources: tuple[HistorySource, ...] = ()


def claim() -> ClaimedJob | None:
    now = datetime.now(UTC)
    with SessionFactory.begin() as db:
        db.execute(update(AnalysisJob).where(
            AnalysisJob.status == "running", AnalysisJob.lease_until < now,
            AnalysisJob.attempts >= config.MAX_ATTEMPTS,
        ).values(status="failed", failure="interrupted", finished_at=now, lease_until=None))
        row = db.execute(select(AnalysisJob, Document.content).outerjoin(Document, Document.id == AnalysisJob.document_id).where(
            AnalysisJob.attempts < config.MAX_ATTEMPTS,
            or_(
                and_(AnalysisJob.status == "queued", AnalysisJob.available_at <= now),
                and_(AnalysisJob.status == "running", AnalysisJob.lease_until < now),
            ),
        ).order_by(AnalysisJob.available_at).limit(1).with_for_update(of=AnalysisJob, skip_locked=True)).first()
        if not row:
            return None
        job, content = row
        job.status = "running"
        job.attempts += 1
        job.lease_until = now + timedelta(seconds=140)
        job.started_at = job.started_at or now
        sources = ()
        if job.project_id is not None:
            ids = [UUID(item) for item in job.snapshot or []]
            rows = db.scalars(select(Document).where(Document.project_id == job.project_id, Document.id.in_(ids)))
            by_id = {document.id: document for document in rows}
            sources = tuple(
                HistorySource(document.id, document.name, document.kind, document.meeting_date, document.content)
                for item in ids if (document := by_id.get(item)) is not None
            )
        return ClaimedJob(job.id, job.attempts, content, sources)


def publish(claimed: ClaimedJob, result: AnalysisResult | DecisionHistory | None = None, failure: str | None = None, retry=False):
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
    log.info("run=%s attempt=%d status=%s saved=%s error=%s", claimed.id, claimed.attempt,
             values["status"], bool(updated.rowcount), failure or "none")


async def run_worker():
    agent = build_agent()
    decision_agent = build_decision_agent()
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
                if claimed.content is None:
                    result = await analyze_history(decision_agent, claimed.sources)
                else:
                    result = await analyze(agent, claimed.content)
        except ModelHTTPError as error:
            transient = error.status_code == 429 or error.status_code >= 500
            code = "rate_limit" if error.status_code == 429 else "provider"
            publish(claimed, failure=code, retry=transient)
        except (TimeoutError, ConnectionError):
            publish(claimed, failure="timeout", retry=True)
        except UnexpectedModelBehavior:
            publish(claimed, failure="invalid_output")
        except Exception as error:
            log.warning("run=%s error_type=%s", claimed.id, type(error).__name__)
            publish(claimed, failure="provider", retry=True)
        else:
            publish(claimed, result=result)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    asyncio.run(run_worker())

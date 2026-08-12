import hashlib
from datetime import timedelta
from uuid import UUID, uuid4

import structlog
from billiard.exceptions import SoftTimeLimitExceeded
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import DBAPIError, IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sales_intelligence.models.entities import Job, utcnow
from sales_intelligence.repositories.jobs import by_key, locked_job
from sales_intelligence.schemas.domain import Resource
from sales_intelligence.services.csv_processing import CSVError, export_csv, import_csv
from sales_intelligence.services.errors import DomainError

MAX_ATTEMPTS = 4
LEASE_SECONDS = 600
logger = structlog.get_logger()


async def submit(
    session: AsyncSession, kind: str, resource: Resource, key: str, payload: str = ""
) -> Job:
    fingerprint = hashlib.sha256(f"{kind}\0{resource}\0{payload}".encode()).hexdigest()
    existing = await by_key(session, key)
    if existing is None and session.get_bind().dialect.name == "sqlite":
        existing = await session.scalar(
            sqlite_insert(Job)
            .values(
                kind=kind,
                resource=resource,
                idempotency_key=key,
                fingerprint=fingerprint,
                payload=payload,
            )
            .on_conflict_do_nothing(index_elements=[Job.idempotency_key])
            .returning(Job)
        )
        if existing is None:
            existing = await by_key(session, key)
        assert existing is not None
    elif existing is None:
        try:
            async with session.begin_nested():
                existing = Job(
                    kind=kind,
                    resource=resource,
                    idempotency_key=key,
                    fingerprint=fingerprint,
                    payload=payload,
                )
                session.add(existing)
                await session.flush()
        except IntegrityError:
            existing = await by_key(session, key)
            if existing is None:
                raise
    if existing.fingerprint != fingerprint:
        raise DomainError(409, "idempotency_conflict", "Idempotency-Key has different content")
    return existing


async def claim(sessions: async_sessionmaker[AsyncSession], job_id: UUID) -> UUID | None:
    token = uuid4()
    async with sessions() as session, session.begin():
        job = await locked_job(session, job_id)
        now = utcnow()
        if job is None or job.status in {"succeeded", "failed"}:
            return None
        if job.status == "running" and job.lease_until and job.lease_until > now:
            return None
        if job.status == "queued" and job.next_attempt_at > now:
            return None
        if job.attempts >= MAX_ATTEMPTS:
            job.status, job.error = "failed", "Attempt limit exceeded after interrupted execution"
            job.lease_until, job.lease_token = None, None
            job.payload = ""
            return None
        job.status, job.lease_token = "running", token
        job.lease_until = now + timedelta(seconds=LEASE_SECONDS)
        job.attempts += 1
    return token


async def execute(sessions: async_sessionmaker[AsyncSession], job_id: UUID) -> None:
    token = await claim(sessions, job_id)
    if token is None:
        return
    try:
        async with sessions() as session, session.begin():
            job = await locked_job(session, job_id)
            if job is None or job.lease_token != token:
                return
            # Hold the job lock through all effects and completion: rollback on crash/failure.
            if job.kind == "import":
                job.result = await import_csv(session, job.resource, job.payload)
            else:
                job.output, job.result = await export_csv(session, job.resource)
            job.status, job.error = "succeeded", None
            job.lease_until, job.lease_token = None, None
            job.payload = ""  # successful imports no longer retain uploaded text
        logger.info("job_succeeded", job_id=str(job_id))
    except Exception as exc:
        retryable = isinstance(
            exc, (OperationalError, OSError, TimeoutError, SoftTimeLimitExceeded)
        ) or (isinstance(exc, DBAPIError) and exc.connection_invalidated)
        async with sessions() as session, session.begin():
            job = await locked_job(session, job_id)
            if job is None or job.lease_token != token:
                return
            job.error = (
                str(exc)
                if isinstance(exc, CSVError)
                else (
                    "Data conflicts with existing records"
                    if isinstance(exc, IntegrityError)
                    else "Temporary infrastructure failure"
                    if retryable
                    else "Job processing failed"
                )
            )
            job.status = "queued" if retryable and job.attempts < MAX_ATTEMPTS else "failed"
            job.next_attempt_at = utcnow() + timedelta(seconds=2**job.attempts * 5)
            if job.status == "failed":
                job.payload = ""
            job.lease_until, job.lease_token = None, None
        logger.warning(
            "job_failed", job_id=str(job_id), retryable=retryable, error_type=type(exc).__name__
        )

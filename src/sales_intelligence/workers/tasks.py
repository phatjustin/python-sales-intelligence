import asyncio
from typing import cast
from uuid import UUID

from celery.app.task import Task
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from sales_intelligence.config import get_settings
from sales_intelligence.models.entities import utcnow
from sales_intelligence.repositories.jobs import dispatchable
from sales_intelligence.services.jobs import execute
from sales_intelligence.workers.celery_app import celery_app


def worker_engine() -> AsyncEngine:
    # Celery prefork processes call asyncio.run repeatedly; never share pooled connections
    # across event loops or processes.
    return create_async_engine(get_settings().database_url, poolclass=NullPool)


async def process(job_id: str) -> None:
    entity_id = UUID(job_id)
    engine = worker_engine()
    try:
        await execute(async_sessionmaker(engine, expire_on_commit=False), entity_id)
    finally:
        await engine.dispose()


@celery_app.task(name="sales.process_job")
def process_job(job_id: str) -> None:
    asyncio.run(process(job_id))


async def pending_ids() -> list[UUID]:
    engine = worker_engine()
    try:
        async with async_sessionmaker(engine)() as session:
            return await dispatchable(session, utcnow())
    finally:
        await engine.dispose()


@celery_app.task(name="sales.dispatch")
def dispatch_jobs() -> None:
    # DB is the durable queue/outbox. Publishing duplicates is safe; failed publishing is
    # retried on the next beat tick without losing accepted requests.
    for job_id in asyncio.run(pending_ids()):
        cast(Task, process_job).delay(str(job_id))

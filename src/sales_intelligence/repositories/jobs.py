from datetime import datetime
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from sales_intelligence.models.entities import Job


async def by_key(session: AsyncSession, key: str) -> Job | None:
    return await session.scalar(select(Job).where(Job.idempotency_key == key))


async def locked_job(session: AsyncSession, job_id: UUID) -> Job | None:
    return await session.scalar(select(Job).where(Job.id == job_id).with_for_update())


async def dispatchable(session: AsyncSession, now: datetime, limit: int = 100) -> list[UUID]:
    return list(
        await session.scalars(
            select(Job.id)
            .where(
                or_(
                    (Job.status == "queued") & (Job.next_attempt_at <= now),
                    (Job.status == "running")
                    & or_(Job.lease_until.is_(None), Job.lease_until <= now),
                )
            )
            .order_by(Job.next_attempt_at, Job.id)
            .limit(limit)
        )
    )

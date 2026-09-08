from datetime import UTC, date, datetime, time
from decimal import Decimal
from uuid import UUID

from sqlalchemy import Date, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sales_intelligence.models.entities import Activity, Opportunity
from sales_intelligence.schemas.domain import (
    ActivitySummary,
    EngagementPoint,
    PipelineRead,
    PipelineStage,
)
from sales_intelligence.services.crm import CRMService


async def pipeline(session: AsyncSession, owner: str | None = None) -> PipelineRead:
    statement = (
        select(Opportunity.stage, func.count(), func.sum(Opportunity.value))
        .group_by(Opportunity.stage)
        .order_by(Opportunity.stage)
    )
    if owner is not None:
        statement = statement.where(Opportunity.owner == owner)
    rows = (await session.execute(statement)).all()
    stages = [PipelineStage(stage=stage, count=count, value=value) for stage, count, value in rows]
    return PipelineRead(
        stages=stages,
        open_value=sum(
            (s.value for s in stages if s.stage not in {"won", "lost"}), Decimal("0.00")
        ),
    )


async def engagement(
    session: AsyncSession, start: date, end: date, opportunity_id: UUID | None = None
) -> list[EngagementPoint]:
    start_at = datetime.combine(start, time.min, UTC)
    end_at = datetime.combine(end, time.max, UTC)
    # PostgreSQL's UTC session timezone is set by deployment; date aggregation is explicit.
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        day = cast(func.timezone("UTC", Activity.occurred_at), Date)
    else:
        day = func.date(Activity.occurred_at)
    statement = (
        select(day, Activity.kind, func.count())
        .where(Activity.occurred_at.between(start_at, end_at))
        .group_by(day, Activity.kind)
        .order_by(day, Activity.kind)
    )
    if opportunity_id is not None:
        await CRMService(session, Opportunity).require(opportunity_id)
        statement = statement.where(Activity.opportunity_id == opportunity_id)
    rows = (await session.execute(statement)).all()
    return [EngagementPoint(day=d, kind=kind, count=count) for d, kind, count in rows]


async def activity_summary(session: AsyncSession, opportunity_id: UUID) -> ActivitySummary:
    await CRMService(session, Opportunity).require(opportunity_id)
    rows = (
        await session.execute(
            select(Activity.kind, func.count(), func.max(Activity.occurred_at))
            .where(Activity.opportunity_id == opportunity_id)
            .group_by(Activity.kind)
        )
    ).all()
    return ActivitySummary(
        opportunity_id=opportunity_id,
        total=sum(row[1] for row in rows),
        by_kind={row[0]: row[1] for row in rows},
        last_activity_at=max((row[2] for row in rows), default=None),
    )

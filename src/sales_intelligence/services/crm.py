import json
from uuid import UUID, uuid4

from pydantic import BaseModel
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from sales_intelligence.models.entities import Account, Activity, Entity, Opportunity, utcnow
from sales_intelligence.repositories.crm import Repository
from sales_intelligence.schemas.domain import ActivityCreate
from sales_intelligence.services.errors import DomainError, not_found


class CRMService[T: Entity]:
    def __init__(self, session: AsyncSession, model: type[T]):
        self.session = session
        self.repo = Repository(session, model)
        self.model = model

    async def require(self, entity_id: UUID, *, lock: bool = False) -> T:
        entity = await self.repo.get(entity_id, lock=lock)
        if entity is None:
            raise not_found(self.model.__tablename__)
        return entity

    async def create(self, data: BaseModel) -> T:
        values = data.model_dump()
        if "account_id" in values and await self.session.get(Account, values["account_id"]) is None:
            raise not_found("account")
        entity = await self.repo.add(values)
        if isinstance(entity, Opportunity):
            await self._history(entity.id, "Opportunity created", {"stage": entity.stage})
        return entity

    async def patch(self, entity_id: UUID, data: BaseModel) -> T:
        entity = await self.require(entity_id, lock=True)
        changes = data.model_dump(exclude_unset=True)
        if any(value is None and key != "expected_close_date" for key, value in changes.items()):
            raise DomainError(422, "null_not_allowed", "Only expected_close_date can be null")
        changes = {key: value for key, value in changes.items() if getattr(entity, key) != value}
        before = {key: str(getattr(entity, key)) for key in changes}
        for key, value in changes.items():
            setattr(entity, key, value)
        if isinstance(entity, Opportunity) and changes:
            await self._history(
                entity.id,
                "Opportunity updated",
                {
                    "before": before,
                    "after": {k: str(v) for k, v in changes.items()},
                },
            )
        await self.session.flush()
        return entity

    async def delete(self, entity_id: UUID) -> None:
        entity = await self.require(entity_id, lock=True)
        if isinstance(entity, Opportunity):
            # History is owned by its opportunity; account/contact references are restrictive.
            await self.session.execute(delete(Activity).where(Activity.opportunity_id == entity.id))
        await self.session.delete(entity)
        await self.session.flush()

    async def _history(self, opportunity_id: UUID, subject: str, detail: dict[str, object]) -> None:
        self.session.add(
            Activity(
                opportunity_id=opportunity_id,
                kind="crm_event",
                subject=subject,
                body=json.dumps(detail),
                occurred_at=utcnow(),
                external_id=f"internal:{uuid4()}",
            )
        )
        await self.session.flush()


async def ingest(session: AsyncSession, data: ActivityCreate) -> Activity:
    if data.external_id.startswith("internal:"):
        raise DomainError(422, "reserved_source", "The internal: external ID prefix is reserved")
    lookup = select(Activity).where(Activity.external_id == data.external_id)
    existing = await session.scalar(lookup)
    if existing is not None:
        return check_activity_replay(existing, data)
    if await session.get(Opportunity, data.opportunity_id) is None:
        raise not_found("opportunity")
    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        statement = postgres_insert(Activity).values(**data.model_dump())
    elif dialect == "sqlite":
        statement = sqlite_insert(Activity).values(**data.model_dump())
    else:
        return await Repository(session, Activity).add(data.model_dump())
    inserted = await session.scalar(
        statement.on_conflict_do_nothing(index_elements=[Activity.external_id]).returning(Activity)
    )
    if inserted is not None:
        return inserted
    existing = (await session.scalars(lookup)).one()
    return check_activity_replay(existing, data)


def check_activity_replay(existing: Activity, data: ActivityCreate) -> Activity:
    if ActivityCreate.model_validate(existing) != data:
        raise DomainError(409, "idempotency_conflict", "External ID has different content")
    return existing

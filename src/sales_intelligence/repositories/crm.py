from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sales_intelligence.models.entities import Entity


class Repository[T: Entity]:
    def __init__(self, session: AsyncSession, model: type[T]):
        self.session = session
        self.model = model

    async def get(self, entity_id: UUID, *, lock: bool = False) -> T | None:
        statement = select(self.model).where(self.model.id == entity_id)
        if lock:
            statement = statement.with_for_update()
        return await self.session.scalar(statement)

    async def page(self, limit: int, offset: int, **filters: object) -> tuple[list[T], int]:
        conditions = [
            getattr(self.model, key) == value for key, value in filters.items() if value is not None
        ]
        total = await self.session.scalar(
            select(func.count()).select_from(self.model).where(*conditions)
        )
        items = await self.session.scalars(
            select(self.model)
            .where(*conditions)
            .order_by(self.model.created_at, self.model.id)
            .limit(limit)
            .offset(offset)
        )
        return list(items), total or 0

    async def add(self, values: dict[str, object]) -> T:
        entity = self.model(**values)
        self.session.add(entity)
        await self.session.flush()
        return entity

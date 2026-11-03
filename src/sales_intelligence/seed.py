"""Insert synthetic records without overwriting edits. Run after Alembic migrations."""

import asyncio
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy.ext.asyncio import AsyncSession

from sales_intelligence.db import engine, session_factory
from sales_intelligence.models.entities import Account, Activity, Contact, Opportunity, Stage


def seed_id(resource: str, index: int) -> UUID:
    return uuid5(NAMESPACE_URL, f"https://seed.sales.example/{resource}/{index}")


async def seed(session: AsyncSession, count: int = 120) -> None:
    industries = ["Manufacturing", "Logistics", "Software", "Energy", "Retail", "Healthcare"]
    first_names = ["Avery", "Jordan", "Morgan", "Riley", "Cameron", "Taylor"]
    products = ["Revenue Insights", "Workflow Automation", "Enterprise Analytics"]
    stages = list(Stage)
    titles = ["VP of Sales", "Head of Operations", "CFO"]
    activity_kinds = ["email", "meeting", "crm_event"]
    subjects = ["Discovery follow-up", "Product demo", "Budget confirmed", "Proposal review"]
    for i in range(count):
        account_id = seed_id("accounts", i)
        contact_id = seed_id("contacts", i)
        opportunity_id = seed_id("opportunities", i)
        if await session.get(Account, account_id) is None:
            session.add(
                Account(
                    id=account_id,
                    name=f"{industries[i % len(industries)]} Labs {i + 1:03}",
                    domain=f"company-{i + 1:03}.example",
                    industry=industries[i % len(industries)],
                    employee_count=25 + (i * 137) % 5000,
                )
            )
        await session.flush()
        if await session.get(Contact, contact_id) is None:
            session.add(
                Contact(
                    id=contact_id,
                    account_id=account_id,
                    name=f"{first_names[i % len(first_names)]} Demo {i + 1:03}",
                    email=f"buyer@company-{i + 1:03}.example",
                    title=titles[i % len(titles)],
                )
            )
        if await session.get(Opportunity, opportunity_id) is None:
            session.add(
                Opportunity(
                    id=opportunity_id,
                    account_id=account_id,
                    name=f"{products[i % len(products)]} — Team {i + 1:03}",
                    stage=stages[i % len(stages)].value,
                    value=Decimal(5000 + (i * 7919) % 245000),
                    owner=f"seller-{i % 8 + 1}@sales.example",
                    expected_close_date=date(2027, 1, 1) + timedelta(days=i % 90),
                )
            )
        await session.flush()
        for j in range(4):
            n = i * 4 + j
            activity_id = seed_id("activities", n)
            if await session.get(Activity, activity_id) is None:
                session.add(
                    Activity(
                        id=activity_id,
                        opportunity_id=opportunity_id,
                        kind=activity_kinds[j % len(activity_kinds)],
                        subject=subjects[j],
                        body="Synthetic buyer discussed timeline, budget and next steps.",
                        occurred_at=datetime(2026, 11, 1, 12, tzinfo=UTC)
                        - timedelta(days=i % 30 - j),
                        external_id=f"seed-event-{n}",
                    )
                )
    await session.flush()


async def main() -> None:
    try:
        async with session_factory() as session, session.begin():
            await seed(session)
        print("Synthetic seed ready: 120 accounts, contacts, opportunities and 480 activities.")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())

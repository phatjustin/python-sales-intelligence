"""Real PostgreSQL/Redis checks. Only run against an isolated *_test database."""

import asyncio
import os
import subprocess
import sys
from collections.abc import AsyncIterator
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from redis.asyncio import Redis
from sqlalchemy import delete, func, select
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from sales_intelligence.api.app import create_app
from sales_intelligence.db import Base, get_session
from sales_intelligence.models.entities import Account, Job, Opportunity, utcnow
from sales_intelligence.services.jobs import claim, execute, submit

pytestmark = pytest.mark.integration


@pytest.fixture
async def postgres_sessions() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL is unset")
    parsed = make_url(url)
    assert parsed.drivername == "postgresql+asyncpg"
    assert parsed.database and parsed.database.endswith("_test"), "Use a disposable *_test database"
    migration_env = {
        key: os.environ[key] for key in ("PATH", "PYTHONPATH", "SYSTEMROOT") if key in os.environ
    }
    migration_env.update(DATABASE_URL=url, ENVIRONMENT="test", AI_PROVIDER="mock")
    for args in (("upgrade", "head"), ("check",)):
        result = await asyncio.to_thread(
            subprocess.run,
            [sys.executable, "-m", "alembic", *args],
            env=migration_env,
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode:
            pytest.fail(f"Alembic {' '.join(args)} failed:\n{result.stderr}", pytrace=False)
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            for table in reversed(Base.metadata.sorted_tables):
                await connection.execute(delete(table))
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


async def test_postgresql_api_transactions_and_decimal(postgres_sessions):
    app = create_app()

    async def session_override():
        async with postgres_sessions() as session, session.begin():
            yield session

    app.dependency_overrides[get_session] = session_override
    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
        payload = {
            "name": "Demo",
            "domain": "pg.example",
            "industry": "Software",
            "employee_count": 100,
        }
        created = await client.post("/api/v1/accounts", json=payload)
        assert created.status_code == 201
        assert (await client.post("/api/v1/accounts", json=payload)).status_code == 409
        opportunity = await client.post(
            "/api/v1/opportunities",
            json={
                "account_id": created.json()["id"],
                "name": "Precision",
                "value": "999999999999.99",
                "owner": "Demo Owner",
            },
        )
        assert opportunity.status_code == 201
        assert opportunity.json()["value"] == "999999999999.99"
        assert (await client.get("/api/v1/analytics/pipeline")).json()[
            "open_value"
        ] == "999999999999.99"
        assert (await client.delete(f"/api/v1/accounts/{created.json()['id']}")).status_code == 409
        today = utcnow().date()
        engagement = await client.get(f"/api/v1/analytics/engagement?start={today}&end={today}")
        assert engagement.status_code == 200 and engagement.json()[0]["count"] == 1
    async with postgres_sessions() as session:
        assert await session.scalar(select(Opportunity.value)) == Decimal("999999999999.99")


async def test_concurrent_job_submission_claim_and_recovery(postgres_sessions):
    async def create():
        async with postgres_sessions() as session, session.begin():
            job = await submit(
                session,
                "import",
                "accounts",
                "concurrent-1",
                "name,domain,industry,employee_count\nDemo,race.example,Software,20\n",
            )
            return job.id

    job_ids = await asyncio.gather(*(create() for _ in range(5)))
    assert len(set(job_ids)) == 1
    job_id = job_ids[0]
    claims = await asyncio.gather(*(claim(postgres_sessions, job_id) for _ in range(5)))
    assert sum(token is not None for token in claims) == 1
    async with postgres_sessions() as session, session.begin():
        job = await session.get(Job, job_id)
        job.lease_until = utcnow() - timedelta(seconds=1)
    await asyncio.gather(*(execute(postgres_sessions, job_id) for _ in range(5)))
    async with postgres_sessions() as session:
        job = await session.get(Job, job_id)
        assert job.status == "succeeded" and job.attempts == 2
        assert await session.scalar(select(func.count()).select_from(Account)) == 1


async def test_redis_round_trip():
    url = os.getenv("TEST_REDIS_URL")
    if not url:
        pytest.skip("TEST_REDIS_URL is unset")
    async with Redis.from_url(url) as redis:
        key = f"sales-test:{uuid4()}"
        try:
            assert await redis.execute_command("PING")
            await redis.set(key, "synthetic", ex=30)
            assert await redis.get(key) == b"synthetic"
        finally:
            await redis.delete(key)


async def test_concurrent_activity_ingest_returns_a_single_event(postgres_sessions):
    from sales_intelligence.models.entities import Activity, ActivityKind
    from sales_intelligence.schemas.domain import ActivityCreate
    from sales_intelligence.seed import seed, seed_id
    from sales_intelligence.services.crm import ingest

    async with postgres_sessions() as session, session.begin():
        await seed(session, count=1)
    event = ActivityCreate(
        opportunity_id=seed_id("opportunities", 0),
        kind=ActivityKind.meeting,
        subject="Replay from two clients",
        occurred_at=utcnow(),
        external_id="concurrent:meeting",
    )

    async def deliver():
        async with postgres_sessions() as session, session.begin():
            return (await ingest(session, event)).id

    ids = await asyncio.gather(*(deliver() for _ in range(5)))
    assert len(set(ids)) == 1
    async with postgres_sessions() as session:
        assert (
            await session.scalar(
                select(func.count())
                .select_from(Activity)
                .where(Activity.external_id == event.external_id)
            )
            == 1
        )

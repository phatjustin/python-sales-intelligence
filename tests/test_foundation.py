import pytest
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from sales_intelligence.config import Settings
from sales_intelligence.models.entities import Account, Activity, Contact, Opportunity
from sales_intelligence.seed import seed


async def test_seed_is_idempotent(sessions):
    async with sessions() as session, session.begin():
        await seed(session)
    async with sessions() as session, session.begin():
        await seed(session)
        for model, expected in [
            (Account, 120),
            (Contact, 120),
            (Opportunity, 120),
            (Activity, 480),
        ]:
            assert await session.scalar(select(func.count()).select_from(model)) == expected


async def test_database_constraints(sessions):
    async with sessions() as session, session.begin():
        session.add(
            Account(name="Demo", domain="demo.example", industry="Software", employee_count=0)
        )
        with pytest.raises(IntegrityError):
            await session.flush()


@pytest.mark.parametrize("key", [None, "", "   "])
def test_production_requires_key(key):
    with pytest.raises(ValidationError, match="API_KEY is required"):
        Settings(environment="production", api_key=key)


@pytest.mark.parametrize("key", [None, "", "   "])
def test_openai_requires_key(key):
    with pytest.raises(ValidationError, match="OPENAI_API_KEY is required"):
        Settings(ai_provider="openai", openai_api_key=key)


def test_log_levels_are_normalized():
    assert Settings(log_level="  warning ").log_level == "WARNING"


def test_unrecognized_log_level_fails_settings_validation():
    with pytest.raises(ValidationError, match="LOG_LEVEL must be"):
        Settings(log_level="INFORMATION")


async def test_seed_preserves_user_edits(sessions):
    from sales_intelligence.seed import seed_id

    async with sessions() as session, session.begin():
        await seed(session, count=1)
        account = await session.get(Account, seed_id("accounts", 0))
        assert account is not None
        account.name = "Edited by seller"
    async with sessions() as session, session.begin():
        await seed(session, count=1)
        account = await session.get(Account, seed_id("accounts", 0))
        assert account is not None
        assert account.name == "Edited by seller"

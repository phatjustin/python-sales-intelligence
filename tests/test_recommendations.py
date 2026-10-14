from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch

import pytest
from httpx import Request
from openai import APIConnectionError
from pydantic import SecretStr

from sales_intelligence.config import Settings
from sales_intelligence.schemas.domain import Recommendation
from sales_intelligence.services.errors import DomainError
from sales_intelligence.services.recommendations import MockProvider, OpenAIProvider


@pytest.mark.parametrize(
    "stage,stale,priority,keyword",
    [
        ("won", True, "low", "retrospective"),
        ("lost", False, "low", "retrospective"),
        ("proposal", True, "high", "follow-up"),
        ("negotiation", False, "high", "procurement"),
        ("qualification", False, "medium", "discovery"),
    ],
)
async def test_mock_is_deterministic(stage, stale, priority, keyword):
    provider = MockProvider()
    context = {"stage": stage, "stale": stale}
    first = await provider.recommend(context)
    assert first == await provider.recommend(context)
    assert first.priority == priority and keyword in first.action


async def test_recommendation_api_uses_history(client):
    account = (
        await client.post(
            "/api/v1/accounts",
            json={
                "name": "Demo",
                "domain": "demo.example",
                "industry": "Software",
                "employee_count": 100,
            },
        )
    ).json()
    opp = (
        await client.post(
            "/api/v1/opportunities",
            json={
                "account_id": account["id"],
                "name": "Demo deal",
                "value": "50000",
                "owner": "Seller",
            },
        )
    ).json()
    path = f"/api/v1/opportunities/{opp['id']}/recommendations"
    first = await client.post(path)
    assert first.status_code == 200 and "follow-up" in first.json()["action"]
    event = {
        "opportunity_id": opp["id"],
        "kind": "meeting",
        "subject": "Discovery",
        "external_id": "demo-1",
        "occurred_at": datetime.now(UTC).isoformat(),
    }
    assert (
        await client.post("/api/v1/activities/ingest", json={"activities": [event]})
    ).status_code == 200
    second = (await client.post(path)).json()
    assert "discovery" in second["action"] and second["history_count"] == 2
    assert second["provider"] == "mock"


async def test_openai_structured_output_and_refusal():
    settings = Settings(ai_provider="openai", openai_api_key=SecretStr("fake-test-key"))
    result = Recommendation(action="Follow up", rationale="Recent demo", priority="medium")
    with patch("sales_intelligence.services.recommendations.AsyncOpenAI") as factory:
        client = factory.return_value.__aenter__.return_value
        client.responses.parse = AsyncMock()
        client.responses.parse.return_value.output_parsed = result
        assert await OpenAIProvider(settings).recommend({"stage": "proposal"}) == result
        assert client.responses.parse.call_args.kwargs["store"] is False
        client.responses.parse.return_value.output_parsed = None
        with pytest.raises(DomainError, match="no recommendation"):
            await OpenAIProvider(settings).recommend({})
        client.responses.parse.side_effect = APIConnectionError(
            request=Request("POST", "https://example.com")
        )
        with pytest.raises(DomainError, match="temporarily unavailable"):
            await OpenAIProvider(settings).recommend({})


async def test_customer_engagement_survives_bounded_history(sessions):
    from datetime import timedelta

    from sales_intelligence.models.entities import Activity
    from sales_intelligence.seed import seed, seed_id
    from sales_intelligence.services.recommendations import recommend

    now = datetime(2026, 11, 11, tzinfo=UTC)
    async with sessions() as session, session.begin():
        await seed(session, count=1)
        oid = seed_id("opportunities", 0)
        session.add(
            Activity(
                opportunity_id=oid,
                kind="meeting",
                subject="Recent discovery",
                body="Synthetic",
                occurred_at=now - timedelta(days=1),
                external_id="recent-customer",
            )
        )
        for i in range(55):
            session.add(
                Activity(
                    opportunity_id=oid,
                    kind="crm_event",
                    subject="Owner update",
                    body="Synthetic",
                    occurred_at=now,
                    external_id=f"noise-{i}",
                )
            )
        await session.flush()
        result = await recommend(session, oid, MockProvider(), now=now)
        assert result.history_count == 50
        assert "discovery" in result.action


async def test_future_activity_is_absent_from_recommendation_context(sessions):
    from datetime import timedelta

    from sales_intelligence.models.entities import Activity
    from sales_intelligence.seed import seed, seed_id
    from sales_intelligence.services.recommendations import recommend

    now = datetime(2026, 11, 15, tzinfo=UTC)
    async with sessions() as session, session.begin():
        await seed(session, count=1)
        opportunity_id = seed_id("opportunities", 0)
        session.add(
            Activity(
                opportunity_id=opportunity_id,
                kind="meeting",
                subject="Future meeting",
                body="",
                occurred_at=now + timedelta(days=1),
                external_id="future-meeting",
            )
        )
        await session.flush()
        result = await recommend(session, opportunity_id, MockProvider(), now=now)
    assert result.history_count == 4
    assert "follow-up" in result.action


async def test_recommendation_credits_the_injected_provider(sessions, monkeypatch):
    from sales_intelligence.config import get_settings
    from sales_intelligence.seed import seed, seed_id
    from sales_intelligence.services.recommendations import recommend

    monkeypatch.setattr(get_settings(), "ai_provider", "openai")
    async with sessions() as session, session.begin():
        await seed(session, count=1)
        result = await recommend(session, seed_id("opportunities", 0), MockProvider())
    assert result.provider == "mock"

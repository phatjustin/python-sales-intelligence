from datetime import UTC, datetime
from uuid import uuid4


async def create_records(client, slug="foundry", owner="avery@sales.example"):
    account = (
        await client.post(
            "/api/v1/accounts",
            json={
                "name": "Synthetic Foundry",
                "domain": f"{slug}.example",
                "industry": "Software",
                "employee_count": 240,
            },
        )
    ).json()
    opportunity = (
        await client.post(
            "/api/v1/opportunities",
            json={
                "account_id": account["id"],
                "name": "Annual analytics",
                "value": "12345.67",
                "owner": owner,
            },
        )
    ).json()
    return account, opportunity


async def test_crud_history_and_analytics(client):
    account, opportunity = await create_records(client)
    oid = opportunity["id"]
    assert opportunity["value"] == "12345.67"
    contact = await client.post(
        "/api/v1/contacts",
        json={
            "account_id": account["id"],
            "name": "Avery Demo",
            "email": "avery@foundry.example",
            "title": "VP Sales",
        },
    )
    assert contact.status_code == 201
    assert (
        await client.patch(f"/api/v1/contacts/{contact.json()['id']}", json={"title": "CFO"})
    ).json()["title"] == "CFO"
    updated = await client.patch(f"/api/v1/opportunities/{oid}", json={"stage": "proposal"})
    assert updated.json()["stage"] == "proposal"
    history = (await client.get(f"/api/v1/opportunities/{oid}/activities")).json()
    assert history["total"] == 2
    assert "proposal" in history["items"][1]["body"]
    pipeline = (await client.get("/api/v1/analytics/pipeline")).json()
    assert pipeline["open_value"] == "12345.67"
    assert (await client.get(f"/api/v1/analytics/opportunities/{oid}/activity")).json()[
        "total"
    ] == 2
    assert (await client.delete(f"/api/v1/accounts/{account['id']}")).status_code == 409
    assert (await client.delete(f"/api/v1/opportunities/{oid}")).status_code == 204
    assert (await client.delete(f"/api/v1/contacts/{contact.json()['id']}")).status_code == 204
    assert (await client.delete(f"/api/v1/accounts/{account['id']}")).status_code == 204


async def test_validation_pagination_conflicts(client):
    account, opportunity = await create_records(client)
    assert (await client.get("/api/v1/accounts?limit=0")).status_code == 422
    assert (await client.get("/api/v1/accounts?limit=1&offset=1")).json()["items"] == []
    assert (await client.get(f"/api/v1/accounts/{uuid4()}")).status_code == 404
    assert (
        await client.patch(f"/api/v1/accounts/{account['id']}", json={"name": None})
    ).status_code == 422
    assert (
        await client.post(
            "/api/v1/accounts",
            json={
                "name": "Duplicate",
                "domain": "foundry.example",
                "industry": "Software",
                "employee_count": 1,
            },
        )
    ).status_code == 409
    assert (
        await client.patch(f"/api/v1/opportunities/{opportunity['id']}", json={"value": "-1"})
    ).status_code == 422
    assert (
        await client.get("/api/v1/analytics/engagement?start=2026-11-10&end=2026-01-01")
    ).status_code == 422


async def test_activity_ingest_idempotency_and_atomicity(client):
    _, opportunity = await create_records(client)
    event = {
        "opportunity_id": opportunity["id"],
        "kind": "email",
        "subject": "Budget",
        "body": "Synthetic buyer confirmed budget",
        "external_id": "email-1",
        "occurred_at": datetime.now(UTC).isoformat(),
    }
    first = await client.post("/api/v1/activities/ingest", json={"activities": [event]})
    assert first.status_code == 200
    second = await client.post("/api/v1/activities/ingest", json={"activities": [event]})
    assert first.json() == second.json()
    conflict = await client.post(
        "/api/v1/activities/ingest",
        json={"activities": [{**event, "external_id": "email-2"}, {**event, "body": "Different"}]},
    )
    assert conflict.status_code == 409
    summary = await client.get(f"/api/v1/analytics/opportunities/{opportunity['id']}/activity")
    assert summary.json()["total"] == 2  # creation + one email; batch rolled back
    day = datetime.now(UTC).date().isoformat()
    trends = await client.get(f"/api/v1/analytics/engagement?start={day}&end={day}")
    assert any(point["kind"] == "email" and point["count"] == 1 for point in trends.json())


async def test_engagement_includes_last_microsecond_of_latest_date(client):
    _, opportunity = await create_records(client)
    result = await client.post(
        "/api/v1/activities/ingest",
        json={
            "activities": [
                {
                    "opportunity_id": opportunity["id"],
                    "kind": "email",
                    "subject": "Budget",
                    "external_id": "email-max-date",
                    "occurred_at": "9999-12-31T23:59:59.999999Z",
                }
            ]
        },
    )
    assert result.status_code == 200
    response = await client.get(
        "/api/v1/analytics/engagement", params={"start": "9999-12-31", "end": "9999-12-31"}
    )
    assert response.status_code == 200
    assert response.json() == [{"day": "9999-12-31", "kind": "email", "count": 1}]


async def test_health_and_openapi(client):
    assert (await client.get("/")).json()["docs"] == "/docs"
    assert (await client.get("/health")).json() == {"status": "ok"}
    response = await client.get("/openapi.json")
    assert "/api/v1/opportunities" in response.json()["paths"]
    assert "X-Request-ID" in response.headers


async def test_activity_replay_accepts_equivalent_timezone_offsets(client):
    _, opportunity = await create_records(client)
    event = {
        "opportunity_id": opportunity["id"],
        "kind": "email",
        "subject": "Time zone test",
        "external_id": "tz:test",
        "occurred_at": "2026-11-12T01:05:00+05:00",
    }
    path = "/api/v1/activities/ingest"
    first = await client.post(path, json={"activities": [event]})
    event["occurred_at"] = "2026-11-11T20:05:00Z"
    second = await client.post(path, json={"activities": [event]})
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert first.json()[0]["occurred_at"] == "2026-11-11T20:05:00Z"


async def test_noop_patch_keeps_opportunity_history_and_timestamp_stable(client):
    _, opportunity = await create_records(client)
    path = f"/api/v1/opportunities/{opportunity['id']}"
    result = await client.patch(path, json={"name": opportunity["name"]})
    assert result.status_code == 200
    assert result.json()["updated_at"] == opportunity["updated_at"]
    history = await client.get(f"{path}/activities")
    assert history.json()["total"] == 1


async def test_industry_filter_scopes_account_totals_before_pagination(client):
    account, _ = await create_records(client)
    other, _ = await create_records(client, slug="service-desk")
    updated = await client.patch(f"/api/v1/accounts/{other['id']}", json={"industry": "Services"})
    assert updated.status_code == 200

    params = {"industry": "Software", "limit": 1}
    response = await client.get("/api/v1/accounts", params=params)
    assert [item["id"] for item in response.json()["items"]] == [account["id"]]
    page = await client.get("/api/v1/accounts", params={**params, "offset": 1})
    assert page.json() == {"items": [], "total": 1, "limit": 1, "offset": 1}


async def test_contact_email_filter_combines_with_account(client):
    account, _ = await create_records(client)
    other, _ = await create_records(client, slug="other")
    contact = await client.post(
        "/api/v1/contacts",
        json={
            "account_id": account["id"],
            "name": "Avery",
            "email": "a@foundry.example",
            "title": "VP",
        },
    )
    assert contact.status_code == 201
    params = {"email": "A@FOUNDRY.EXAMPLE"}
    filtered = await client.get("/api/v1/contacts", params=params)
    assert [item["id"] for item in filtered.json()["items"]] == [contact.json()["id"]]
    excluded = await client.get("/api/v1/contacts", params={**params, "account_id": other["id"]})
    assert excluded.json()["total"] == 0


async def test_opportunity_history_filter_and_unknown_kind(client):
    _, opportunity = await create_records(client)
    path = f"/api/v1/opportunities/{opportunity['id']}/activities"
    crm_events = await client.get(path, params={"kind": "crm_event"})
    assert crm_events.json()["total"] == 1
    meetings = await client.get(path, params={"kind": "meeting"})
    assert meetings.json()["total"] == 0
    invalid = await client.get(path, params={"kind": "unknown"})
    assert invalid.status_code == 422


async def test_owner_pipeline_excludes_other_sellers_and_closed_value(client):
    _, opportunity = await create_records(client, owner="Avery")
    await create_records(client, slug="other-seller", owner="Jordan")
    result = await client.patch(f"/api/v1/opportunities/{opportunity['id']}", json={"stage": "won"})
    assert result.status_code == 200
    pipeline = await client.get("/api/v1/analytics/pipeline", params={"owner": "Avery"})
    assert pipeline.json() == {
        "currency": "USD",
        "open_value": "0.00",
        "stages": [{"stage": "won", "count": 1, "value": "12345.67"}],
    }


async def test_engagement_filter_selects_only_one_opportunity(client):
    _, opportunity = await create_records(client)
    await create_records(client, slug="other-engagement")
    day = opportunity["created_at"].split("T")[0]
    params = {"start": day, "end": day, "opportunity_id": opportunity["id"]}
    response = await client.get("/api/v1/analytics/engagement", params=params)
    assert response.json() == [{"day": day, "kind": "crm_event", "count": 1}]
    missing = await client.get(
        "/api/v1/analytics/engagement", params={**params, "opportunity_id": str(uuid4())}
    )
    assert missing.status_code == 404


async def test_activity_ingest_reserves_internal_audit_event_ids(client):
    _, opportunity = await create_records(client)
    event = {
        "opportunity_id": opportunity["id"],
        "kind": "crm_event",
        "subject": "Reserved prefix",
        "external_id": "internal:sample",
        "occurred_at": "2026-11-11T20:05:00Z",
    }
    response = await client.post("/api/v1/activities/ingest", json={"activities": [event]})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "reserved_source"


async def test_expected_close_date_can_be_set_and_cleared(client):
    _, opportunity = await create_records(client)
    path = f"/api/v1/opportunities/{opportunity['id']}"
    dated = await client.patch(path, json={"expected_close_date": "2027-01-08"})
    assert dated.json()["expected_close_date"] == "2027-01-08"
    cleared = await client.patch(path, json={"expected_close_date": None})
    assert cleared.json()["expected_close_date"] is None
    assert cleared.json()["name"] == opportunity["name"]


async def test_engagement_range_counts_both_boundary_days(client):
    base = "/api/v1/analytics/engagement"
    allowed = await client.get(base, params={"start": "2024-01-01", "end": "2024-12-31"})
    assert allowed.status_code == 200
    oversized = await client.get(base, params={"start": "2024-01-01", "end": "2025-01-01"})
    assert oversized.status_code == 422
    assert oversized.json()["error"]["code"] == "invalid_range"


async def test_activity_summary_counts_each_kind_and_latest_timestamp(client):
    _, opportunity = await create_records(client)
    last = "2099-01-01T00:00:00Z"
    event = {
        "opportunity_id": opportunity["id"],
        "kind": "email",
        "subject": "Summary check",
        "external_id": "summary-last",
        "occurred_at": last,
    }
    assert (
        await client.post("/api/v1/activities/ingest", json={"activities": [event]})
    ).status_code == 200
    response = await client.get(f"/api/v1/analytics/opportunities/{opportunity['id']}/activity")
    assert response.json()["by_kind"] == {"crm_event": 1, "email": 1}
    assert response.json()["last_activity_at"] == last

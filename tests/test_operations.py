from uuid import UUID

from pydantic import SecretStr

from sales_intelligence.config import get_settings


async def test_api_key_gate(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "api_key", SecretStr("local-test-only"))
    assert (await client.get("/api/v1/accounts")).status_code == 401
    assert (await client.get("/api/v1/accounts", headers={"X-API-Key": "wrong"})).status_code == 401
    assert (
        await client.get("/api/v1/accounts", headers={b"X-API-Key": b"wrong-\xe9"})
    ).status_code == 401
    assert (
        await client.get("/api/v1/accounts", headers={"X-API-Key": "local-test-only"})
    ).status_code == 200
    assert (await client.get("/health")).status_code == 200


async def test_streamed_payload_limit(client):
    async def body():
        yield b'{"payload":"'
        yield b"x" * 1_500_000
        yield b"x" * 600_000
        yield b'"}'

    response = await client.post(
        "/api/v1/jobs/imports", content=body(), headers={"Content-Type": "application/json"}
    )
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "payload_too_large"


async def test_error_contract_and_request_id(client):
    response = await client.get("/not-a-route", headers={"X-Request-ID": "untrusted"})
    assert response.status_code == 404 and response.json()["error"]["code"] == "http_error"
    assert UUID(response.headers["X-Request-ID"])
    response = await client.post("/api/v1/accounts", json={"private_input": "do-not-echo-this"})
    assert response.status_code == 422 and "do-not-echo-this" not in response.text
    schema = (await client.get("/openapi.json")).json()
    error_schema = schema["paths"]["/api/v1/accounts"]["post"]["responses"]["422"]["content"][
        "application/json"
    ]["schema"]
    assert error_schema["$ref"].endswith("ErrorRead")


async def test_readiness_fails_without_migrations(client):
    response = await client.get("/ready")
    assert response.status_code == 503 and response.json()["error"]["code"] == "not_ready"


async def test_cors_for_future_frontend(client):
    response = await client.options(
        "/api/v1/accounts",
        headers={
            "Origin": "http://localhost:3000",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Content-Type,Idempotency-Key",
        },
    )
    assert response.status_code == 200
    assert response.headers["Access-Control-Allow-Origin"] == "http://localhost:3000"


async def test_valid_request_id_is_echoed(client):
    request_id = "a91214fe-628d-4668-97ed-9d61e3f1625a"
    result = await client.get("/health", headers={"X-Request-ID": request_id})
    assert result.headers["x-request-id"] == request_id


async def test_disconnected_request_is_not_replayed():
    from unittest.mock import AsyncMock

    from sales_intelligence.api.app import BodyLimit

    upstream = AsyncMock()
    receive = AsyncMock(
        side_effect=[
            {"type": "http.request", "body": b"partial", "more_body": True},
            {"type": "http.disconnect"},
        ]
    )
    send = AsyncMock()
    await BodyLimit(upstream)({"type": "http"}, receive, send)
    upstream.assert_not_awaited()
    send.assert_not_awaited()


async def test_authenticated_route_describes_its_header_in_openapi(client):
    response = await client.get("/openapi.json")
    schema = response.json()
    requirements = schema["paths"]["/api/v1/accounts"]["get"]["security"]
    assert requirements
    scheme = next(iter(requirements[0]))
    assert schema["components"]["securitySchemes"][scheme] == {
        "type": "apiKey",
        "in": "header",
        "name": "X-API-Key",
    }
    assert "security" not in schema["paths"]["/health"]["get"]

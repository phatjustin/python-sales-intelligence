from datetime import timedelta
from typing import cast
from unittest.mock import patch

import pytest
from celery.app.task import Task
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError

from sales_intelligence.models.entities import Account, Job, utcnow
from sales_intelligence.repositories.jobs import dispatchable
from sales_intelligence.services import csv_processing
from sales_intelligence.services.jobs import MAX_ATTEMPTS, claim, execute, submit

CSV = "name,domain,industry,employee_count\nDemo Foundry,foundry.example,Manufacturing,250\n"


async def new_job(sessions, kind="import", key="test-job", payload=CSV):
    async with sessions() as session, session.begin():
        job = await submit(session, kind, "accounts", key, payload if kind == "import" else "")
        return job.id


async def test_import_and_duplicate_delivery(sessions):
    job_id = await new_job(sessions)
    await execute(sessions, job_id)
    await execute(sessions, job_id)
    async with sessions() as session:
        job = await session.get(Job, job_id)
        assert job.status == "succeeded"
        assert job.attempts == 1
        assert job.payload == ""
        assert job.result == {"processed_rows": 1}
        assert await session.scalar(select(func.count()).select_from(Account)) == 1


@pytest.mark.parametrize(
    "payload,reason",
    [
        (
            "name,domain,industry,employee_count\nDemo,demo.example,Software,100\nBad,bad.example,Software,-1\n",
            "Row 3",
        ),
        ("name,name\nA,B", "column"),
        ("unknown\nvalue", "column"),
        ("name,domain,industry\nDemo,demo.example,Software\n", "column"),
        ("name,domain,industry,employee_count\n", "at least one"),
        ("name,domain,industry,employee_count\nA,a.example,Software,20,extra", "column count"),
    ],
)
async def test_invalid_import_rolls_back_all_rows(sessions, payload, reason):
    job_id = await new_job(sessions, payload=payload)
    await execute(sessions, job_id)
    async with sessions() as session:
        job = await session.get(Job, job_id)
        assert job.status == "failed"
        assert reason in job.error
        assert await session.scalar(select(func.count()).select_from(Account)) == 0


async def test_transient_retry_and_attempt_limit(sessions):
    job_id = await new_job(sessions)
    failure = OperationalError("SELECT", {}, OSError("database unavailable"))
    with patch("sales_intelligence.services.jobs.import_csv", side_effect=failure):
        for attempt in range(1, MAX_ATTEMPTS + 1):
            await execute(sessions, job_id)
            async with sessions() as session, session.begin():
                job = await session.get(Job, job_id)
                assert job.attempts == attempt
                assert job.status == ("queued" if attempt < MAX_ATTEMPTS else "failed")
                assert "SELECT" not in job.error
                if job.status == "queued":
                    assert job.payload == CSV
                    assert job.next_attempt_at > utcnow()
                    job.next_attempt_at = utcnow() - timedelta(seconds=1)


async def test_lease_and_crash_recovery(sessions):
    job_id = await new_job(sessions)
    token = await claim(sessions, job_id)
    assert token is not None
    assert await claim(sessions, job_id) is None
    async with sessions() as session, session.begin():
        job = await session.get(Job, job_id)
        job.lease_until = utcnow() - timedelta(seconds=1)
    async with sessions() as session:
        assert job_id in await dispatchable(session, utcnow())
    await execute(sessions, job_id)
    async with sessions() as session:
        job = await session.get(Job, job_id)
        assert job.status == "succeeded" and job.attempts == 2


async def test_export_escapes_spreadsheet_formulas(sessions):
    async with sessions() as session, session.begin():
        session.add(
            Account(
                name=" =HYPERLINK(1)", domain="demo.example", industry="Software", employee_count=20
            )
        )
    job_id = await new_job(sessions, kind="export")
    await execute(sessions, job_id)
    async with sessions() as session:
        job = await session.get(Job, job_id)
        assert job.status == "succeeded"
        assert "' =HYPERLINK(1)" in job.output
        assert job.result == {"processed_rows": 1}


async def test_export_counts_unicode_output_in_bytes(sessions, monkeypatch):
    async with sessions() as session, session.begin():
        session.add(Account(name="Café", domain="cafe.example", industry="Food", employee_count=20))
        await session.flush()
        output, _ = await csv_processing.export_csv(session, "accounts")
        monkeypatch.setattr(csv_processing, "MAX_EXPORT_BYTES", len(output.encode("utf-8")))
        accepted, _ = await csv_processing.export_csv(session, "accounts")
        assert accepted == output

        monkeypatch.setattr(csv_processing, "MAX_EXPORT_BYTES", len(output))
        with pytest.raises(csv_processing.CSVError, match="Export exceeds 10 MB"):
            await csv_processing.export_csv(session, "accounts")


async def test_job_http_idempotency_and_download(client, sessions):
    body = {"resource": "accounts", "csv_data": CSV}
    first = await client.post(
        "/api/v1/jobs/imports", json=body, headers={"Idempotency-Key": "import-1"}
    )
    assert first.status_code == 202
    repeat = await client.post(
        "/api/v1/jobs/imports", json=body, headers={"Idempotency-Key": "import-1"}
    )
    assert first.json()["id"] == repeat.json()["id"]
    conflict = await client.post(
        "/api/v1/jobs/imports",
        json={**body, "csv_data": CSV + "\n"},
        headers={"Idempotency-Key": "import-1"},
    )
    assert conflict.status_code == 409
    assert (await client.post("/api/v1/jobs/imports", json=body)).status_code == 422
    from uuid import UUID

    await execute(sessions, UUID(first.json()["id"]))
    assert (await client.get(f"/api/v1/jobs/{first.json()['id']}")).json()["status"] == "succeeded"
    exported = await client.post(
        "/api/v1/jobs/exports",
        json={"resource": "accounts"},
        headers={"Idempotency-Key": "export-1"},
    )
    jid = exported.json()["id"]
    assert (await client.get(f"/api/v1/jobs/{jid}/download")).status_code == 409
    await execute(sessions, UUID(jid))
    download = await client.get(f"/api/v1/jobs/{jid}/download")
    assert download.status_code == 200
    assert "Demo Foundry" in download.text
    assert download.headers["content-type"].startswith("text/csv")
    assert download.headers["cache-control"] == "no-store"
    schema = (await client.get("/openapi.json")).json()
    responses = schema["paths"]["/api/v1/jobs/{job_id}/download"]["get"]["responses"]
    assert responses["200"]["content"] == {"text/csv": {"schema": {"type": "string"}}}


async def test_worker_task_calls_async_processor():
    from unittest.mock import AsyncMock

    from sales_intelligence.workers.tasks import process_job

    with patch("sales_intelligence.workers.tasks.process", new_callable=AsyncMock) as mocked:
        # This test is sync at the worker boundary: run it on a thread outside pytest's loop.
        import asyncio

        await asyncio.to_thread(cast(Task, process_job).run, "test-id")
        mocked.assert_awaited_once_with("test-id")


async def test_exhausted_crash_lease_becomes_terminal(sessions):
    job_id = await new_job(sessions)
    async with sessions() as session, session.begin():
        job = await session.get(Job, job_id)
        job.attempts, job.status = MAX_ATTEMPTS, "running"
        job.lease_until = utcnow() - timedelta(seconds=1)
    assert await claim(sessions, job_id) is None
    async with sessions() as session:
        assert (await session.get(Job, job_id)).status == "failed"


async def test_soft_timeout_is_retried(sessions):
    from billiard.exceptions import SoftTimeLimitExceeded

    job_id = await new_job(sessions)
    with patch("sales_intelligence.services.jobs.import_csv", side_effect=SoftTimeLimitExceeded):
        await execute(sessions, job_id)
    async with sessions() as session:
        job = await session.get(Job, job_id)
        assert job.status == "queued" and job.attempts == 1


async def test_csv_imports_all_related_resources(sessions):
    from sales_intelligence.models.entities import Activity, Contact, Opportunity

    account_job = await new_job(sessions)
    await execute(sessions, account_job)
    async with sessions() as session:
        account_id = await session.scalar(select(Account.id))

    async def run_import(resource, key, payload):
        async with sessions() as session, session.begin():
            job = await submit(session, "import", resource, key, payload)
            jid = job.id
        await execute(sessions, jid)
        async with sessions() as session:
            assert (await session.get(Job, jid)).status == "succeeded"

    await run_import(
        "contacts",
        "contact-import",
        f"account_id,name,email,title\n{account_id},Avery Demo,avery@foundry.example,CFO\n",
    )
    await run_import(
        "opportunities",
        "opportunity-import",
        "account_id,name,value,owner,expected_close_date\n"
        f"{account_id},Enterprise rollout,24000.50,Demo Seller,\n",
    )
    async with sessions() as session:
        opportunity = await session.scalar(select(Opportunity))
        oid = opportunity.id
        assert opportunity.expected_close_date is None
        assert await session.scalar(select(func.count()).select_from(Contact)) == 1
    event_csv = "opportunity_id,kind,subject,occurred_at,external_id\n" + (
        f"{oid},email,Confirm budget,2026-11-11T12:00:00Z,mail:csv-1\n"
    )
    await run_import("activities", "activity-import-1", event_csv)
    await run_import("activities", "activity-import-2", event_csv)
    async with sessions() as session:
        assert await session.scalar(select(func.count()).select_from(Activity)) == 2


async def test_duplicate_import_fails_with_sanitized_error(sessions):
    await execute(sessions, await new_job(sessions, key="original"))
    duplicate = await new_job(sessions, key="duplicate")
    await execute(sessions, duplicate)
    async with sessions() as session:
        job = await session.get(Job, duplicate)
        assert job.status == "failed" and job.attempts == 1
        assert job.error == "Data conflicts with existing records"
        assert await session.scalar(select(func.count()).select_from(Account)) == 1


async def test_rolled_back_job_submission_is_not_visible(sessions):
    async with sessions() as session:
        job = await submit(session, "export", "accounts", "rolled-back")
        job_id = job.id
        await session.rollback()
    async with sessions() as session:
        assert await session.get(Job, job_id) is None


async def test_terminal_import_failure_discards_uploaded_csv(sessions):
    job_id = await new_job(
        sessions, payload="name,domain,industry,employee_count\nA,a.example,Bad,no"
    )
    await execute(sessions, job_id)
    async with sessions() as session:
        job = await session.get(Job, job_id)
        assert job.status == "failed"
        assert job.payload == ""
        assert job.error == "Row 2: validation_error"


async def test_import_accepts_a_utf8_bom_and_quoted_csv(sessions):
    payload = (
        '\ufeffname,domain,industry,employee_count\r\n"Demo, Inc.",demo.example,Software,20\r\n'
    )
    job_id = await new_job(sessions, payload=payload)
    await execute(sessions, job_id)
    async with sessions() as session:
        account = await session.scalar(select(Account))
        assert account is not None
        assert account.name == "Demo, Inc."


async def test_import_size_limit_measures_encoded_bytes(client, monkeypatch):
    from sales_intelligence.api import jobs

    monkeypatch.setattr(jobs, "MAX_IMPORT_BYTES", 4)
    response = await client.post(
        "/api/v1/jobs/imports",
        json={"resource": "accounts", "csv_data": "ééé"},
        headers={"Idempotency-Key": "oversize"},
    )
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "payload_too_large"


async def test_import_rejects_nul_before_creating_a_job(client, sessions):
    result = await client.post(
        "/api/v1/jobs/imports",
        json={"resource": "accounts", "csv_data": CSV + "\x00"},
        headers={"Idempotency-Key": "nul-csv"},
    )
    assert result.status_code == 422
    assert result.json()["error"]["code"] == "invalid_csv"
    async with sessions() as session:
        assert await session.scalar(select(func.count()).select_from(Job)) == 0


async def test_running_job_with_missing_lease_is_dispatched(sessions):
    job_id = await new_job(sessions)
    async with sessions() as session, session.begin():
        job = await session.get(Job, job_id)
        job.status = "running"
        assert await dispatchable(session, utcnow()) == [job_id]


async def test_export_idempotency_key_cannot_be_reused_for_an_import(client):
    headers = {"Idempotency-Key": "one-operation"}
    exported = await client.post(
        "/api/v1/jobs/exports", json={"resource": "accounts"}, headers=headers
    )
    assert exported.status_code == 202
    imported = await client.post(
        "/api/v1/jobs/imports", json={"resource": "accounts", "csv_data": CSV}, headers=headers
    )
    assert imported.status_code == 409
    assert imported.json()["error"]["code"] == "idempotency_conflict"

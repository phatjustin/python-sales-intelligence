"""Smoke check a running Compose stack, including actual Celery import/export dispatch."""

import csv
import io
import os
import time
from uuid import uuid4

import httpx


def wait_for_job(client: httpx.Client, job_id: str) -> dict[str, object]:
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        response = client.get(f"/api/v1/jobs/{job_id}")
        response.raise_for_status()
        job = response.json()
        if job["status"] == "failed":
            raise RuntimeError(f"Background job {job_id} failed: {job['error']}")
        if job["status"] == "succeeded":
            return job
        time.sleep(1)
    raise TimeoutError(f"Celery job {job_id} did not complete within 90 seconds")


def main() -> None:
    headers = {"X-API-Key": os.environ["API_KEY"]} if os.getenv("API_KEY") else {}
    base_url = os.getenv("SMOKE_BASE_URL", "http://localhost:8000")
    with httpx.Client(base_url=base_url, timeout=25, headers=headers) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/ready").status_code == 200
        assert client.get("/docs").status_code == 200
        accounts = client.get("/api/v1/accounts")
        accounts.raise_for_status()
        assert accounts.json()["total"] >= 120
        opportunity_page = client.get("/api/v1/opportunities")
        opportunity_page.raise_for_status()
        opportunities = opportunity_page.json()
        assert opportunities["total"] >= 120
        oid = opportunities["items"][0]["id"]
        recommendation = client.post(f"/api/v1/opportunities/{oid}/recommendations")
        recommendation.raise_for_status()
        assert recommendation.json()["action"]
        unique = uuid4().hex
        domain = f"{unique}.example"
        csv_data = f"name,domain,industry,employee_count\nSmoke Demo,{domain},Software,30\n"
        payload = {"resource": "accounts", "csv_data": csv_data}
        imported = client.post(
            "/api/v1/jobs/imports",
            json=payload,
            headers={"Idempotency-Key": f"smoke-import-{unique}"},
        )
        imported.raise_for_status()
        repeated = client.post(
            "/api/v1/jobs/imports",
            json=payload,
            headers={"Idempotency-Key": f"smoke-import-{unique}"},
        )
        assert repeated.json()["id"] == imported.json()["id"]
        assert wait_for_job(client, imported.json()["id"])["result"] == {"processed_rows": 1}
        exported = client.post(
            "/api/v1/jobs/exports",
            json={"resource": "accounts"},
            headers={"Idempotency-Key": f"smoke-export-{unique}"},
        )
        exported.raise_for_status()
        wait_for_job(client, exported.json()["id"])
        download = client.get(f"/api/v1/jobs/{exported.json()['id']}/download")
        download.raise_for_status()
        records = csv.DictReader(io.StringIO(download.text, newline=""))
        account = next((row for row in records if row["domain"] == domain), None)
        assert account is not None, "Export did not include the imported smoke account"
        assert client.delete(f"/api/v1/accounts/{account['id']}").status_code == 204
        print("Compose smoke passed: health, readiness, seed, AI, Celery import/export and replay.")


if __name__ == "__main__":
    main()

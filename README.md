# AI Sales Intelligence Platform

A Python 3.14 backend for a synthetic sales CRM with advisory AI recommendations, durable CSV
jobs, and pipeline analytics. FastAPI · Pydantic v2 · async SQLAlchemy 2 · Alembic · PostgreSQL ·
Redis · Celery · OpenAI SDK · OpenTelemetry. MIT licensed. No frontend or paid service is required.

## Start with Docker

Requirements: Docker Desktop/Engine with Compose v2, available ports 8000, 5432 and 6379.

```bash
cp .env.example .env
docker compose up --build -d --wait api worker beat
docker compose exec -T api python -m sales_intelligence.seed
curl http://localhost:8000/ready
```

- API: <http://localhost:8000>
- Swagger: <http://localhost:8000/docs>
- OpenAPI contract: <http://localhost:8000/openapi.json>
- ReDoc: <http://localhost:8000/redoc>

The API root returns service discovery links. Application data starts at `/api/v1/accounts`.
Compose runs migrations before starting the API, worker, and beat scheduler. The seed command
inserts 120 fictional accounts, 120 contacts, 120 opportunities, and 480 activities. It uses
stable UUIDs and reserved `.example` domains; rerunning it preserves existing records and edits.
Run seed commands sequentially. All supplied names and interactions are synthetic.

If PostgreSQL already uses port 5432, set `POSTGRES_PORT=15432` and update the port in
`DATABASE_URL` in `.env` before startup. Redis's host port is similarly configurable with
`REDIS_PORT`; update `REDIS_URL` for host commands. Container service URLs are set by Compose.

```bash
docker compose logs -f api worker beat
docker compose ps
docker compose down
```

`down` preserves named volumes. Back up any data you wish to retain before removing volumes.
When changing application code, rerun `docker compose up --build -d --wait api worker beat`.

## Develop with uv

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and Python 3.14, then:

```bash
uv sync --frozen --all-groups
cp .env.example .env  # only if you have not already configured it
docker compose up -d postgres redis
uv run alembic upgrade head
uv run python -m sales_intelligence.seed
uv run uvicorn sales_intelligence.api.app:app --reload --host 127.0.0.1 --port 8000
```

In separate terminals:

```bash
uv run celery -A sales_intelligence.workers.celery_app:celery_app worker --loglevel=INFO --concurrency=2
uv run celery -A sales_intelligence.workers.celery_app:celery_app beat --loglevel=INFO --schedule=/tmp/sales-celerybeat
```

Use either container processes or host processes for the API, worker and beat, avoiding duplicate
API ports and beat schedulers. `uv.lock` pins resolved dependencies; `uv sync --frozen` reproduces
the environment. Python 3.14 is required by project metadata and the container image.

## API contracts

Application endpoints are under `/api/v1`. UUID IDs, UTC timestamps and decimal money strings
are shared frontend contracts. Lists return `{items, total, limit, offset}` with `limit` 1–100
and nonnegative `offset`. Inputs reject unknown fields. PATCH accepts supplied fields only;
send `"expected_close_date": null` to clear an opportunity's close date. Other PATCH fields
must have a value when supplied. Money is USD throughout.

| Method | Path | Behavior |
| --- | --- | --- |
| GET, POST | `/accounts`, `/contacts`, `/opportunities` | Paginated list or create |
| GET, PATCH, DELETE | `/accounts/{id}`, `/contacts/{id}`, `/opportunities/{id}` | Read, update, delete |
| GET | `/opportunities/{id}/activities` | Paginated history, optionally filtered by `kind` |
| POST | `/activities/ingest` | Atomic batch of emails, meetings, CRM events |
| POST | `/opportunities/{id}/recommendations` | Next Best Action from bounded history |
| POST | `/jobs/imports` | Accept CSV import; requires `Idempotency-Key` |
| POST | `/jobs/exports` | Accept export; requires `Idempotency-Key` |
| GET | `/jobs/{id}` | Queued/running/succeeded/failed status, attempts and result |
| GET | `/jobs/{id}/download` | Download completed export as CSV |
| GET | `/analytics/pipeline` | Counts and value by stage and open pipeline total, optionally scoped by `owner` |
| GET | `/analytics/engagement?start=2026-10-01&end=2026-11-30` | Daily UTC counts by kind, optionally scoped by `opportunity_id` |
| GET | `/analytics/opportunities/{id}/activity` | Counts and most recent activity |
| GET | `/health`, `/ready` (no prefix) | Liveness and dependency readiness |

Accounts support an exact `industry` filter. Contacts accept `account_id` and exact `email`
filters. Email lookup is case-insensitive. Opportunities accept `account_id`, `stage`, and
`owner`. List totals reflect filters before pagination.
Stages: `prospecting`, `qualification`, `proposal`, `negotiation`, `won`, `lost`. Opportunity
creation and updates that change a value add CRM history atomically. Delete contacts/opportunities before their
account; deleting an opportunity removes its history.

Engagement includes both UTC dates in a range of up to 366 calendar days. The scoped report
returns 404 when its opportunity does not exist. Pipeline open value excludes won and lost
opportunities, which still appear in the stage breakdown.

```bash
curl -X POST http://localhost:8000/api/v1/accounts \
  -H 'Content-Type: application/json' \
  -d '{"name":"Demo Foundry","domain":"demo-foundry.example","industry":"Manufacturing","employee_count":250}'

curl -X POST http://localhost:8000/api/v1/jobs/imports \
  -H 'Content-Type: application/json' -H 'Idempotency-Key: demo-import-1' \
  -d '{"resource":"accounts","csv_data":"name,domain,industry,employee_count\nSynthetic North,north.example,Software,180\n"}'
```

Poll the returned job ID at `/api/v1/jobs/{id}`. Dispatch normally starts within about ten seconds.
Repeat the same key and exact content to recover the original job; changing content with that
key returns 409. Jobs retry transient infrastructure failures up to four attempts with backoff.
Permanent validation/conflict errors return a failed job with a sanitized error. CSV imports are
atomic: a bad row rolls back the entire import. Uploaded CSV text is retained while a retry is
pending and cleared when the job succeeds or fails permanently.

CSV resources: `accounts`, `contacts`, `opportunities`, `activities`. Column names match each
resource's create schema in Swagger. Required columns:

| Resource | Required columns |
| --- | --- |
| accounts | `name,domain,industry,employee_count` |
| contacts | `account_id,name,email,title` |
| opportunities | `account_id,name,value,owner` (optional `stage,expected_close_date`) |
| activities | `opportunity_id,kind,subject,occurred_at,external_id` (optional `body`) |

Imports are insert-only; existing unique domains/emails fail. Activity replays use a globally
unique `external_id` and compare content. Prefix source IDs to avoid collisions and reserve
`internal:` for server-generated audit events. Send an explicit offset in `occurred_at`.
Timestamps representing the same instant compare equal across offsets. The API accepts CSV as a JSON string and allows a UTF-8 byte-order mark. Imports are limited to
1,000,000 UTF-8 bytes and 10,000 rows. NUL characters and missing required headers are rejected.
Exports are limited to 10,000 rows and 10,000,000 UTF-8 bytes and add ID/timestamp columns. They are reporting downloads,
not directly importable backups. Formula-like text is escaped for spreadsheet consumers.

Typical errors use `{"error":{"code":"not_found","message":"..."}}`; validation errors add
field locations and types without echoing submitted data. 404 means missing resource, 409 means
uniqueness/reference/idempotency conflict, 422 means invalid input, and 503 means a dependency
is unavailable. Responses carry `X-Request-ID` for log correlation. Send a UUID in that header to correlate
the request with an existing client trace or log entry. The API generates an ID if the header
is missing or invalid.

## Configuration and AI

All variables are listed in [.env.example](.env.example). Defaults run fully offline from AI
services using a deterministic rule-based mock. `API_KEY` optionally gates application routes
with `X-API-Key`; production mode requires a nonempty key. Health and documentation stay public.
The local Compose ports bind to loopback.

To opt into OpenAI, set `AI_PROVIDER=openai`, `OPENAI_API_KEY`, and optionally `OPENAI_MODEL`
(default `gpt-4.1-mini`), then recreate the API container. This mode requires your own credentials
and can incur charges. Only the configured mode makes AI requests; tests use mocked SDK calls.
The SDK uses [structured outputs](https://developers.openai.com/api/docs/guides/structured-outputs)
with a Pydantic recommendation schema, a timeout and one retry. Context includes up to 50
activities recorded at or before generation time, with at most 1,000 characters per body.
The mock checks the full eligible email and meeting history when evaluating staleness. Recommendations
remain advisory. OpenAI errors are surfaced explicitly. Never place real customer information or
secrets in seed data, fixtures, source files, or committed environment files.

Structlog emits JSON request/job logs. Set `LOG_LEVEL` to control their verbosity. Python
logging level names such as `DEBUG`, `INFO`, and `WARNING` are accepted case-insensitively.
Set `OTEL_EXPORTER_OTLP_ENDPOINT` to an OTLP HTTP collector
base URL to enable FastAPI, SQLAlchemy, and Celery tracing. Leave it empty for no exporter;
Compose does not require or include a collector.

## Verification

```bash
uv run ruff check .
uv run ruff format --check .
uv run pyright
uv run pytest --cov=sales_intelligence --cov-report=term-missing
```

The default suite uses in-memory SQLite for isolated business/API/worker tests. Integration
tests skip unless their dedicated URLs are set. Create an isolated test database:

```bash
docker compose exec -T postgres createdb -U sales sales_test
TEST_DATABASE_URL=postgresql+asyncpg://sales:sales@localhost:5432/sales_test \
TEST_REDIS_URL=redis://localhost:6379/15 uv run pytest -m integration -v
```

Adjust the test URL port if `.env` uses a different `POSTGRES_PORT`. Integration fixtures require
a database name ending in `_test`, apply Alembic, check schema drift, and delete application rows
in that database for isolation. Never target a database containing data you want to retain.

With the full stack and seed running, verify real Celery imports/exports:

```bash
uv run python scripts/smoke.py
```

If `API_KEY` is configured, export it in the shell before running the smoke script. Set
`SMOKE_BASE_URL` when the API is listening somewhere other than `http://localhost:8000`.
A successful run deletes the synthetic account it imported. CI runs lint,
format, Pyright, unit/API tests, PostgreSQL/Redis integration, Docker build, and Compose smoke.
For schema changes, run `uv run alembic revision --autogenerate -m 'Describe change'`, inspect the
migration, and apply `uv run alembic upgrade head`. Do not edit an already deployed migration.

## Design and current boundaries

See [architecture decisions](docs/architecture.md), the [implementation plan](docs/implementation-plan.md),
and [verification record](docs/verification.md).

The backend is a single-tenant engineering reference with bounded synthetic data. A public
production deployment still needs OIDC/RBAC, tenant isolation if applicable, rate limiting,
TLS, managed secrets, backups, and operational alerts. The shared API key is a minimal service
gate, not a user identity system. Jobs/exports have no retention cleanup; large files need object
storage and streaming. The mock is explainable rule logic rather than an evaluated predictive
model. Real OpenAI calls require separate credentialed validation. No React frontend is included.

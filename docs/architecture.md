# Architecture and decisions

## Boundaries

The API layer owns HTTP validation, authentication, pagination, and response contracts.
Pydantic v2 schemas describe input and output separately. Services enforce business rules and
coordinate writes; repositories encapsulate common persistence queries. SQLAlchemy 2 models
and PostgreSQL constraints enforce final integrity. Workers call the same application services.
Imports and request handlers never bypass the service layer to create CRM entities.

```text
React/TypeScript consumer (future)
             |
     FastAPI /api/v1 ---- recommendation service ---- mock | OpenAI
             |
       CRM/job services
             |
        repositories
             |
         PostgreSQL <----- Celery workers <----- Redis <----- Celery beat
            jobs               |                               |
              ^----------------+-------------------------------+
                    durable dispatch every 10 seconds
```

A request-scoped async session commits before the response is sent (`Depends` with function
scope). Any failed request, including an activity batch, rolls back all its effects. Integrity
errors become sanitized 409 responses; raw database messages and supplied values never appear
in errors. Explicit migrations are checked against model metadata in PostgreSQL integration tests.
No application startup `create_all` or automatic destructive schema synchronization is used.

## Domain and HTTP contracts

Accounts own contacts and opportunities. Account deletion is restricted while children exist;
contacts are independently deletable. Opportunity deletion explicitly deletes its activity
history in the same transaction. Account membership is immutable through PATCH. Opportunity
updates lock the row and atomically append before/after CRM events. Any valid stage can transition
to another valid stage, including reopening; no organization-specific sales process is assumed.
Owners are descriptive strings, not authenticated identities. There is one currency: USD.

UUIDs are stable identifiers. Monetary values use `NUMERIC(14,2)` and JSON decimal strings.
All timestamps carry UTC offsets; ingestion requires timezone-aware timestamps. List responses
contain `items`, `total`, `limit`, and `offset`, with a maximum page size of 100. Lists order by
creation time then UUID; history uses ingestion order, and `occurred_at` records event time.
Offset pagination is suitable for this bounded demo; concurrent writes may shift pages.
Counts and page queries run under PostgreSQL's default READ COMMITTED isolation.

Ingested activities are append-only. `external_id` is globally unique, so integrations should
namespace IDs (`mail:...`, `crm:...`). Replays with identical content return the original record;
changed content returns 409. A concurrent unique-key race may return 409 and can be replayed.
The `internal:` namespace is reserved for application-generated history.

Analytics run aggregates in PostgreSQL; engagement dates use UTC explicitly and count emails,
meetings, and CRM events. Missing day/kind combinations are omitted rather than zero-filled.
Pipeline value excludes won/lost opportunities; per-stage totals include them.

## Durable asynchronous work

PostgreSQL's jobs table doubles as a durable queue/outbox. Submitting a job commits it to the
database without relying on a successful broker publish in the request. Beat enqueues a dispatch
task every ten seconds; the dispatcher publishes up to 100 eligible jobs per tick. A broker outage
retains accepted jobs; a later dispatcher run resumes publishing. Run one beat scheduler.

`Idempotency-Key` is global across job kinds/resources and retained with the job. SHA-256 binds
the key to kind, resource and exact CSV content. A nested transaction handles concurrent
submissions without rolling back unrelated work. Same key/content returns the same job;
different content returns 409. Keep the same key when retrying a request after a lost response.

Workers claim jobs under `SELECT FOR UPDATE`, assign a fencing token and a ten-minute lease,
and increment attempts. Execution holds the job row lock through both business writes and the
terminal success update. Both commit atomically. Repeated broker deliveries skip a live lease or
terminal job. A process crash rolls back effects; beat republishes expired leases. Token checks
prevent an obsolete claimant from finishing another execution. Celery uses late acknowledgements,
worker-loss redelivery, JSON-only messages, a five-minute hard limit, and a 15-minute Redis
visibility timeout. A forced termination is recoverable after lease expiry.

Transient operational, connection, and timeout failures (including Celery soft timeouts) requeue in the database with exponential
backoff (10, 20, 40 seconds, up to four attempts total). Validation and integrity errors fail
permanently. Attempt exhaustion after repeated crashes also ends in failure. PostgreSQL owns
retry timing and status, rather than Celery's result backend or `Task.retry`, so status and retry
intent cannot diverge after a broker failure. Infrastructure failures before claiming leave the
job eligible for the next dispatch. A prolonged outage needs operational alerting.

Worker tasks create a NullPool async engine per event loop: Celery prefork and repeated
`asyncio.run` calls must not reuse connections from another process or loop. This sacrifices some
connection efficiency for a straightforward, safe synchronous-to-async boundary.

CSV imports are insert-only, atomic, UTF-8 JSON strings, limited to 1 MB and 10,000 rows. All four
CRM resources are supported. Activities retain external-ID replay semantics. Exports contain IDs,
creation/update timestamps, and schema fields; they are reporting artifacts, not directly
reimportable backups. They are capped at 10,000 rows and 10 MB, escape spreadsheet formula
prefixes, and preserve numeric values as text. Successful imports clear their payload; failed
imports retain it for diagnosis. Export content and job history remain in PostgreSQL. This is
appropriate for bounded synthetic datasets; larger workloads need object storage, streaming,
retention policies, and chunked jobs with checkpoints.

## AI boundary

The provider protocol returns a validated recommendation (action, rationale, priority). The
mock is deterministic for identical context: closed deals get retrospectives; deals without a
recent customer interaction get follow-ups; engaged late-stage deals get close plans; others
get discovery. Creation/update CRM events do not count as customer engagement.

The service loads the latest 50 activities and truncates each body to 1,000 characters. Staleness
is relative to the current UTC time (injectable in service tests), so identical history at a
different date may change the result. The OpenAI provider uses the SDK's Responses structured
output parser, a timeout and one SDK retry, and `store=False`. Provider refusals/unavailability
produce explicit errors; there is no silent fallback that would conceal provider outages.
Recommendations are advisory and never send emails, change stages or execute tools. They are
computed on demand rather than persisted. Staleness is computed over the full customer
activity history, even when recent CRM updates crowd the bounded AI context. OpenAI mode sends the bounded activity context to
OpenAI and requires explicit configuration; the default sends nothing externally.

Official integration reference: [OpenAI structured outputs](https://developers.openai.com/api/docs/guides/structured-outputs).

## Operations and security scope

`/health` checks process liveness; `/ready` checks PostgreSQL, the expected migration revision,
and Redis within three seconds. Readiness does not prove worker availability; the Compose smoke
check verifies actual dispatch and processing. Compose separates migration, API, worker and beat
processes, uses non-root backend containers, persists database/broker data, and binds host ports
to loopback. Credentials in `.env.example` are development-only examples.

A shared `X-API-Key` gate is optional locally and required in production mode. It is constant-time
compared and is documented in OpenAPI. This is a single-tenant reference service, not a complete
identity system: public deployment requires TLS termination, OIDC/RBAC, tenant isolation, rate
limits, secret management, and backups. The API bounds request bodies before parsing and exposes
explicit CORS origins for a future frontend. Docs and health remain publicly readable.

Structlog emits JSON with request/job IDs, durations, status, and error categories, without logging
request bodies, API keys, CSV content or raw SQL failures. Optional OTLP HTTP export instruments
FastAPI, API SQLAlchemy queries and Celery tasks. SQL parameters must not be collected by an
external collector configuration. No collector is required for local use; configure one via the
OTLP endpoint variable. Instrumentation is disabled by default.

## Verification strategy

Fast unit/API tests use SQLite solely for speed and isolation, with foreign keys enabled and a
UTC type adapter. They do not establish PostgreSQL locking correctness. Explicit integration
tests run Alembic and metadata drift checks against a disposable PostgreSQL database, exercise
real row locking and concurrent idempotency, and verify Redis. The Compose smoke script checks
real Celery dispatch, import/export, seed data, recommendations, health, and Swagger. CI runs
formatting, lint, Pyright, tests, and the container smoke path on Python 3.14.

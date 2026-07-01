# Implementation plan

1. Foundation: package/tool configuration, validated settings, async database, domain models,
   explicit Alembic migration, deterministic seed; verify model constraints and seed repeatability.
2. HTTP contracts: schemas, repositories, transactional services, CRUD, activity ingestion,
   history, analytics, health, errors; verify HTTP behavior and business rules.
3. Background work: database-backed jobs, idempotency, leases, bounded CSV processing,
   retry/recovery dispatch, deterministic and optional OpenAI recommendations; verify jobs,
   duplicate delivery, failure paths and provider boundaries.
4. Delivery: Compose, CI, logging/tracing, docs and license; run formatting, lint, typing,
   unit/API tests, real PostgreSQL/Redis integration and documented Compose smoke procedure.

API endpoints use `/api/v1`, UUID identifiers, UTC timestamps, decimal money serialized as
strings, paginated envelopes, explicit error codes and Pydantic OpenAPI schemas. No frontend.

## Completion record

- Milestone 1 complete: foundation and seed tests passed (4 tests).
- Milestone 2 complete: CRUD/history/ingestion/analytics HTTP suite passed (8 cumulative tests).
- Milestone 3 complete: job and provider tests passed (26 cumulative tests).
- Milestone 4 complete: security and regression tests, real PostgreSQL concurrency/migration
  checks, Redis checks, and all-resource CSV tests passed (39 tests, 91% coverage).
- Ruff lint/format, Pyright, frozen uv installation and Compose build/readiness passed.
- The running stack uses localhost:8000; this machine's occupied PostgreSQL port required
  a local `.env` override to port 15432. Public example defaults remain 5432.

# Verification record

Verified locally on November 11, 2026. Host Python 3.14.7; container Python 3.14.10.

| Check | Result |
| --- | --- |
| `uv sync --frozen --all-groups` | Passed; dependency lock reproduced |
| `ruff check .` | Passed |
| `ruff format --check .` | Passed; 40 Python files formatted |
| `pyright` | Passed; zero errors or warnings |
| Full pytest suite with PostgreSQL and Redis URLs | 39 passed, zero skips, no warnings |
| pytest-cov | 91% statement coverage (includes API, services, repositories and worker code) |
| Alembic upgrade and metadata drift check | Passed against PostgreSQL 17 in a disposable `sales_test` database |
| Concurrent submission and row-lock claims | Passed; five submissions yielded one job; only one live lease |
| Documented `docker compose up --build -d --wait --wait-timeout 180` | Passed |
| Synthetic seed command, including rerun | Passed; 120 accounts, 120 contacts, 120 opportunities, 480 activities |
| `python scripts/smoke.py` after final rebuild | Passed against real API, Redis, worker and beat |

The final smoke verified root dependencies through health/readiness, Swagger, seed counts,
mock recommendations, CSV import/export, identical-key replay, job status, and CSV download.
The imported smoke account was deleted afterward; completed job records remain by design.
The services are left running for local review at <http://localhost:8000/docs>.

The local PostgreSQL port 5432 was already occupied, so `.env` sets `POSTGRES_PORT=15432`
and a matching host `DATABASE_URL`. Compose's internal database address remains `postgres:5432`.
Redis uses host port 6379; the API uses host port 8000. The example environment retains the
standard default ports and documents how to change them.

No paid AI request was made. OpenAI SDK behavior, refusal, and API failure were tested with mocks.
OTLP collector delivery was not exercised against a live collector. The GitHub Actions workflow
is supplied; it has not been run remotely from this initially empty, non-Git workspace.

Remaining deployment boundaries: single shared API key rather than OIDC/RBAC or tenant isolation;
no automatic job/export retention; bounded in-database CSV content rather than streamed object
storage; no production TLS, backup provisioning, rate limiting, or alerting stack. These are
explicit architecture tradeoffs, documented in architecture.md and README.md.

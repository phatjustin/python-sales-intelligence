import asyncio
import time
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

import structlog
from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from sales_intelligence.api.crm import router
from sales_intelligence.api.dependencies import authenticate
from sales_intelligence.api.jobs import router as jobs_router
from sales_intelligence.config import get_settings
from sales_intelligence.db import engine
from sales_intelligence.observability import configure_logging, configure_tracing
from sales_intelligence.schemas.domain import ErrorRead
from sales_intelligence.services.errors import DomainError

logger = structlog.get_logger()
MAX_REQUEST_BYTES = 2_000_000


class BodyLimit:
    """Bound incoming JSON before parsing, including requests with chunked transfer encoding."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        chunks: deque[Message] = deque()
        size = 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            size += len(message.get("body", b""))
            if size > MAX_REQUEST_BYTES:
                await JSONResponse(
                    status_code=413,
                    content={
                        "error": {"code": "payload_too_large", "message": "Request exceeds 2 MB"}
                    },
                )(scope, receive, send)
                return
            chunks.append(message)
            if not message.get("more_body", False):
                break

        async def replay() -> Message:
            return chunks.popleft() if chunks else await receive()

        await self.app(scope, replay, send)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    configure_logging()
    configure_tracing(engine)
    try:
        yield
    finally:
        await engine.dispose()


def create_app() -> FastAPI:
    migration_head = ScriptDirectory.from_config(Config("alembic.ini")).get_current_head()
    if migration_head is None:
        raise RuntimeError("No Alembic migration revisions are configured")
    app = FastAPI(
        responses={
            status: {"model": ErrorRead} for status in (401, 404, 409, 413, 422, 500, 502, 503)
        },
        title="AI Sales Intelligence",
        version="0.1.0",
        lifespan=lifespan,
        description="Synthetic sales CRM, durable CSV jobs, and advisory AI. USD only.",
    )
    app.add_middleware(BodyLimit)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=get_settings().cors_origins,
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["Content-Type", "X-API-Key", "Idempotency-Key", "X-Request-ID"],
        expose_headers=["X-Request-ID"],
    )

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        try:
            request_id = str(UUID(request.headers.get("X-Request-ID", "")))
        except ValueError:
            request_id = str(uuid4())
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)
        started = time.monotonic()
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        logger.info(
            "http_request",
            method=request.method,
            route=getattr(request.scope.get("route"), "path", "unmatched"),
            status=response.status_code,
            duration_ms=round((time.monotonic() - started) * 1000, 2),
        )
        return response

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        return JSONResponse(
            status_code=exc.status_code,
            headers=exc.headers,
            content={"error": {"code": "http_error", "message": str(exc.detail)}},
        )

    @app.exception_handler(DomainError)
    async def domain_error(request: Request, exc: DomainError):
        return JSONResponse(
            status_code=exc.status, content={"error": {"code": exc.code, "message": exc.message}}
        )

    @app.exception_handler(IntegrityError)
    async def integrity_error(request: Request, exc: IntegrityError):
        return JSONResponse(
            status_code=409,
            content={
                "error": {
                    "code": "constraint_conflict",
                    "message": "Duplicate record or referenced resource",
                }
            },
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "validation_error",
                    "message": "Request validation failed",
                    "fields": [{"loc": list(e["loc"]), "type": e["type"]} for e in exc.errors()],
                }
            },
        )

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, exc: Exception):
        logger.error("unhandled_error", error_type=type(exc).__name__)
        return JSONResponse(
            status_code=500,
            content={"error": {"code": "internal_error", "message": "Unexpected server error"}},
        )

    @app.get("/", include_in_schema=False)
    async def index() -> dict[str, str]:
        return {
            "service": "AI Sales Intelligence",
            "version": "0.1.0",
            "docs": "/docs",
            "api": "/api/v1",
        }

    @app.get("/health", tags=["operations"])
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/ready", tags=["operations"])
    async def ready():
        try:
            async with asyncio.timeout(3):
                async with engine.connect() as connection:
                    await connection.execute(text("SELECT 1"))
                    revision = await connection.scalar(
                        text("SELECT version_num FROM alembic_version")
                    )
                    if revision != migration_head:
                        raise DomainError(503, "not_ready", "Database migration is required")
                async with Redis.from_url(get_settings().redis_url) as redis:
                    await redis.execute_command("PING")
        except SQLAlchemyError, OSError, TimeoutError, RedisError:
            raise DomainError(503, "not_ready", "Database or broker unavailable") from None
        return {"status": "ready"}

    app.include_router(router, prefix="/api/v1", dependencies=[Depends(authenticate)])
    app.include_router(jobs_router, prefix="/api/v1", dependencies=[Depends(authenticate)])
    if get_settings().otel_exporter_otlp_endpoint:
        FastAPIInstrumentor.instrument_app(app, excluded_urls="health,ready")
    return app


app = create_app()

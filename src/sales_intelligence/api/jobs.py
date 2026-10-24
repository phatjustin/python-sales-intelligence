from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header
from fastapi.responses import Response

from sales_intelligence.api.dependencies import Session
from sales_intelligence.models.entities import Job
from sales_intelligence.schemas.domain import (
    ExportRequest,
    ImportRequest,
    JobRead,
    RecommendationRead,
)
from sales_intelligence.services.crm import CRMService
from sales_intelligence.services.errors import DomainError
from sales_intelligence.services.jobs import submit
from sales_intelligence.services.recommendations import AIProvider, get_provider, recommend

router = APIRouter()
MAX_IMPORT_BYTES = 1_000_000
Key = Annotated[
    str,
    Header(alias="Idempotency-Key", min_length=1, max_length=200, pattern=r"^[A-Za-z0-9._:-]+$"),
]


@router.post("/jobs/imports", response_model=JobRead, status_code=202, tags=["jobs"])
async def import_job(data: ImportRequest, session: Session, idempotency_key: Key):
    if len(data.csv_data.encode("utf-8")) > MAX_IMPORT_BYTES:
        raise DomainError(413, "payload_too_large", "CSV exceeds 1 MB")
    if "\x00" in data.csv_data:
        raise DomainError(422, "invalid_csv", "CSV must not contain NUL characters")
    return await submit(session, "import", data.resource, idempotency_key, data.csv_data)


@router.post("/jobs/exports", response_model=JobRead, status_code=202, tags=["jobs"])
async def export_job(data: ExportRequest, session: Session, idempotency_key: Key):
    return await submit(session, "export", data.resource, idempotency_key)


@router.get("/jobs/{job_id}", response_model=JobRead, tags=["jobs"])
async def job_status(job_id: UUID, session: Session):
    return await CRMService(session, Job).require(job_id)


@router.get(
    "/jobs/{job_id}/download",
    tags=["jobs"],
    response_class=Response,
    responses={200: {"content": {"text/csv": {"schema": {"type": "string"}}}}},
)
async def job_download(job_id: UUID, session: Session):
    job = await CRMService(session, Job).require(job_id)
    if job.kind != "export" or job.status != "succeeded" or job.output is None:
        raise DomainError(409, "export_not_ready", "A successful export is required")
    return Response(
        job.output,
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="{job.resource}-{job.id}.csv"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


@router.post(
    "/opportunities/{entity_id}/recommendations",
    response_model=RecommendationRead,
    tags=["recommendations"],
)
async def recommendation(
    entity_id: UUID, session: Session, provider: Annotated[AIProvider, Depends(get_provider)]
):
    return await recommend(session, entity_id, provider)

from datetime import date
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Response

from sales_intelligence.api.dependencies import Session
from sales_intelligence.models.entities import (
    Account,
    Activity,
    ActivityKind,
    Contact,
    Opportunity,
    Stage,
)
from sales_intelligence.schemas.domain import (
    AccountCreate,
    AccountPatch,
    AccountRead,
    ActivityRead,
    ActivitySummary,
    ContactCreate,
    ContactPatch,
    ContactRead,
    EngagementPoint,
    IngestRequest,
    OpportunityCreate,
    OpportunityPatch,
    OpportunityRead,
    Page,
    PipelineRead,
)
from sales_intelligence.services import analytics
from sales_intelligence.services.crm import CRMService, ingest
from sales_intelligence.services.errors import DomainError

router = APIRouter()
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0)]


@router.get("/accounts", response_model=Page[AccountRead], tags=["accounts"])
async def list_accounts(
    session: Session, limit: Limit = 50, offset: Offset = 0, industry: str | None = None
):
    items, total = await CRMService(session, Account).repo.page(limit, offset, industry=industry)
    return dict(items=items, total=total, limit=limit, offset=offset)


@router.post("/accounts", response_model=AccountRead, status_code=201, tags=["accounts"])
async def create_account(data: AccountCreate, session: Session):
    return await CRMService(session, Account).create(data)


@router.get("/accounts/{entity_id}", response_model=AccountRead, tags=["accounts"])
async def get_account(entity_id: UUID, session: Session):
    return await CRMService(session, Account).require(entity_id)


@router.patch("/accounts/{entity_id}", response_model=AccountRead, tags=["accounts"])
async def patch_account(entity_id: UUID, data: AccountPatch, session: Session):
    return await CRMService(session, Account).patch(entity_id, data)


@router.delete("/accounts/{entity_id}", status_code=204, tags=["accounts"])
async def delete_account(entity_id: UUID, session: Session):
    await CRMService(session, Account).delete(entity_id)
    return Response(status_code=204)


@router.get("/contacts", response_model=Page[ContactRead], tags=["contacts"])
async def list_contacts(
    session: Session,
    limit: Limit = 50,
    offset: Offset = 0,
    account_id: UUID | None = None,
    email: str | None = None,
):
    items, total = await CRMService(session, Contact).repo.page(
        limit, offset, account_id=account_id, email=email.lower() if email is not None else None
    )
    return dict(items=items, total=total, limit=limit, offset=offset)


@router.post("/contacts", response_model=ContactRead, status_code=201, tags=["contacts"])
async def create_contact(data: ContactCreate, session: Session):
    return await CRMService(session, Contact).create(data)


@router.get("/contacts/{entity_id}", response_model=ContactRead, tags=["contacts"])
async def get_contact(entity_id: UUID, session: Session):
    return await CRMService(session, Contact).require(entity_id)


@router.patch("/contacts/{entity_id}", response_model=ContactRead, tags=["contacts"])
async def patch_contact(entity_id: UUID, data: ContactPatch, session: Session):
    return await CRMService(session, Contact).patch(entity_id, data)


@router.delete("/contacts/{entity_id}", status_code=204, tags=["contacts"])
async def delete_contact(entity_id: UUID, session: Session):
    await CRMService(session, Contact).delete(entity_id)
    return Response(status_code=204)


@router.get("/opportunities", response_model=Page[OpportunityRead], tags=["opportunities"])
async def list_opportunities(
    session: Session,
    limit: Limit = 50,
    offset: Offset = 0,
    account_id: UUID | None = None,
    stage: Stage | None = None,
    owner: str | None = None,
):
    items, total = await CRMService(session, Opportunity).repo.page(
        limit, offset, account_id=account_id, stage=stage, owner=owner
    )
    return dict(items=items, total=total, limit=limit, offset=offset)


@router.post(
    "/opportunities", response_model=OpportunityRead, status_code=201, tags=["opportunities"]
)
async def create_opportunity(data: OpportunityCreate, session: Session):
    return await CRMService(session, Opportunity).create(data)


@router.get("/opportunities/{entity_id}", response_model=OpportunityRead, tags=["opportunities"])
async def get_opportunity(entity_id: UUID, session: Session):
    return await CRMService(session, Opportunity).require(entity_id)


@router.patch("/opportunities/{entity_id}", response_model=OpportunityRead, tags=["opportunities"])
async def patch_opportunity(entity_id: UUID, data: OpportunityPatch, session: Session):
    return await CRMService(session, Opportunity).patch(entity_id, data)


@router.delete("/opportunities/{entity_id}", status_code=204, tags=["opportunities"])
async def delete_opportunity(entity_id: UUID, session: Session):
    await CRMService(session, Opportunity).delete(entity_id)
    return Response(status_code=204)


@router.get(
    "/opportunities/{entity_id}/activities", response_model=Page[ActivityRead], tags=["activities"]
)
async def opportunity_history(
    entity_id: UUID,
    session: Session,
    limit: Limit = 50,
    offset: Offset = 0,
    kind: ActivityKind | None = None,
):
    await CRMService(session, Opportunity).require(entity_id)
    items, total = await CRMService(session, Activity).repo.page(
        limit, offset, opportunity_id=entity_id, kind=kind
    )
    return dict(items=items, total=total, limit=limit, offset=offset)


@router.post("/activities/ingest", response_model=list[ActivityRead], tags=["activities"])
async def ingest_activities(data: IngestRequest, session: Session):
    return [await ingest(session, activity) for activity in data.activities]


@router.get("/analytics/pipeline", response_model=PipelineRead, tags=["analytics"])
async def pipeline(session: Session, owner: str | None = None):
    return await analytics.pipeline(session, owner)


@router.get("/analytics/engagement", response_model=list[EngagementPoint], tags=["analytics"])
async def engagement(session: Session, start: date, end: date, opportunity_id: UUID | None = None):
    if end < start or (end - start).days >= 366:
        raise DomainError(422, "invalid_range", "Use an ordered date range of at most 366 days")
    return await analytics.engagement(session, start, end, opportunity_id)


@router.get(
    "/analytics/opportunities/{entity_id}/activity",
    response_model=ActivitySummary,
    tags=["analytics"],
)
async def opportunity_activity(entity_id: UUID, session: Session):
    return await analytics.activity_summary(session, entity_id)

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints

from sales_intelligence.models.entities import ActivityKind, Stage

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Money = Annotated[Decimal, Field(ge=0, max_digits=14, decimal_places=2)]
Domain = Annotated[
    str,
    StringConstraints(to_lower=True, pattern=r"^[a-z0-9][a-z0-9.-]*\.[a-z]{2,}$", max_length=253),
]
Resource = Literal["accounts", "contacts", "opportunities", "activities"]


class Schema(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)


class AccountCreate(Schema):
    name: Name
    domain: Domain
    industry: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    employee_count: int = Field(gt=0, le=100_000_000)


class AccountPatch(Schema):
    name: Name | None = None
    domain: Domain | None = None
    industry: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
        | None
    ) = None
    employee_count: int | None = Field(default=None, gt=0, le=100_000_000)


class Record(Schema):
    id: UUID
    created_at: datetime
    updated_at: datetime


class AccountRead(AccountCreate, Record):
    pass


class ContactCreate(Schema):
    account_id: UUID
    name: Name
    email: Annotated[
        str, StringConstraints(to_lower=True, pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$", max_length=254)
    ]
    title: Name


class ContactPatch(Schema):
    name: Name | None = None
    email: (
        Annotated[
            str,
            StringConstraints(to_lower=True, pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$", max_length=254),
        ]
        | None
    ) = None
    title: Name | None = None


class ContactRead(ContactCreate, Record):
    pass


class OpportunityCreate(Schema):
    account_id: UUID
    name: Name
    stage: Stage = Stage.prospecting
    value: Money
    owner: Name
    expected_close_date: date | None = None


class OpportunityPatch(Schema):
    name: Name | None = None
    stage: Stage | None = None
    value: Money | None = None
    owner: Name | None = None
    expected_close_date: date | None = None


class OpportunityRead(OpportunityCreate, Record):
    pass


class ActivityCreate(Schema):
    opportunity_id: UUID
    kind: ActivityKind
    subject: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
    body: str = Field(default="", max_length=10_000)
    occurred_at: AwareDatetime
    external_id: Name


class ActivityRead(ActivityCreate, Record):
    pass


class IngestRequest(Schema):
    activities: list[ActivityCreate] = Field(min_length=1, max_length=500)


class Page[T](Schema):
    items: list[T]
    total: int
    limit: int
    offset: int


class Recommendation(Schema):
    action: str = Field(min_length=1, max_length=500)
    rationale: str = Field(min_length=1, max_length=2000)
    priority: Literal["low", "medium", "high"]


class RecommendationRead(Recommendation):
    opportunity_id: UUID
    provider: Literal["mock", "openai"]
    generated_at: datetime
    history_count: int


class ImportRequest(Schema):
    resource: Resource
    csv_data: str = Field(min_length=1, max_length=1_000_000)


class ExportRequest(Schema):
    resource: Resource


class JobRead(Record):
    kind: str
    resource: Resource
    status: Literal["queued", "running", "succeeded", "failed"]
    attempts: int
    next_attempt_at: datetime
    result: dict[str, object] | None
    error: str | None


class PipelineStage(Schema):
    stage: Stage
    count: int
    value: Decimal


class PipelineRead(Schema):
    currency: Literal["USD"] = "USD"
    open_value: Decimal
    stages: list[PipelineStage]


class EngagementPoint(Schema):
    day: date
    kind: ActivityKind
    count: int


class ActivitySummary(Schema):
    opportunity_id: UUID
    total: int
    by_kind: dict[str, int]
    last_activity_at: datetime | None


class ValidationField(Schema):
    loc: list[str | int]
    type: str


class ErrorDetail(Schema):
    code: str
    message: str
    fields: list[ValidationField] | None = None


class ErrorRead(Schema):
    error: ErrorDetail

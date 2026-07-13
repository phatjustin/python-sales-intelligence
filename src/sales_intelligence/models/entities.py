import enum
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import JSON, CheckConstraint, DateTime, ForeignKey, Index, Numeric, String, Text
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import TypeDecorator

from sales_intelligence.db import Base


def utcnow() -> datetime:
    return datetime.now(UTC)


class Stage(enum.StrEnum):
    prospecting = "prospecting"
    qualification = "qualification"
    proposal = "proposal"
    negotiation = "negotiation"
    won = "won"
    lost = "lost"


class ActivityKind(enum.StrEnum):
    email = "email"
    meeting = "meeting"
    crm_event = "crm_event"


class UTCDateTime(TypeDecorator[datetime]):
    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class Entity(Base):
    __abstract__ = True
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, onupdate=utcnow)


class Account(Entity):
    __tablename__ = "accounts"
    name: Mapped[str] = mapped_column(String(200), index=True)
    domain: Mapped[str] = mapped_column(String(253), unique=True)
    industry: Mapped[str] = mapped_column(String(100))
    employee_count: Mapped[int]
    __table_args__ = (CheckConstraint("employee_count > 0", name="positive_employees"),)


class Contact(Entity):
    __tablename__ = "contacts"
    account_id: Mapped[UUID] = mapped_column(ForeignKey("accounts.id"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    email: Mapped[str] = mapped_column(String(254), unique=True)
    title: Mapped[str] = mapped_column(String(200))


class Opportunity(Entity):
    __tablename__ = "opportunities"
    account_id: Mapped[UUID] = mapped_column(ForeignKey("accounts.id"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    stage: Mapped[str] = mapped_column(String(30), index=True)
    value: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    owner: Mapped[str] = mapped_column(String(200), index=True)
    expected_close_date: Mapped[date | None]
    __table_args__ = (
        CheckConstraint("value >= 0", name="nonnegative_value"),
        CheckConstraint(
            "stage IN ('prospecting','qualification','proposal','negotiation','won','lost')",
            name="valid_stage",
        ),
    )


class Activity(Entity):
    __tablename__ = "activities"
    opportunity_id: Mapped[UUID] = mapped_column(ForeignKey("opportunities.id"), index=True)
    kind: Mapped[str] = mapped_column(String(30))
    subject: Mapped[str] = mapped_column(String(300))
    body: Mapped[str] = mapped_column(Text)
    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime(), index=True)
    external_id: Mapped[str] = mapped_column(String(200), unique=True)
    __table_args__ = (
        CheckConstraint("kind IN ('email','meeting','crm_event')", name="valid_kind"),
        Index("ix_activities_opportunity_time", "opportunity_id", "occurred_at"),
    )


class Job(Entity):
    __tablename__ = "jobs"
    kind: Mapped[str] = mapped_column(String(20))
    resource: Mapped[str] = mapped_column(String(30))
    idempotency_key: Mapped[str] = mapped_column(String(200), unique=True)
    fingerprint: Mapped[str] = mapped_column(String(64))
    payload: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="queued", index=True)
    attempts: Mapped[int] = mapped_column(default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    lease_until: Mapped[datetime | None] = mapped_column(UTCDateTime())
    lease_token: Mapped[UUID | None]
    result: Mapped[dict[str, object] | None] = mapped_column(JSON)
    output: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(String(500))
    __table_args__ = (
        CheckConstraint("kind IN ('import','export')", name="valid_kind"),
        CheckConstraint("status IN ('queued','running','succeeded','failed')", name="valid_status"),
        Index("ix_jobs_dispatch", "status", "next_attempt_at"),
    )

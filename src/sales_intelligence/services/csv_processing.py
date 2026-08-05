import csv
import io
from typing import Any

from pydantic import BaseModel, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sales_intelligence.models.entities import Account, Activity, Entity, Opportunity
from sales_intelligence.models.entities import Contact as ContactModel
from sales_intelligence.schemas.domain import (
    AccountCreate,
    ActivityCreate,
    ContactCreate,
    OpportunityCreate,
)
from sales_intelligence.services.crm import CRMService, ingest
from sales_intelligence.services.errors import DomainError

SCHEMAS: dict[str, type[BaseModel]] = {
    "accounts": AccountCreate,
    "contacts": ContactCreate,
    "opportunities": OpportunityCreate,
    "activities": ActivityCreate,
}
MODELS: dict[str, type[Entity]] = {
    "accounts": Account,
    "contacts": ContactModel,
    "opportunities": Opportunity,
    "activities": Activity,
}
MAX_ROWS = 10_000
MAX_EXPORT_BYTES = 10_000_000


class CSVError(ValueError):
    pass


async def import_csv(session: AsyncSession, resource: str, payload: str) -> dict[str, object]:
    schema, model = SCHEMAS[resource], MODELS[resource]
    try:
        reader = csv.DictReader(
            io.StringIO(payload.removeprefix("\ufeff"), newline=""), strict=True
        )
        headers = reader.fieldnames
        required = {name for name, field in schema.model_fields.items() if field.is_required()}
        if (
            not headers
            or len(headers) != len(set(headers))
            or set(headers) - schema.model_fields.keys()
            or not required.issubset(headers)
        ):
            raise CSVError("CSV has missing, duplicate, or unknown column names")
        count = 0
        for row_number, row in enumerate(reader, start=2):
            if row_number > MAX_ROWS + 1:
                raise CSVError(f"CSV exceeds {MAX_ROWS} rows")
            if None in row or any(value is None for value in row.values()):
                raise CSVError(f"Row {row_number}: column count mismatch")
            values: dict[str, Any] = dict(row)
            if values.get("expected_close_date") == "":
                values["expected_close_date"] = None
            try:
                data = schema.model_validate(values)
                if isinstance(data, ActivityCreate):
                    await ingest(session, data)
                else:
                    await CRMService(session, model).create(data)
            except (ValidationError, DomainError) as exc:
                # Report row and category, never raw uploaded content or SQL.
                category = exc.code if isinstance(exc, DomainError) else "validation_error"
                raise CSVError(f"Row {row_number}: {category}") from None
            count += 1
        if count == 0:
            raise CSVError("CSV must contain at least one data row")
        return {"processed_rows": count}
    except csv.Error:
        raise CSVError("Malformed CSV") from None


def safe_cell(value: object) -> str:
    text = "" if value is None else str(value)
    # Defend spreadsheet consumers against formula injection, including leading whitespace.
    return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text


async def export_csv(session: AsyncSession, resource: str) -> tuple[str, dict[str, object]]:
    model, schema = MODELS[resource], SCHEMAS[resource]
    rows = list(await session.scalars(select(model).order_by(model.id).limit(MAX_ROWS + 1)))
    if len(rows) > MAX_ROWS:
        raise CSVError(f"Export exceeds {MAX_ROWS} rows; narrow the dataset first")
    with (
        io.BytesIO() as output,
        io.TextIOWrapper(output, encoding="utf-8", newline="", write_through=True) as stream,
    ):
        fields = ["id", *schema.model_fields.keys(), "created_at", "updated_at"]
        writer = csv.writer(stream)
        writer.writerow(fields)
        for row in rows:
            writer.writerow([safe_cell(getattr(row, field)) for field in fields])
            if output.tell() > MAX_EXPORT_BYTES:
                raise CSVError("Export exceeds 10 MB")
        return output.getvalue().decode("utf-8"), {"processed_rows": len(rows)}

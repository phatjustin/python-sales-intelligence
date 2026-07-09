import secrets
from typing import Annotated

from fastapi import Depends, Security
from fastapi.security import APIKeyHeader
from sqlalchemy.ext.asyncio import AsyncSession

from sales_intelligence.config import get_settings
from sales_intelligence.db import get_session
from sales_intelligence.services.errors import DomainError

Session = Annotated[AsyncSession, Depends(get_session, scope="function")]
key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


async def authenticate(key: Annotated[str | None, Security(key_header)] = None) -> None:
    configured = get_settings().api_key
    if configured and (
        key is None
        or not secrets.compare_digest(
            key.encode("utf-8"), configured.get_secret_value().encode("utf-8")
        )
    ):
        raise DomainError(401, "unauthorized", "A valid X-API-Key is required")

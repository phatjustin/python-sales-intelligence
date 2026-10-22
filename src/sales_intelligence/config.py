import logging
from functools import lru_cache
from typing import Literal

from pydantic import SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    environment: Literal["development", "test", "production"] = "development"
    database_url: str = "postgresql+asyncpg://sales:sales@localhost:5432/sales"
    redis_url: str = "redis://localhost:6379/0"
    api_key: SecretStr | None = None
    cors_origins: list[str] = ["http://localhost:3000"]
    ai_provider: Literal["mock", "openai"] = "mock"
    openai_api_key: SecretStr | None = None
    openai_model: str = "gpt-4.1-mini"
    otel_exporter_otlp_endpoint: str | None = None
    log_level: str = "INFO"

    @field_validator("log_level")
    @classmethod
    def normalize_log_level(cls, value: str) -> str:
        level = value.strip().upper()
        if level not in logging.getLevelNamesMapping():
            raise ValueError("LOG_LEVEL must be a recognized Python logging level")
        return level

    @model_validator(mode="after")
    def validate_secrets(self) -> Settings:
        if self.environment == "production" and (
            self.api_key is None or not self.api_key.get_secret_value().strip()
        ):
            raise ValueError("API_KEY is required in production")
        if self.ai_provider == "openai" and (
            self.openai_api_key is None or not self.openai_api_key.get_secret_value().strip()
        ):
            raise ValueError("OPENAI_API_KEY is required for the openai provider")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()

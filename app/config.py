from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration.

    The defaults are intentionally safe for a fresh checkout: no API key is
    accepted until one is explicitly configured, and the interactive API docs
    are disabled. Production values come from the systemd EnvironmentFile.
    """

    storage_backend: Literal["redis", "memory"] = "redis"
    redis_url: str = "redis://127.0.0.1:6379/0"
    api_keys: str = ""
    admin_api_keys: str = ""

    health_check_interval_seconds: int = Field(default=60, ge=5)
    health_check_url: str = "https://httpbin.org/ip"
    health_check_timeout_seconds: float = Field(default=10.0, gt=0, le=60)
    health_check_concurrency: int = Field(default=32, ge=1, le=256)

    lease_ttl_seconds: int = Field(default=60, ge=1, le=3600)
    failure_cooldown_seconds: int = Field(default=300, ge=1, le=86400)
    min_remaining_ttl_seconds: int = Field(default=60, ge=0, le=3600)
    expiry_warning_seconds: int = Field(default=300, ge=1, le=86400)
    quarantine_rejected_until_expiry: bool = True
    rate_limit_per_minute: int = Field(default=6000, ge=0)
    docs_enabled: bool = False
    log_level: str = "INFO"

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    @field_validator("storage_backend", mode="before")
    @classmethod
    def _normalise_storage_backend(cls, value: object) -> object:
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("health_check_url")
    @classmethod
    def _validate_health_check_url(cls, value: str) -> str:
        value = value.strip()
        if not value.startswith(("http://", "https://")):
            raise ValueError("HEALTH_CHECK_URL must be an http(s) URL")
        return value

    @staticmethod
    def _split_keys(raw: str) -> set[str]:
        return {item.strip() for item in raw.split(",") if item.strip()}

    @property
    def api_key_set(self) -> set[str]:
        return self._split_keys(self.api_keys)

    @property
    def admin_key_set(self) -> set[str]:
        return self._split_keys(self.admin_api_keys)


settings = Settings()

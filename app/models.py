from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


class ProxyProtocol(str, Enum):
    http = "http"
    https = "https"


class ProxySource(str, Enum):
    free = "free"
    commercial_list = "commercial_list"
    commercial_gateway = "commercial_gateway"


def _clean_host(value: str) -> str:
    value = value.strip()
    if not value or len(value) > 253:
        raise ValueError("host must be between 1 and 253 characters")
    if any(char.isspace() for char in value) or "/" in value or "@" in value:
        raise ValueError("host must be a hostname or IP address without a URL scheme")
    return value


def _clean_country(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip().upper()
    return cleaned or None


class ProxyNode(BaseModel):
    node_id: str
    host: str
    port: int = Field(ge=1, le=65535)
    protocol: ProxyProtocol = ProxyProtocol.http
    source: ProxySource
    country: str | None = None
    username: str | None = None
    password: str | None = None
    provider: str | None = None
    enabled: bool = True
    score: float = 0.0
    latency_ms: float | None = None
    success_rate: float = 0.0
    consecutive_failures: int = 0
    cooldown_until: datetime | None = None
    expires_at: datetime | None = None
    last_checked_at: datetime | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("expires_at")
    @classmethod
    def _ensure_expiry_aware(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value


class ProxyCreate(BaseModel):
    host: str
    port: int = Field(ge=1, le=65535)
    protocol: ProxyProtocol = ProxyProtocol.http
    source: ProxySource
    country: str | None = None
    username: str | None = None
    password: str | None = None
    provider: str | None = None
    expires_at: datetime | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("host")
    @classmethod
    def _validate_host(cls, value: str) -> str:
        return _clean_host(value)

    @field_validator("country")
    @classmethod
    def _validate_country(cls, value: str | None) -> str | None:
        return _clean_country(value)

    @field_validator("provider")
    @classmethod
    def _validate_provider(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @field_validator("expires_at")
    @classmethod
    def _ensure_expiry_aware(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value


class LeaseRequest(BaseModel):
    country: str | None = None
    protocols: list[ProxyProtocol] = Field(
        default_factory=lambda: [ProxyProtocol.http, ProxyProtocol.https]
    )
    sources: list[ProxySource] | None = None
    providers: list[str] | None = None

    @field_validator("country")
    @classmethod
    def _validate_country(cls, value: str | None) -> str | None:
        return _clean_country(value)

    @field_validator("providers")
    @classmethod
    def _validate_providers(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        cleaned = [item.strip() for item in value if item and item.strip()]
        return cleaned or None


class AdminNodeView(BaseModel):
    """Node state that is safe for API clients (never contains credentials)."""

    node_id: str
    host: str
    port: int
    protocol: ProxyProtocol
    source: ProxySource
    country: str | None = None
    provider: str | None = None
    enabled: bool = True
    score: float = 0.0
    latency_ms: float | None = None
    success_rate: float = 0.0
    consecutive_failures: int = 0
    cooldown_until: datetime | None = None
    expires_at: datetime | None = None
    last_checked_at: datetime | None = None


class LeaseResponse(BaseModel):
    node_id: str
    proxy_url: str
    protocol: ProxyProtocol
    country: str | None
    source: ProxySource
    provider: str | None
    expires_at: datetime
    node_expires_at: datetime | None = None
    retry_after_seconds: int = 0


class ReportRequest(BaseModel):
    outcome: Literal["success", "timeout", "connect_error", "upstream_rejected"]
    latency_ms: float | None = Field(default=None, ge=0, le=600000)
    detail: str | None = Field(default=None, max_length=500)


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    redis: Literal["ok", "unavailable", "not_used"]
    storage: Literal["redis", "memory"]
    version: str
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class AdminSummary(BaseModel):
    total_nodes: int
    enabled_nodes: int
    cooling_down_nodes: int
    available_now: int
    expired_nodes: int = 0
    expiring_soon_nodes: int = 0
    by_source: dict[str, int]
    by_country: dict[str, int]
    by_provider: dict[str, int] = Field(default_factory=dict)
    generated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

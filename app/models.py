from datetime import datetime, timezone
from enum import Enum
from typing import Any
from pydantic import BaseModel, Field, HttpUrl

class ProxyProtocol(str, Enum):
    http = "http"
    https = "https"

class ProxySource(str, Enum):
    free = "free"
    commercial_list = "commercial_list"
    commercial_gateway = "commercial_gateway"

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
    last_checked_at: datetime | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

class ProxyCreate(BaseModel):
    host: str
    port: int = Field(ge=1, le=65535)
    protocol: ProxyProtocol = ProxyProtocol.http
    source: ProxySource
    country: str | None = None
    username: str | None = None
    password: str | None = None
    provider: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

class LeaseRequest(BaseModel):
    country: str | None = None
    protocols: list[ProxyProtocol] = [ProxyProtocol.http, ProxyProtocol.https]
    sources: list[ProxySource] | None = None

class AdminNodeView(BaseModel):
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
    last_checked_at: datetime | None = None

class LeaseResponse(BaseModel):
    node_id: str
    proxy_url: str
    protocol: ProxyProtocol
    country: str | None
    source: ProxySource
    provider: str | None
    expires_at: datetime
    retry_after_seconds: int = 0

class ReportRequest(BaseModel):
    outcome: str = Field(pattern="^(success|timeout|connect_error|upstream_rejected)$")
    latency_ms: float | None = Field(default=None, ge=0)
    detail: str | None = None

class HealthResponse(BaseModel):
    status: str
    redis: str
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

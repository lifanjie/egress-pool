import hashlib
import hmac
import json
import logging
import sys
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response, status
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from redis.asyncio import from_url
from redis.exceptions import RedisError

from app.config import settings
from app.models import (
    AdminNodeView,
    AdminSummary,
    HealthResponse,
    LeaseRequest,
    LeaseResponse,
    ProxyCreate,
    ReportRequest,
)
from app.proxy_url import build_proxy_url
from app.rate_limit import hit_local_counter
from app.store import MemoryStore, ProxyStore, make_node_id

SERVICE_VERSION = "0.2.0"
RATE_LIMIT_SCRIPT = """
local current = redis.call('INCR', KEYS[1])
if current == 1 then
    redis.call('EXPIRE', KEYS[1], ARGV[1])
end
return current
"""

logger = logging.getLogger("egress_pool")
if not logger.handlers:
    _handler = logging.StreamHandler(sys.stdout)
    _handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(_handler)
    logger.setLevel(getattr(logging, settings.log_level.upper(), logging.INFO))
    logger.propagate = False

redis = from_url(settings.redis_url, decode_responses=True)
store = MemoryStore() if settings.storage_backend == "memory" else ProxyStore(redis)


@asynccontextmanager
async def lifespan(_: FastAPI):
    missing = [
        name
        for name, value in (
            ("API_KEYS", settings.api_key_set),
            ("ADMIN_API_KEYS", settings.admin_key_set),
        )
        if not value
    ]
    if missing:
        raise RuntimeError(
            "missing required production configuration: " + ", ".join(missing)
        )
    placeholders = {"change-me", "replace-with-a-long-random-key"}
    exposed = [
        name
        for name, keys in (
            ("API_KEYS", settings.api_key_set),
            ("ADMIN_API_KEYS", settings.admin_key_set),
        )
        if keys & placeholders
    ]
    if exposed:
        raise RuntimeError(
            "placeholder API key still configured: " + ", ".join(exposed)
        )

    if settings.storage_backend == "redis":
        try:
            await redis.ping()
        except RedisError as exc:
            logger.error(
                json.dumps({"event": "startup_failed", "error": type(exc).__name__})
            )
            raise RuntimeError("redis is not reachable") from exc

    logger.info(
        json.dumps(
            {
                "event": "startup",
                "version": SERVICE_VERSION,
                "storage": settings.storage_backend,
                "rate_limit_per_minute": settings.rate_limit_per_minute,
                "docs_enabled": settings.docs_enabled,
            }
        )
    )
    try:
        yield
    finally:
        if settings.storage_backend == "redis":
            await redis.aclose()


docs_enabled = settings.docs_enabled
app = FastAPI(
    title="Egress Pool",
    version=SERVICE_VERSION,
    lifespan=lifespan,
    docs_url="/docs" if docs_enabled else None,
    redoc_url=None,
    openapi_url="/openapi.json" if docs_enabled else None,
)


@app.middleware("http")
async def audit_request(request: Request, call_next):
    request_id = uuid.uuid4().hex
    started = time.perf_counter()
    raw_key = request.headers.get("x-api-key")
    key_fingerprint = (
        hashlib.sha256(raw_key.encode("utf-8")).hexdigest()[:12] if raw_key else None
    )
    try:
        response = await call_next(request)
    except Exception:
        logger.exception(
            json.dumps(
                {
                    "event": "request_error",
                    "request_id": request_id,
                    "method": request.method,
                    "path": request.url.path,
                    "api_key_fingerprint": key_fingerprint,
                }
            )
        )
        raise

    duration_ms = round((time.perf_counter() - started) * 1000, 2)
    response.headers["X-Request-ID"] = request_id
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    if request.url.path.startswith("/v1/"):
        response.headers["Cache-Control"] = "no-store"

    logger.info(
        json.dumps(
            {
                "event": "request",
                "request_id": request_id,
                "method": request.method,
                "path": request.url.path,
                "status": response.status_code,
                "duration_ms": duration_ms,
                "client_ip": request.client.host if request.client else None,
                "api_key_fingerprint": key_fingerprint,
            }
        )
    )
    return response


def _key_matches(candidate: str | None, valid_keys: set[str]) -> bool:
    if not candidate or not valid_keys:
        return False
    candidate_bytes = candidate.encode("utf-8")
    return any(
        hmac.compare_digest(candidate_bytes, key.encode("utf-8"))
        for key in valid_keys
    )


def _fingerprint(api_key: str) -> str:
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()


async def _enforce_rate_limit(scope: str, fingerprint: str) -> None:
    limit = settings.rate_limit_per_minute
    if limit <= 0:
        return

    now = time.time()
    window = int(now // 60)
    counter_key = f"egress:ratelimit:{scope}:{fingerprint}:{window}"
    if settings.storage_backend == "redis":
        count = int(await redis.eval(RATE_LIMIT_SCRIPT, 1, counter_key, 130))
    else:
        count = hit_local_counter(counter_key)

    if count > limit:
        retry_after = max(1, int(60 - (now % 60)))
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="rate limit exceeded",
            headers={"Retry-After": str(retry_after)},
        )


async def require_api_key(
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> str:
    if not _key_matches(x_api_key, settings.api_key_set):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid api key",
            headers={"WWW-Authenticate": "ApiKey"},
        )
    assert x_api_key is not None
    fingerprint = _fingerprint(x_api_key)
    await _enforce_rate_limit("business", fingerprint)
    return fingerprint[:12]


async def require_admin_key(
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> str:
    if not _key_matches(x_api_key, settings.admin_key_set):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid admin api key",
            headers={"WWW-Authenticate": "ApiKey"},
        )
    assert x_api_key is not None
    fingerprint = _fingerprint(x_api_key)
    await _enforce_rate_limit("admin", fingerprint)
    return fingerprint[:12]


@app.get("/", include_in_schema=False)
async def root() -> dict[str, str]:
    return {
        "service": "egress-pool",
        "version": SERVICE_VERSION,
        "health": "/v1/health",
    }


@app.get("/v1/health", response_model=HealthResponse)
async def health():
    if settings.storage_backend == "memory":
        return HealthResponse(
            status="ok",
            redis="not_used",
            storage="memory",
            version=SERVICE_VERSION,
        )
    try:
        await redis.ping()
    except RedisError:
        payload = HealthResponse(
            status="degraded",
            redis="unavailable",
            storage="redis",
            version=SERVICE_VERSION,
        )
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content=jsonable_encoder(payload),
        )
    return HealthResponse(
        status="ok",
        redis="ok",
        storage="redis",
        version=SERVICE_VERSION,
    )


@app.post(
    "/v1/admin/nodes",
    response_model=AdminNodeView,
    dependencies=[Depends(require_admin_key)],
)
async def add_node(item: ProxyCreate) -> AdminNodeView:
    node = await store.add_node(item, make_node_id(item))
    return AdminNodeView.model_validate(node.model_dump())


@app.post(
    "/v1/admin/nodes/bulk",
    response_model=list[AdminNodeView],
    dependencies=[Depends(require_admin_key)],
)
async def add_nodes_bulk(items: list[ProxyCreate]) -> list[AdminNodeView]:
    if len(items) > 1000:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="at most 1000 nodes can be imported per request",
        )
    imported: list[AdminNodeView] = []
    for item in items:
        node = await store.add_node(item, make_node_id(item))
        imported.append(AdminNodeView.model_validate(node.model_dump()))
    return imported


@app.get(
    "/v1/admin/nodes",
    response_model=list[AdminNodeView],
    dependencies=[Depends(require_admin_key)],
)
async def list_nodes() -> list[AdminNodeView]:
    return [
        AdminNodeView.model_validate(node.model_dump())
        for node in await store.list_nodes()
    ]


@app.delete(
    "/v1/admin/nodes/{node_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_admin_key)],
)
async def delete_node(node_id: str) -> Response:
    if not await store.delete_node(node_id):
        raise HTTPException(status_code=404, detail="proxy node not found")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.get(
    "/v1/admin/summary",
    response_model=AdminSummary,
    dependencies=[Depends(require_admin_key)],
)
async def admin_summary() -> AdminSummary:
    return AdminSummary.model_validate(await store.summary())


@app.post(
    "/v1/proxies/lease",
    response_model=LeaseResponse,
    dependencies=[Depends(require_api_key)],
)
async def lease(request: LeaseRequest) -> LeaseResponse:
    node = await store.lease(request)
    if not node:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="no eligible proxy available",
            headers={"Retry-After": "30"},
        )
    now = datetime.now(timezone.utc)
    expires = now + timedelta(seconds=settings.lease_ttl_seconds)
    if node.expires_at is not None:
        # Never promise a lease beyond the upstream proxy's own lifetime.
        expires = min(expires, node.expires_at)
    return LeaseResponse(
        node_id=node.node_id,
        proxy_url=build_proxy_url(node),
        protocol=node.protocol,
        country=node.country,
        source=node.source,
        provider=node.provider,
        expires_at=expires,
        node_expires_at=node.expires_at,
        retry_after_seconds=0,
    )


@app.post(
    "/v1/proxies/{node_id}/report",
    response_model=AdminNodeView,
    dependencies=[Depends(require_api_key)],
)
async def report(node_id: str, request: ReportRequest) -> AdminNodeView:
    node = await store.report(node_id, request)
    if not node:
        raise HTTPException(status_code=404, detail="proxy node not found")
    return AdminNodeView.model_validate(node.model_dump())

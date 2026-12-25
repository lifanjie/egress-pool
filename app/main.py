import uuid
from datetime import datetime, timedelta, timezone
from fastapi import Depends, FastAPI, Header, HTTPException, status
from redis.asyncio import from_url
from redis.exceptions import RedisError
from app.config import settings
from app.models import AdminNodeView, HealthResponse, LeaseRequest, LeaseResponse, ProxyCreate, ProxyNode, ReportRequest
from app.store import MemoryStore, ProxyStore

app = FastAPI(title="Egress Pool", version="0.1.0")
redis = from_url(settings.redis_url, decode_responses=True)
store = MemoryStore() if settings.storage_backend == "memory" else ProxyStore(redis)

def require_api_key(x_api_key: str | None = Header(default=None)) -> str:
    if not x_api_key or x_api_key not in settings.api_key_set:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid api key")
    return x_api_key

def proxy_url(node: ProxyNode) -> str:
    credentials = ""
    if node.username:
        from urllib.parse import quote
        credentials = quote(node.username, safe="")
        if node.password:
            credentials += ":" + quote(node.password, safe="")
        credentials += "@"
    return f"{node.protocol.value}://{credentials}{node.host}:{node.port}"

@app.get("/v1/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    try:
        await redis.ping()
        return HealthResponse(status="ok", redis="ok")
    except RedisError:
        return HealthResponse(status="degraded", redis="unavailable")

@app.post("/v1/admin/nodes", response_model=AdminNodeView, dependencies=[Depends(require_api_key)])
async def add_node(item: ProxyCreate) -> AdminNodeView:
    node_id = uuid.uuid5(uuid.NAMESPACE_URL, f"{item.source}:{item.provider}:{item.host}:{item.port}").hex
    node = await store.add_node(item, node_id)
    return AdminNodeView.model_validate(node.model_dump())

@app.get("/v1/admin/nodes", response_model=list[AdminNodeView], dependencies=[Depends(require_api_key)])
async def list_nodes() -> list[AdminNodeView]:
    return [AdminNodeView.model_validate(node.model_dump()) for node in await store.list_nodes()]

@app.post("/v1/proxies/lease", response_model=LeaseResponse, dependencies=[Depends(require_api_key)])
async def lease(request: LeaseRequest) -> LeaseResponse:
    node = await store.lease(request)
    if not node:
        raise HTTPException(status_code=503, detail="no eligible proxy available", headers={"Retry-After": "30"})
    expires = datetime.now(timezone.utc) + timedelta(seconds=settings.lease_ttl_seconds)
    return LeaseResponse(node_id=node.node_id, proxy_url=proxy_url(node), protocol=node.protocol, country=node.country, source=node.source, provider=node.provider, expires_at=expires, retry_after_seconds=0)

@app.post("/v1/proxies/{node_id}/report", response_model=ProxyNode, dependencies=[Depends(require_api_key)])
async def report(node_id: str, request: ReportRequest) -> ProxyNode:
    node = await store.get_node(node_id)
    if not node:
        raise HTTPException(status_code=404, detail="proxy node not found")
    return await store.report(node, request)


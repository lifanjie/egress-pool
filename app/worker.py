import asyncio
import json
import logging
import sys
import time
from collections.abc import Callable
from datetime import datetime, timezone

import httpx
from redis.asyncio import from_url

from app.config import settings
from app.models import ProxyNode
from app.proxy_url import build_proxy_url
from app.store import ProxyStore

logger = logging.getLogger("egress_pool.worker")
if not logger.handlers:
    _handler = logging.StreamHandler(sys.stdout)
    _handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(_handler)
    logger.setLevel(getattr(logging, settings.log_level.upper(), logging.INFO))
    logger.propagate = False

ClientFactory = Callable[..., httpx.AsyncClient]


async def check_node(node: ProxyNode, client_factory: ClientFactory = httpx.AsyncClient) -> tuple[bool, float | None]:
    """Test one proxy through an explicit per-node client.

    httpx 0.28 no longer accepts a per-request proxy argument, so each check
    uses a short-lived client with the proxy configured at construction time.
    The proxy URL includes credentials and must never be logged.
    """

    started = time.perf_counter()
    try:
        async with client_factory(
            proxy=build_proxy_url(node),
            timeout=settings.health_check_timeout_seconds,
            follow_redirects=True,
            trust_env=False,
        ) as client:
            response = await client.get(settings.health_check_url)
        latency_ms = (time.perf_counter() - started) * 1000
        return 200 <= response.status_code < 400, latency_ms
    except Exception as exc:
        logger.debug(
            json.dumps(
                {
                    "event": "health_check_node_error",
                    "node_id": node.node_id,
                    "error": type(exc).__name__,
                }
            )
        )
        return False, None


async def run_once(
    store: ProxyStore,
    client_factory: ClientFactory = httpx.AsyncClient,
) -> dict[str, int | float]:
    nodes = await store.list_nodes()
    enabled = [node for node in nodes if node.enabled]
    now = datetime.now(timezone.utc)
    checkable = [
        node
        for node in enabled
        if node.expires_at is None or node.expires_at > now
    ]
    skipped_expired = len(enabled) - len(checkable)
    started = time.perf_counter()
    semaphore = asyncio.Semaphore(settings.health_check_concurrency)

    async def process(node: ProxyNode) -> bool:
        async with semaphore:
            ok, latency_ms = await check_node(node, client_factory)
        updated = await store.health_check(node.node_id, ok, latency_ms)
        return ok and updated is not None

    results = await asyncio.gather(*(process(node) for node in checkable))
    stats: dict[str, int | float] = {
        "event": "health_check",
        "total_nodes": len(nodes),
        "checked_nodes": len(checkable),
        "skipped_expired_nodes": skipped_expired,
        "ok_nodes": sum(1 for ok in results if ok),
        "failed_nodes": sum(1 for ok in results if not ok),
        "duration_ms": round((time.perf_counter() - started) * 1000, 2),
    }
    logger.info(json.dumps(stats))
    return stats


async def main() -> None:
    if settings.storage_backend != "redis":
        raise RuntimeError("the health worker requires STORAGE_BACKEND=redis")
    redis = from_url(settings.redis_url, decode_responses=True)
    store = ProxyStore(redis)
    try:
        while True:
            try:
                await run_once(store)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception(
                    json.dumps(
                        {
                            "event": "health_check_loop_error",
                            "error": type(exc).__name__,
                        }
                    )
                )
            await asyncio.sleep(settings.health_check_interval_seconds)
    finally:
        await redis.aclose()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass

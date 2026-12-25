import asyncio
import time
import httpx
from redis.asyncio import from_url
from app.config import settings
from app.store import ProxyStore

async def run_once() -> None:
    redis = from_url(settings.redis_url, decode_responses=True)
    store = ProxyStore(redis)
    nodes = await store.list_nodes()
    async with httpx.AsyncClient(timeout=10, follow_redirects=True) as client:
        for node in nodes:
            started = time.perf_counter()
            ok = False
            latency = None
            try:
                proxy = f"{node.protocol.value}://{node.host}:{node.port}"
                response = await client.get(settings.health_check_url, proxy=proxy)
                ok = response.status_code < 500
                latency = (time.perf_counter() - started) * 1000
            except Exception:
                pass
            await store.health_check(node, ok, latency)
    await redis.aclose()

async def main() -> None:
    while True:
        try:
            await run_once()
        except Exception as exc:
            print(f"health check loop error: {exc}", flush=True)
        await asyncio.sleep(settings.health_check_interval_seconds)

if __name__ == "__main__":
    asyncio.run(main())


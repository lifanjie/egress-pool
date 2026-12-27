import asyncio
import random
import uuid
from collections import Counter
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import AsyncIterator, Callable

from redis.asyncio import Redis
from redis.exceptions import LockError

from app.config import settings
from app.models import LeaseRequest, ProxyCreate, ProxyNode, ReportRequest

NODE_PREFIX = "proxy:node:"
NODE_LOCK_PREFIX = "proxy:lock:"
REPORT_FAILURE_THRESHOLD = 3
HEALTH_FAILURE_THRESHOLD = 2


def make_node_id(item: ProxyCreate) -> str:
    """Return a stable id for a provider endpoint."""

    key = f"{item.source.value}:{item.provider or ''}:{item.host.lower()}:{item.port}"
    return uuid.uuid5(uuid.NAMESPACE_URL, key).hex


class ProxyStore:
    def __init__(self, redis: Redis):
        self.redis = redis

    async def add_node(self, item: ProxyCreate, node_id: str) -> ProxyNode:
        # Keep provider re-imports serialized with reports and health checks.
        # Without the lock, a sync racing with a report could write an older
        # health snapshot over the report's newer state.
        async with self._node_lock(node_id):
            existing = await self.get_node(node_id)
            if existing is not None:
                # Re-importing a provider list refreshes endpoint configuration
                # but must not erase observed health, scores, or an active
                # cooldown. Only overwrite fields explicitly supplied by the
                # provider so a generic re-import cannot drop a deadline
                # supplied by the Qingguo sync (or other operational metadata).
                node = existing.model_copy(update=item.model_dump(exclude_unset=True))
            else:
                node = ProxyNode(node_id=node_id, **item.model_dump())
            await self.save_node(node)
            return node

    async def get_node(self, node_id: str) -> ProxyNode | None:
        raw = await self.redis.get(NODE_PREFIX + node_id)
        return ProxyNode.model_validate_json(raw) if raw else None

    async def save_node(self, node: ProxyNode) -> None:
        await self.redis.set(NODE_PREFIX + node.node_id, node.model_dump_json())

    async def delete_node(self, node_id: str) -> bool:
        return bool(await self.redis.delete(NODE_PREFIX + node_id))

    async def list_nodes(self) -> list[ProxyNode]:
        keys = [key async for key in self.redis.scan_iter(match=NODE_PREFIX + "*")]
        if not keys:
            return []
        values = await self.redis.mget(keys)
        return [ProxyNode.model_validate_json(value) for value in values if value]

    @asynccontextmanager
    async def _node_lock(self, node_id: str) -> AsyncIterator[None]:
        lock = self.redis.lock(
            NODE_LOCK_PREFIX + node_id,
            timeout=5,
            blocking_timeout=5,
        )
        acquired = await lock.acquire(blocking=True)
        if not acquired:
            raise TimeoutError(f"timed out waiting for node lock: {node_id}")
        try:
            yield
        finally:
            try:
                await lock.release()
            except LockError:
                # The lock expired and may belong to another worker now.
                pass

    async def update_node(
        self,
        node_id: str,
        update: Callable[[ProxyNode], ProxyNode],
    ) -> ProxyNode | None:
        async with self._node_lock(node_id):
            node = await self.get_node(node_id)
            if node is None:
                return None
            node = update(node)
            await self.save_node(node)
            return node

    @staticmethod
    def eligible(node: ProxyNode, request: LeaseRequest, now: datetime) -> bool:
        if not node.enabled or node.protocol not in request.protocols:
            return False
        if request.country and (node.country or "").lower() != request.country.lower():
            return False
        if request.sources and node.source not in request.sources:
            return False
        if request.providers:
            requested_providers = {item.lower() for item in request.providers}
            if (node.provider or "").lower() not in requested_providers:
                return False
        if node.expires_at is not None and node.expires_at <= now + timedelta(
            seconds=settings.min_remaining_ttl_seconds
        ):
            return False
        if node.cooldown_until and node.cooldown_until > now:
            return False
        return True

    async def lease(self, request: LeaseRequest) -> ProxyNode | None:
        now = datetime.now(timezone.utc)
        nodes = [n for n in await self.list_nodes() if self.eligible(n, request, now)]
        if not nodes:
            return None
        nodes.sort(key=lambda n: (n.score, n.success_rate), reverse=True)
        top = nodes[: min(10, len(nodes))]
        return random.choice(top)

    async def report(self, node_id: str, report: ReportRequest) -> ProxyNode | None:
        now = datetime.now(timezone.utc)

        def apply(node: ProxyNode) -> ProxyNode:
            if report.outcome == "success":
                node.consecutive_failures = 0
                node.success_rate = min(1.0, node.success_rate * 0.8 + 0.2)
                node.score = min(100.0, node.score * 0.8 + 20.0)
                node.cooldown_until = None
            else:
                node.consecutive_failures += 1
                node.success_rate = max(0.0, node.success_rate * 0.8)
                penalty = {
                    "timeout": 20.0,
                    "connect_error": 30.0,
                    "upstream_rejected": 10.0,
                }.get(report.outcome, 20.0)
                node.score = max(0.0, node.score - penalty)
                # An upstream 429/403 is a fast circuit-break signal: stop
                # leasing this exit for a cooling period immediately. Other
                # failures need three consecutive reports first.
                if (
                    report.outcome == "upstream_rejected"
                    or node.consecutive_failures >= REPORT_FAILURE_THRESHOLD
                ):
                    cooldown = now + timedelta(
                        seconds=settings.failure_cooldown_seconds
                    )
                    if (
                        report.outcome == "upstream_rejected"
                        and settings.quarantine_rejected_until_expiry
                        and node.expires_at is not None
                        and node.expires_at > now
                    ):
                        cooldown = max(cooldown, node.expires_at)
                    if node.cooldown_until is not None:
                        cooldown = max(cooldown, node.cooldown_until)
                    node.cooldown_until = cooldown
            if report.latency_ms is not None:
                node.latency_ms = report.latency_ms
            return node

        return await self.update_node(node_id, apply)

    async def health_check(
        self,
        node_id: str,
        ok: bool,
        latency_ms: float | None,
    ) -> ProxyNode | None:
        now = datetime.now(timezone.utc)

        def apply(node: ProxyNode) -> ProxyNode:
            node.last_checked_at = now
            if ok:
                node.consecutive_failures = 0
                node.success_rate = min(1.0, node.success_rate * 0.7 + 0.3)
                latency_score = 100.0 / (1.0 + ((latency_ms or 1000.0) / 500.0))
                node.score = min(100.0, node.score * 0.5 + latency_score * 0.5)
                node.cooldown_until = None
            else:
                node.consecutive_failures += 1
                node.success_rate = max(0.0, node.success_rate * 0.8)
                node.score = max(0.0, node.score - 25.0)
                if node.consecutive_failures >= HEALTH_FAILURE_THRESHOLD:
                    node.cooldown_until = now + timedelta(
                        seconds=settings.failure_cooldown_seconds
                    )
            if latency_ms is not None:
                node.latency_ms = latency_ms
            return node

        return await self.update_node(node_id, apply)

    async def summary(self) -> dict:
        nodes = await self.list_nodes()
        now = datetime.now(timezone.utc)
        cooling = [
            n for n in nodes if n.cooldown_until is not None and n.cooldown_until > now
        ]
        enabled = [n for n in nodes if n.enabled]
        expiry_margin = timedelta(seconds=settings.min_remaining_ttl_seconds)
        expiry_warning = timedelta(seconds=settings.expiry_warning_seconds)
        expired = [
            n for n in nodes if n.expires_at is not None and n.expires_at <= now
        ]
        expiring_soon = [
            n
            for n in enabled
            if n.expires_at is not None
            and now < n.expires_at <= now + expiry_warning
        ]
        available = [
            n
            for n in enabled
            if (n.cooldown_until is None or n.cooldown_until <= now)
            and (
                n.expires_at is None
                or n.expires_at > now + expiry_margin
            )
        ]
        return {
            "total_nodes": len(nodes),
            "enabled_nodes": len(enabled),
            "cooling_down_nodes": len(cooling),
            "available_now": len(available),
            "expired_nodes": len(expired),
            "expiring_soon_nodes": len(expiring_soon),
            "by_source": dict(Counter(n.source.value for n in nodes)),
            "by_country": dict(
                Counter((n.country or "unknown") for n in nodes)
            ),
            "by_provider": dict(
                Counter((n.provider or "unknown") for n in nodes)
            ),
            "generated_at": now,
        }


class MemoryStore(ProxyStore):
    def __init__(self):
        self.items: dict[str, ProxyNode] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def get_node(self, node_id: str) -> ProxyNode | None:
        return self.items.get(node_id)

    async def save_node(self, node: ProxyNode) -> None:
        self.items[node.node_id] = node

    async def delete_node(self, node_id: str) -> bool:
        return self.items.pop(node_id, None) is not None

    async def list_nodes(self) -> list[ProxyNode]:
        return list(self.items.values())

    @asynccontextmanager
    async def _node_lock(self, node_id: str) -> AsyncIterator[None]:
        lock = self._locks.setdefault(node_id, asyncio.Lock())
        async with lock:
            yield

import json
import math
import random
from datetime import datetime, timedelta, timezone
from typing import Iterable
from redis.asyncio import Redis
from app.config import settings
from app.models import ProxyNode, ProxyCreate, LeaseRequest, ReportRequest

NODE_PREFIX = "proxy:node:"

class ProxyStore:
    def __init__(self, redis: Redis):
        self.redis = redis

    async def add_node(self, item: ProxyCreate, node_id: str) -> ProxyNode:
        node = ProxyNode(node_id=node_id, **item.model_dump())
        await self.redis.set(NODE_PREFIX + node_id, node.model_dump_json())
        return node

    async def get_node(self, node_id: str) -> ProxyNode | None:
        raw = await self.redis.get(NODE_PREFIX + node_id)
        return ProxyNode.model_validate_json(raw) if raw else None

    async def save_node(self, node: ProxyNode) -> None:
        await self.redis.set(NODE_PREFIX + node.node_id, node.model_dump_json())

    async def list_nodes(self) -> list[ProxyNode]:
        keys = [key async for key in self.redis.scan_iter(match=NODE_PREFIX + "*")]
        if not keys:
            return []
        values = await self.redis.mget(keys)
        return [ProxyNode.model_validate_json(value) for value in values if value]

    @staticmethod
    def eligible(node: ProxyNode, request: LeaseRequest, now: datetime) -> bool:
        if not node.enabled or node.protocol not in request.protocols:
            return False
        if request.country and node.country and node.country.lower() != request.country.lower():
            return False
        if request.country and not node.country:
            return False
        if request.sources and node.source not in request.sources:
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

    async def report(self, node: ProxyNode, report: ReportRequest) -> ProxyNode:
        if report.outcome == "success":
            node.consecutive_failures = 0
            node.success_rate = min(1.0, node.success_rate * 0.8 + 0.2)
            node.score = min(100.0, node.score * 0.8 + 20.0)
        else:
            node.consecutive_failures += 1
            node.success_rate = max(0.0, node.success_rate * 0.8)
            penalty = {"timeout": 20, "connect_error": 30, "upstream_rejected": 10}.get(report.outcome, 20)
            node.score = max(0.0, node.score - penalty)
            if node.consecutive_failures >= 3:
                node.cooldown_until = datetime.now(timezone.utc) + timedelta(seconds=settings.failure_cooldown_seconds)
        if report.latency_ms is not None:
            node.latency_ms = report.latency_ms
        await self.save_node(node)
        return node

    async def health_check(self, node: ProxyNode, ok: bool, latency_ms: float | None) -> ProxyNode:
        node.last_checked_at = datetime.now(timezone.utc)
        if ok:
            node.consecutive_failures = 0
            node.success_rate = min(1.0, node.success_rate * 0.7 + 0.3)
            latency_score = 100 / (1 + ((latency_ms or 1000) / 500))
            node.score = min(100.0, node.score * 0.5 + latency_score * 0.5)
            node.cooldown_until = None
        else:
            node.consecutive_failures += 1
            node.score = max(0.0, node.score - 25)
            if node.consecutive_failures >= 2:
                node.cooldown_until = datetime.now(timezone.utc) + timedelta(seconds=settings.failure_cooldown_seconds)
        if latency_ms is not None:
            node.latency_ms = latency_ms
        await self.save_node(node)
        return node

class MemoryStore(ProxyStore):
    def __init__(self):
        self.items: dict[str, ProxyNode] = {}
    async def add_node(self, item: ProxyCreate, node_id: str) -> ProxyNode:
        node = ProxyNode(node_id=node_id, **item.model_dump())
        self.items[node_id] = node
        return node
    async def get_node(self, node_id: str) -> ProxyNode | None:
        return self.items.get(node_id)
    async def save_node(self, node: ProxyNode) -> None:
        self.items[node.node_id] = node
    async def list_nodes(self) -> list[ProxyNode]:
        return list(self.items.values())

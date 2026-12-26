from datetime import datetime, timedelta, timezone

import httpx

from app import worker
from app.config import settings
from app.models import ProxyCreate, ProxyNode, ProxyProtocol, ProxySource
from app.proxy_url import build_proxy_url
from app.store import MemoryStore, make_node_id


class FakeResponse:
    def __init__(self, status_code=200):
        self.status_code = status_code


class FakeClient:
    instances: list["FakeClient"] = []
    response = FakeResponse(200)
    error: Exception | None = None
    next_status = 200

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.requested_urls: list[str] = []
        self.response = FakeResponse(self.__class__.next_status)
        if self.__class__.error is not None:
            self.error = self.__class__.error
        else:
            self.error = None
        self.__class__.instances.append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def get(self, url):
        self.requested_urls.append(url)
        if self.error is not None:
            raise self.error
        return self.response


def make_node(**overrides):
    payload = {
        "host": "proxy.example.com",
        "port": 8080,
        "protocol": ProxyProtocol.http,
        "source": ProxySource.commercial_list,
        "country": "US",
        "username": "user@example.com",
        "password": "p:w/ord",
    }
    payload.update(overrides)
    return ProxyNode(node_id="node-1", **payload)


def test_proxy_url_encodes_credentials_and_ipv6():
    node = make_node(host="2001:db8::1")
    assert (
        build_proxy_url(node)
        == "http://user%40example.com:p%3Aw%2Ford@[2001:db8::1]:8080"
    )
    no_auth = make_node(username=None, password=None)
    assert build_proxy_url(no_auth) == "http://proxy.example.com:8080"


async def test_check_node_uses_authenticated_proxy_and_target(monkeypatch):
    FakeClient.instances.clear()
    FakeClient.next_status = 200
    FakeClient.error = None
    monkeypatch.setattr(settings, "health_check_url", "https://health.example/check")

    node = make_node()
    ok, latency_ms = await worker.check_node(node, FakeClient)

    assert ok is True
    assert latency_ms is not None and latency_ms >= 0
    client = FakeClient.instances[-1]
    assert client.kwargs["proxy"] == (
        "http://user%40example.com:p%3Aw%2Ford@proxy.example.com:8080"
    )
    assert client.kwargs["trust_env"] is False
    assert client.kwargs["follow_redirects"] is True
    assert client.requested_urls == ["https://health.example/check"]


async def test_check_node_treats_upstream_429_and_errors_as_failure():
    FakeClient.instances.clear()
    FakeClient.next_status = 429
    FakeClient.error = None
    ok, latency_ms = await worker.check_node(make_node(), FakeClient)
    assert ok is False
    assert latency_ms is not None

    FakeClient.error = httpx.ConnectError("refused")
    ok, latency_ms = await worker.check_node(make_node(), FakeClient)
    assert ok is False
    assert latency_ms is None


async def test_run_once_updates_enabled_nodes_and_cooldown(monkeypatch):
    FakeClient.instances.clear()
    FakeClient.next_status = 502
    FakeClient.error = None
    monkeypatch.setattr(settings, "health_check_url", "https://health.example/check")
    monkeypatch.setattr(settings, "rate_limit_per_minute", 0)

    store = MemoryStore()
    item = ProxyCreate(host="proxy.example.com", port=8080, source="free")
    node = await store.add_node(item, make_node_id(item))

    first = await worker.run_once(store, FakeClient)
    assert first["total_nodes"] == 1
    assert first["checked_nodes"] == 1
    assert first["ok_nodes"] == 0
    assert first["failed_nodes"] == 1
    current = await store.get_node(node.node_id)
    assert current is not None
    assert current.consecutive_failures == 1
    assert current.cooldown_until is None
    assert current.last_checked_at is not None

    second = await worker.run_once(store, FakeClient)
    assert second["failed_nodes"] == 1
    current = await store.get_node(node.node_id)
    assert current is not None
    assert current.consecutive_failures == 2
    assert current.cooldown_until is not None


async def test_run_once_skips_disabled_nodes(monkeypatch):
    FakeClient.instances.clear()
    FakeClient.next_status = 200
    FakeClient.error = None
    store = MemoryStore()
    item = ProxyCreate(host="proxy.example.com", port=8080, source="free")
    node = await store.add_node(item, make_node_id(item))
    node.enabled = False
    await store.save_node(node)

    stats = await worker.run_once(store, FakeClient)
    assert stats["total_nodes"] == 1
    assert stats["checked_nodes"] == 0
    assert FakeClient.instances == []


async def test_run_once_recovers_node_on_success(monkeypatch):
    FakeClient.instances.clear()
    FakeClient.error = None
    FakeClient.next_status = 200
    store = MemoryStore()
    item = ProxyCreate(host="proxy.example.com", port=8080, source="free")
    node = await store.add_node(item, make_node_id(item))
    await store.health_check(node.node_id, False, None)
    await store.health_check(node.node_id, False, None)
    before = await store.get_node(node.node_id)
    assert before is not None and before.cooldown_until is not None

    stats = await worker.run_once(store, FakeClient)
    assert stats["ok_nodes"] == 1
    after = await store.get_node(node.node_id)
    assert after is not None
    assert after.cooldown_until is None
    assert after.consecutive_failures == 0
    assert after.score > 0


async def test_run_once_skips_expired_nodes(monkeypatch):
    FakeClient.instances.clear()
    FakeClient.next_status = 200
    FakeClient.error = None
    store = MemoryStore()
    expired = ProxyCreate(
        host="expired.example.com",
        port=8080,
        source="commercial_list",
        provider="qingguo",
        expires_at=datetime.now(timezone.utc) - timedelta(seconds=1),
    )
    fresh = ProxyCreate(
        host="fresh.example.com",
        port=8080,
        source="commercial_list",
        provider="qingguo",
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
    )
    await store.add_node(expired, make_node_id(expired))
    await store.add_node(fresh, make_node_id(fresh))

    stats = await worker.run_once(store, FakeClient)
    assert stats["total_nodes"] == 2
    assert stats["checked_nodes"] == 1
    assert stats["skipped_expired_nodes"] == 1
    assert len(FakeClient.instances) == 1

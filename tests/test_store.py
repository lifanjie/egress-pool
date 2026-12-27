import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from app.config import settings
from app.models import LeaseRequest, ProxyCreate, ProxyNode, ProxyProtocol, ProxySource, ReportRequest
from app.store import MemoryStore, make_node_id


async def make_store_with_node(**overrides):
    store = MemoryStore()
    payload = {
        "host": "proxy.example.com",
        "port": 8080,
        "protocol": ProxyProtocol.http,
        "source": ProxySource.free,
        "country": "us",
    }
    payload.update(overrides)
    item = ProxyCreate(**payload)
    node = await store.add_node(item, make_node_id(item))
    return store, node


def test_make_node_id_is_stable_and_normalises_host():
    first = ProxyCreate(host="Proxy.Example.com", port=8080, source="free")
    second = ProxyCreate(
        host="proxy.example.com", port=8080, source="free", provider=""
    )
    assert make_node_id(first) == make_node_id(second)


async def test_reimport_preserves_health_state():
    store, node = await make_store_with_node()
    await store.report(node.node_id, ReportRequest(outcome="success"))
    before = await store.get_node(node.node_id)
    assert before is not None and before.score > 0

    refreshed = ProxyCreate(
        host="proxy.example.com",
        port=8080,
        source="free",
        country="de",
        metadata={"source_version": 2},
    )
    updated = await store.add_node(refreshed, make_node_id(refreshed))
    assert updated.node_id == node.node_id
    assert updated.country == "DE"
    assert updated.score == before.score
    assert updated.success_rate == before.success_rate
    assert updated.metadata == {"source_version": 2}


async def test_reimport_uses_same_node_lock_as_reports():
    store, node = await make_store_with_node()
    await store.report(node.node_id, ReportRequest(outcome="success"))
    async with store._node_lock(node.node_id):
        import_task = asyncio.create_task(
            store.add_node(
                ProxyCreate(
                    host="proxy.example.com",
                    port=8080,
                    source="free",
                    metadata={"import": 1},
                ),
                node.node_id,
            )
        )
        await asyncio.sleep(0)
        assert not import_task.done()
    updated = await import_task
    assert updated.score > 0
    assert updated.metadata == {"import": 1}


async def test_report_success_and_failure_scoring():
    store, node = await make_store_with_node()

    success = await store.report(
        node.node_id, ReportRequest(outcome="success", latency_ms=150)
    )
    assert success is not None
    assert success.consecutive_failures == 0
    assert success.success_rate == pytest.approx(0.2)
    assert success.score == pytest.approx(20)
    assert success.latency_ms == 150

    timeout = await store.report(
        node.node_id, ReportRequest(outcome="timeout")
    )
    assert timeout is not None
    assert timeout.consecutive_failures == 1
    assert timeout.score == pytest.approx(0)
    assert timeout.cooldown_until is None

    rejected = await store.report(
        node.node_id, ReportRequest(outcome="upstream_rejected")
    )
    assert rejected is not None
    assert rejected.consecutive_failures == 2
    assert rejected.cooldown_until is not None
    assert rejected.cooldown_until > datetime.now(timezone.utc)


async def test_report_three_failures_cooldown_and_success_recovery():
    store, node = await make_store_with_node()
    for _ in range(2):
        current = await store.report(
            node.node_id, ReportRequest(outcome="connect_error")
        )
        assert current is not None and current.cooldown_until is None
    current = await store.report(
        node.node_id, ReportRequest(outcome="connect_error")
    )
    assert current is not None and current.cooldown_until is not None
    assert await store.lease(LeaseRequest()) is None

    recovered = await store.report(
        node.node_id, ReportRequest(outcome="success")
    )
    assert recovered is not None
    assert recovered.cooldown_until is None
    assert recovered.consecutive_failures == 0
    assert (await store.lease(LeaseRequest())) is not None


async def test_health_check_threshold_and_recovery(monkeypatch):
    monkeypatch.setattr(settings, "failure_cooldown_seconds", 120)
    store, node = await make_store_with_node()

    first = await store.health_check(node.node_id, False, None)
    assert first is not None
    assert first.consecutive_failures == 1
    assert first.cooldown_until is None

    second = await store.health_check(node.node_id, False, None)
    assert second is not None
    assert second.consecutive_failures == 2
    assert second.cooldown_until is not None
    assert (await store.lease(LeaseRequest())) is None

    recovered = await store.health_check(node.node_id, True, 100)
    assert recovered is not None
    assert recovered.consecutive_failures == 0
    assert recovered.cooldown_until is None
    assert recovered.success_rate == pytest.approx(0.3)
    assert recovered.latency_ms == 100
    assert recovered.last_checked_at is not None
    assert recovered.score > 0
    assert (await store.lease(LeaseRequest())) is not None


async def test_lease_filters_and_disabled_nodes():
    store = MemoryStore()
    http_us = ProxyCreate(
        host="us.example.com", port=8000, source="free", country="us"
    )
    https_de = ProxyCreate(
        host="de.example.com",
        port=8443,
        protocol=ProxyProtocol.https,
        source=ProxySource.commercial_list,
        country="de",
    )
    disabled = ProxyCreate(
        host="disabled.example.com", port=9000, source="free"
    )
    for item in (http_us, https_de, disabled):
        await store.add_node(item, make_node_id(item))
    disabled_node = (await store.list_nodes())[2]
    disabled_node.enabled = False
    await store.save_node(disabled_node)

    request = LeaseRequest(country="de", protocols=[ProxyProtocol.https])
    selected = await store.lease(request)
    assert selected is not None
    assert selected.host == "de.example.com"

    assert await store.lease(LeaseRequest(country="jp")) is None
    assert await store.lease(LeaseRequest(protocols=[ProxyProtocol.https], sources=[ProxySource.free])) is None
    assert await store.lease(LeaseRequest(country="cn")) is None


async def test_summary_counts():
    store = MemoryStore()
    for host, country, source in (
        ("a.example.com", "us", "free"),
        ("b.example.com", "de", "commercial_list"),
        ("c.example.com", "de", "commercial_list"),
    ):
        item = ProxyCreate(host=host, port=8000, source=source, country=country)
        await store.add_node(item, make_node_id(item))
    summary = await store.summary()
    assert summary["total_nodes"] == 3
    assert summary["enabled_nodes"] == 3
    assert summary["available_now"] == 3
    assert summary["by_source"] == {"free": 1, "commercial_list": 2}
    assert summary["by_country"] == {"US": 1, "DE": 2}


async def test_lease_can_filter_by_provider():
    store = MemoryStore()
    for host, provider in (("qg.example.com", "qingguo"), ("other.example.com", "other")):
        item = ProxyCreate(
            host=host,
            port=8000,
            source="commercial_list",
            country="cn",
            provider=provider,
        )
        await store.add_node(item, make_node_id(item))

    selected = await store.lease(LeaseRequest(providers=["QINGGUO"]))
    assert selected is not None
    assert selected.provider == "qingguo"
    assert await store.lease(LeaseRequest(providers=["missing"])) is None


async def test_lease_excludes_nodes_inside_expiry_margin():
    store = MemoryStore()
    now = datetime.now(timezone.utc)
    nearly_expired = ProxyCreate(
        host="expiring.example.com",
        port=8000,
        source="commercial_list",
        provider="qingguo",
        expires_at=now + timedelta(seconds=settings.min_remaining_ttl_seconds - 1),
    )
    await store.add_node(nearly_expired, make_node_id(nearly_expired))
    assert await store.lease(LeaseRequest(providers=["qingguo"])) is None

    usable = ProxyCreate(
        host="fresh.example.com",
        port=8000,
        source="commercial_list",
        provider="qingguo",
        expires_at=now + timedelta(seconds=settings.min_remaining_ttl_seconds + 120),
    )
    await store.add_node(usable, make_node_id(usable))
    selected = await store.lease(LeaseRequest(providers=["qingguo"]))
    assert selected is not None and selected.host == "fresh.example.com"


async def test_upstream_rejected_quarantines_dynamic_node_until_expiry():
    store = MemoryStore()
    now = datetime.now(timezone.utc)
    item = ProxyCreate(
        host="dynamic.example.com",
        port=8000,
        source="commercial_list",
        provider="qingguo",
        expires_at=now + timedelta(minutes=20),
    )
    node = await store.add_node(item, make_node_id(item))
    rejected = await store.report(
        node.node_id, ReportRequest(outcome="upstream_rejected")
    )
    assert rejected is not None
    assert rejected.expires_at is not None
    assert rejected.cooldown_until is not None
    assert rejected.cooldown_until >= rejected.expires_at
    assert await store.lease(LeaseRequest(providers=["qingguo"])) is None


async def test_summary_reports_expired_expiring_and_provider_counts(monkeypatch):
    store = MemoryStore()
    now = datetime.now(timezone.utc)
    for host, provider, expires_at in (
        ("expired.example.com", "qingguo", now - timedelta(seconds=1)),
        ("soon.example.com", "qingguo", now + timedelta(seconds=120)),
        ("later.example.com", "other", now + timedelta(hours=1)),
    ):
        item = ProxyCreate(
            host=host,
            port=8000,
            source="commercial_list",
            provider=provider,
            expires_at=expires_at,
        )
        await store.add_node(item, make_node_id(item))
    summary = await store.summary()
    assert summary["expired_nodes"] == 1
    assert summary["expiring_soon_nodes"] == 1
    assert summary["by_provider"] == {"qingguo": 2, "other": 1}
    assert summary["available_now"] == 2


async def test_reimport_without_expiry_preserves_existing_deadline():
    store = MemoryStore()
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(minutes=30)
    item = ProxyCreate(
        host="keep-expiry.example.com",
        port=8000,
        source="commercial_list",
        provider="qingguo",
        expires_at=expires_at,
    )
    node = await store.add_node(item, make_node_id(item))
    refreshed = ProxyCreate(
        host="keep-expiry.example.com",
        port=8000,
        source="commercial_list",
        provider="qingguo",
        metadata={"source_version": 3},
    )
    updated = await store.add_node(refreshed, node.node_id)
    assert updated.expires_at == expires_at
    assert updated.metadata == {"source_version": 3}

import pytest

from app.config import settings


def node_payload(**overrides):
    payload = {
        "host": "proxy.example.com",
        "port": 8080,
        "protocol": "http",
        "source": "free",
        "country": "us",
        "username": "user name",
        "password": "p@ss:word",
        "provider": "test-provider",
    }
    payload.update(overrides)
    return payload


def add_node(client, admin_headers, **overrides):
    response = client.post(
        "/v1/admin/nodes",
        json=node_payload(**overrides),
        headers=admin_headers,
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_requires_api_key(client):
    response = client.post("/v1/proxies/lease", json={})
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "ApiKey"


def test_invalid_api_key_rejected(client, business_headers):
    response = client.post(
        "/v1/proxies/lease",
        json={},
        headers={"X-API-Key": "wrong-key"},
    )
    assert response.status_code == 401
    assert response.json() == {"detail": "invalid api key"}


def test_health_shape_and_security_headers(client):
    response = client.get("/v1/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["storage"] == "memory"
    assert body["redis"] == "not_used"
    assert body["version"] == "0.2.0"
    assert "timestamp" in body
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert len(response.headers["x-request-id"]) == 32


def test_docs_are_disabled_by_default(client):
    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404


def test_admin_requires_admin_key(client, business_headers, admin_headers):
    assert client.get("/v1/admin/nodes").status_code == 401
    assert (
        client.get("/v1/admin/nodes", headers=business_headers).status_code == 401
    )
    response = client.get("/v1/admin/nodes", headers=admin_headers)
    assert response.status_code == 200
    assert response.json() == []


def test_node_lease_report_and_fast_cooldown(
    client, business_headers, admin_headers
):
    created = add_node(client, admin_headers)
    node_id = created["node_id"]
    assert created["country"] == "US"
    assert "username" not in created
    assert "password" not in created

    listed = client.get("/v1/admin/nodes", headers=admin_headers).json()
    assert len(listed) == 1
    assert listed[0]["node_id"] == node_id
    assert "username" not in listed[0]
    assert "password" not in listed[0]

    lease = client.post(
        "/v1/proxies/lease",
        json={"country": "us", "protocols": ["http"], "sources": ["free"]},
        headers=business_headers,
    )
    assert lease.status_code == 200
    rented = lease.json()
    assert rented["node_id"] == node_id
    assert rented["country"] == "US"
    assert rented["source"] == "free"
    assert rented["provider"] == "test-provider"
    assert rented["proxy_url"] == (
        "http://user%20name:p%40ss%3Aword@proxy.example.com:8080"
    )
    assert "username" not in rented

    success = client.post(
        f"/v1/proxies/{node_id}/report",
        json={"outcome": "success", "latency_ms": 123.5},
        headers=business_headers,
    )
    assert success.status_code == 200
    state = success.json()
    assert state["consecutive_failures"] == 0
    assert state["success_rate"] == pytest.approx(0.2)
    assert state["latency_ms"] == 123.5
    assert state["score"] == pytest.approx(20.0)
    assert "username" not in state
    assert "password" not in state

    rejected = client.post(
        f"/v1/proxies/{node_id}/report",
        json={"outcome": "upstream_rejected", "detail": "HTTP 429"},
        headers=business_headers,
    )
    assert rejected.status_code == 200
    state = rejected.json()
    assert state["consecutive_failures"] == 1
    assert state["cooldown_until"] is not None

    unavailable = client.post(
        "/v1/proxies/lease", json={}, headers=business_headers
    )
    assert unavailable.status_code == 503
    assert unavailable.headers["retry-after"] == "30"

    summary = client.get("/v1/admin/summary", headers=admin_headers)
    assert summary.status_code == 200
    data = summary.json()
    assert data["total_nodes"] == 1
    assert data["enabled_nodes"] == 1
    assert data["cooling_down_nodes"] == 1
    assert data["available_now"] == 0
    assert data["by_source"] == {"free": 1}
    assert data["by_country"] == {"US": 1}


def test_three_consecutive_connect_errors_trigger_cooldown(
    client, business_headers, admin_headers
):
    node_id = add_node(client, admin_headers)["node_id"]
    for attempt in range(1, 4):
        response = client.post(
            f"/v1/proxies/{node_id}/report",
            json={"outcome": "timeout"},
            headers=business_headers,
        )
        assert response.status_code == 200
        body = response.json()
        assert body["consecutive_failures"] == attempt
        if attempt < 3:
            assert body["cooldown_until"] is None
        else:
            assert body["cooldown_until"] is not None


def test_filters_and_no_eligible_node(client, business_headers, admin_headers):
    us_id = add_node(client, admin_headers, host="us.proxy.example.com")["node_id"]
    de_id = add_node(
        client,
        admin_headers,
        host="de.proxy.example.com",
        country="de",
        protocol="https",
        source="commercial_list",
    )["node_id"]

    missing = client.post(
        "/v1/proxies/lease",
        json={"country": "jp"},
        headers=business_headers,
    )
    assert missing.status_code == 503

    leases = {
        client.post(
            "/v1/proxies/lease",
            json={"country": "de", "protocols": ["https"]},
            headers=business_headers,
        ).json()["node_id"]
        for _ in range(5)
    }
    assert leases == {de_id}

    wrong_protocol = client.post(
        "/v1/proxies/lease",
        json={"protocols": ["https"], "sources": ["free"]},
        headers=business_headers,
    )
    assert wrong_protocol.status_code == 503

    wrong_source = client.post(
        "/v1/proxies/lease",
        json={"sources": ["commercial_gateway"]},
        headers=business_headers,
    )
    assert wrong_source.status_code == 503

    us_lease = client.post(
        "/v1/proxies/lease",
        json={"country": "us", "sources": ["free"]},
        headers=business_headers,
    )
    assert us_lease.status_code == 200
    assert us_lease.json()["node_id"] == us_id


def test_bulk_import_and_delete(client, business_headers, admin_headers):
    payload = [
        node_payload(host="one.proxy.example.com", country="us"),
        node_payload(
            host="two.proxy.example.com",
            port=8443,
            protocol="https",
            country="gb",
            source="commercial_gateway",
        ),
    ]
    response = client.post(
        "/v1/admin/nodes/bulk", json=payload, headers=admin_headers
    )
    assert response.status_code == 200
    imported = response.json()
    assert len(imported) == 2
    assert {item["country"] for item in imported} == {"US", "GB"}

    node_id = imported[0]["node_id"]
    deleted = client.delete(f"/v1/admin/nodes/{node_id}", headers=admin_headers)
    assert deleted.status_code == 204
    assert deleted.content == b""
    assert (
        client.delete(f"/v1/admin/nodes/{node_id}", headers=admin_headers).status_code
        == 404
    )
    assert len(client.get("/v1/admin/nodes", headers=admin_headers).json()) == 1


def test_rate_limit_blocks_excess_requests(
    client, business_headers, admin_headers, monkeypatch
):
    monkeypatch.setattr(
        settings,
        "rate_limit_per_minute",
        2,
    )
    for _ in range(2):
        response = client.post(
            "/v1/proxies/lease", json={}, headers=business_headers
        )
        assert response.status_code == 503

    limited = client.post("/v1/proxies/lease", json={}, headers=business_headers)
    assert limited.status_code == 429
    assert limited.json() == {"detail": "rate limit exceeded"}
    assert 1 <= int(limited.headers["retry-after"]) <= 60

    # Admin and business keys use separate buckets.
    summary = client.get("/v1/admin/summary", headers=admin_headers)
    assert summary.status_code == 200


def test_invalid_report_outcome_is_rejected(
    client, business_headers, admin_headers
):
    node_id = add_node(client, admin_headers)["node_id"]
    response = client.post(
        f"/v1/proxies/{node_id}/report",
        json={"outcome": "made-up"},
        headers=business_headers,
    )
    assert response.status_code == 422


def test_report_missing_node_returns_404(client, business_headers):
    response = client.post(
        "/v1/proxies/does-not-exist/report",
        json={"outcome": "success"},
        headers=business_headers,
    )
    assert response.status_code == 404


def test_lease_expiry_never_exceeds_node_expiry(
    client, business_headers, admin_headers, monkeypatch
):
    from datetime import datetime, timedelta, timezone

    monkeypatch.setattr(settings, "lease_ttl_seconds", 300)
    node_expiry = datetime.now(timezone.utc) + timedelta(seconds=90)
    created = add_node(
        client,
        admin_headers,
        host="expiring.proxy.example.com",
        expires_at=node_expiry.isoformat(),
    )
    leased = client.post(
        "/v1/proxies/lease",
        json={},
        headers=business_headers,
    )
    assert leased.status_code == 200
    body = leased.json()
    assert body["node_id"] == created["node_id"]
    assert body["expires_at"] == body["node_expires_at"]

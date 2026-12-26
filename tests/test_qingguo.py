import json
from datetime import datetime, timezone

import httpx
import pytest

from app.models import ProxyCreate, ProxyProtocol, ProxySource
from app.qingguo import (
    QingguoAPIError,
    QingguoLongTermAdapter,
    _normalise_tasks,
    _parse_deadline,
    _parse_server,
)
from app.qingguo_sync import build_parser, sync


def make_adapter(handler, **kwargs):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    adapter = QingguoLongTermAdapter(
        "qg-api-key-secret",
        client=client,
        **kwargs,
    )
    return adapter, client


def query_payload(tasks):
    return {
        "code": "SUCCESS",
        "data": {"tasks": tasks, "num": len(tasks) if isinstance(tasks, list) else 1},
        "request_id": "qg-request-1",
    }


def qg_resource(**overrides):
    resource = {
        "proxy_ip": "198.51.100.77",
        "server": "203.0.113.10:12345",
        "area": "福建省泉州市",
        "isp": "电信",
        "deadline": "2027-01-01 00:00:00",
    }
    resource.update(overrides)
    return resource


async def test_channels_and_optional_api_password():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "code": "SUCCESS",
                "data": {"total": 8, "idle": 3},
                "request_id": "req-1",
            },
        )

    adapter, client = make_adapter(handler, api_pwd="api-password-secret")
    async with client:
        assert await adapter.channels() == {"total": 8, "idle": 3}

    assert requests[0].url.path == "/channels"
    assert requests[0].url.params["key"] == "qg-api-key-secret"
    assert requests[0].url.params["pwd"] == "api-password-secret"

    requests.clear()
    adapter2, client2 = make_adapter(handler)
    async with client2:
        assert await adapter2.channels() == {"total": 8, "idle": 3}
    assert "pwd" not in requests[0].url.params


async def test_query_uses_server_not_proxy_ip_and_carries_auth():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(
            200,
            json=query_payload(
                {
                    "task_id": "task-abc",
                    "ips": [qg_resource()],
                    "num": 1,
                }
            ),
        )

    adapter, client = make_adapter(
        handler,
        auth_key="proxy-auth-user",
        auth_pwd="proxy-auth-pass",
    )
    async with client:
        nodes = await adapter.discover()

    assert len(nodes) == 1
    node = nodes[0]
    assert node.host == "203.0.113.10"  # server field
    assert node.port == 12345
    assert node.host != "198.51.100.77"  # never use proxy_ip as proxy address
    assert node.protocol is ProxyProtocol.http
    assert node.source is ProxySource.commercial_list
    assert node.country == "CN"
    assert node.username == "proxy-auth-user"
    assert node.password == "proxy-auth-pass"
    assert node.provider == "qingguo"
    assert node.metadata["task_id"] == "task-abc"
    assert node.metadata["proxy_ip"] == "198.51.100.77"
    assert node.metadata["area"] == "福建省泉州市"
    assert node.metadata["isp"] == "电信"
    assert seen[0].url.path == "/query"
    assert seen[0].url.params["key"] == "qg-api-key-secret"
    assert "pwd" not in seen[0].url.params


async def test_query_accepts_list_and_mapping_shapes_and_deduplicates():
    resource = qg_resource(area_code=350500, isp_code=1)
    task = {"task_id": "task-list", "ips": [resource, resource]}
    payload = query_payload([task])

    async def handler(request):
        if handler.calls == 0:
            handler.calls += 1
            return httpx.Response(200, json=payload)
        handler.calls += 1
        return httpx.Response(
            200,
            json=query_payload({"task-keyed": {"ips": [qg_resource(server="203.0.113.11:23456")]}}),
        )

    handler.calls = 0
    adapter, client = make_adapter(handler)
    async with client:
        first = await adapter.discover()
        second = await adapter.discover()

    assert len(first) == 1  # duplicate resource deduplicated
    assert first[0].metadata["area_code"] == 350500
    assert first[0].metadata["isp_code"] == 1
    assert len(second) == 1
    assert second[0].metadata["task_id"] == "task-keyed"
    assert second[0].host == "203.0.113.11"


async def test_query_skips_invalid_server_and_never_falls_back_to_proxy_ip():
    payload = query_payload(
        [
            {
                "task_id": "task-bad",
                "ips": [
                    qg_resource(server="not-a-host-port"),
                    qg_resource(server=None),
                    {"proxy_ip": "198.51.100.99"},  # no server field
                    qg_resource(server="[2001:db8::1]:3128"),
                ],
            }
        ]
    )

    async def handler(request):
        return httpx.Response(200, json=payload)

    adapter, client = make_adapter(handler)
    async with client:
        nodes = await adapter.discover()

    assert len(nodes) == 1
    assert nodes[0].host == "2001:db8::1"
    assert nodes[0].port == 3128
    assert {node.host for node in nodes} == {"2001:db8::1"}


async def test_allocate_uses_documented_get_parameters():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "code": "SUCCESS",
                "data": {
                    "task_id": "task-new",
                    "ips": [qg_resource()],
                    "num": 1,
                },
                "request_id": "req-alloc",
            },
        )

    adapter, client = make_adapter(handler, api_pwd="api-password-secret")
    async with client:
        result = await adapter.allocate(2, area="福建省泉州市", isp=1)

    assert result["task_id"] == "task-new"
    assert result["num"] == 1
    assert result["ips"][0]["server"] == "203.0.113.10:12345"
    request = seen[0]
    assert request.url.path == "/get"
    assert request.url.params["key"] == "qg-api-key-secret"
    assert request.url.params["pwd"] == "api-password-secret"
    assert request.url.params["num"] == "2"
    assert request.url.params["area"] == "福建省泉州市"
    assert request.url.params["isp"] == "1"


async def test_structured_error_does_not_leak_credentials():
    def handler(request):
        return httpx.Response(
            400,
            json={
                "code": "INVALID_KEY",
                "message": "Key不存在或已过期",
                "request_id": "req-error",
            },
        )

    adapter, client = make_adapter(handler, api_pwd="api-password-secret")
    async with client:
        with pytest.raises(QingguoAPIError) as captured:
            await adapter.channels()

    error = captured.value
    assert error.code == "INVALID_KEY"
    assert error.request_id == "req-error"
    assert "INVALID_KEY" in str(error)
    assert "qg-api-key-secret" not in str(error)
    assert "api-password-secret" not in str(error)


def test_input_validation_and_helpers():
    with pytest.raises(ValueError):
        QingguoLongTermAdapter("")
    with pytest.raises(ValueError):
        QingguoLongTermAdapter("key", auth_key="only-user")
    with pytest.raises(ValueError):
        QingguoLongTermAdapter("key", auth_pwd="only-password")

    assert _parse_server("203.0.113.10:8080") == ("203.0.113.10", 8080)
    assert _parse_server("[2001:db8::1]:8080") == ("2001:db8::1", 8080)
    assert _parse_server("198.51.100.1") is None
    assert _parse_server("http://198.51.100.1:8080") is None
    assert _parse_server("198.51.100.1:0") is None

    assert _normalise_tasks(None) == []
    assert _normalise_tasks({"ips": []})[0]["ips"] == []
    assert {task["task_id"] for task in _normalise_tasks({"t1": {}, "t2": {}})} == {
        "t1",
        "t2",
    }


class FakeAdapter:
    def __init__(self, nodes, *, channels=(2, 0)):
        self.nodes = nodes
        self.channel_counts = {"total": channels[0], "idle": channels[1]}
        self.allocations = []

    async def channels(self):
        return dict(self.channel_counts)

    async def allocate(self, num, *, area=None, isp=None):
        self.allocations.append({"num": num, "area": area, "isp": isp})
        return {"task_id": "task-new", "num": num, "ips": []}

    async def discover(self):
        return list(self.nodes)


def make_proxy_node(host="203.0.113.10", port=12345, provider="qingguo"):
    return ProxyCreate(
        host=host,
        port=port,
        source=ProxySource.commercial_list,
        country="CN",
        username="auth-user",
        password="auth-pass",
        provider=provider,
        metadata={"task_id": "task-abc"},
    )


async def test_sync_upserts_and_prunes_only_own_stale_nodes():
    actions = []
    existing = [
        # Still active: must stay.
        {
            "node_id": "keep-1",
            "host": "203.0.113.10",
            "port": 12345,
            "provider": "qingguo",
        },
        # Same provider but no longer returned by Qingguo: prune.
        {
            "node_id": "stale-1",
            "host": "203.0.113.99",
            "port": 9999,
            "provider": "qingguo",
        },
        # Different provider: never prune.
        {
            "node_id": "other-1",
            "host": "198.51.100.1",
            "port": 4321,
            "provider": "someone-else",
        },
    ]

    async def handler(request):
        actions.append((request.method, request.url.path, request.headers.get("x-api-key")))
        if request.method == "POST" and request.url.path == "/v1/admin/nodes/bulk":
            payload = json.loads(request.content)
            return httpx.Response(200, json=[{**item, "node_id": f"id-{i}"} for i, item in enumerate(payload)])
        if request.method == "GET" and request.url.path == "/v1/admin/nodes":
            return httpx.Response(200, json=existing)
        if request.method == "DELETE" and request.url.path == "/v1/admin/nodes/stale-1":
            return httpx.Response(204)
        raise AssertionError(f"unexpected admin request: {request.method} {request.url}")

    admin = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://admin.test"
    )
    args = build_parser().parse_args(["--prune", "--provider", "qingguo"])
    async with admin:
        result = await sync(
            args,
            env={"QG_API_KEY": "qg-key", "EGRESS_POOL_ADMIN_KEY": "admin-key"},
            adapter=FakeAdapter([make_proxy_node()]),
            admin_client=admin,
        )

    assert result == {"active": 1, "upserted": 1, "pruned": 1, "allocated": 0}
    assert ("POST", "/v1/admin/nodes/bulk", "admin-key") in actions
    assert ("GET", "/v1/admin/nodes", "admin-key") in actions
    assert ("DELETE", "/v1/admin/nodes/stale-1", "admin-key") in actions
    assert not any(action[1].endswith("keep-1") for action in actions)
    assert not any(action[1].endswith("other-1") for action in actions)


async def test_sync_dry_run_does_not_allocate_or_write():
    def forbidden_admin(request):
        raise AssertionError("dry-run must not call the admin API")

    admin = httpx.AsyncClient(
        transport=httpx.MockTransport(forbidden_admin), base_url="http://admin.test"
    )
    args = build_parser().parse_args(["--allocate-idle", "--dry-run"])
    fake = FakeAdapter([make_proxy_node()], channels=(2, 2))
    async with admin:
        result = await sync(
            args,
            env={"QG_API_KEY": "qg-key", "EGRESS_POOL_ADMIN_KEY": "admin-key"},
            adapter=fake,
            admin_client=admin,
        )
    assert result["upserted"] == 0
    assert result["allocated"] == 0
    assert fake.allocations == []


async def test_sync_allocate_idle_calls_allocate_then_syncs():
    calls = []

    async def handler(request):
        calls.append((request.method, request.url.path))
        payload = json.loads(request.content)
        return httpx.Response(200, json=[{**item, "node_id": "n1"} for item in payload])

    admin = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://admin.test"
    )
    args = build_parser().parse_args(["--allocate-idle", "--area", "350500", "--isp", "1"])
    fake = FakeAdapter([make_proxy_node()], channels=(3, 2))
    async with admin:
        result = await sync(
            args,
            env={"QG_API_KEY": "qg-key", "EGRESS_POOL_ADMIN_KEY": "admin-key"},
            adapter=fake,
            admin_client=admin,
        )
    assert result["allocated"] == 2
    assert fake.allocations == [{"num": 2, "area": "350500", "isp": 1}]
    assert calls == [("POST", "/v1/admin/nodes/bulk")]


async def test_sync_refuses_allocate_more_than_idle_channels():
    admin = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=[])),
        base_url="http://admin.test",
    )
    args = build_parser().parse_args(["--allocate", "5"])
    fake = FakeAdapter([], channels=(3, 2))
    async with admin:
        with pytest.raises(ValueError, match="exceeds available idle channels"):
            await sync(
                args,
                env={"QG_API_KEY": "qg-key", "EGRESS_POOL_ADMIN_KEY": "admin-key"},
                adapter=fake,
                admin_client=admin,
            )
    assert fake.allocations == []


def test_parse_deadline_treats_beijing_naive_time_as_utc_plus_eight():
    parsed = _parse_deadline("2027-01-01 00:00:00")
    assert parsed == datetime(2026, 12, 31, 16, 0, tzinfo=timezone.utc)
    assert _parse_deadline("2027-01-01T00:00:00+08:00") == parsed
    assert _parse_deadline("not-a-date") is None
    assert _parse_deadline(None) is None


async def test_discover_track_expiry_sets_node_expires_at_from_deadline():
    def handler(request):
        return httpx.Response(
            200,
            json=query_payload(
                [
                    {
                        "task_id": "task-exp",
                        "ips": [qg_resource(deadline="2026-12-26 20:00:00")],
                    }
                ]
            ),
        )

    adapter, client = make_adapter(handler, track_expiry=True)
    async with client:
        nodes = await adapter.discover()
    assert len(nodes) == 1
    assert nodes[0].expires_at == datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
    assert nodes[0].metadata["deadline"] == "2026-12-26 20:00:00"


async def test_discover_track_expiry_skips_missing_or_invalid_deadline():
    def handler(request):
        return httpx.Response(
            200,
            json=query_payload(
                [
                    {
                        "task_id": "task-mixed",
                        "ips": [
                            qg_resource(server="203.0.113.20:8000", deadline=None),
                            qg_resource(server="203.0.113.21:8001", deadline="bad"),
                            qg_resource(server="203.0.113.22:8002", deadline="2026-12-26 20:00:00"),
                        ],
                    }
                ]
            ),
        )

    adapter, client = make_adapter(handler, track_expiry=True)
    async with client:
        nodes = await adapter.discover()
    assert [node.host for node in nodes] == ["203.0.113.22"]
    assert nodes[0].expires_at is not None


async def test_sync_allocate_idle_max_allocate_limits_each_run_for_staggering():
    calls = []

    async def handler(request):
        calls.append(request.url.path)
        payload = json.loads(request.content)
        return httpx.Response(200, json=[{**item, "node_id": "n1"} for item in payload])

    admin = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://admin.test"
    )
    args = build_parser().parse_args(["--allocate-idle", "--max-allocate", "1"])
    fake = FakeAdapter([make_proxy_node()], channels=(5, 4))
    async with admin:
        result = await sync(
            args,
            env={"QG_API_KEY": "qg-key", "EGRESS_POOL_ADMIN_KEY": "admin-key"},
            adapter=fake,
            admin_client=admin,
        )
    assert result["allocated"] == 1
    assert fake.allocations == [{"num": 1, "area": None, "isp": None}]
    assert calls == ["/v1/admin/nodes/bulk"]


async def test_sync_max_allocate_requires_allocate_idle():
    admin = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=[])),
        base_url="http://admin.test",
    )
    args = build_parser().parse_args(["--max-allocate", "1"])
    async with admin:
        with pytest.raises(ValueError, match="requires --allocate-idle"):
            await sync(
                args,
                env={"QG_API_KEY": "qg-key", "EGRESS_POOL_ADMIN_KEY": "admin-key"},
                adapter=FakeAdapter([], channels=(5, 4)),
                admin_client=admin,
            )


async def test_dynamic_tunnel_query_list_shape_skips_deadline_gate():
    def handler(request):
        return httpx.Response(
            200,
            json={
                "code": "SUCCESS",
                "data": [
                    {"server": "tunpool-test.qg.net:20882", "distinct": False},
                ],
                "request_id": "tunnel-query-1",
            },
        )

    adapter, client = make_adapter(handler, track_expiry=True)
    async with client:
        nodes = await adapter.discover()
    assert len(nodes) == 1
    node = nodes[0]
    assert node.host == "tunpool-test.qg.net"
    assert node.port == 20882
    assert node.expires_at is None
    assert node.metadata["dynamic_tunnel"] is True
    assert node.metadata["distinct"] is False
    assert "task_id" not in node.metadata


async def test_dynamic_tunnel_get_list_shape_counts_allocated_endpoint():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "code": "SUCCESS",
                "data": [
                    {"server": "tunpool-test.qg.net:20882", "distinct": False},
                ],
                "request_id": "tunnel-get-1",
            },
        )

    adapter, client = make_adapter(handler)
    async with client:
        result = await adapter.allocate(1)
    assert result["num"] == 1
    assert result["ips"] == [
        {"server": "tunpool-test.qg.net:20882", "distinct": False}
    ]
    assert seen[0].url.path == "/get"
    assert seen[0].url.params["num"] == "1"
    assert _normalise_tasks(
        [{"server": "tunpool-test.qg.net:20882", "distinct": False}]
    )[0]["dynamic_tunnel"] is True

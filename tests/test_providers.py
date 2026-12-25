from app.models import ProxyCreate, ProxySource
from app.providers import DynamicGatewayAdapter, JsonListAdapter, StaticListAdapter


async def test_static_and_dynamic_gateway_adapters():
    static_node = ProxyCreate(host="static.example.com", port=8080, source="free")
    assert await StaticListAdapter("free-list", [static_node]).discover() == [static_node]

    gateway = await DynamicGatewayAdapter(
        "gateway-a", "gw.example.com", 9000, "user", "pass"
    ).discover()
    assert len(gateway) == 1
    assert gateway[0].source is ProxySource.commercial_gateway
    assert gateway[0].provider == "gateway-a"
    assert gateway[0].username == "user"


async def test_json_list_adapter_normalises_provider_fields(monkeypatch):
    payload = {
        "proxies": [
            {
                "host": "one.example.com",
                "port": 8080,
                "country": "us",
                "source": "free",
                "provider": "ignored",
            }
        ]
    }
    captured = {}

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return payload

    class FakeClient:
        def __init__(self, **kwargs):
            captured["kwargs"] = kwargs

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def get(self, url, headers=None):
            captured["url"] = url
            captured["headers"] = headers
            return FakeResponse()

    monkeypatch.setattr("app.providers.httpx.AsyncClient", FakeClient)
    adapter = JsonListAdapter(
        "commercial-a",
        "https://provider.example/list",
        headers={"Authorization": "Bearer token"},
    )
    nodes = await adapter.discover()
    assert len(nodes) == 1
    assert nodes[0].source is ProxySource.commercial_list
    assert nodes[0].provider == "commercial-a"
    assert nodes[0].country == "US"
    assert captured["url"] == "https://provider.example/list"
    assert captured["headers"] == {"Authorization": "Bearer token"}

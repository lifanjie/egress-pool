from abc import ABC, abstractmethod

import httpx

from app.models import ProxyCreate, ProxySource


class ProviderAdapter(ABC):
    name: str

    @abstractmethod
    async def discover(self) -> list[ProxyCreate]:
        raise NotImplementedError


class StaticListAdapter(ProviderAdapter):
    def __init__(self, name: str, nodes: list[ProxyCreate]):
        self.name = name
        self.nodes = nodes

    async def discover(self) -> list[ProxyCreate]:
        return self.nodes


class JsonListAdapter(ProviderAdapter):
    """Adapter for a JSON provider endpoint returning a list of proxies.

    Each item uses the ProxyCreate shape: host, port, optional protocol,
    country, username, password and metadata. The provider name and source are
    supplied by the adapter.
    """

    def __init__(
        self,
        name: str,
        url: str,
        headers: dict[str, str] | None = None,
        source: ProxySource = ProxySource.commercial_list,
    ):
        self.name = name
        self.url = url
        self.headers = headers or {}
        self.source = source

    async def discover(self) -> list[ProxyCreate]:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.get(self.url, headers=self.headers)
            response.raise_for_status()
            payload = response.json()
        items = payload.get("proxies", payload) if isinstance(payload, dict) else payload
        if not isinstance(items, list):
            raise ValueError("provider response must contain a list of proxies")
        nodes: list[ProxyCreate] = []
        for item in items:
            node = dict(item)
            node.pop("source", None)
            node.pop("provider", None)
            nodes.append(
                ProxyCreate(
                    source=self.source,
                    provider=self.name,
                    **node,
                )
            )
        return nodes


class DynamicGatewayAdapter(ProviderAdapter):
    """A commercial rotating gateway represented as one proxied endpoint."""

    def __init__(
        self,
        name: str,
        host: str,
        port: int,
        username: str | None = None,
        password: str | None = None,
    ):
        self.name = name
        self.host = host
        self.port = port
        self.username = username
        self.password = password

    async def discover(self) -> list[ProxyCreate]:
        return [
            ProxyCreate(
                source=ProxySource.commercial_gateway,
                provider=self.name,
                host=self.host,
                port=self.port,
                username=self.username,
                password=self.password,
            )
        ]

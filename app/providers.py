from abc import ABC, abstractmethod
from typing import AsyncIterator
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
    def __init__(self, name: str, url: str, headers: dict[str, str] | None = None):
        self.name, self.url, self.headers = name, url, headers or {}
    async def discover(self) -> list[ProxyCreate]:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.get(self.url, headers=self.headers)
            response.raise_for_status()
            payload = response.json()
        items = payload.get("proxies", payload) if isinstance(payload, dict) else payload
        return [ProxyCreate(source=ProxySource.commercial_list, provider=self.name, **item) for item in items]

class DynamicGatewayAdapter(ProviderAdapter):
    def __init__(self, name: str, host: str, port: int, username: str | None = None, password: str | None = None):
        self.name, self.host, self.port = name, host, port
        self.username, self.password = username, password
    async def discover(self) -> list[ProxyCreate]:
        return [ProxyCreate(source=ProxySource.commercial_gateway, provider=self.name, host=self.host, port=self.port, username=self.username, password=self.password)]

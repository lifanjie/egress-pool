"""Qingguo (qg.net) long-lived proxy provider adapter.

The adapter targets the domestic 长效代理 product API documented at
https://www.qg.net/doc/2143.html (API host: longterm.proxy.qg.net).

For the static-IP plans (静态IP 普惠版 / 高级版), one Qingguo channel is one
long-lived endpoint. Each active IP returned by /query is converted into one
Egress Pool node so the pool can rotate across exits and cool a single exit
after an upstream 429.

Qingguo's API has two independent credentials:

* ``key`` (and optional ``pwd`` when API password auth is enabled) for calling
  the extraction API.
* ``AuthKey`` / ``AuthPwd`` for authenticating to the proxy endpoint itself.
  Those two become the node's username/password and therefore the credentials
  embedded in a lease's ``proxy_url``.

Per Qingguo's proxy verification guide, HTTP/HTTPS proxy endpoints must be used
with an ``http://`` proxy URL (not ``https://``), even when the target URL is
HTTPS. That is why the adapter's protocol defaults to ``http``.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from app.models import ProxyCreate, ProxyProtocol, ProxySource
from app.providers import ProviderAdapter

logger = logging.getLogger(__name__)

QINGGUO_LONGTERM_API_BASE = "https://longterm.proxy.qg.net"
CHINA_TZ = timezone(timedelta(hours=8))


class QingguoAPIError(RuntimeError):
    """A safe, structured error from a Qingguo API call.

    The exception intentionally contains only the API error code/message and
    request id. API keys and passwords are passed as query parameters and are
    never embedded in this exception.
    """

    def __init__(
        self,
        code: str,
        message: str | None = None,
        *,
        request_id: str | None = None,
        http_status: int | None = None,
    ):
        self.code = code
        self.message = message or ""
        self.request_id = request_id
        self.http_status = http_status
        parts = [code]
        if self.message:
            parts.append(self.message)
        if request_id:
            parts.append(f"request_id={request_id}")
        if http_status is not None:
            parts.append(f"http_status={http_status}")
        super().__init__("Qingguo API error: " + " | ".join(parts))


def _normalise_tasks(tasks: Any) -> list[dict[str, Any]]:
    """Accept the list and object shapes documented for /query by Qingguo.

    The docs show data.tasks as an object in the sample and describe it as an
    array in the table. We accept both, plus a mapping keyed by task id, plus
    the tunnel-forwarding shape returned by the fixed-duration dynamic product
    (``data`` is a list of ``{"server": "...", "distinct": false}`` entries).
    """

    if isinstance(tasks, list):
        items = [task for task in tasks if isinstance(task, dict)]
        if items and all("server" in item and "ips" not in item for item in items):
            return [{"dynamic_tunnel": True, "ips": items}]
        return items
    if isinstance(tasks, dict):
        if "tasks" in tasks and "ips" not in tasks and "task_id" not in tasks:
            return _normalise_tasks(tasks.get("tasks"))
        if "ips" in tasks or "task_id" in tasks:
            return [tasks]
        if "server" in tasks:
            return [{"dynamic_tunnel": True, "ips": [tasks]}]
        result: list[dict[str, Any]] = []
        for task_id, task in tasks.items():
            if isinstance(task, dict):
                item = dict(task)
                item.setdefault("task_id", task_id)
                result.append(item)
        return result
    return []


def _parse_server(server: Any) -> tuple[str, int] | None:
    """Parse Qingguo's ``server`` field (host:port), never proxy_ip.

    Qingguo's docs explicitly say that ``server`` is the proxy address while
    ``proxy_ip`` is the real egress IP. A resource containing only proxy_ip is
    therefore invalid for our node model.
    """

    if not isinstance(server, str):
        return None
    value = server.strip()
    if not value or "://" in value:
        return None

    if value.startswith("["):
        host, separator, remainder = value[1:].partition("]")
        if not separator or not remainder.startswith(":"):
            return None
        port_text = remainder[1:]
    else:
        host, separator, port_text = value.rpartition(":")
        if not separator:
            return None

    if not host or any(char.isspace() for char in host):
        return None
    try:
        port = int(port_text)
    except (TypeError, ValueError):
        return None
    if not 1 <= port <= 65535:
        return None
    return host, port


def _parse_deadline(value: Any) -> datetime | None:
    """Parse Qingguo's deadline into an aware UTC datetime.

    The API examples return a Beijing-local timestamp without an offset
    ("2023-02-25 15:38:36"). A value with an explicit offset is accepted too.
    """

    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=CHINA_TZ)
        return parsed.astimezone(timezone.utc)
    except ValueError:
        pass
    try:
        parsed = datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
        return parsed.replace(tzinfo=CHINA_TZ).astimezone(timezone.utc)
    except ValueError:
        return None


class QingguoLongTermAdapter(ProviderAdapter):
    """Qingguo domestic 长效代理 (long-lived) adapter.

    ``discover()`` only calls the read-only ``/query`` API. Call ``allocate()``
    explicitly to consume idle channels via ``/get``. This separation prevents a
    routine sync from accidentally allocating new billable resources.
    """

    def __init__(
        self,
        api_key: str,
        *,
        api_pwd: str | None = None,
        auth_key: str | None = None,
        auth_pwd: str | None = None,
        name: str = "qingguo",
        country: str = "CN",
        protocol: ProxyProtocol = ProxyProtocol.http,
        track_expiry: bool = False,
        client: httpx.AsyncClient | None = None,
        base_url: str = QINGGUO_LONGTERM_API_BASE,
    ):
        api_key = (api_key or "").strip()
        if not api_key:
            raise ValueError("Qingguo API key is required")
        self.api_key = api_key
        self.api_pwd = api_pwd or None
        self.auth_key = auth_key or None
        self.auth_pwd = auth_pwd or None
        if bool(self.auth_key) != bool(self.auth_pwd):
            raise ValueError("Qingguo AuthKey and AuthPwd must be provided together")
        self.name = name
        self.country = country.strip().upper() or "CN"
        self.protocol = protocol
        self.track_expiry = bool(track_expiry)
        self._client = client
        self.base_url = base_url.rstrip("/")

    async def _request(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        query: dict[str, Any] = {"key": self.api_key}
        if self.api_pwd:
            # API authentication password (optional). This is separate from
            # the proxy AuthPwd stored on the node.
            query["pwd"] = self.api_pwd
        if params:
            query.update({key: value for key, value in params.items() if value is not None})

        url = f"{self.base_url}/{path.lstrip('/')}"
        if self._client is not None:
            response = await self._client.get(url, params=query)
        else:
            async with httpx.AsyncClient(timeout=20, trust_env=False) as client:
                response = await client.get(url, params=query)

        try:
            payload = response.json()
        except ValueError as exc:
            raise QingguoAPIError(
                "INVALID_RESPONSE",
                f"non-JSON response (HTTP {response.status_code})",
                http_status=response.status_code,
            ) from exc
        if not isinstance(payload, dict):
            raise QingguoAPIError(
                "INVALID_RESPONSE",
                "response is not a JSON object",
                http_status=response.status_code,
            )

        code = str(payload.get("code", ""))
        if code != "SUCCESS" or response.status_code >= 400:
            raise QingguoAPIError(
                code or f"HTTP_{response.status_code}",
                str(payload.get("message") or ""),
                request_id=payload.get("request_id"),
                http_status=response.status_code,
            )
        return payload

    async def channels(self) -> dict[str, int]:
        """Return {"total": N, "idle": M} for this Qingguo product key."""

        payload = await self._request("channels")
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        # The docs table has a typo ("toal"); the sample uses "total".
        total = data.get("total", data.get("toal", 0))
        idle = data.get("idle", 0)
        try:
            return {"total": int(total), "idle": int(idle)}
        except (TypeError, ValueError):
            raise QingguoAPIError("INVALID_RESPONSE", "invalid channel counters")

    async def allocate(
        self,
        num: int,
        *,
        area: str | None = None,
        isp: int | None = None,
    ) -> dict[str, Any]:
        """Call /get to allocate up to ``num`` idle channels.

        This is the only method that consumes idle channels / may incur
        additional resource allocations. It is deliberately not called by
        discover().
        """

        if num < 1:
            raise ValueError("num must be >= 1")
        payload = await self._request(
            "get",
            {"num": int(num), "area": area, "isp": isp},
        )
        data = payload.get("data")
        if isinstance(data, dict):
            ips = data.get("ips") if isinstance(data.get("ips"), list) else []
            if "server" in data and "ips" not in data:
                # Fixed-duration dynamic products with tunnel forwarding may
                # return one endpoint object instead of a task wrapper.
                ips = [data]
            return {
                "task_id": data.get("task_id"),
                "num": int(data.get("num", len(ips)) or 0),
                "ips": ips,
            }
        if isinstance(data, list):
            # Observed on the Qingguo fixed-duration dynamic tunnel product:
            # data is a list of {"server": "tunpool-....qg.net:port",
            # "distinct": false}. There is no task_id/num wrapper.
            ips = [item for item in data if isinstance(item, dict)]
            return {"task_id": None, "num": len(ips), "ips": ips}
        return {"task_id": None, "num": 0, "ips": []}

    async def query_active(self) -> list[dict[str, Any]]:
        """Return the active Qingguo tasks via the read-only /query API."""

        payload = await self._request("query")
        data = payload.get("data")
        if isinstance(data, dict) and "tasks" in data:
            return _normalise_tasks(data.get("tasks"))
        return _normalise_tasks(data)

    async def discover(self) -> list[ProxyCreate]:
        """Convert active Qingguo long-lived endpoints into Egress Pool nodes.

        Only read-only /query requests are used here. Use allocate() explicitly
        when idle channels should be turned into static IPs.
        """

        tasks = await self.query_active()
        nodes: dict[tuple[str, int], ProxyCreate] = {}
        for task in tasks:
            task_id = task.get("task_id")
            tunnel_task = bool(task.get("dynamic_tunnel"))
            ips = task.get("ips")
            if not isinstance(ips, list):
                continue
            for resource in ips:
                if not isinstance(resource, dict):
                    continue
                parsed = _parse_server(resource.get("server"))
                if parsed is None:
                    logger.warning(
                        "qg_server_invalid task_id=%s proxy_ip=%s",
                        task_id,
                        resource.get("proxy_ip"),
                    )
                    continue
                host, port = parsed
                deadline = resource.get("deadline")
                deadline_at = (
                    _parse_deadline(deadline)
                    if self.track_expiry and not tunnel_task
                    else None
                )
                if self.track_expiry and not tunnel_task and deadline_at is None:
                    logger.warning(
                        "qg_deadline_invalid task_id=%s server=%s deadline=%s; skipping node",
                        task_id,
                        host,
                        deadline,
                    )
                    continue
                metadata: dict[str, Any] = {
                    "qingguo_api": "longterm",
                    "task_id": task_id,
                    "area": resource.get("area"),
                    "isp": resource.get("isp"),
                    "deadline": deadline,
                    "proxy_ip": resource.get("proxy_ip"),
                }
                if tunnel_task:
                    metadata["dynamic_tunnel"] = True
                    if resource.get("distinct") is not None:
                        metadata["distinct"] = resource.get("distinct")
                if deadline_at is not None:
                    metadata["deadline_utc"] = deadline_at.isoformat()
                for extra_key in ("area_code", "isp_code"):
                    if resource.get(extra_key) is not None:
                        metadata[extra_key] = resource[extra_key]
                metadata = {key: value for key, value in metadata.items() if value is not None}
                node = ProxyCreate(
                    host=host,
                    port=port,
                    protocol=self.protocol,
                    source=ProxySource.commercial_list,
                    country=self.country,
                    username=self.auth_key,
                    password=self.auth_pwd,
                    provider=self.name,
                    expires_at=deadline_at,
                    metadata=metadata,
                )
                nodes.setdefault((host.lower(), port), node)
        return list(nodes.values())

"""Minimal upstream client that leases a proxy, rotates on HTTP 429, and reports.

Usage:
    set EGRESS_POOL_API_KEY=...      (PowerShell: $env:EGRESS_POOL_API_KEY = "...")
    python examples/upstream_client.py https://api.example.com/resource

The script never prints proxy URLs because they contain node credentials.
Requires httpx (already in requirements.txt).
"""

from __future__ import annotations

import os
import sys
import time

import httpx

POOL_URL = os.getenv("EGRESS_POOL_URL", "https://egress.lifanjie.cn").rstrip("/")
API_KEY = os.getenv("EGRESS_POOL_API_KEY", "").strip()
TARGET_URL = sys.argv[1] if len(sys.argv) > 1 else ""
ATTEMPTS = int(os.getenv("UPSTREAM_ATTEMPTS", "3"))

if not API_KEY:
    raise SystemExit("Set EGRESS_POOL_API_KEY first (see docs/USAGE.md).")
if not TARGET_URL:
    raise SystemExit("Usage: python examples/upstream_client.py <target-url>")


def report(pool: httpx.Client, node_id: str, outcome: str, *, latency_ms: float | None = None, detail: str | None = None) -> None:
    payload: dict[str, object] = {"outcome": outcome}
    if latency_ms is not None:
        payload["latency_ms"] = round(latency_ms, 2)
    if detail:
        payload["detail"] = detail[:500]
    try:
        response = pool.post(
            f"/v1/proxies/{node_id}/report",
            json=payload,
            headers={"X-API-Key": API_KEY},
            timeout=10,
        )
        response.raise_for_status()
    except httpx.HTTPError as exc:
        # A failed report must not hide the upstream response / error.
        print(f"warning: reporting {outcome} failed: {type(exc).__name__}", file=sys.stderr)


def fetch_with_rotation() -> httpx.Response:
    # trust_env=False keeps a developer's HTTP(S)_PROXY from intercepting calls
    # to the pool or to the leased proxy.
    with httpx.Client(base_url=POOL_URL, trust_env=False, timeout=15) as pool:
        for attempt in range(1, ATTEMPTS + 1):
            lease_response = pool.post(
                "/v1/proxies/lease",
                json={"protocols": ["http", "https"]},  # add country/sources if required
                headers={"X-API-Key": API_KEY},
            )
            if lease_response.status_code in (429, 503):
                retry_after = lease_response.headers.get("Retry-After", "30")
                try:
                    delay = min(float(retry_after), 10.0)
                except ValueError:
                    delay = 5.0
                print(
                    f"attempt {attempt}: pool returned {lease_response.status_code}; "
                    f"waiting {delay:.0f}s"
                )
                time.sleep(delay)
                continue
            lease_response.raise_for_status()
            lease = lease_response.json()
            node_id = lease["node_id"]
            print(
                f"attempt {attempt}: leased node {node_id[:12]}… "
                f"country={lease.get('country')} source={lease.get('source')}"
            )

            started = time.perf_counter()
            try:
                with httpx.Client(
                    proxy=lease["proxy_url"],
                    trust_env=False,
                    timeout=20,
                    follow_redirects=False,
                ) as upstream:
                    response = upstream.get(TARGET_URL)
                latency_ms = (time.perf_counter() - started) * 1000
            except httpx.TimeoutException:
                report(pool, node_id, "timeout", detail="upstream request timed out")
                print(f"attempt {attempt}: proxy timed out; rotating")
                continue
            except httpx.HTTPError as exc:
                # Do not put proxy_url into a log: it contains node credentials.
                report(pool, node_id, "connect_error", detail=type(exc).__name__)
                print(f"attempt {attempt}: proxy connection failed ({type(exc).__name__}); rotating")
                continue

            # 403/429 means the exit was blocked/rate-limited. Reporting this
            # cools the node down immediately so the next lease selects another.
            if response.status_code in (403, 429):
                report(
                    pool,
                    node_id,
                    "upstream_rejected",
                    latency_ms=latency_ms,
                    detail=f"upstream HTTP {response.status_code}",
                )
                print(
                    f"attempt {attempt}: upstream HTTP {response.status_code}; "
                    "node cooled down, rotating"
                )
                continue

            # Any other response proves the proxy path itself works. Application
            # status handling is left to the caller's real upstream client.
            report(pool, node_id, "success", latency_ms=latency_ms)
            return response

    raise RuntimeError("upstream request failed after all rotating attempts")


if __name__ == "__main__":
    result = fetch_with_rotation()
    print(f"upstream status={result.status_code} bytes={len(result.content)}")
    if not 200 <= result.status_code < 400:
        raise SystemExit(1)

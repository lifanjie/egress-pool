"""Import Qingguo long-lived static proxy endpoints into Egress Pool.

Run on the ECS (or through an SSH tunnel) so the admin endpoint is reachable:

    QG_API_KEY=... QG_AUTH_KEY=... QG_AUTH_PWD=... \
    EGRESS_POOL_ADMIN_KEY=... \
    python -m app.qingguo_sync --allocate-idle --prune

The command only uses the read-only ``/query`` endpoint unless --allocate or
--allocate-idle is supplied. --dry-run never allocates or writes anything.

Credentials are read from environment variables, never command-line flags:

    QG_API_KEY                 required, Qingguo product key
    QG_API_PWD                 optional, only when Qingguo API password auth is on
    QG_AUTH_KEY / QG_AUTH_PWD  optional, proxy-auth AuthKey/AuthPwd (recommended)
    EGRESS_POOL_ADMIN_KEY      required, Egress Pool admin API key
    EGRESS_POOL_ADMIN_URL      default http://127.0.0.1:8000

QG_AUTH_KEY and QG_AUTH_PWD must either both be set or both be omitted.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from collections.abc import Mapping
from typing import Any

import httpx

from app.models import ProxyProtocol
from app.qingguo import QingguoAPIError, QingguoLongTermAdapter


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "将青果网络国内长效代理（推荐静态IP）在用节点同步到 Egress Pool 管理 API。"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例:\n"
            "  python -m app.qingguo_sync --dry-run\n"
            "  python -m app.qingguo_sync --allocate-idle --prune\n"
            "  python -m app.qingguo_sync --prune\n"
        ),
    )
    allocation = parser.add_mutually_exclusive_group()
    allocation.add_argument(
        "--allocate",
        type=int,
        metavar="N",
        help="先调用青果 /get 申请 N 个空闲通道（会产生实际 IP 资源），再同步",
    )
    allocation.add_argument(
        "--allocate-idle",
        action="store_true",
        help="先申请当前全部空闲通道（/channels 的 idle 数），再同步",
    )
    parser.add_argument(
        "--max-allocate",
        type=int,
        metavar="N",
        help="仅与 --allocate-idle 搭配：每轮最多申请 N 个空闲通道，用于分批错峰提取 30 分钟动态 IP",
    )
    parser.add_argument(
        "--track-expiry",
        action="store_true",
        help="将青果 deadline 解析为节点 expires_at；30 分钟动态套餐必须开启（缺失/无法解析的节点会被跳过）",
    )
    parser.add_argument("--area", help="申请时按青果地区筛选，原样传给 /get 的 area")
    parser.add_argument(
        "--isp",
        type=int,
        choices=(1, 2, 3),
        help="申请时按运营商筛选：1 电信，2 移动，3 联通",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只读取青果通道/在用 IP 并打印计划，不分配、不写入 Egress Pool",
    )
    parser.add_argument(
        "--prune",
        action="store_true",
        help="同步后删除同 provider 下已不在青果在用列表中的旧节点",
    )
    parser.add_argument(
        "--provider",
        default=os.getenv("QG_PROVIDER", "qingguo"),
        help="写入 Egress Pool 的 provider 名称（默认 qingguo）",
    )
    parser.add_argument(
        "--country",
        default=os.getenv("QG_COUNTRY", "CN"),
        help="写入节点的 country 字段（青果国内长效代理默认 CN）",
    )
    parser.add_argument(
        "--protocol",
        choices=("http", "https"),
        default=os.getenv("QG_PROTOCOL", "http"),
        help="代理端点协议；青果 HTTP/HTTPS 代理请保持 http（默认）",
    )
    parser.add_argument(
        "--admin-url",
        default=os.getenv("EGRESS_POOL_ADMIN_URL", "http://127.0.0.1:8000"),
        help="Egress Pool 管理 API 地址（默认本机回环 8000）",
    )
    return parser


async def _admin_request(
    client: httpx.AsyncClient,
    method: str,
    path: str,
    admin_key: str,
    *,
    expected_status: int = 200,
    json_body: Any = None,
) -> Any:
    response = await client.request(
        method,
        path,
        headers={"X-API-Key": admin_key},
        json=json_body,
    )
    if response.status_code != expected_status:
        body = response.text[:500]
        raise RuntimeError(
            f"Egress Pool admin API {method} {path} returned HTTP "
            f"{response.status_code}: {body}"
        )
    if response.content:
        return response.json()
    return None


async def sync(
    args: argparse.Namespace,
    *,
    env: Mapping[str, str] | None = None,
    adapter: QingguoLongTermAdapter | None = None,
    admin_client: httpx.AsyncClient | None = None,
) -> dict[str, int]:
    """Run one import cycle.

    Injectable ``adapter`` / ``admin_client`` are used by tests; production
    calls construct real HTTP clients from the environment.
    """

    values = os.environ if env is None else env
    api_key = (values.get("QG_API_KEY") or "").strip()
    api_pwd = (values.get("QG_API_PWD") or "").strip() or None
    auth_key = (values.get("QG_AUTH_KEY") or "").strip() or None
    auth_pwd = (values.get("QG_AUTH_PWD") or "").strip() or None
    admin_key = (values.get("EGRESS_POOL_ADMIN_KEY") or "").strip()
    if not api_key:
        raise ValueError("QG_API_KEY is required")
    if not admin_key:
        raise ValueError("EGRESS_POOL_ADMIN_KEY is required")
    if bool(auth_key) != bool(auth_pwd):
        raise ValueError("QG_AUTH_KEY and QG_AUTH_PWD must be provided together")
    max_allocate = getattr(args, "max_allocate", None)
    track_expiry = bool(getattr(args, "track_expiry", False))
    if max_allocate is not None:
        if not args.allocate_idle:
            raise ValueError("--max-allocate requires --allocate-idle")
        if max_allocate < 1:
            raise ValueError("--max-allocate must be >= 1")

    owns_admin = admin_client is None
    if admin_client is None:
        admin_client = httpx.AsyncClient(
            base_url=args.admin_url.rstrip("/"),
            trust_env=False,
            timeout=30,
        )
    if adapter is None:
        adapter = QingguoLongTermAdapter(
            api_key,
            api_pwd=api_pwd,
            auth_key=auth_key,
            auth_pwd=auth_pwd,
            name=args.provider,
            country=args.country,
            protocol=ProxyProtocol(args.protocol),
            track_expiry=track_expiry,
        )

    try:
        counts = await adapter.channels()
        print(
            f"qingguo_channels total={counts['total']} idle={counts['idle']}",
            flush=True,
        )

        allocated = 0
        requested = 0
        if args.allocate_idle:
            requested = counts["idle"]
            if max_allocate is not None:
                requested = min(requested, max_allocate)
            if requested <= 0:
                print("qingguo_allocate skipped: no idle channel", flush=True)
            elif args.dry_run:
                print(f"dry_run would allocate up to {requested} idle channels")
            else:
                result = await adapter.allocate(
                    requested, area=args.area, isp=args.isp
                )
                allocated = int(result.get("num") or 0)
                print(
                    f"qingguo_allocated requested={requested} allocated={allocated} "
                    f"task_id={result.get('task_id') or '-'}",
                    flush=True,
                )
        elif args.allocate is not None:
            requested = args.allocate
            if requested < 1:
                raise ValueError("--allocate N must be >= 1")
            if requested > counts["idle"]:
                raise ValueError(
                    f"--allocate {requested} exceeds available idle channels "
                    f"({counts['idle']}); reduce N or buy more channels"
                )
            if args.dry_run:
                print(f"dry_run would allocate {requested} idle channels")
            else:
                result = await adapter.allocate(
                    requested, area=args.area, isp=args.isp
                )
                allocated = int(result.get("num") or 0)
                print(
                    f"qingguo_allocated requested={requested} allocated={allocated} "
                    f"task_id={result.get('task_id') or '-'}",
                    flush=True,
                )

        nodes = await adapter.discover()
        print(f"qingguo_active_nodes={len(nodes)}", flush=True)
        if not nodes:
            print(
                "No active Qingguo IPs found. If this is a new static-IP product, "
                "run with --allocate-idle (or --allocate N) to extract idle channels.",
                file=sys.stderr,
            )
            return {"active": 0, "upserted": 0, "pruned": 0, "allocated": allocated}
        if args.dry_run:
            print(
                f"dry_run would upsert {len(nodes)} nodes provider={args.provider}"
            )
            return {"active": len(nodes), "upserted": 0, "pruned": 0, "allocated": allocated}

        payloads = [node.model_dump(mode="json") for node in nodes]
        upserted = 0
        for start in range(0, len(payloads), 1000):
            chunk = payloads[start : start + 1000]
            imported = await _admin_request(
                admin_client,
                "POST",
                "/v1/admin/nodes/bulk",
                admin_key,
                json_body=chunk,
            )
            upserted += len(imported)
            print(
                f"egress_pool_upserted chunk={len(imported)} total={upserted}",
                flush=True,
            )

        pruned = 0
        if args.prune:
            existing = await _admin_request(
                admin_client,
                "GET",
                "/v1/admin/nodes",
                admin_key,
            )
            desired = {(node.host.lower(), int(node.port)) for node in nodes}
            stale = [
                existing_node
                for existing_node in existing
                if existing_node.get("provider") == args.provider
                and (
                    str(existing_node.get("host", "")).lower(),
                    int(existing_node.get("port", 0) or 0),
                )
                not in desired
            ]
            for existing_node in stale:
                await _admin_request(
                    admin_client,
                    "DELETE",
                    f"/v1/admin/nodes/{existing_node['node_id']}",
                    admin_key,
                    expected_status=204,
                )
                pruned += 1
            print(
                f"egress_pool_pruned={pruned} provider={args.provider}",
                flush=True,
            )

        print(
            f"sync_complete active={len(nodes)} upserted={upserted} "
            f"pruned={pruned} allocated={allocated}",
            flush=True,
        )
        return {
            "active": len(nodes),
            "upserted": upserted,
            "pruned": pruned,
            "allocated": allocated,
        }
    finally:
        if owns_admin:
            await admin_client.aclose()


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        result = asyncio.run(sync(args))
    except QingguoAPIError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except httpx.HTTPError as exc:
        # Don't render request URLs: Qingguo API keys are query parameters.
        print(f"HTTP error during sync: {type(exc).__name__}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"sync failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    # An empty active list is a successful preview in dry-run mode; a real
    # sync with no nodes is a failure the operator needs to notice.
    return 0 if args.dry_run or result.get("active", 0) > 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())

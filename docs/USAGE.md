# Egress Pool 使用文档

生产地址：<https://egress.lifanjie.cn>  
应用版本：`0.2.0`  
适用对象：业务接入方、节点运营/值班人员

> **当前状态（2026-12-26）**：控制面、Redis、Worker、HTTPS、备份与证书续期就绪；已接入青果固定时长动态 + 隧道转发 1 个通道（`total_nodes=1, available_now=1`），30 秒 timer active。扩更多通道由 timer 自动补货；若节点全部冷却，租约仍返回 `503 no eligible proxy available`。

## 1. 它解决什么问题

上游服务通常按出口 IP 做限流。业务请求固定从一个公网 IP 发出时，很容易触发 429。Egress Pool 的做法是：

1. 维护多个可用的出口代理节点（免费列表、商业节点列表或商业动态网关）。
2. 业务每次需要短连接时向池申请一个 `proxy_url`。
3. 请求真的经过该代理发出；成功或失败后向池上报。
4. 一旦上报 `upstream_rejected`（通常对应上游 429/403），该节点**立即进入冷却**，下一次租约不会选它。
5. 后台 Worker 每 60 秒通过每个代理做健康检查；连续失败 2 次进入冷却，恢复成功后自动回到可用池。

边界：

- 本服务只返回代理租约，**不代替业务转发请求**，也不保存业务流量内容。
- 它不能突破上游的账号级配额、并发上限或授权限制，只能分散单 IP 限流风险。
- 请遵守阿里云、代理供应商和目标站点的使用条款；不要把池用于未授权访问。
- 只有 1 个节点时，节点冷却期间池会返回 503；生产上应接入多个不同出口 IP 的节点。

## 2. 凭据与鉴权

部署时生成了两把 64 字符高强度 Key，并分别保存在：

- ECS：`/etc/egress-pool/client-access.env`（root 专属，`0600`）
- 本工作区：`.secrets/production-access.env`（被 `.gitignore` 忽略，**不要提交**）

两份文件包含：

| 变量 | 用途 |
| --- | --- |
| `EGRESS_POOL_URL` | `https://egress.lifanjie.cn` |
| `EGRESS_POOL_API_KEY` | 业务 Key：租约、上报、健康检查之外的业务接口 |
| `EGRESS_POOL_ADMIN_KEY` | 管理 Key：节点导入/查看/删除/汇总，仅允许走 SSH 隧道 |

读取本机副本（PowerShell）：

```powershell
$env:EGRESS_POOL_URL = "https://egress.lifanjie.cn"
$env:EGRESS_POOL_API_KEY = ((Get-Content .secrets\production-access.env | Where-Object { $_ -like 'EGRESS_POOL_API_KEY=*' }) -split '=', 2)[1]
$ADMIN_KEY = ((Get-Content .secrets\production-access.env | Where-Object { $_ -like 'EGRESS_POOL_ADMIN_KEY=*' }) -split '=', 2)[1]
```

在 ECS 上读取完整文件：

```bash
ssh -i ~/.ssh/id_rsa root@47.116.72.228 'cat /etc/egress-pool/client-access.env'
```

所有需要鉴权的请求都带：

```http
X-API-Key: <EGRESS_POOL_API_KEY 或 EGRESS_POOL_ADMIN_KEY>
```

- 缺失或错误：`401 {"detail":"invalid api key"}` / `{"detail":"invalid admin api key"}`。
- 业务 Key 不能调用管理接口（401）；管理 Key 不能调用业务租约接口（401）。
- 日志只记录 Key 的 SHA-256 前 12 位指纹，不记录 Key 原文。

## 3. 先确认服务在线

```bash
curl -sS https://egress.lifanjie.cn/v1/health
```

预期返回 `200`：

```json
{"status":"ok","redis":"ok","storage":"redis","version":"0.2.0","timestamp":"..."}
```

- Redis 不可用时返回 `503`，`status` 为 `degraded`。
- 响应头有 `X-Request-ID`，排查问题时请提供该 ID；相关日志在 `journalctl -u egress-pool-api`。
- `/docs`、`/openapi.json` 生产已关闭。接口定义见本文件和 [README](../README.md)。

## 4. 管理节点（SSH 隧道）

公网 Nginx 对 `/v1/admin/*` 直接返回 404，管理 API 只监听 ECS 的 `127.0.0.1:8000`。在本机打开隧道：

```bash
ssh -i ~/.ssh/id_rsa -N -L 18000:127.0.0.1:8000 root@47.116.72.228
```

保持这个终端不关，另开一个终端，把 `$ADMIN_KEY` 设置成上面的管理 Key。以下命令都走本地 `http://127.0.0.1:18000`：

```bash
curl -sS http://127.0.0.1:18000/v1/admin/summary -H "X-API-Key: $ADMIN_KEY"
```

### 4.1 查看概况

`GET /v1/admin/summary` 返回：

```json
{
  "total_nodes": 0,
  "enabled_nodes": 0,
  "cooling_down_nodes": 0,
  "available_now": 0,
  "expired_nodes": 0,
  "expiring_soon_nodes": 0,
  "by_source": {},
  "by_country": {},
  "by_provider": {},
  "generated_at": "..."
}
```

`available_now` 统计当前未冷却、且不是“已过期/剩余寿命不足 `MIN_REMAINING_TTL_SECONDS`”的启用节点；它不会按某个请求的协议/国家再过滤。`expired_nodes` 统计所有已过期节点，`expiring_soon_nodes` 统计 `EXPIRY_WARNING_SECONDS`（默认 300 秒）内到期的启用节点，`by_provider` 按供应商计数。

### 4.2 新增单个节点

`POST /v1/admin/nodes`

```json
{
  "host": "gateway.provider.example",
  "port": 8080,
  "protocol": "http",
  "source": "commercial_list",
  "country": "SG",
  "username": "provider-user",
  "password": "provider-password",
  "provider": "provider-a",
  "metadata": {"plan": "residential"}
}
```

字段说明：

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `host` | 是 | 代理主机名或 IP，不带 `http://` 和路径 |
| `port` | 是 | 1–65535 |
| `protocol` | 否 | 代理端点协议：`http`（默认）或 `https`；不是目标 URL 的协议 |
| `source` | 是 | `free`、`commercial_list`、`commercial_gateway` |
| `country` | 否 | ISO 两位地区码，保存时自动转大写，如 `US`/`SG`；不填则该节点只能匹配不限制国家的租约 |
| `username` / `password` | 否 | 代理认证；只在服务端和租约返回的 `proxy_url` 中使用，管理/上报响应不会返回 |
| `provider` | 否 | 供应商名称，用于筛选和统计 |
| `metadata` | 否 | 自定义 JSON 对象 |

同一 `source + provider + host + port` 再次导入时，会刷新端点配置但**保留**健康状态、分数和冷却时间。

### 4.3 批量导入节点

`POST /v1/admin/nodes/bulk`，请求体是一个节点数组（单次最多 1000 个）。从供应商节点列表 API 拉取后批量导入即可：

```bash
curl -sS -X POST http://127.0.0.1:18000/v1/admin/nodes/bulk \
  -H "X-API-Key: $ADMIN_KEY" -H "Content-Type: application/json" \
  --data-binary @nodes.json
```

响应是导入后的节点视图数组（不含用户名/密码）。供应商适配器（`app/providers.py`）可把供应商 JSON 转成同样的字段，再提交到这里。青果网络长效代理的专用适配器与同步命令见 [青果网络接入方案](QINGGUO.md)。

### 4.4 查看和删除

```bash
curl -sS http://127.0.0.1:18000/v1/admin/nodes -H "X-API-Key: $ADMIN_KEY"
curl -sS -X DELETE -o /dev/null -w '%{http_code}\n' \
  http://127.0.0.1:18000/v1/admin/nodes/<NODE_ID> -H "X-API-Key: $ADMIN_KEY"
```

`DELETE` 成功返回 `204`；不存在返回 `404`。列表接口不包含 `username`、`password`。

## 5. 业务接入流程

### 5.1 申请租约

`POST https://egress.lifanjie.cn/v1/proxies/lease`

请求体都可以省略：

```json
{
  "country": "SG",
  "protocols": ["http", "https"],
  "sources": ["commercial_list", "commercial_gateway"],
  "providers": ["provider-a"]
}
```

- `country` 不填表示不限地区；填了则只返回同国家节点。
- `protocols` 默认同时接受 `http` 和 `https` **代理端点**（不是目标 URL 的协议）；只传 `["https"]` 不会匹配 `protocol=http` 的节点。
- `sources` 不填表示不限来源。
- `providers` 可选，按供应商名称筛选（不区分大小写），如青果节点可用 `["qingguo"]`。
- 服务从可用节点中按 (`score`, `success_rate`) 排序取前 10 个，再随机选 1 个；进入冷却的节点不会被选择。

成功返回 `200`：

```json
{
  "node_id": "922f0e7f0e4e48f8a4deab1b7f94d4e7",
  "proxy_url": "http://user:password@gateway.provider.example:8080",
  "protocol": "http",
  "country": "SG",
  "source": "commercial_list",
  "provider": "provider-a",
  "expires_at": "2026-12-26T01:00:00+00:00",
  "node_expires_at": "2026-12-26T05:30:00+00:00",
  "retry_after_seconds": 0
}
```

**安全提醒：`proxy_url` 可能包含代理用户名和密码。不要打印到日志、错误上报或聊天中；只放在内存/受保护配置中。** `node_id` 可以写入日志用于追踪。

租约语义：

- `expires_at` 是建议有效期（当前 `LEASE_TTL_SECONDS=60`），不是独占锁；服务不会因为你持有租约而预留该节点。`node_expires_at` 是动态出口本身的失效时间（静态节点为 `null`）；池不会租出已过期或剩余寿命小于 `MIN_REMAINING_TTL_SECONDS` 的节点。
- 每次上游重试都重新申请租约；短连接默认轮换。不要长期缓存 `proxy_url`。
- 没有可用节点：`503 {"detail":"no eligible proxy available"}`，响应带 `Retry-After: 30`。请退避、告警，不要空转重试。

### 5.2 经过代理发请求

以 `httpx`（同步）为例；`httpx` 0.28 的代理参数必须放在 `Client` 构造处：

```python
with httpx.Client(proxy=lease["proxy_url"], trust_env=False, timeout=20) as client:
    response = client.get("https://api.example.com/resource")
```

不要把 `proxy_url` 和 `trust_env=True` 混用，否则本机的 `HTTP(S)_PROXY` 可能覆盖租约代理。

### 5.3 上报结果

`POST /v1/proxies/{node_id}/report`

```json
{"outcome": "success", "latency_ms": 123.5, "detail": "optional"}
```

`outcome` 只能是：

| outcome | 含义 | 节点状态变化（当前默认值） |
| --- | --- | --- |
| `success` | 经代理请求成功 | 连续失败清零、清除冷却；`score=min(100, score*0.8+20)`；`success_rate=min(1, success_rate*0.8+0.2)` |
| `timeout` | 连接/读取超时 | 连续失败 +1；`score-=20`；`success_rate*=0.8` |
| `connect_error` | 连接代理/目标失败 | 连续失败 +1；`score-=30`；`success_rate*=0.8` |
| `upstream_rejected` | **上游明确限流/拒绝，如 429/403** | 连续失败 +1；`score-=10`；**立即冷却**：动态节点默认冷却到 `node_expires_at`（`QUARANTINE_REJECTED_UNTIL_EXPIRY=true`），无到期节点冷却 `FAILURE_COOLDOWN_SECONDS=300` 秒 |

除 `upstream_rejected` 外，连续 3 次失败才进入 300 秒冷却。任何一次 `success` 会清除连续失败和冷却。上报接口返回的节点视图不包含用户名/密码；节点不存在返回 404。

### 5.4 推荐的 429 轮换策略

```text
申请租约
  └─ 经 proxy_url 请求上游
       ├─ 2xx/3xx/4xx（非 403/429）：report success
       ├─ 403/429：report upstream_rejected → 节点立即冷却 → 下一个 attempt 重新 lease
       ├─ 超时：report timeout → 重试
       ├─ 连接异常：report connect_error → 重试
       └─ 503：读取 Retry-After，退避后重试/告警
```

重试次数建议 2–4 次并加随机 jitter。**同一个 `node_id` 收到 429 后不要继续复用**；本池对 `upstream_rejected` 的立即冷却正是为此设计的。但冷却只影响池内调度，不会解除上游的区域封禁/账号限额。

完整可运行示例见 [`examples/upstream_client.py`](../examples/upstream_client.py)：

```powershell
$env:EGRESS_POOL_API_KEY = '<业务 Key>'
python examples/upstream_client.py https://api.example.com/resource
```

示例不会打印 `proxy_url`，并在 403/429 时上报 `upstream_rejected`、自动换租约。

## 6. 健康检查与自动恢复

Worker 服务 `egress-pool-worker.service` 每 `HEALTH_CHECK_INTERVAL_SECONDS=60` 秒对启用的节点执行一次检查：

- 使用节点真实代理地址和认证凭据，访问 `HEALTH_CHECK_URL`（当前 `https://httpbin.org/ip`）。
- 单次超时 10 秒，最多 32 个检查并发。
- 状态码 `200–399` 记为成功；429/403/5xx/连接失败记为失败。
- 成功：清零连续失败、清除冷却、`score` 与 `success_rate` 回升，并记录延迟。
- 失败：`score-=25`、`success_rate*=0.8`、连续失败 +1；连续 **2 次**失败进入 300 秒冷却。
- 禁用节点（`enabled=false`）不检查。

检查日志为单行 JSON，例如：

```json
{"event":"health_check","total_nodes":100,"checked_nodes":100,"ok_nodes":92,"failed_nodes":8,"duration_ms":3450.2}
```

## 7. 限流、重试与错误码

| HTTP 状态 | 场景 | 客户端处理 |
| --- | --- | --- |
| `200` | 成功 | — |
| `204` | 删除节点成功 | — |
| `401` | Key 缺失/错误、用了错误类型的 Key | 检查 `X-API-Key`，不要重试 |
| `404` | 节点不存在；或公网访问管理路由 | 检查 `node_id`；管理接口走 SSH 隧道 |
| `422` | 请求体字段不合法 | 按错误信息修正请求 |
| `429` | 应用按 Key 限流（6000 次/分钟/Key/命名空间），或 Nginx 边缘限流（每源 IP 200 r/s、burst 400） | 读取 `Retry-After`，退避后重试 |
| `503` | 没有可用节点，或健康检查发现 Redis 不可用 | 读取 `Retry-After`，退避、告警；检查节点池 |

- 应用限流按 Key 的 SHA-256 指纹固定窗口计数，业务与管理桶分开；命中后 `Retry-After` 为距离下一分钟窗口的秒数。
- 生产默认 `RATE_LIMIT_PER_MINUTE=6000`。修改需要更新 `/etc/egress-pool/egress-pool.env` 后重启 `egress-pool-api`。
- 未授权的无效 Key 尝试由 Nginx 边缘限流兜底；不要把 Key 放在 URL 查询参数中。

## 8. 常见问题

**租约总是 503？**  
先看 `GET /v1/admin/summary` 的 `total_nodes` / `available_now`。若为 0，按要求接入节点；若 `cooling_down_nodes` 很多，检查上游反馈和 Worker 日志，必要时补充节点或调大 `FAILURE_COOLDOWN_SECONDS`。

**节点刚导入就一直失败？**  
确认节点 `host:port` 从 ECS 可连接、`protocol` 是代理端点自身协议、用户名/密码正确。Worker 会通过该代理实际访问 `HEALTH_CHECK_URL`；在 ECS 上用同样代理 `curl -x http://user:pass@host:port https://httpbin.org/ip` 验证。若供应商要求白名单，把 ECS 公网 IP `47.116.72.228` 加入白名单。

**业务收到 429，但池里还有节点？**  
检查业务是否真的在 403/429 后调用了 `report` 且 `outcome` 为 `upstream_rejected`；仅换租约不上报不会触发快速熔断。Nginx 的 429 是池自身的边缘限流，可能来自同一源 IP 请求过密。

**需要看 API 文档？**  
生产 `/docs` 已关闭（安全考虑）。本文档即对外契约；修改接口时同步更新本文件。本地开发设置 `DOCS_ENABLED=true` 可在 `http://127.0.0.1:8000/docs` 查看自动生成的 OpenAPI。

**Key 怎么轮换？**  
在 ECS 修改 `/etc/egress-pool/egress-pool.env` 的 `API_KEYS` / `ADMIN_API_KEYS`（逗号支持多把，滚动切换时两把并存），然后 `systemctl restart egress-pool-api`。不要提交真实 Key。

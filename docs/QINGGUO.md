# 青果网络（qg.net）接入方案

> 调研/实现日期：2026-12-26。官方产品与接口可能调整，最终价格、可售城市、套餐与字段以青果控制台和你登录后的 API 调试工具为准。

## 1. 结论：接“长效代理 → 静态IP”，优先高级版

针对当前 Egress Pool 的“**按节点租约、轮换出口、逐节点健康检查、429 单独冷却**”模型，最适合的是：

**青果国内代理 → 长效代理 → 静态IP（高级版优先；预算敏感或先验证可选普惠版）**

| 页面上的选项 | 官方说明（摘要） | 与当前项目的匹配度 |
| --- | --- | --- |
| **静态IP · 高级版** | IP 可长期固定，亦可自主更换；释放频率 24 小时起、1 周 2 次；每通道独享带宽 2Mbps；国内 29 个城市可选 | **首选**。每个通道对应一个长期端点，适合建为池中一个节点；坏 IP 可低频更换后重新同步 |
| **静态IP · 普惠版** | IP 固定不变；每通道独享带宽 1Mbps；国内 29 个城市可选 | **次选/低成本验证**。同样适配当前池，但 IP 不能自行更换，带宽更低 |
| 固定时长 / 自然失效（动态长效） | IP 存活 0.5 小时至数小时/数天；可指定 200+ 城市、带宽 2/5/10M 可选 | **暂不适合**。到期后节点会失效；需要定时提取、自动补齐和清理，当前项目没有自动补货任务 |
| 隧道代理 | 一个入口，云端按请求自动换 IP | **不建议作为第一批**。池只能看到一个出口，无法逐节点评分；一次 429 可能把整个入口冷却 5 分钟，和当前的逐节点冷却逻辑冲突 |
| 短效代理 / 独享代理 | 1–30 分钟短效，或 0–24 小时可灵活控制的动态 IP | **暂不适合**。同样依赖自动补货；更适合以后做动态供应商同步 |

官方页面给出的起步价为：**静态IP 49 元/月起**（具体普惠版/高级版及带宽价格以控制台结算页为准）。页面同时提供 6 小时免费试用，建议先用试用确认你的目标上游在该青果 IP 上的可用率。

> **地理范围提示**：你链接的这页是**国内长效代理（国内 200+ 城市；静态版 29 个城市可选）**。如果上游需要海外出口，应该改看青果“全球HTTP”下的长效/独享产品，而不是这页的国内静态IP。当前同步工具把国内节点写为 `country=CN`。

### 为什么不是隧道或动态 IP

Egress Pool 的核心逻辑是：一个真实可连接的 `host:port` = 一个节点；节点可以分别健康检查、打分、进入冷却，然后由池在这些节点之间轮换。静态IP正好是一个通道一个稳定端点。

- 动态长效 IP：当前没有“到期前自动调用 `/get` 补充 + 从池中摘除过期节点”的定时任务。虽然可以手工同步，但运维负担高。
- 隧道代理：青果自身在网关内换 IP，池无法知道单次请求实际出口，也就无法把一次 429 对应到具体出口；并且池的 `upstream_rejected` 冷却会把整个网关节点摘除 300 秒。
- 短效/独享：IP 生命周期短，需要持续探测、补货与释放；当前只适合作为后续增强。

## 2. 青果侧需要配置什么

青果有两套**互相独立**的鉴权，请不要混淆：

### 2.1 API 鉴权（调用提取接口）

接口基域：`https://longterm.proxy.qg.net`。长效代理接口使用 `key` 参数；如果启用了 **API 密码鉴权**，还要带 `pwd` 参数（对应本项目的 `QG_API_PWD`）。如果 API 鉴权选的是白名单，则把发起 API 请求的机器出口 IP 加入青果白名单即可，不需要 `pwd`。

- 在 ECS 上运行同步命令时，API 请求来源是 ECS 公网 IP `47.116.72.228`（如果你改在白名单里，就加这个 IP）。
- 如果从开发机通过 SSH 隧道运行，来源会变成开发机的公网 IP；此时建议启用 API 密码鉴权，使用 `QG_API_PWD`。
- 开发者指南说明 API 鉴权默认关闭；建议至少使用白名单或密码之一。

### 2.2 代理授权（真正使用代理端点）

支持白名单或账密（`AuthKey` / `AuthPwd`）。**推荐账密模式**：租约返回的 `proxy_url` 会直接携带这组用户名/密码，ECS 上的 Worker 和任何业务客户端都能使用，不必把所有业务客户端的出口 IP 都加进代理白名单。

- 若选白名单模式，则所有发起代理请求的机器 IP（ECS Worker、业务方）都要在青果代理白名单里。
- 若两种方式同时打开，青果文档的说明是白名单命中时直接放行、不再校验账密；测试时请以实际控制台设置为准。

### 2.3 协议注意点（容易踩坑）

- 青果长效代理支持 HTTP / HTTPS / SOCKS5，但**当前项目只建模了 HTTP/HTTPS 代理**，不支持 SOCKS5。
- 青果的 HTTP/HTTPS 代理在使用时，`curl -x` / 代码中的**代理 URL 协议头必须写 `http://`**；官方明确说明写成 `https://` 不能访问。目标 URL 仍然可以是 HTTPS。
- 因此同步到池里的节点 `protocol` 应为 **`http`**。租约请求的 `protocols` 是**代理端点协议**，不要只传 `["https"]`，否则匹配不到这些节点；默认的 `["http","https"]` 或显式 `["http"]` 都可以。

### 2.4 你需要从青果控制台拿到

| 变量 | 来源/含义 |
| --- | --- |
| `QG_API_KEY` | 长效代理产品唯一标识，即提取接口里的 `key` |
| `QG_API_PWD` | API 密码鉴权开启时的 `pwd`；未开启可留空 |
| `QG_AUTH_KEY` | 代理账号 `AuthKey`（推荐账密模式） |
| `QG_AUTH_PWD` | 代理密码 `AuthPwd` |
| `QG_PROVIDER` | 可选，写入池的 provider 名称，默认 `qingguo` |

## 3. 项目里已经准备好的接入代码

本次新增（还未在未提供青果 Key 的情况下真实调用过青果）：[`app/qingguo.py`](../app/qingguo.py) 与 [`app/qingguo_sync.py`](../app/qingguo_sync.py)。

### 3.1 接口与字段映射

适配器使用长效代理 API（[官方 API 总览](https://www.qg.net/doc/2143.html)）：

| 青果接口/字段 | 项目处理 |
| --- | --- |
| `GET /channels` → `data.total` / `data.idle` | 查询已购通道和空闲通道数，决定要不要申请 |
| `GET /query` → `data.tasks` | **只读**查询在用 IP；兼容 tasks 为数组、单任务对象、以 task_id 为键的对象三种形态 |
| `GET /get?num=…&area=…&isp=…` | 仅在 `--allocate` 或 `--allocate-idle` 时调用，把空闲通道提取为 IP |
| `server`（如 `203.0.113.10:12345`） | **代理地址**，拆分后作为池节点 `host`/`port` |
| `proxy_ip` | 真实出口 IP，仅存进 `metadata.proxy_ip` 用于核对，**绝不拿它当代理地址** |
| `area` / `isp` / `deadline` / `task_id` | 存入 `metadata` |
| `AuthKey` / `AuthPwd` | 写入节点 `username`/`password`，最终体现在租约的 `proxy_url` 中 |

每个同步节点会写成：

```json
{
  "host": "203.0.113.10",
  "port": 12345,
  "protocol": "http",
  "source": "commercial_list",
  "country": "CN",
  "username": "<AuthKey>",
  "password": "<AuthPwd>",
  "provider": "qingguo",
  "metadata": {
    "qingguo_api": "longterm",
    "task_id": "...",
    "area": "...",
    "isp": "...",
    "deadline": "...",
    "proxy_ip": "..."
  }
}
```

`ProxyCreate` 的 `provider` 为 `qingguo`，可直接用于租约筛选（本次新增的 `LeaseRequest.providers` 字段）。

### 3.2 同步命令

在 ECS 上先准备一个只允许 root 读取的环境文件：

```bash
cat > /etc/egress-pool/qingguo.env <<'EOF'
QG_API_KEY=在青果控制台复制
QG_API_PWD=
QG_AUTH_KEY=在青果控制台复制
QG_AUTH_PWD=在青果控制台复制
QG_PROVIDER=qingguo
EOF
chown root:root /etc/egress-pool/qingguo.env
chmod 600 /etc/egress-pool/qingguo.env
```

然后加载两套环境（Egress Pool 的管理 Key 已在 `/etc/egress-pool/client-access.env`）：

```bash
set -a
source /etc/egress-pool/client-access.env
source /etc/egress-pool/qingguo.env
set +a
export EGRESS_POOL_ADMIN_URL=http://127.0.0.1:8000
cd /opt/egress-pool
```

先做**只读预览**（不会申请 IP，不会写池）：

```bash
.venv/bin/python -m app.qingguo_sync --dry-run
```

输出类似：

```text
qingguo_channels total=5 idle=5
qingguo_active_nodes=0
No active Qingguo IPs found. ...
```

确认是你要的套餐和通道数后，首次把空闲通道提取为静态 IP，并导入池：

```bash
.venv/bin/python -m app.qingguo_sync --allocate-idle --prune
```

- `--allocate-idle`：调用 `/get` 申请当前 `idle` 个通道；只想先放出一部分，用 `--allocate N`（N 不能超过 `idle`）。
- `--prune`：同步后删除“`provider=qingguo` 但已经不在青果当前在用列表里”的旧节点；不会删除其他 provider 的节点。**在青果没有在用 IP 时，脚本不会执行 prune**。
- 如果 `channels` 显示 `idle=0` 且在用的 IP 已存在，则直接执行 `.venv/bin/python -m app.qingguo_sync --prune` 即可。
- `--dry-run` 始终不分配、不写入；它和 `--allocate-idle` 同用时只显示“将会申请多少个”。

同步后立刻核对池：

```bash
curl -fsS http://127.0.0.1:8000/v1/health
curl -sS http://127.0.0.1:8000/v1/admin/summary \
  -H "X-API-Key: $EGRESS_POOL_ADMIN_KEY"
systemctl restart egress-pool-worker.service
sleep 3
journalctl -u egress-pool-worker.service -n 5 --no-pager -o cat
```

`summary` 的 `total_nodes` 应与青果在用 IP 数一致；Worker 日志里应出现 `health_check ... ok_nodes=N`。如果 `failed_nodes>0`，优先检查 `AuthKey/AuthPwd`、代理白名单和 `server` 是否从 ECS 可达（见第 6 节）。

业务租约示例（公网 HTTPS，使用业务 Key）：

```bash
curl -sS -X POST https://egress.lifanjie.cn/v1/proxies/lease \
  -H "X-API-Key: $EGRESS_POOL_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"country":"CN","sources":["commercial_list"],"providers":["qingguo"]}'
```

返回的 `proxy_url` 已包含代理密码，**不要回显到日志**。用该 URL 访问 `https://httpbin.org/ip` 应看到 `metadata.proxy_ip` 对应的出口；然后调用 `/v1/proxies/{node_id}/report` 上报 `success` 或 `upstream_rejected`（见[使用文档](USAGE.md)）。

## 4. 日常同步与更换 IP

- **只换池中的节点，不操作青果**：用 `--prune` 按当前 `/query` 结果对齐。
- **需要更换青果静态 IP**（仅高级版支持）：先在青果控制台释放指定 IP，或使用其控制台/API 的 `/delete`。青果文档明确：静态资源 **24 小时后才能释放**，每通道 **1 周 2 次**机会；动态型没有该功能。释放后重新运行：
  ```bash
  .venv/bin/python -m app.qingguo_sync --allocate-idle --prune
  ```
- 当前同步命令**不会主动调用青果 `/delete`**，以避免误用每周仅 2 次的释放机会；请先在青果控制台确认要释放的 IP。
- 当前没有把同步脚本做成定时任务；静态 IP 不需要频繁同步。以后如启用定时同步，请先确认 `--allocate-idle` 不会在非预期时消耗通道，并做好凭证文件的权限。

## 5. 容量与限流预期

- 长效静态 IP 的带宽按通道计：普惠版 1Mbps/通道，高级版 2Mbps/通道。Egress Pool 每个租约返回一个节点；并发高时，同一节点可能被多路请求同时使用，单通道会被其带宽上限限制。**应先用 3–5 个通道小流量验证，再按“并发 × 平均响应大小 / 每通道带宽”规划数量**；没有足够的通道，池也不能凭空增加出口。
- 静态 IP 只是提供多个固定出口，不能消除上游的账号级配额/区域限制。池会把 429/403 的 `upstream_rejected` 上报转换为**该节点 300 秒冷却**，让流量转到其他通道；如果所有通道都被冷却，租约返回 503。
- 青果接口频率限制（官方文档）：长效 `/get` 为 `(通道数 × 5 + 10)` 次/分钟；`/query`、`/channels` 多为 60 次/分钟；`/delete` 每通道每周 2 次。同步脚本每次只调用少量接口，正常不会触发。

## 6. 常见问题

| 现象 | 排查 |
| --- | --- |
| 同步报 `Qingguo API error: INVALID_KEY` | `QG_API_KEY` 复制错误/过期/不是长效代理套餐的 Key |
| 报 `API_AUTH_DENY` | 开启了 API 鉴权：要么在青果 API 白名单加入发起机器 IP（ECS 为 `47.116.72.228`），要么设置 `QG_API_PWD` 对应青果 API 密码 |
| `NO_RESOURCE_FOUND` | 没有空闲通道/需购买更多通道；检查 `/channels` 的 `total`/`idle` |
| 池里节点存在，但 Worker/代理请求 407 | 代理账密错误或白名单冲突；确认 `QG_AUTH_KEY`/`QG_AUTH_PWD`，或所有客户端 IP 都在代理白名单 |
| 代理访问 HTTPS 目标失败 | 代理 URL 应为 `http://AuthKey:AuthPwd@server:port`；不要把 `protocol` 改成 `https` |
| `country=US` 租不到青果节点 | 本页是**国内**长效代理，节点 `country=CN`；海外需求改用青果全球 HTTP 产品 |
| 需要按城市/运营商筛选 | 当前池只按 `country`/`providers`/`sources` 等筛选；`area`/`isp` 已存进 `metadata`，但没有按 metadata 过滤的接口。可按需扩展 |
| 执行了 `--prune` 删除了节点 | 它只会删除 `provider=qingguo` 且不在 `/query` 当前列表中的节点；被青果释放/过期的旧 IP 应删。不会动其他供应商 |

## 7. 官方资料

- [青果长效代理产品页](https://www.qg.net/product/static_proxy.html)
- [长效代理 API 接口总览](https://www.qg.net/doc/2143.html)
- [长效代理-提取 IP 接口 /get](https://www.qg.net/doc/1863.html)
- [长效代理-查询在用 IP /query](https://www.qg.net/doc/1861.html)
- [长效代理-释放静态 IP /delete](https://www.qg.net/doc/1862.html)
- [长效代理-查询通道数 /channels](https://www.qg.net/doc/1860.html)
- [如何使用 API 鉴权（pwd/白名单）](https://www.qg.net/doc/2283.html)
- [代理验证与 HTTP/HTTPS 代理 URL 写法](https://www.qg.net/doc/1574.html)
- [长效代理开发者指南](https://www.qg.net/doc/developer/11_284/1928.html)

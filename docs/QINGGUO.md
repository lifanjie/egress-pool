# 青果网络（qg.net）接入方案

> 调研/实现日期：2026-12-26。官方产品与接口可能调整，最终价格、可售城市、套餐与字段以青果控制台和你登录后的 API 调试工具为准。

## 1. 结论（2026-12-26 更新）：接 30 分钟固定时长动态 IP

**用户最终选择：青果国内长效代理 → 固定时长、30 分钟有效的动态 IP。** 这比静态 IP 更贴合东财 push2 的“短时限流”：节点被限后可以让该出口自然到期，下一轮自动换成新 IP。原先“静态 IP 首选”的判断只反映当时的池能力；本轮已经把动态生命周期补齐。

| 页面上的选项 | 官方说明（摘要） | 与当前项目的匹配度 |
| --- | --- | --- |
| **固定时长 / 自然失效（30 分钟动态）** | IP 存活 0.5 小时至数小时/数天；可指定 200+ 城市、带宽 2/5/10M 可选 | **当前选择**。配合 `expires_at`、最小剩余寿命、到期前自动补货、逐请求代理轮换和 `upstream_rejected` 冷却到到期使用 |
| 静态IP · 高级版 | IP 可长期固定，亦可自主更换；释放频率 24 小时起、1 周 2 次；带宽 2Mbps | 稳定但更换慢，不是短时限流旋转方案；代码仍兼容，但不要开 `--track-expiry`，除非确认其 deadline 就是套餐到期 |
| 静态IP · 普惠版 | IP 固定不变；每通道 1Mbps | 低成本长期通道；不适用于短时限流旋转 |
| 隧道代理 | 一个入口，云端按请求自动换 IP | **仍不建议作为第一批**。池只能看到一个出口，无法逐节点评分/按出口限流隔离 |
| 短效代理 / 独享代理 | 1–30 分钟短效，或 0–24 小时可动态控制 | 本轮不使用；当前代码面向“长效代理”接口（`longterm.proxy.qg.net`） |

> **地理范围提示**：本页和同步工具面向**国内长效代理**，节点 `country=CN`。如上游需要海外出口，应改用青果全球 HTTP 产品。价格、套餐与可售城市以登录后的控制台结算页和 API 调试工具为准。

### 为什么现在可以接动态 IP

Egress Pool 的核心逻辑是：一个真实可连接的 `host:port` = 一个节点；节点分别健康检查、打分、进入冷却，再由池轮换。2026-12-26 已补齐两类青果资源形态：

**A. 静态 / 任务 shape（`data.tasks[].ips[]`，文档示例）**

1. `--track-expiry` 把 `deadline`（无时区按北京时间 UTC+8）解析为 UTC `expires_at`；`MIN_REMAINING_TTL_SECONDS`（默认 60 秒）以内的节点不再出租。
2. 动态到期节点被上报 `upstream_rejected` 时，`QUARANTINE_REJECTED_UNTIL_EXPIRY=true` 让它冷却到 `expires_at`。
3. `egress-pool-qingguo-sync.timer` 每 30 秒运行 `--allocate-idle --max-allocate 1 --prune --track-expiry`，逐批补货/错峰，避免所有通道同时到期。

**B. 固定时长动态 + 隧道转发（本次实际购买账户的 `/query` 返回）**

- `data` 是 **list**：`[{"server": "tunpool-....qg.net:20882", "distinct": false}]`；没有 `task_id`、`ips`、`deadline`。`server` 是稳定隧道入口，青果云端在 IP 失效后自动换成新 IP；网关实际出口可从 `httpbin.org/ip` 验证（本次实测 200）。
- `discover()` 已识别这种 list・隧道 shape：节点 `host:port` 取 `server`，`expires_at=null`，`metadata.dynamic_tunnel=true` 且保留 `distinct`；**不会**因为没有 `deadline` 而跳过（`track_expiry` 只对静态任务 shape 强制）。
- 首次 `/get` 也会返回 list shape；已兼容并把 `len(data)` 作为 `num`。提完后 `channels.idle=0`，timer 每 30 秒只从 `/query` upsert 同一隧道入口，不再重复提取。
- 因此该形态下池无法预知单个出口 IP 的 30 分钟截止时刻，`expired_nodes`/`expiring_soon_nodes` 对隧道节点为 0；到期换 IP 由青果云端负责。若需按 IP 截止隔离，只能按普通 `FAILURE_COOLDOWN_SECONDS=300` 或由上游提供 deadline 的静态 shape 使用。

可观测：`/v1/admin/summary` 有 `expired_nodes`、`expiring_soon_nodes`、`by_provider`；租约响应有 `node_expires_at`。静态任务 shape 用 `deadline`；隧道 shape 用 `metadata.dynamic_tunnel` 区分，不能把隧道入口误当成 30 分钟后整条链接失效。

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

> 2026-12-26 本账户实测：控制台给出的同一组 `Authkey`/`Authpwd` 也可作为 API 的 `key`/`pwd` 通过 `/channels` 鉴权（HTTP 200 SUCCESS）。因此本轮把同一组值填入 `QG_API_KEY`/`QG_API_PWD` 与 `QG_AUTH_KEY`/`QG_AUTH_PWD`；如果其他套餐/账户的 API Key 与代理 AuthKey 不同，请按控制台分别填写。凭据只写入 `/etc/egress-pool/qingguo.env`（root 600）和本地被忽略的 `.secrets/qingguo.env`，不写入仓库或报告。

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
| `area` / `isp` / `deadline` / `task_id` | 存入 `metadata`；启用 `--track-expiry` 时 `deadline` 还会解析为 UTC 顶层 `expires_at`（无时区按北京时间 UTC+8） |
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
  "expires_at": "2027-01-01T00:00:00Z",
  "metadata": {
    "qingguo_api": "longterm",
    "task_id": "...",
    "area": "...",
    "isp": "...",
      "deadline": "...",
      "deadline_utc": "...",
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
- 30 分钟动态套餐使用 §3.3 的 systemd timer 自动补货；静态 IP 可关闭 timer。启用前确认 `/etc/egress-pool/qingguo.env` 权限为 600，且 `--max-allocate 1` 符合你的通道预算。

### 3.3 30 分钟动态 IP 自动补货（2026-12-26 新增）

`deploy/install_alinux.sh` 会安装并启用/停用下列 units：

- `deploy/egress-pool-qingguo-sync.service`：`Type=oneshot`，加载 `/etc/egress-pool/client-access.env` + `/etc/egress-pool/qingguo.env`，执行
  `python -m app.qingguo_sync --allocate-idle --max-allocate 1 --prune --track-expiry`。
  它有 `ConditionPathExists=/etc/egress-pool/qingguo.env`，凭证文件不存在时不发任何 API 请求。
- `deploy/egress-pool-qingguo-sync.timer`：每 30 秒触发（`OnUnitActiveSec=30s`）。
- 安装脚本按凭证文件是否存在决定是否 `enable --now` timer；**没有 Key 时不会启用**。填好 `/etc/egress-pool/qingguo.env` 后执行：

  ```bash
  systemctl enable --now egress-pool-qingguo-sync.timer
  systemctl list-timers egress-pool-qingguo-sync.timer --no-pager
  journalctl -u egress-pool-qingguo-sync.service -n 30 --no-pager -o cat
  ```

- `--track-expiry` 只对含 `deadline` 的任务 shape 生效：此 shape 下缺失/无法解析 deadline 的节点会被跳过并写 warn。**固定时长隧道转发 shape 无 deadline，会被自动识别为 `metadata.dynamic_tunnel=true`，不以此为由跳过，也不设 `expires_at`**（到期换 IP 由青果云端负责）。静态 IP 是否适合该开关取决于其 deadline 是否代表单 IP 寿命。
- `--max-allocate 1` 限制每轮最多申请 1 个空闲通道，避免一次性提取多通道；对含 deadline 的静态/任务 shape 还能错开到期。隧道转发 shape 首次 `/get` 后 `channels.idle=0`，此后 timer 只从 `/query` upsert 同一隧道入口，不会重复扣通道。
- `summary.available_now` 只算未冷却且剩余寿命大于 `MIN_REMAINING_TTL_SECONDS` 的节点；`expiring_soon_nodes` 默认统计 300 秒内到期。无 `deadline` 的隧道节点不参与 `expired_nodes` / `expiring_soon_nodes`；Worker 会跳过已过期节点，日志多 `skipped_expired_nodes`。
- 终止/回滚：`systemctl disable --now egress-pool-qingguo-sync.timer`，再按需 `systemctl restart egress-pool-api egress-pool-worker`；已入池节点可继续租，到期后会被 `eligible()` 过滤。

## 5. 容量与限流预期

- 长效静态 IP 的带宽按通道计：普惠版 1Mbps/通道，高级版 2Mbps/通道。Egress Pool 每个租约返回一个节点；并发高时，同一节点可能被多路请求同时使用，单通道会被其带宽上限限制。**应先用 3–5 个通道小流量验证，再按“并发 × 平均响应大小 / 每通道带宽”规划数量**；没有足够的通道，池也不能凭空增加出口。
- 代理只是提供多个出口，不能消除上游的账号级配额/区域限制。池会把 429/403 的 `upstream_rejected` 上报转换为该节点冷却：含 `expires_at` 的节点默认冷却到到期（`QUARANTINE_REJECTED_UNTIL_EXPIRY=true`），静态与隧道入口等无到期节点为 300 秒；如果所有通道都被冷却，租约返回 503。该 503 不是“直连回退”的信号。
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

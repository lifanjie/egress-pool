# 阿里云生产部署与运维

本文记录 Egress Pool 在阿里云 ECS 上的实际生产部署、发布、备份恢复与安全检查。部署日期：2026-12-26（Asia/Shanghai）。

## 1. 当前生产环境

| 项目 | 值 |
| --- | --- |
| 阿里云地域 / 可用区 | `cn-shanghai` / `cn-shanghai-m` |
| ECS 实例 | `i-uf6ev6e814cg6n9p9ync`（`ecs.e-c1m4.large`，2 vCPU / 8 GiB） |
| 公网 IP / 私网 IP | `47.116.72.228` / `172.31.120.40` |
| 操作系统 | Alibaba Cloud Linux 3.2104 LTS 64 位 |
| 安全组 | `sg-uf6inqji776k5x0ybszb`（已有共享安全组；本服务未新增公网端口） |
| 业务域名 | <https://egress.lifanjie.cn>（A 记录 → `47.116.72.228`，TTL 600） |
| 应用目录 | `/opt/egress-pool`（非 Git clone，发布快照由 `git archive` 上传） |
| 应用版本 | `0.2.0` |
| TLS 证书 | Let's Encrypt，`CN=egress.lifanjie.cn`，有效期至 **2027-03-25 16:45 UTC** |
| 当前节点池 | **0 个节点**（上线后先接入代理供应商，见[使用文档](USAGE.md#4-管理节点ssh-隧道)） |

ECS 上还有 `academic-research`、`dashboard`、`zhidaapi` 等既有服务。本次仅在 `/etc/nginx/conf.d/` 新增独立 `egress-pool.conf`，使用独立域名、独立 Redis 实例（6380）和独立 systemd 服务；没有修改既有站点的 location。Nginx 仍由共享的 `nginx.service` 管理，重载前后均执行过 `nginx -t`。

### 拓扑

```text
Internet
   │ HTTPS 443 / HTTP 80→443
   ▼
Nginx  egress.lifanjie.cn
   ├─ /v1/admin/* ─────────────── 404（仅本机管理）
   └─ /v1/health、/v1/proxies/* ──► 127.0.0.1:8000  Uvicorn (2 workers)
                                         │
                                         ▼
                                 Redis 127.0.0.1:6380
                                         ▲
                                         │
egress-pool-worker.service ── 每 60 秒经节点代理检查 ── 上游代理节点
                                         │
系统运维 ── SSH 隧道 ──► 127.0.0.1:8000 /v1/admin/*

systemd timer：每日备份 Redis RDB；每日两次检查 TLS 续期。
```

### 服务与监听端口

| 单元 | 作用 | 监听/调度 |
| --- | --- | --- |
| `egress-pool-redis.service` | 专用 Redis 6.2 实例 | `127.0.0.1:6380`，仅回环，`requirepass` |
| `egress-pool-api.service` | FastAPI，2 个 Uvicorn worker | `127.0.0.1:8000`，仅回环 |
| `egress-pool-worker.service` | 节点健康检查循环 | 每 `HEALTH_CHECK_INTERVAL_SECONDS=60` 秒 |
| `nginx.service` | 共享 Nginx，终止 HTTPS | `0.0.0.0:80/443` |
| `egress-pool-backup.timer` | 每日 03:20（±10 分钟）备份 | 最近一次调度见 `systemctl list-timers` |
| `egress-pool-tls-renew.timer` | 每日 04:15 / 16:15（±30 分钟）尝试续期证书 | 只有到期前 30 天内才真正续签 |
| `egress-pool-qingguo-sync.timer` | 青果动态 IP 自动补货（`--allocate-idle --max-allocate 1 --prune --track-expiry`） | 每 30 秒；无 `/etc/egress-pool/qingguo.env` 时不启用 |

公网安全组入方向当前放行 TCP 22、3389、80、443 和 ICMP；**没有放行 8000 或 6380**。`ss -lntp` 确认 8000/6380 只绑定 `127.0.0.1`。Nginx 对 `/v1/admin/*` 返回 404，因此管理 API 必须通过 SSH 隧道访问。`/docs` 与 `/openapi.json` 因 `DOCS_ENABLED=false` 返回 404。

## 2. 文件、配置与权限

| 路径 | 所有者/权限 | 说明 |
| --- | --- | --- |
| `/opt/egress-pool` | `root:egresspool 0750` | 应用、部署产物与 `.venv`；由 root 管理，服务用户仅可读/执行 |
| `/etc/egress-pool/egress-pool.env` | `root:egresspool 0640` | 运行时配置：Redis URL/密码、业务/管理 API Key、超时、限流等 |
| `/etc/egress-pool/client-access.env` | `root:root 0600` | 运维凭据：URL、业务 Key、管理 Key；不要把内容发到公开渠道 |
| `/etc/egress-pool/qingguo.env` | `root:root 0600` | 青果 API/代理凭据；由运营人员创建；不存在时同步 timer 不启用 |
| `/etc/egress-pool/redis.conf` | `root:egresspool 0640` | 渲染后的 Redis 配置（含 `requirepass`） |
| `/var/lib/egress-pool/redis` | `egresspool:egresspool 0700` | Redis `appendonly.aof`、`dump.rdb` |
| `/var/backups/egress-pool` | `root:root 0700` | gzip 压缩的 RDB 快照，保留 14 天 |
| `/etc/nginx/conf.d/egress-pool.conf` | `root:root 0644` | 由模板渲染的最终 HTTPS 虚拟主机 |
| `/etc/letsencrypt/live/egress.lifanjie.cn/` | Certbot 管理 | 证书与私钥（`fullchain.pem` / `privkey.pem`） |
| `/usr/local/sbin/egress-pool-backup` | `root:root 0755` | 备份脚本；由 `egress-pool-backup.service` 调用 |
| `/etc/sysctl.d/99-egress-pool-redis.conf` | root | `vm.overcommit_memory = 1`（Redis BGSAVE 建议） |
| `/etc/systemd/system/egress-pool-*` | root | 服务与 timer 单元（由脚本安装） |

本工作区另有被 `.gitignore` 忽略的 `.secrets/production-access.env`（部署时从 ECS scp 得到，供本地操作使用）。不要把 `.secrets/`、真实的 `egress-pool.env`、`client-access.env`、证书私钥提交到 Git。

### 运维读取配置

```bash
# 在 ECS 上
stat -c '%a %U:%G %n' /etc/egress-pool/egress-pool.env
grep -vE '^($|#)' /etc/egress-pool/client-access.env | sed -E 's/^(EGRESS_POOL_[A-Z_]+)=.*/\1=<redacted>/'
```

修改 `/etc/egress-pool/egress-pool.env` 后：

```bash
systemctl restart egress-pool-api egress-pool-worker
curl -fsS http://127.0.0.1:8000/v1/health
```

## 3. 本次生产配置

`/etc/egress-pool/egress-pool.env` 的关键项（可由 [`.env.production.example`](../.env.production.example) 重建）：

```dotenv
STORAGE_BACKEND=redis
REDIS_URL=redis://:<REDIS_PASSWORD>@127.0.0.1:6380/0
API_KEYS=<BUSINESS_API_KEY>
ADMIN_API_KEYS=<ADMIN_API_KEY>
HEALTH_CHECK_INTERVAL_SECONDS=60
HEALTH_CHECK_URL=https://httpbin.org/ip
HEALTH_CHECK_TIMEOUT_SECONDS=10
HEALTH_CHECK_CONCURRENCY=32
LEASE_TTL_SECONDS=60
FAILURE_COOLDOWN_SECONDS=300
RATE_LIMIT_PER_MINUTE=6000
DOCS_ENABLED=false
LOG_LEVEL=INFO
```

真实值由 `install_alinux.sh` 首次安装时用 `secrets.token_urlsafe()` 生成，不打印到终端。真实文件还保存 `REDIS_PASSWORD` 和 `REDIS_PORT=6380` 供备份脚本使用。

Redis 配置要点：`bind 127.0.0.1`、`protected-mode yes`、随机 `requirepass`、`port 6380`、`maxmemory 256mb`、`maxmemory-policy noeviction`、`appendonly yes`（每秒 fsync）+ 周期性 RDB、禁用 `FLUSHALL`/`FLUSHDB`。端口 6380 而不是默认 6379，避免和后续其他项目冲突；发行版自带的 `redis.service` 安装后为 `disabled/inactive`，本服务用独立的 `egress-pool-redis.service`。

Nginx 配置要点：

- HTTP 80：保留 `/.well-known/acme-challenge/` 给 Certbot，其余 308 跳转 HTTPS。
- HTTPS 443：TLSv1.2/1.3、HSTS、独立 access/error 日志。
- `limit_req_zone` 按源 IP `200 r/s`，`burst=400 nodelay`。
- `/v1/admin/` 在 Nginx 层直接 `return 404`。
- 只反代到 `http://127.0.0.1:8000`，传递 `X-Forwarded-For`/`X-Forwarded-Proto`。

## 4. 首次部署 / 重建

前置条件：ECS 为 Alibaba Cloud Linux 3、能访问 EPEL（`certbot` 包来自 EPEL）、已在阿里云 DNS 添加 `egress.lifanjie.cn` 的 A 记录指向 `47.116.72.228`；安全组放行 80/443。ECS 到 GitHub 的出站在本次部署时不通（`git ls-remote` 空回复/超时），因此从开发机用 `git archive` + `scp` 上传发布包；ECS 能正常访问 Let's Encrypt 与 `httpbin.org`。

在开发机（仓库根目录）：

```powershell
python -m pytest -q
git archive --format=tar.gz -o "$env:TEMP\egress-pool-release.tar.gz" HEAD
scp -i "$env:USERPROFILE\.ssh\id_rsa" "$env:TEMP\egress-pool-release.tar.gz" root@47.116.72.228:/tmp/
ssh -i "$env:USERPROFILE\.ssh\id_rsa" root@47.116.72.228 "mkdir -p /opt/egress-pool && tar -xzf /tmp/egress-pool-release.tar.gz -C /opt/egress-pool"
```

在 ECS（root）：

```bash
DOMAIN=egress.lifanjie.cn \
PUBLIC_BASE_URL=https://egress.lifanjie.cn \
bash /opt/egress-pool/deploy/install_alinux.sh
```

首次执行会：安装 `python3`/`python3-pip`/`redis`/`nginx`/`certbot`；创建无登录 shell 的 `egresspool` 用户和目录；把仓库复制到 `/opt/egress-pool`；创建 venv 并安装运行时依赖；生成 `egress-pool.env` 与 `client-access.env`；渲染 Redis 与 Nginx 配置；安装 systemd 单元和备份脚本；设置 `vm.overcommit_memory=1`；启用并启动 Redis、API、Worker、备份 timer；进行本机健康检查。重复执行是幂等的：保留已有 `egress-pool.env` 和证书。

证书首次签发（HTTP-01，使用现有 Nginx 80 端口）：

```bash
DOMAIN=egress.lifanjie.cn \
CERTBOT_EMAIL=610248668@qq.com \
bash /opt/egress-pool/deploy/issue_certificate.sh
```

脚本会临时切换为 HTTP-only 的 challenge server，让 Certbot 签发证书，然后渲染完整 HTTPS 配置并 `nginx -t` + reload，最后启用 `egress-pool-tls-renew.timer`。签发成功后证书位于 `/etc/letsencrypt/live/egress.lifanjie.cn/`。

本次实际写入的阿里云 DNS 记录（通过 Alibaba Cloud CLI / `alidns AddDomainRecord`）：

```text
RR=egress  Type=A  Value=47.116.72.228  TTL=600
RecordId=2136513518135555072
```

阿里云 DNS 公网解析（DoH）已验证 `egress.lifanjie.cn A 47.116.72.228`。

## 5. 发布更新与回滚

### 发布新版本（ECS 无法直连 GitHub 的当前环境）

1. 在开发机确认测试通过并提交到 `main`。
2. 先备份当前生产应用目录（可选但推荐）：
   ```bash
   ssh -i ~/.ssh/id_rsa root@47.116.72.228 \
     "tar -czf /root/egress-pool-app-$(date -u +%Y%m%dT%H%M%SZ).tar.gz -C /opt egress-pool"
   ```
3. 在开发机 `git archive` 打包并通过 `scp` 上传；在 ECS 解包到 `/opt/egress-pool`，然后重新运行 `install_alinux.sh`：
   ```bash
   tar -xzf /tmp/egress-pool-release.tar.gz -C /opt/egress-pool
   DOMAIN=egress.lifanjie.cn bash /opt/egress-pool/deploy/install_alinux.sh
   ```
   脚本会重新安装依赖、渲染配置、`daemon-reload` 并重启 Redis/API/Worker。实测 Redis/API 重启期间健康检查短暂不可用，恢复后节点状态保留；需要把发布安排在低峰期。
4. 发布后验证：`curl -fsS https://egress.lifanjie.cn/v1/health`、管理摘要、`journalctl` 与 `python -m pytest -q`（开发机）。

> 如果后续 ECS 能访问 GitHub，也可以直接在 ECS `git clone`/`git pull` 到 `/opt/egress-pool` 再运行安装脚本；不要把凭据写进 Git remote URL。

### 回滚

备份压缩包保留原目录结构。解包到临时目录确认 `app/main.py` 存在后替换 `/opt/egress-pool`（先停 API/Worker、保留旧目录为 `.rollback-<时间>`），再运行 `install_alinux.sh`；最后恢复上一版应用并重启。Redis 数据结构本次没有做不兼容变更；若需要回滚 Redis 数据，按第 6 节恢复对应 RDB 备份。回滚后重新执行健康检查和关键租约/上报快速验证。

### Key 轮换（零中断）

1. 在 `/etc/egress-pool/egress-pool.env` 的 `API_KEYS`（或 `ADMIN_API_KEYS`）中追加新 Key（逗号分隔，支持同时多把）。
2. `systemctl restart egress-pool-api`，让新 Key 生效。
3. 通知业务方切换到新 Key。
4. 移除旧 Key，再次重启 API。观察日志中的 `api_key_fingerprint` 不再出现旧指纹。

### 配置修改

修改 `/etc/egress-pool/egress-pool.env` 的 `HEALTH_CHECK_*`、`LEASE_TTL_SECONDS`、`FAILURE_COOLDOWN_SECONDS`、`RATE_LIMIT_PER_MINUTE` 后重启 `egress-pool-api` 和 `egress-pool-worker`。Nginx 边缘限流或域名变更需修改部署模板并重新运行 `issue_certificate.sh` / `install_alinux.sh`，不要直接手改线上生成的配置（重新部署会覆盖）。

## 6. 备份、校验与恢复

### 已启用

- `egress-pool-backup.timer` 每日 03:20（随机延迟 ≤10 分钟）触发 `egress-pool-backup.service`，调用 `/usr/local/sbin/egress-pool-backup`。
- 备份脚本从 `/etc/egress-pool/egress-pool.env` 读取 `REDIS_URL`，在 Redis 上执行 `BGSAVE` 并等待 `rdb_last_bgsave_status=ok`，再把 `/var/lib/egress-pool/redis/dump.rdb` gzip 到 `/var/backups/egress-pool/egress-pool-<UTC时间>.rdb.gz`（`0600 root:root`）。
- 只保留 14 天内的 `egress-pool-*.rdb.gz`。
- Redis 自身还启用 AOF 实时持久化（`appendonly.aof`）与 RDB 快照。它们是运行态文件，**不要**替代异地备份。

### 手动备份与校验

```bash
systemctl start egress-pool-backup.service
systemctl show egress-pool-backup.service -p Result -p ExecMainStatus
ls -lh /var/backups/egress-pool
latest=$(ls -1t /var/backups/egress-pool/egress-pool-*.rdb.gz | head -1)
gzip -t "$latest" && echo gzip_ok
gzip -dc "$latest" > /tmp/egress-pool-check.rdb
redis-check-rdb /tmp/egress-pool-check.rdb
rm -f /tmp/egress-pool-check.rdb
```

本次上线演练：在临时端口 16380 启动 scratch Redis 加载最新备份，`redis-check-rdb` 显示 RDB OK，恢复出的 `proxy:node:*` 包含备份时的探针节点。另外在临时端口实测了 `appendonly yes` 时的恢复步骤：先以 `appendonly no` 启动加载 RDB，再 `CONFIG SET appendonly yes` 生成 AOF，最后恢复正常配置重启，数据仍在（详见[验证记录](VERIFICATION.md)）。

### 从 RDB 恢复生产数据（谨慎操作）

> **Redis 6.2 实测：** 在 `appendonly yes` 且 AOF 文件不存在时直接启动，Redis 会创建空 AOF 并忽略刚放回的 `dump.rdb`，导致恢复后 `DBSIZE=0`。因此必须分两阶段：先把 AOF 移走、以 `appendonly no` 启动加载 RDB，再用 `CONFIG SET appendonly yes` 从当前数据重建 AOF，最后恢复正常配置重启。以下命令假定备份文件已通过 `gzip -t` / `redis-check-rdb` 校验。建议先在临时端口演练，并提前用 SSH 保持会话。

```bash
set -euo pipefail
latest=$(ls -1t /var/backups/egress-pool/egress-pool-*.rdb.gz | head -1)
stamp=$(date -u +%Y%m%dT%H%M%SZ)
systemctl stop egress-pool-worker egress-pool-api egress-pool-redis
cd /var/lib/egress-pool/redis
if [ -f appendonly.aof ]; then mv appendonly.aof "appendonly.aof.pre-restore-$stamp"; fi
# Redis 7 可能使用 appendonlydir/；如存在也先 mv 到旁边
if [ -d appendonlydir ]; then mv appendonlydir "appendonlydir.pre-restore-$stamp"; fi
gzip -dc "$latest" > dump.rdb.restore
chown egresspool:egresspool dump.rdb.restore
chmod 0600 dump.rdb.restore
mv dump.rdb.restore dump.rdb

# 第一阶段：临时禁用 AOF，加载恢复的 RDB
cp -a /etc/egress-pool/redis.conf "/etc/egress-pool/redis.conf.pre-restore-$stamp"
sed -i 's/^appendonly yes$/appendonly no/' /etc/egress-pool/redis.conf
systemctl start egress-pool-redis
set -a; source /etc/egress-pool/egress-pool.env; set +a
for i in $(seq 1 20); do
  REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli -h 127.0.0.1 -p "$REDIS_PORT" --no-auth-warning ping 2>/dev/null | grep -q PONG && break
  sleep 0.5
done
echo "restored_keys=$(REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli -h 127.0.0.1 -p "$REDIS_PORT" --no-auth-warning DBSIZE)"

# 第二阶段：从已加载的 RDB 数据集生成 AOF，确认完成后再恢复原配置
REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli -h 127.0.0.1 -p "$REDIS_PORT" --no-auth-warning CONFIG SET appendonly yes
for i in $(seq 1 60); do
  progress=$(REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli -h 127.0.0.1 -p "$REDIS_PORT" --no-auth-warning INFO persistence | tr -d '\r' | awk -F: '/^aof_rewrite_in_progress:/{print $2}')
  if [ "$progress" = "0" ] && [ -s /var/lib/egress-pool/redis/appendonly.aof ]; then break; fi
  sleep 0.5
done
[ -s /var/lib/egress-pool/redis/appendonly.aof ] || { echo "AOF rebuild did not finish; do not continue"; exit 1; }
mv "/etc/egress-pool/redis.conf.pre-restore-$stamp" /etc/egress-pool/redis.conf
systemctl restart egress-pool-redis
sleep 1
systemctl start egress-pool-api egress-pool-worker
curl -fsS http://127.0.0.1:8000/v1/health
```

之后用 SSH 隧道检查 `GET /v1/admin/summary` 与节点列表。确认恢复成功后，`*.pre-restore-*` 文件可保留几天再清理。若恢复失败，停止服务并把 `appendonly.aof.pre-restore-*` 改回 `appendonly.aof`、把 `redis.conf.pre-restore-*` 改回 `redis.conf`，重新启动即可回退到恢复前状态。

## 7. 日志与监控

### 常用命令

```bash
systemctl status egress-pool-api egress-pool-worker egress-pool-redis nginx
systemctl list-timers --all | grep -E 'egress-pool|tls'
journalctl -u egress-pool-api -n 100 --no-pager -o cat
journalctl -u egress-pool-worker -n 100 --no-pager -o cat
journalctl -u egress-pool-redis -n 100 --no-pager
tail -n 50 /var/log/nginx/egress-pool.access.log
tail -n 50 /var/log/nginx/egress-pool.error.log
curl -fsS https://egress.lifanjie.cn/v1/health
```

应用日志为单行 JSON：`event=request` 含 `request_id`、方法、路径、状态码、耗时、客户端 IP、`api_key_fingerprint`（SHA-256 前 12 位），不记录 Key 原文/请求体/代理凭据。`event=health_check` 汇总节点检查结果。Nginx 日志与应用日志中的 `X-Request-ID` 可用于跨层排查。

### 建议的告警（本次未接入外部联系人/短信平台）

当前已经部署健康端点和本地日志，但**没有**创建阿里云云监控告警规则或外部通知。建议至少配置：

- 外部拨测 `https://egress.lifanjie.cn/v1/health` 连续 2 次非 200。
- 业务 5xx/429 比例；401 突增（Key 泄露/配置错误）。
- `egress-pool-api` / `worker` / `redis` systemd 服务异常退出（`Restart=on-failure` 会自动拉起，但应告警）。
- `/v1/admin/summary` 的 `available_now` 长时间为 0 或 `cooling_down_nodes` 占比过高。
- `journalctl -u egress-pool-worker` 超过 3 个周期没有新的 `health_check` 日志。
- 磁盘使用率（当前根分区约 41%，剩余 23G）与 `/var/backups/egress-pool` 最近备份时间。
- 证书剩余有效期（当前 2027-03-25 到期；`egress-pool-tls-renew.timer` 每 12 小时尝试续期，失败时应告警）。

## 8. 安全与故障排查

- **公网面**：只暴露 Nginx 的 80/443。8000/6380 都只在 `127.0.0.1` 监听；安全组不含 8000/6380；`/v1/admin/*` Nginx 返回 404；`/docs` 关闭。
- **进程隔离**：API/Worker/Redis 均以无登录 shell 的 `egresspool` 运行；systemd 启用 `NoNewPrivileges`、`ProtectSystem=strict`、`ProtectHome`、`PrivateTmp`、`PrivateDevices`、`RestrictSUIDSGID`、`RestrictAddressFamilies` 等 hardening。systemd 239 不识别 `ProtectClock`/`ProtectKernelLogs`/`ProtectHostname`，因此模板未使用这些较新指令。
- **凭据**：API Key 只在环境文件、内存、`X-API-Key` 请求头出现；`/v1/admin/nodes` 与 `/v1/proxies/*/report` 响应不含代理用户名/密码；日志只记 Key 指纹。`proxy_url` 会包含代理凭据，业务方不得记录或回传。
- **Nginx 共享安全组**：当前入方向 22/3389 对 `0.0.0.0/0` 开放（历史规则）。建议尽快把 22 限制到管理员固定出口 IP，并确认是否需要 3389；本服务不依赖它们。
- **资源**：2 vCPU/8G 与既有项目共享。Redis 限制 256MB 内存 `noeviction`，健康检查并发上限 32。目标 100–1000 节点 / 50–500 并发尚未进行全量压测，上线初期请先用真实供应商节点做小流量压测。
- 常见故障：`journalctl -u egress-pool-api`（Redis 连接、启动配置校验失败）、`journalctl -u egress-pool-worker`（健康检查汇总）、`nginx -t`（反代配置错误）。`egress-pool-api` 启动时若 `API_KEYS` 或 `ADMIN_API_KEYS` 为空、仍是示例占位值，会主动启动失败并在 journal 中留下 `startup_failed`。

### 已知限制 / 后续工作

1. **已接入青果固定时长动态 + 隧道转发 1 个通道**（2026-12-26）：`total_nodes=1, available_now=1`，30 秒 timer 运行；当前只有 1 个通道，尚不能做多出口并发/429 压测，扩容后 timer 会自动补货。
2. 单台 ECS + 单 Redis，没有跨可用区高可用；RPO 约为最近一次 AOF fsync（≤1 秒）/RDB 备份周期，RTO 取决于手工恢复。
3. 没有管理后台/UI，节点运营通过 SSH 隧道 + API 完成。
4. 青果定时同步（`egress-pool-qingguo-sync.timer`，30 秒周期，`--allocate-idle --max-allocate 1 --prune --track-expiry`）已 enabled/active；`/etc/egress-pool/qingguo.env` 已配置（root 600）。实际套餐为隧道转发 shape：`/query` 返回 `[{server, distinct}]`，没有 deadline，节点 `expires_at=null`、`metadata.dynamic_tunnel=true`，到期换 IP 由青果云端负责；其他供应商适配器仍由运营脚本调用 `/v1/admin/nodes/bulk` 导入。
5. 阿里云云监控告警联系人尚未配置；健康端点、日志与 timer 已就绪。

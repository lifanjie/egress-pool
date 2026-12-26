# 上线验证记录

- 验证日期：2026-12-26（Asia/Shanghai）
- 环境：阿里云上海 ECS `i-uf6ev6e814cg6n9p9ync`（`47.116.72.228`）
- 域名：<https://egress.lifanjie.cn>
- 应用代码：`0.2.0`，提交 `ca86efc`（此后的文档提交不改变运行代码）
- 结论：**控制面部署与公网 HTTPS 验证通过；探针数据已清理，生产节点池当前为 0，等待接入真实供应商。**

## 1. 自动化测试

```text
$ python -m pytest -q -p no:warnings
27 passed in 0.18s
```

覆盖：API 鉴权、管理/业务 Key 隔离、租约与地域/协议/来源过滤、成功/失败上报、429 立即冷却、连续失败阈值、节点凭据不从管理/上报响应泄露、内存限流、批量导入/删除、内存存储评分与恢复、httpx 0.28 每节点代理客户端、Worker 并发检查与恢复、供应商适配器。

另执行 `python -m compileall -q app tests` 与 `bash -n` 检查三个 shell 脚本，均通过。

## 2. 公网 HTTPS 端到端验证

验证脚本通过真实域名（把 `egress.lifanjie.cn` 解析到 `47.116.72.228`）访问 HTTPS；管理请求走真实 SSH 本地转发（`127.0.0.1:18000` → ECS `127.0.0.1:8000`）。只记录了状态码和脱敏字段，没有打印 Key。

**18/18 检查通过**，包括：

| 检查 | 结果 |
| --- | --- |
| `GET https://egress.lifanjie.cn/v1/health` | `200`，`status=ok`、`redis=ok`、`storage=redis`、`version=0.2.0` |
| HSTS / 安全响应头 / `X-Request-ID` / `Cache-Control: no-store` | 存在 |
| 公网 `GET /docs` | `404` |
| 公网 `/v1/admin/summary`（无 Key / 带管理 Key） | 均为 `404`（Nginx 阻断） |
| 业务租约无 Key | `401 invalid api key` |
| 空节点池租约（带业务 Key） | `503 no eligible proxy available`，`Retry-After: 30` |
| SSH 隧道管理摘要 | `200`，初始 `total_nodes=0` |
| 管理接口使用业务 Key | `401` |
| 管理新增临时节点 | `200`，响应不含 `username`/`password`，国家规范化为 `US` |
| 管理列表 | `200`，不含代理凭据 |
| 公网业务租约 | `200`，`proxy_url` 正确对用户名/密码 URL 编码，`node_id`、`country=US`、`source=free`、`expires_at` 正确 |
| 公网上报 `success` | `200`，`consecutive_failures=0`，`score>0`、`success_rate>0`，响应不含凭据 |
| 公网上报 `upstream_rejected` | `200`，`cooldown_until` 非空，`consecutive_failures>=1` |
| 再次租约（冷却中） | `503`，`Retry-After: 30` |
| 管理摘要 | `cooling_down_nodes=1`、`available_now=0` |
| 管理删除临时节点 | `204`，再查节点列表为空 |

原始脱敏报告保存在本地 `.secrets/verification-live.json`（Git 忽略）。临时节点 `node_id` 在验证后已删除。

## 3. 探针：经过真实代理的 Worker 健康检查

为验证 Worker 的“带认证代理 + HTTPS 目标 + httpx 0.28 每节点代理客户端”路径，在 ECS 上临时启动了一个仅监听 `127.0.0.1:18081` 的带 Basic Auth 的 HTTP CONNECT 探针代理（不是业务组件，未纳入代码/服务），通过管理 API 注册为 `commercial_list` / `country=SG` 节点，并立即重启 Worker。

Worker 实测结果（节点 `7f3499584c9d51978e5789153dff4433`，验证后已删除）：

```json
{
  "score": 19.746961430850853,
  "latency_ms": 766.0175636410713,
  "success_rate": 0.3,
  "consecutive_failures": 0,
  "cooldown_until": null,
  "last_checked_at": "2026-12-25T17:52:44.978124Z",
  "summary": {
    "total_nodes": 1,
    "available_now": 1,
    "cooling_down_nodes": 0,
    "by_source": {"commercial_list": 1}
  }
}
```

随后用公网业务 Key 按 `country=sg, sources=[commercial_list], protocols=[http]` 申请租约，返回 `200` 且命中该节点；`proxy_url` 包含凭据（未记录其值）。这证明健康检查成功、分数提升、节点可被真实业务租约选择。探针节点随后删除、探针代理停止，Worker 重启后日志为 `total_nodes=0, checked_nodes=0`。

## 4. 备份与恢复演练

- `systemctl start egress-pool-backup.service`：`Result=success`、`ExecMainStatus=0`。
- 生成 `/var/backups/egress-pool/egress-pool-20261225T175342Z.rdb.gz`（探针节点存在时的演练样例），711 字节，`0600 root:root`，`gzip -t` 通过。
- 解压到临时目录后 `redis-check-rdb` 输出 `RDB looks OK!`（`3 keys read`，`2 expires`）。
- 在临时端口 `16380` 启动 scratch Redis 加载该备份，`SCAN proxy:node:*` 找到 1 个键，且 `proxy:node:7f3499584c9d51978e5789153dff4433` 与备份时的探针节点一致；随后 `SHUTDOWN NOSAVE` 并清理临时目录。未改动生产 Redis 数据。
- 追加验证 AOF 恢复路径：Redis 6.2 在 `appendonly yes` 且 AOF 缺失时直接启动会得到 0 个键（创建空 AOF、忽略 RDB）；改为先以 `appendonly no` 启动加载 RDB（1 个键），`CONFIG SET appendonly yes` 等待 AOF 重写完成后，再以 `appendonly yes` 重启，仍有 1 个键。文档中的恢复步骤据此修正并实测通过。
- 演练完成后删除了含探针的备份样例；重新对清理后的生产状态执行备份，生成 `/var/backups/egress-pool/egress-pool-20261225T181127Z.rdb.gz`（120 字节，`redis-check-rdb` 显示 `0 keys read`，`Result=success`）。当前生产 Redis 与最新备份均不含探针节点。

## 5. Redis / API 重启与持久化

在探针节点仍存在时执行：

```text
systemctl restart egress-pool-redis.service
→ egress-pool-redis active，egress-pool-api active，egress-pool-worker active
→ 健康检查恢复 200（status=ok）
→ 管理列表仍为 1 个节点，探针节点仍在
```

```text
systemctl restart egress-pool-api.service egress-pool-worker.service
→ 健康检查 200
→ 管理列表仍为 1 个节点
→ Worker 重启后立即进行健康检查，last_checked_at 更新为 2026-12-25T17:54:59.597508Z
```

重启期间没有丢节点状态。后续按使用文档要求删除了临时节点并停止探针代理。

## 6. TLS 与网络边界

- Let's Encrypt 证书签发成功：`CN=egress.lifanjie.cn`，签发者 `Let's Encrypt YR2`，`notBefore=2026-12-25 16:45:09 UTC`，`notAfter=2027-03-25 16:45:08 UTC`。
- `certbot renew --dry-run --non-interactive`：`Congratulations, all simulated renewals succeeded`（成功完成 HTTP-01 验证）。
- `egress-pool-tls-renew.timer` 已启用，下次计划运行时间可用 `systemctl list-timers` 查看。
- 直接启动生产 hardening 后的 `egress-pool-tls-renew.service`（`--no-random-sleep-on-renew`，未到续期窗口时只检查、不重签）得到 `Result=success`、`ExecMainStatus=0`，证明 systemd 沙箱内 Certbot 可以正常执行。
- HTTP 80 对业务路径返回 `308` → HTTPS；`/.well-known/acme-challenge/` 继续由 webroot 提供。
- `ss -lntp`：Redis 仅 `127.0.0.1:6380`；Uvicorn 仅 `127.0.0.1:8000`；Nginx 监听 80/443。
- 阿里云安全组 `sg-uf6inqji776k5x0ybszb` 入方向规则为：ICMP、TCP 22、3389、80、443；**没有 8000/6380**。从 ECS 访问自身公网 IP 的 8000/6380 也超时，进一步确认未暴露。
- HTTPS 通过 Let's Encrypt 公共证书链正常验证（未使用 `-k`/跳过证书验证），返回 HSTS 与安全响应头。

## 7. 清理与最终状态

- 临时公网 E2E 节点（`deploy-check`）已删除。
- 临时 Worker 探针节点（`worker-probe`）已删除；探针代理进程已停止，`/tmp/egress-test-proxy*` 已清理。
- `GET /v1/admin/summary`（经 SSH 隧道）：`total_nodes=0`、`available_now=0`、`cooling_down_nodes=0`。
- Worker 重启后日志：`{"event":"health_check","total_nodes":0,"checked_nodes":0,"ok_nodes":0,"failed_nodes":0,...}`。
- 服务最终状态：`egress-pool-redis`、`egress-pool-api`、`egress-pool-worker`、`nginx` 均为 `active`。

## 8. 未覆盖 / 后续验证

- 尚未接入真实商业或免费代理供应商，因此没有用真实多出口 IP 做 429 轮换压测。
- 未执行 100–1000 节点 / 50–500 并发全量压测；上线初期应先用供应商真实节点小流量验证延迟、成功率与冷却比例。
- 未配置阿里云云监控告警联系人/短信；建议规则见[部署文档](DEPLOYMENT.md#7-日志与监控)。

## 9. 2026-12-26 追加：青果网络适配器

- 新增 [青果长效代理适配器](../app/qingguo.py) 与 [同步命令](../app/qingguo_sync.py)，并补充 `LeaseRequest.providers` 供应商筛选；详见[青果网络接入方案](QINGGUO.md)。
- 自动化测试更新为 **39 passed**。新增测试覆盖：`/channels`、`/query`、`/get` 参数、API `pwd` 可选参数、`tasks` 多种返回形状、`server` 与 `proxy_ip` 区分、IPv6 `[host]:port`、错误不泄露 Key、同步参数、dry-run 不写入、只 prune 本供应商的陈旧节点、按 provider 租约筛选等。
- 使用 `httpx.MockTransport` 模拟青果官方文档中的响应结构；**由于用户尚未提供青果 Key，本次没有对青果真实账号执行 `/get`、`/query` 或代理连通性测试**。真实接入前请按[青果文档第 3 节](QINGGUO.md#3-项目里已经准备好的接入代码)用实际 Key 做 `--dry-run`，再用 `--allocate-idle` 导入并由 Worker 验证。
- 已对公网探测 `https://longterm.proxy.qg.net/channels?key=invalid`，返回 `INVALID_KEY` JSON（HTTP 400），确认 API 域名与错误结构可达；不能替代有效 Key 的验收。

## 10. 2026-12-26 更新：30 分钟动态 IP 生命周期（已上线）

- 发布：commit **b9adbda**；`git archive HEAD` 包 sha256 `9305e3df6a52f9f1934654aec26f9077fe5d747d42d5808dbdfc63583868b81e`（66,579 bytes）。生产备份改名保留为 `/root/egress-pool-app-20261226T081155Z-pre-dynamic.tar.gz`（17,562,739 bytes）。
- 部署后在 ECS 实测：`egress-pool-api` / `egress-pool-worker` / `egress-pool-redis` / `nginx` 均 active；`https://egress.lifanjie.cn/v1/health` → `{"status":"ok","redis":"ok","storage":"redis","version":"0.2.0"}`（200）。
- `GET /v1/admin/summary` 返回 `total_nodes:0, available_now:0, expired_nodes:0, expiring_soon_nodes:0, by_provider:{}`——新字段已生效；生产池当时为 0 节点（还没有青果凭据；后续激活见 §11）。
- `egress-pool-qingguo-sync.service` 与 `.timer` 已安装（`/etc/systemd/system`），timer `disabled/inactive`：`/etc/egress-pool/qingguo.env` **absent**，所以没有向青果发请求。`install_alinux.sh` 在运行中检测缺失并显式停用了 timer。
- 自动化测试：**49 passed**（基线 39 + 10 项新增/增强）；新增覆盖 `expires_at` 解析（无时区按 UTC+8）、`--track-expiry` 缺失/非法 deadline 跳过、最小剩余寿命排除、动态节点 `upstream_rejected` 冷却到到期、summary 到期/即将到期/provider 计数、重导入保留 deadline、`--allocate-idle --max-allocate` 错峰、worker 跳过过期节点。
- 当时未验证（§11 已完成凭据与已购 1 个通道的真实调用）：没有有效青果 Key，未真实调用 `/channels`/`/query`/`/get`，未真实连接 30 分钟动态代理，也未做真实多出口 429 压测；按 `QINGGUO.md §3.3` 激活后需先用 `--dry-run`、`summary` 和一次真实租约确认。

## 11. 2026-12-26 16:48–16:51：青果凭据配置与生产激活

- 用户提供了青果 `Authkey`/`Authpwd`。本地写入 `D:\egress-pool\.secrets\qingguo.env`（gitignored，已限制为当前用户 ACL），ECS 写入 `/etc/egress-pool/qingguo.env`（`root:root 0600`）；两者均设置 `QG_API_KEY` / `QG_API_PWD` 和 `QG_AUTH_KEY` / `QG_AUTH_PWD`（本账户两套值相同，实测 `GET /channels?key=…&pwd=…` → HTTP 200 `SUCCESS`, `total=1, idle=1`；不含凭据原文）。
- 首次 `systemctl start egress-pool-qingguo-sync.service` 暴露了真实产品 shape 与文档静态 shape 不同：`/query` 的 `data` 是 `[{server:"tunpool-mfmpg.qg.net:20882",distinct:false}]`（无 `task_id`/`deadline`），首次 `/get` 也是 list，导致旧代码 `allocated=0`、`active_nodes=0`。已修复并提交 **9050e4e**（archive sha256 `672b70a8fe52318fbd344f75b4fce194e6ad9fc02a0be2ea4b36d6fd4c81f82f`，68,444 bytes；`/root/egress-pool-app-20261226T084808Z-pre-tunnel-fix.tar.gz` 备份），自动化测试 **51 passed**。
- 修复后 timer 自动运行成功：`channels total=1 idle=0`、`active_nodes=1`、`upserted=1`、`pruned=0`；`/v1/admin/nodes` 显示节点 `host=tunpool-mfmpg.qg.net:20882`、`provider=qingguo`、`expires_at=null`；`summary`：`total_nodes=1, available_now=1, by_provider={"qingguo":1}`。`metadata.dynamic_tunnel=true`（隧道转发 shape，不再因缺少 deadline 跳过）。
- 真实代理连通：经 `tunpool-mfmpg.qg.net:20882` 访问 `https://httpbin.org/ip` → HTTP 200，出口 `27.192.174.164`；Worker 健康检查 `ok_nodes=1, failed_nodes=0, latency≈1471ms`，节点 score≈12.68。
- 随后按报告给 academic-research 生产写入 `/etc/academic-research/egress.env`（`AKSHARE_EGRESS_ENABLED=1`，Egress 业务 Key 从 `client-access.env` 读取，不落报告）并重启 API。真实小流量验证：`fund_flow_minute sh600519` → OK，240 行，1.25s；`fund_flow_batch sh600519,sz000001` → OK，2 行，1.44s。`/opt/academic-research/logs/akshare_rate_limit.json` mtime 仍为当日本地 03:50（本次没有写入全局限流冷却）。
- 已知边界：该隧道转发 shape 只有 `server`/`distinct`，没有单个出口 IP 的 `deadline`，所以该节点不参与 `expired_nodes`/`expiring_soon_nodes`，到期由青果云端自动换 IP；青果账户当前仅 1 个通道，无法做多出口并发/429 压测。

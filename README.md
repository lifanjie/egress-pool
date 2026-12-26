# Egress Pool

面向“上游按出口 IP 限流”场景的代理 IP 池控制面：维护出口代理节点，按地域/协议/来源筛选并轮换租约，记录成功与失败，对上游 429/403 立即熔断，再由后台健康检查恢复节点。

> 第一阶段只提供代理租约 API，不代替业务转发请求；业务方拿到 `proxy_url` 后自行发请求并上报结果。服务不能绕过上游的账号配额或授权限制。

## 生产环境

- API 地址：<https://egress.lifanjie.cn>
- 健康检查：<https://egress.lifanjie.cn/v1/health>
- 运行环境：阿里云华东 2（上海）ECS `i-uf6ev6e814cg6n9p9ync`，公网 IP `47.116.72.228`
- 应用版本：`0.2.0`
- 管理 API 仅绑定 ECS 回环地址，公网 `/v1/admin/*` 返回 404，需通过 SSH 隧道访问
- 当前生产池：**1 个青果固定时长动态隧道入口节点**（`provider=qingguo`，`available_now=1`），由 30 秒 timer 从 `/query` 自动 upsert；扩容后 timer 自动补货，详见[青果接入文档](docs/QINGGUO.md)

运维凭据保存在 ECS 的 `/etc/egress-pool/client-access.env`（`root:root 0600`），部署时已复制到本工作区被 Git 忽略的 `.secrets/production-access.env`。不要提交、截图或粘贴这两份文件。

## 文档

| 文档 | 内容 |
| --- | --- |
| [使用文档](docs/USAGE.md) | 鉴权、节点接入、租约、上报、轮换示例、限流与错误处理 |
| [青果网络接入方案](docs/QINGGUO.md) | 30 分钟动态 IP 选型、到期/冷却语义、自动补货 timer、鉴权配置与常见问题 |
| [部署与运维](docs/DEPLOYMENT.md) | 阿里云架构、配置位置、发布更新、备份恢复、证书与监控 |
| [验证记录](docs/VERIFICATION.md) | 本次上线的测试、故障演练与公网检查结果 |
| [客户端示例](examples/upstream_client.py) | 可直接运行的租约 → 代理请求 → 429 轮换 → 上报示例 |

## API 一览

| 方法与路径 | 鉴权 | 用途 |
| --- | --- | --- |
| `GET /v1/health` | 无 | 存活与 Redis 就绪检查 |
| `POST /v1/proxies/lease` | 业务 Key | 获取一个代理租约 |
| `POST /v1/proxies/{node_id}/report` | 业务 Key | 上报 `success` / `timeout` / `connect_error` / `upstream_rejected` |
| `POST /v1/admin/nodes` / `POST /v1/admin/nodes/bulk` | 管理 Key + SSH 隧道 | 新增/导入节点 |
| `GET /v1/admin/nodes`、`DELETE /v1/admin/nodes/{node_id}` | 管理 Key + SSH 隧道 | 查看/删除节点（不返回凭据） |
| `GET /v1/admin/summary` | 管理 Key + SSH 隧道 | 节点数量、来源、冷却概况 |

除 `/v1/health` 外，请求头需要 `X-API-Key`；业务 Key 和管理 Key 分离。`/docs` 与 `/openapi.json` 在生产环境关闭。

## 本地开发

需要 Python 3.11+（本次验证使用 Python 3.14）。

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
.\run_api.ps1
```

内存模式默认地址为 `http://127.0.0.1:8000`，开发 Key 为 `local-dev-key` / `local-admin-key`；交互式文档为 `/docs`。完整 Redis 模式见 [.env.example](.env.example) 与 [部署文档](docs/DEPLOYMENT.md)。

运行测试：

```powershell
python -m pytest -q
```

## 目录

```text
app/                 FastAPI 控制面、Redis 存储、健康检查 Worker、供应商适配器
deploy/              Alibaba Cloud Linux 安装脚本、systemd 单元、Nginx/Redis 模板、备份脚本
examples/            上游服务接入示例
tests/               API、存储、Worker、适配器测试
docs/                使用与运维文档
```

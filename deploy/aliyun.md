# 非 Docker 部署

项目可以直接运行在 Python 虚拟环境中。生产环境使用 ECS 本机 Redis、systemd 管理 API 和健康检查 Worker，Nginx 或阿里云负载均衡终止 HTTPS 并转发到 `127.0.0.1:8000`。

## 阿里云 ECS

1. 安装 Python 3.12、Redis Server、Nginx。
2. 创建 `egresspool` 系统用户，将项目放到 `/opt/egress-pool`。
3. 复制 `.env.example` 到 `/etc/egress-pool/egress-pool.env`，设置真实 `REDIS_URL`、`REDIS_PASSWORD` 相关配置和 `API_KEYS`。
4. 执行 `bash deploy/install_alinux.sh`，或手动安装虚拟环境和 systemd 文件。
5. 配置 Nginx 使用已有域名和证书，将 HTTPS 反向代理到 `127.0.0.1:8000`。
6. 安全组只开放 80/443。8000 和 Redis 只监听本机或 VPC。

## 本地无 Docker 运行

只验证 API 时可以使用内存模式，不需要 Redis：

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
.\run_api.ps1
```

API 会在 `http://127.0.0.1:8000` 启动，API Key 为 `local-dev-key`。内存模式适合本地功能验证，进程重启后节点数据会清空。

要完整验证 Redis、健康检查和节点持久化，需要在本机安装 Redis Server，设置 `STORAGE_BACKEND=redis` 后运行 `run_worker.ps1`。

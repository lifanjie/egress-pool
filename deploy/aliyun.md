# 阿里云部署

完整的实际生产拓扑、安装、发布、备份恢复、证书、监控与安全说明见 [`docs/DEPLOYMENT.md`](../docs/DEPLOYMENT.md)。

当前生产地址：<https://egress.lifanjie.cn>。

快速路径（在 Alibaba Cloud Linux 3 ECS 上以 root 运行，仓库位于 `/opt/egress-pool`）：

```bash
DOMAIN=egress.lifanjie.cn \
PUBLIC_BASE_URL=https://egress.lifanjie.cn \
bash deploy/install_alinux.sh

DOMAIN=egress.lifanjie.cn \
CERTBOT_EMAIL=<ops-email> \
bash deploy/issue_certificate.sh
```

生产使用本机 Redis（专用 6380 端口）、systemd 和 Nginx，不需要 Docker。首次安装后按 [`docs/USAGE.md`](../docs/USAGE.md) 通过 SSH 隧道导入代理节点；在此之前租约接口会返回 503。

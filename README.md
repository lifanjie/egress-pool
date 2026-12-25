# Egress Pool

Python 代理 IP 池 MVP，支持直接运行在 Python 虚拟环境中。生产部署采用 ECS 本机 Redis、systemd 和 Nginx，不依赖 Docker。

## 本地启动

无 Docker 时可以使用内存模式：

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
.\run_api.ps1
```

生产部署步骤见 [`deploy/aliyun.md`](deploy/aliyun.md)。

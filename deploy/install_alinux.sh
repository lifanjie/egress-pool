#!/usr/bin/env bash
set -euo pipefail
APP_DIR=/opt/egress-pool
sudo useradd --system --home "$APP_DIR" --shell /usr/sbin/nologin egresspool || true
sudo mkdir -p /etc/egress-pool
sudo cp -r . "$APP_DIR"
cd "$APP_DIR"
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt
sudo cp deploy/egress-pool-api.service /etc/systemd/system/
sudo cp deploy/egress-pool-worker.service /etc/systemd/system/
sudo cp .env.example /etc/egress-pool/egress-pool.env
sudo chown -R egresspool:egresspool "$APP_DIR"
sudo systemctl daemon-reload
sudo systemctl enable --now egress-pool-api egress-pool-worker

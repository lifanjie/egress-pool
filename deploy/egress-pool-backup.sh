#!/usr/bin/env bash
set -Eeuo pipefail

ENV_FILE="${ENV_FILE:-/etc/egress-pool/egress-pool.env}"
BACKUP_DIR="${BACKUP_DIR:-/var/backups/egress-pool}"
DATA_DIR="${DATA_DIR:-/var/lib/egress-pool/redis}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"

# systemd runs this service as root. The env file is root:egresspool 0640.
set -a
# shellcheck disable=SC1090
source "$ENV_FILE"
set +a

if [[ -z "${REDIS_URL:-}" ]]; then
    echo "REDIS_URL is missing from $ENV_FILE" >&2
    exit 1
fi

install -d -o root -g root -m 0700 "$BACKUP_DIR"

# Trigger a fresh RDB snapshot and wait for Redis to report success.
/opt/egress-pool/.venv/bin/python - <<'PY'
import os
import sys
import time

from redis import Redis

client = Redis.from_url(os.environ["REDIS_URL"], socket_connect_timeout=5, socket_timeout=10)
if not client.ping():
    raise SystemExit("redis ping failed")
client.bgsave()

deadline = time.monotonic() + 120
while time.monotonic() < deadline:
    info = client.info("persistence")
    if info.get("rdb_bgsave_in_progress", 0) == 0:
        if info.get("rdb_last_bgsave_status") != "ok":
            raise SystemExit("redis BGSAVE failed")
        break
    time.sleep(0.5)
else:
    raise SystemExit("timed out waiting for redis BGSAVE")
PY

timestamp="$(date -u +%Y%m%dT%H%M%SZ)"
tmp="$(mktemp "$BACKUP_DIR/.egress-pool-$timestamp.XXXXXX")"
trap 'rm -f "$tmp"' EXIT
gzip -c "$DATA_DIR/dump.rdb" > "$tmp"
chmod 0600 "$tmp"
mv "$tmp" "$BACKUP_DIR/egress-pool-$timestamp.rdb.gz"
trap - EXIT

# Keep only recent snapshots. The pattern is restricted to files this script creates.
find "$BACKUP_DIR" -maxdepth 1 -type f -name 'egress-pool-*.rdb.gz' -mtime "+$RETENTION_DAYS" -delete
ls -lh "$BACKUP_DIR/egress-pool-$timestamp.rdb.gz"

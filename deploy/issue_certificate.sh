#!/usr/bin/env bash
# Issue (if needed) a Let's Encrypt certificate using the existing Nginx on :80
# and activate the full Egress Pool HTTPS virtual host.
set -Eeuo pipefail
umask 027

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DOMAIN="${DOMAIN:-egress.lifanjie.cn}"
CERTBOT_EMAIL="${CERTBOT_EMAIL:-}"
NGINX_TARGET="/etc/nginx/conf.d/egress-pool.conf"
WEBROOT="/var/www/letsencrypt"

die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
[[ "${EUID}" -eq 0 ]] || die "run this script as root"
command -v certbot >/dev/null || die "certbot is not installed; run deploy/install_alinux.sh first"
command -v nginx >/dev/null || die "nginx is not installed"

render_nginx() {
    local template="$1"
    local tmp
    tmp="$(mktemp)"
    python3 - "$template" "$tmp" "$DOMAIN" <<'PY'
from pathlib import Path
import sys
source, target, domain = sys.argv[1:4]
text = Path(source).read_text(encoding="utf-8").replace("__DOMAIN__", domain)
Path(target).write_text(text, encoding="utf-8")
PY
    install -m 0644 "$tmp" "$NGINX_TARGET"
    rm -f "$tmp"
}

install -d -o root -g root -m 0755 "$WEBROOT"

if [[ ! -s "/etc/letsencrypt/live/$DOMAIN/fullchain.pem" ]]; then
    echo "==> Installing HTTP-01 challenge server for $DOMAIN"
    render_nginx "$REPO_DIR/deploy/nginx-egress-pool-http.conf.template"
    nginx -t
    if systemctl is-active --quiet nginx; then
        systemctl reload nginx
    else
        systemctl enable --now nginx
    fi

    certbot_args=(certonly --webroot -w "$WEBROOT" -d "$DOMAIN" --non-interactive --agree-tos --keep-until-expiring --no-eff-email)
    if [[ -n "$CERTBOT_EMAIL" ]]; then
        certbot_args+=(--email "$CERTBOT_EMAIL")
    else
        certbot_args+=(--register-unsafely-without-email)
    fi
    echo "==> Requesting certificate for $DOMAIN"
    certbot "${certbot_args[@]}"
fi

echo "==> Enabling HTTPS virtual host for $DOMAIN"
render_nginx "$REPO_DIR/deploy/nginx-egress-pool.conf.template"
nginx -t
systemctl reload nginx
systemctl enable --now egress-pool-tls-renew.timer

openssl x509 -in "/etc/letsencrypt/live/$DOMAIN/fullchain.pem" -noout -subject -issuer -dates
echo "Certificate ready: https://$DOMAIN"

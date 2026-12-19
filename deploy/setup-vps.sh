#!/usr/bin/env bash
# Put the Satoshi's Bag pool online on a fresh Ubuntu 24.04 VPS.
#
#   1. In GoDaddy DNS, add an A record:  pool  ->  <this server's IP>
#   2. ssh root@<server-ip>, then:
#        curl -fsSL https://raw.githubusercontent.com/fpavia111-creator/satoshis-bag/main/deploy/setup-vps.sh -o setup.sh
#        sudo bash setup.sh pool.satoshisbag.com
#
# Result: https://pool.satoshisbag.com serving the pool, HTTPS certificate
# handled by Caddy, pool restarted automatically on crash or reboot, ledger in
# /var/lib/satoshisbag/pool.sqlite with a nightly backup.
set -euo pipefail

DOMAIN="${1:?usage: setup-vps.sh pool.yourdomain.com}"
REPO="https://github.com/fpavia111-creator/satoshis-bag"
APP=/opt/satoshis-bag
DATA=/var/lib/satoshisbag

apt-get update
apt-get install -y python3-venv git sqlite3 debian-keyring debian-archive-keyring apt-transport-https curl gpg ufw

# Caddy (reverse proxy with automatic HTTPS), from its official apt repo.
if ! command -v caddy >/dev/null; then
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' > /etc/apt/sources.list.d/caddy-stable.list
  apt-get update && apt-get install -y caddy
fi

id satoshisbag >/dev/null 2>&1 || useradd --system --home "$DATA" --shell /usr/sbin/nologin satoshisbag
mkdir -p "$DATA/backups" && chown -R satoshisbag: "$DATA"

if [ -d "$APP/.git" ]; then git -C "$APP" pull --ff-only; else git clone --depth 1 "$REPO" "$APP"; fi
python3 -m venv "$APP/.venv"
"$APP/.venv/bin/pip" install -q -r "$APP/pool/requirements.txt"

install -m 644 "$APP/deploy/satoshisbag-pool.service" /etc/systemd/system/satoshisbag-pool.service
sed "s/pool.satoshisbag.com/$DOMAIN/" "$APP/deploy/Caddyfile" > /etc/caddy/Caddyfile

# Nightly ledger backup (sqlite online backup, keeps 14 days).
cat > /etc/cron.daily/satoshisbag-backup <<CRON
#!/bin/sh
sqlite3 $DATA/pool.sqlite ".backup '$DATA/backups/pool-\$(date +%F).sqlite'"
find $DATA/backups -name 'pool-*.sqlite' -mtime +14 -delete
CRON
chmod +x /etc/cron.daily/satoshisbag-backup

ufw allow OpenSSH && ufw allow 80/tcp && ufw allow 443/tcp && ufw --force enable

systemctl daemon-reload
systemctl enable --now satoshisbag-pool
systemctl restart caddy

sleep 3
echo
echo "Local check:"; curl -s http://127.0.0.1:8080/stats; echo
echo "Public check (works once DNS points here): https://$DOMAIN/stats"

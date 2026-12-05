#!/usr/bin/env bash
# On vps3, as root: unpack the release's deploy/ folder into /etc/hotel-infra and (re)install its timers.
# The files take effect when the timers run (infra-sync every 10 min, db-maintenance at :50).
set -euo pipefail
tmp=$(mktemp -d)
tar -xzf /tmp/hotel-src.tgz -C "$tmp" deploy
find "$tmp/deploy" -type f -exec sed -i 's/\r$//' {} +
install -d -m 0755 /etc/hotel-infra
cp -r "$tmp"/deploy/. /etc/hotel-infra/
chmod 0755 /etc/hotel-infra/infra-sync.sh /etc/hotel-infra/db/db-maintenance.sh
for u in /etc/hotel-infra/systemd/*.service /etc/hotel-infra/systemd/*.timer; do install -m 0644 "$u" /etc/systemd/system/; done
systemctl daemon-reload
systemctl enable --now infra-sync.timer db-maintenance.timer >/dev/null 2>&1
rm -rf "$tmp" /tmp/hotel-src.tgz
echo "vps3: /etc/hotel-infra updated"

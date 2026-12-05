#!/usr/bin/env bash
# vps3: hourly dump of the hotel databases to the backup volume. Idempotent.
set -euo pipefail

install -d -m 755 /mnt/backup
grep -q '/mnt/backup' /etc/fstab || echo 'nas01.hotel.lan:/export/mongo  /mnt/backup  nfs4  noauto,_netdev,soft  0 0' >> /etc/fstab

cat > /usr/local/sbin/hotel-backup <<'EOF'
#!/usr/bin/env bash
# Dump every hotel database to the backup volume; keep 7 days.
set -euo pipefail
DEST=/mnt/backup/mongo/$(date -u +%Y%m%dT%H%M)
if ! mountpoint -q /mnt/backup; then
  echo "backup volume /mnt/backup is not mounted" >&2
  exit 1
fi
mkdir -p "$DEST"
for port in 27017 27018 27019 27020 27021 27022 27023 27024; do
  mongodump --quiet --port "$port" --username backup --password "$(cat /etc/hotel-backup/pw)" \
    --authenticationDatabase admin --gzip --archive="$DEST/$port.gz"
done
find /mnt/backup/mongo -mindepth 1 -maxdepth 1 -mtime +7 -exec rm -rf {} +
EOF
chmod 755 /usr/local/sbin/hotel-backup

cat > /etc/systemd/system/hotel-backup.service <<'EOF'
[Unit]
Description=Dump hotel databases to the backup volume
After=network-online.target

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/hotel-backup
Nice=10
EOF

cat > /etc/systemd/system/hotel-backup.timer <<'EOF'
[Unit]
Description=Hourly hotel database dump

[Timer]
OnCalendar=*-*-* *:20:00

[Install]
WantedBy=timers.target
EOF

systemctl daemon-reload
systemctl enable --now hotel-backup.timer
systemctl start hotel-backup.service || true

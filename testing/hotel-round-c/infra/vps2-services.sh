#!/usr/bin/env bash
# vps2: memcached x4 + exporter, 8 hotel services, report job + timer. Idempotent.
# Needs /tmp/setup/: secrets.env, hotel-bin.tgz, memcached_exporter.tar.gz, hotel-common.sh
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run as root"; exit 1; }
. /tmp/setup/secrets.env
. /tmp/setup/hotel-common.sh

DEBIAN_FRONTEND=noninteractive apt-get install -y -q memcached
systemctl disable --now memcached 2>/dev/null || true

# name:port:MB
CACHES="rate:11211:128 profile:11212:128 reserve:11213:128 review:11214:64"
for c in $CACHES; do
  IFS=: read -r name port mb <<<"$c"
  cat > /etc/memcached-$name.conf <<EOF
# memcached for $name
-p $port
-l 0.0.0.0
-U 0
-m $mb
-c 1024
-t 2
-u memcache
EOF
done
cat > /etc/systemd/system/memcached@.service <<'EOF'
[Unit]
Description=memcached %i
After=network-online.target

[Service]
ExecStart=/bin/sh -c 'exec /usr/bin/memcached $(grep -v "^#" /etc/memcached-%i.conf | tr "\\n" " ")'
Restart=on-failure
RestartSec=2

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
for c in $CACHES; do systemctl enable --now memcached@${c%%:*}; done

# memcached_exporter in multi-target mode only (Prometheus asks /scrape?target=host:port).
tar -xzf /tmp/setup/memcached_exporter.tar.gz -C /tmp
install -m 0755 /tmp/memcached_exporter-*/memcached_exporter /usr/local/bin/memcached_exporter
id memcached_exporter >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin memcached_exporter
cat > /etc/systemd/system/memcached_exporter.service <<'EOF'
[Unit]
Description=memcached exporter for Prometheus (multi-target)
After=network-online.target

[Service]
User=memcached_exporter
ExecStart=/usr/local/bin/memcached_exporter --memcached.address="" --web.listen-address=:9150
Restart=on-failure

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable --now memcached_exporter

hotel_install_release
for svc in profile geo rate recommendation user reservation review attractions; do hotel_unit "$svc"; done

# Nightly occupancy report.
install -d -o hotel -g hotel /var/lib/hotel-report
cat > /etc/systemd/system/hotel-report.service <<'EOF'
[Unit]
Description=Hotel occupancy report
After=network-online.target

[Service]
Type=oneshot
User=hotel
Group=hotel
Environment=HOTEL_CONFIG=/etc/hotel/report.json
Environment=REPORT_DIR=/var/lib/hotel-report
ExecStart=/opt/hotel/current/bin/report
# The report must finish; let the kernel pick something else under memory pressure.
OOMScoreAdjust=-500
EOF
install -d /etc/systemd/system/hotel-report.service.d
cat > /etc/systemd/system/hotel-report.service.d/batch.conf <<'EOF'
[Service]
Environment=REPORT_BATCH_SIZE=10000
EOF
cat > /etc/systemd/system/hotel-report.timer <<'EOF'
[Unit]
Description=Run the hotel occupancy report every 30 minutes

[Timer]
OnCalendar=*:05,35
Persistent=true

[Install]
WantedBy=timers.target
EOF
cat > /etc/tmpfiles.d/hotel-report.conf <<'EOF'
# keep one week of reports
d /var/lib/hotel-report 0755 hotel hotel 7d
EOF
systemctl daemon-reload
systemctl enable --now hotel-report.timer
echo "vps2 ready"

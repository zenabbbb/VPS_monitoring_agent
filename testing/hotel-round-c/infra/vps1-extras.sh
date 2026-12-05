#!/usr/bin/env bash
# vps1: partner availability passthrough in nginx, and the web log archive job. Idempotent.
set -euo pipefail

site=/etc/nginx/sites-enabled/hotel
if ! grep -q 'location /partner/' "$site"; then
  # Partner availability feed, served by the partner-sync service on this host.
  sed -i '0,/    location \/ {/s//    location \/partner\/ {\n        proxy_pass http:\/\/127.0.0.1:9300;\n        proxy_connect_timeout 2s;\n    }\n\n    location \/ {/' "$site"
  nginx -t
  systemctl reload nginx
fi

cat > /usr/local/sbin/weblog-archive <<'EOF'
#!/usr/bin/env bash
# Keep compressed copies of the hotel access log; keep the newest 24.
set -euo pipefail
DIR=/var/backups/weblogs
mkdir -p "$DIR"
xz -6 -T1 -c /var/log/nginx/hotel_access.log > "$DIR/hotel_access-$(date -u +%Y%m%dT%H%M).log.xz"
ls -1t "$DIR"/hotel_access-*.log.xz | tail -n +25 | xargs -r rm -f
EOF
chmod 755 /usr/local/sbin/weblog-archive

cat > /etc/systemd/system/weblog-archive.service <<'EOF'
[Unit]
Description=Archive the hotel access log

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/weblog-archive
EOF

cat > /etc/systemd/system/weblog-archive.timer <<'EOF'
[Unit]
Description=Archive the hotel access log every 20 minutes

[Timer]
OnCalendar=*-*-* *:00/20:00

[Install]
WantedBy=timers.target
EOF

systemctl daemon-reload
systemctl enable --now weblog-archive.timer

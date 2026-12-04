#!/usr/bin/env bash
# vps1: Consul server, nginx in front of frontend, nginx exporter, frontend + search. Idempotent.
# Needs /tmp/setup/: secrets.env, hotel-bin.tgz, hotel-common.sh, nginx-exporter.tar.gz
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run as root"; exit 1; }
. /tmp/setup/secrets.env
. /tmp/setup/hotel-common.sh

if [ ! -f /etc/apt/sources.list.d/hashicorp.list ]; then
  curl -fsSL --retry 5 https://apt.releases.hashicorp.com/gpg | gpg --dearmor -o /usr/share/keyrings/hashicorp.gpg
  echo "deb [signed-by=/usr/share/keyrings/hashicorp.gpg] https://apt.releases.hashicorp.com noble main" > /etc/apt/sources.list.d/hashicorp.list
fi
for i in $(seq 15); do
  apt-get update -q >/dev/null 2>&1 || true
  DEBIAN_FRONTEND=noninteractive apt-get install -y -q consul nginx && break
  echo "apt attempt $i failed, retrying"; sleep 5
done
command -v consul >/dev/null

cat > /etc/consul.d/consul.hcl <<'EOF'
datacenter       = "hotel"
data_dir         = "/opt/consul"
server           = true
bootstrap_expect = 1
bind_addr        = "{{ GetPrivateInterfaces | include \"type\" \"IPv4\" | attr \"address\" }}"
client_addr      = "0.0.0.0"
ui_config { enabled = true }
log_level        = "INFO"
telemetry {
  prometheus_retention_time = "60s"
  disable_hostname          = true
}
EOF
# Single server with no join: Consul never sends the systemd "ready" message, so don't wait for it.
install -d /etc/systemd/system/consul.service.d
cat > /etc/systemd/system/consul.service.d/override.conf <<'EOF'
[Service]
Type=simple
EOF
systemctl daemon-reload
systemctl enable consul >/dev/null 2>&1
systemctl restart consul
for i in $(seq 30); do consul members >/dev/null 2>&1 && break; sleep 1; done

# nginx: public entry on :80, status page for the exporter on 127.0.0.1:8080.
cat > /etc/nginx/sites-available/hotel <<'EOF'
log_format hotel '$remote_addr [$time_iso8601] "$request" $status $body_bytes_sent '
                 'rt=$request_time urt=$upstream_response_time us=$upstream_status ua="$http_user_agent"';

upstream hotel_frontend {
    server 127.0.0.1:5000;
    keepalive 32;
}

server {
    listen 80 default_server;
    server_name _;
    access_log /var/log/nginx/hotel_access.log hotel;
    error_log  /var/log/nginx/hotel_error.log warn;

    location / {
        proxy_pass http://hotel_frontend;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_connect_timeout 3s;
        proxy_read_timeout 30s;
    }
}

server {
    listen 127.0.0.1:8080;
    access_log off;
    location /nginx_status { stub_status; }
}
EOF
ln -sf /etc/nginx/sites-available/hotel /etc/nginx/sites-enabled/hotel
rm -f /etc/nginx/sites-enabled/default
nginx -t
systemctl reload nginx || systemctl restart nginx

tar -xzf /tmp/setup/nginx-exporter.tar.gz -C /tmp nginx-prometheus-exporter
install -m 0755 /tmp/nginx-prometheus-exporter /usr/local/bin/nginx-prometheus-exporter
id nginx_exporter >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin nginx_exporter
cat > /etc/systemd/system/nginx_exporter.service <<'EOF'
[Unit]
Description=nginx exporter for Prometheus
After=nginx.service

[Service]
User=nginx_exporter
ExecStart=/usr/local/bin/nginx-prometheus-exporter --nginx.scrape-uri=http://127.0.0.1:8080/nginx_status --web.listen-address=:9113
Restart=on-failure

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable --now nginx_exporter

hotel_install_release
for svc in search frontend; do hotel_unit "$svc"; done
echo "vps1 ready"

#!/usr/bin/env bash
# mon: Prometheus, Alertmanager, blackbox exporter, Jaeger, traffic, Go build tools, vpsmon. Idempotent.
# Needs /tmp/setup/: prometheus.yml, alertmanager.yml, blackbox.yml, jaeger.tar.gz, jaeger.yaml,
#                    hotel-traffic.py, vpsmon-src.tgz
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run as root"; exit 1; }
S=/tmp/setup

apt-get update -q
DEBIAN_FRONTEND=noninteractive apt-get install -y -q prometheus prometheus-alertmanager \
  prometheus-blackbox-exporter python3 python3-venv git bubblewrap ca-certificates golang-go

# Ubuntu 24.04 blocks unprivileged user namespaces through AppArmor; vpsmon's sandbox (bubblewrap) needs them.
echo 'kernel.apparmor_restrict_unprivileged_userns=0' > /etc/sysctl.d/60-userns.conf
sysctl -q --system

# Prometheus: 5 s scrape, 7 days of data.
echo 'ARGS="--storage.tsdb.retention.time=7d --web.enable-lifecycle"' > /etc/default/prometheus
install -d /etc/prometheus/rules /etc/prometheus/file_sd
install -m 0644 $S/prometheus.yml /etc/prometheus/prometheus.yml
[ -f $S/alerts.yml ] && install -m 0644 $S/alerts.yml /etc/prometheus/rules/alerts.yml
[ -f $S/probes.yml ] && install -m 0644 $S/probes.yml /etc/prometheus/file_sd/probes.yml
promtool check config /etc/prometheus/prometheus.yml
systemctl restart prometheus

# Alertmanager: one route to vpsmon. The token file is written by the admin (vpsmon Settings shows it once).
install -m 0644 $S/alertmanager.yml /etc/prometheus/alertmanager.yml
[ -f /etc/prometheus/vpsmon-alert-token ] || install -m 0640 -o root -g prometheus /dev/null /etc/prometheus/vpsmon-alert-token
amtool check-config /etc/prometheus/alertmanager.yml
systemctl enable prometheus-alertmanager && systemctl restart prometheus-alertmanager

install -m 0644 $S/blackbox.yml /etc/prometheus/blackbox.yml
systemctl enable prometheus-blackbox-exporter && systemctl restart prometheus-blackbox-exporter

# Jaeger (traces from all hotel services; in-memory, capped).
if [ ! -x /usr/local/bin/jaeger ]; then
  tar -xzf $S/jaeger.tar.gz -C /tmp
  install -m 0755 /tmp/jaeger-*-linux-amd64/jaeger /usr/local/bin/jaeger
fi
id jaeger >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin jaeger
install -d /etc/jaeger && install -m 0644 $S/jaeger.yaml /etc/jaeger/config.yaml
cat > /etc/systemd/system/jaeger.service <<'EOF'
[Unit]
Description=Jaeger tracing (all-in-one, memory storage)
After=network-online.target

[Service]
User=jaeger
ExecStart=/usr/local/bin/jaeger --config /etc/jaeger/config.yaml
Restart=on-failure
MemoryMax=400M

[Install]
WantedBy=multi-user.target
EOF

# Background traffic to the hotel site.
id traffic >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin traffic
install -d /opt/hotel-traffic && install -m 0755 $S/hotel-traffic.py /opt/hotel-traffic/hotel-traffic.py
cat > /etc/systemd/system/hotel-traffic.service <<'EOF'
[Unit]
Description=Hotel site background traffic (mixed workload and user journeys)
After=network-online.target

[Service]
User=traffic
Environment=HOTEL_URL=http://vps1
Environment=TRAFFIC_RPS=15
Environment=METRICS_PORT=9300
ExecStart=/usr/bin/python3 /opt/hotel-traffic/hotel-traffic.py
Restart=on-failure

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable jaeger && systemctl restart jaeger

# vpsmon (dashboard already built into vpsmon/static).
if [ -f $S/vpsmon-src.tgz ] && [ ! -x /opt/vpsmon/venv/bin/vpsmon ]; then
  rm -rf /opt/vpsmon-src && install -d /opt/vpsmon-src
  tar -xzf $S/vpsmon-src.tgz -C /opt/vpsmon-src
  cd /opt/vpsmon-src && ./deploy/install.sh
fi
echo "mon ready"

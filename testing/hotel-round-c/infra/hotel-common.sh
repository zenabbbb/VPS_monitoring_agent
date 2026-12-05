# Shared by vps1/vps2 setup and deploy. Sourced, not run.
# Needs: secrets.env loaded, /tmp/setup/hotel-bin.tgz (bin/* and COMMIT).

declare -A HOTEL_METRICS=( [frontend]=9080 [profile]=9081 [search]=9082 [geo]=9083 [rate]=9084
  [recommendation]=9085 [user]=9086 [reservation]=9087 [review]=9088 [attractions]=9089 )

hotel_install_release() {
  id hotel >/dev/null 2>&1 || useradd --system --home-dir /opt/hotel --shell /usr/sbin/nologin hotel
  install -d /opt/hotel /etc/hotel
  local tmp; tmp=$(mktemp -d)
  tar -xzf /tmp/setup/hotel-bin.tgz -C "$tmp"
  local commit; commit=$(cat "$tmp/COMMIT")
  if [ ! -d /opt/hotel/$commit ]; then
    install -d /opt/hotel/$commit/bin
    install -m 0755 "$tmp"/bin/* /opt/hotel/$commit/bin/
    cp "$tmp/COMMIT" /opt/hotel/$commit/
  fi
  ln -sfn /opt/hotel/$commit /opt/hotel/current
  rm -rf "$tmp"
  hotel_config > /etc/hotel/config.json.new
  install -m 0640 -g hotel /etc/hotel/config.json.new /etc/hotel/config.json && rm /etc/hotel/config.json.new
  hotel_report_config > /etc/hotel/report.json.new
  install -m 0640 -g hotel /etc/hotel/report.json.new /etc/hotel/report.json && rm /etc/hotel/report.json.new

  cat > /etc/systemd/system/hotel@.service <<'EOF'
[Unit]
Description=Hotel reservation: %i service
After=network-online.target
Wants=network-online.target

[Service]
User=hotel
Group=hotel
Environment=HOTEL_CONFIG=/etc/hotel/config.json
EnvironmentFile=/etc/hotel/%i.env
WorkingDirectory=/opt/hotel/current
ExecStart=/opt/hotel/current/bin/%i
Restart=on-failure
RestartSec=3
TimeoutStopSec=10
LimitNOFILE=4096
NoNewPrivileges=yes
ProtectSystem=full
PrivateTmp=yes

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
}

# hotel_unit <service>: env file + enable/start.
hotel_unit() {
  local svc=$1
  if [ ! -f /etc/hotel/$svc.env ]; then
    cat > /etc/hotel/$svc.env <<EOF
METRICS_PORT=${HOTEL_METRICS[$svc]}
LOG_LEVEL=info
JAEGER_SAMPLE_RATIO=0.1
GC=100
MEMC_TIMEOUT=2
EOF
  fi
  systemctl enable hotel@$svc >/dev/null 2>&1
  systemctl restart hotel@$svc
}

mongo_addr() { # mongo_addr <user> <password> <port>
  printf '%s:%s@vps3:%s/?authSource=admin' "$1" "$2" "$3"
}

hotel_config() {
  cat <<EOF
{
  "consulAddress": "vps1:8500",
  "jaegerAddress": "mon:6831",
  "FrontendPort": "5000",
  "SearchPort": "8082",
  "ProfilePort": "8081",
  "ProfileMongoAddress": "$(mongo_addr profile "$MONGO_PW_PROFILE" 27018)",
  "ProfileMemcAddress": "vps2:11212",
  "GeoPort": "8083",
  "GeoMongoAddress": "$(mongo_addr geo "$MONGO_PW_GEO" 27017)",
  "RatePort": "8084",
  "RateMongoAddress": "$(mongo_addr rate "$MONGO_PW_RATE" 27019)",
  "RateMemcAddress": "vps2:11211",
  "RecommendPort": "8085",
  "RecommendMongoAddress": "$(mongo_addr recommendation "$MONGO_PW_RECOMMENDATION" 27020)",
  "UserPort": "8086",
  "UserMongoAddress": "$(mongo_addr user "$MONGO_PW_USER" 27022)",
  "ReservePort": "8087",
  "ReserveMongoAddress": "$(mongo_addr reservation "$MONGO_PW_RESERVATION" 27021)",
  "ReserveMemcAddress": "vps2:11213",
  "ReviewPort": "8088",
  "ReviewMongoAddress": "$(mongo_addr review "$MONGO_PW_REVIEW" 27023)",
  "ReviewMemcAddress": "vps2:11214",
  "AttractionsPort": "8089",
  "AttractionsMongoAddress": "$(mongo_addr attractions "$MONGO_PW_ATTRACTIONS" 27024)",
  "KnativeDomainName": ""
}
EOF
}

hotel_report_config() {
  cat <<EOF
{
  "ReportReserveMongoAddress": "$(mongo_addr report "$MONGO_PW_REPORT" 27021)",
  "ReportProfileMongoAddress": "$(mongo_addr report "$MONGO_PW_REPORT" 27018)"
}
EOF
}

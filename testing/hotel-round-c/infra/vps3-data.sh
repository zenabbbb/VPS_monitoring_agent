#!/usr/bin/env bash
# vps3: one MongoDB 8.0 instance per service (auth on), mongodb_exporter. Idempotent.
# Needs /tmp/setup/secrets.env and /tmp/setup/mongodb_exporter.tar.gz.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run as root"; exit 1; }
. /tmp/setup/secrets.env

# name:port
INSTANCES="geo:27017 profile:27018 rate:27019 recommendation:27020 reservation:27021 user:27022 review:27023 attractions:27024"

if [ ! -f /etc/apt/sources.list.d/mongodb-org-8.0.list ]; then
  curl -fsSL --retry 5 https://pgp.mongodb.com/server-8.0.asc | gpg --dearmor -o /usr/share/keyrings/mongodb-server-8.0.gpg
  echo "deb [ arch=amd64 signed-by=/usr/share/keyrings/mongodb-server-8.0.gpg ] https://repo.mongodb.org/apt/ubuntu noble/mongodb-org/8.0 multiverse" \
    > /etc/apt/sources.list.d/mongodb-org-8.0.list
fi
if ! command -v mongosh >/dev/null || ! command -v mongod >/dev/null; then
  apt-get update -q
  DEBIAN_FRONTEND=noninteractive apt-get install -y -q mongodb-org-server mongodb-mongosh mongodb-database-tools
fi
systemctl disable --now mongod 2>/dev/null || true

cat > /etc/systemd/system/mongod@.service <<'EOF'
[Unit]
Description=MongoDB instance %i
After=network-online.target
Wants=network-online.target

[Service]
User=mongodb
Group=mongodb
ExecStart=/usr/bin/mongod --config /etc/mongod-%i.conf
Restart=on-failure
RestartSec=3
LimitNOFILE=64000
LimitNPROC=64000

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
install -d -o mongodb -g mongodb /var/log/mongodb

for inst in $INSTANCES; do
  name=${inst%%:*}; port=${inst##*:}
  install -d -o mongodb -g mongodb /var/lib/mongodb-$name
  cat > /etc/mongod-$name.conf <<EOF
storage:
  dbPath: /var/lib/mongodb-$name
  wiredTiger:
    engineConfig:
      configString: "cache_size=100M"
systemLog:
  destination: file
  path: /var/log/mongodb/$name.log
  logAppend: true
  logRotate: reopen
net:
  port: $port
  bindIp: 0.0.0.0
security:
  authorization: enabled
operationProfiling:
  mode: off
  slowOpThresholdMs: 100
EOF
  systemctl enable mongod@$name >/dev/null 2>&1
  systemctl restart mongod@$name
done

cat > /etc/logrotate.d/mongodb-instances <<'EOF'
/var/log/mongodb/*.log {
    daily
    rotate 7
    compress
    delaycompress
    missingok
    notifempty
    sharedscripts
    postrotate
        /usr/bin/pkill -USR1 -x mongod || true
    endscript
}
EOF

wait_up() { for i in $(seq 60); do mongosh --quiet --port "$1" --eval 'db.runCommand({ping:1}).ok' >/dev/null 2>&1 && return 0; sleep 1; done; echo "mongod on $1 did not start"; exit 1; }

for inst in $INSTANCES; do
  name=${inst%%:*}; port=${inst##*:}; wait_up $port
  pwvar="MONGO_PW_$(echo $name | tr a-z A-Z)"
  # Localhost exception: works only while the instance has no users; fails harmlessly afterwards.
  mongosh --quiet --port $port --eval "db.getSiblingDB('admin').createUser({user:'admin', pwd:'$MONGO_PW_ADMIN', roles:['root']})" >/dev/null 2>&1 || true
  mongosh --quiet --port $port -u admin -p "$MONGO_PW_ADMIN" --authenticationDatabase admin --eval "
    const a = db.getSiblingDB('admin');
    function ensure(u, pw, roles) {
      if (a.getUser(u)) { a.updateUser(u, {pwd: pw, roles: roles}); } else { a.createUser({user: u, pwd: pw, roles: roles}); }
    }
    ensure('$name', '${!pwvar}', [{role:'readWrite', db:'$name-db'}]);
    ensure('exporter', '$MONGO_PW_EXPORTER', [{role:'clusterMonitor', db:'admin'}, {role:'read', db:'local'}]);
    if ('$name' === 'reservation') ensure('report', '$MONGO_PW_REPORT', [{role:'read', db:'reservation-db'}]);
    if ('$name' === 'profile')     ensure('report', '$MONGO_PW_REPORT', [{role:'read', db:'profile-db'}]);
  " >/dev/null
done

# mongodb_exporter, multi-target: Prometheus asks /scrape?target=mongodb://localhost:<port>.
tar -xzf /tmp/setup/mongodb_exporter.tar.gz -C /tmp
install -m 0755 /tmp/mongodb_exporter-*/mongodb_exporter /usr/local/bin/mongodb_exporter
id mongodb_exporter >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin mongodb_exporter
URIS=""
for inst in $INSTANCES; do port=${inst##*:}; URIS="$URIS,mongodb://exporter:$MONGO_PW_EXPORTER@localhost:$port/admin"; done
( umask 077; printf 'MONGODB_URI=%s\n' "${URIS#,}" > /etc/default/mongodb_exporter )
chown mongodb_exporter /etc/default/mongodb_exporter
cat > /etc/systemd/system/mongodb_exporter.service <<'EOF'
[Unit]
Description=MongoDB exporter for Prometheus (all instances)
After=network-online.target

[Service]
User=mongodb_exporter
EnvironmentFile=/etc/default/mongodb_exporter
ExecStart=/usr/local/bin/mongodb_exporter --mongodb.uri=${MONGODB_URI} --web.listen-address=:9216 --collect-all --compatible-mode
Restart=on-failure

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable mongodb_exporter >/dev/null 2>&1
systemctl restart mongodb_exporter
echo "vps3 ready"

#!/usr/bin/env bash
# Install VPS Monitor on a Debian 12+ main server. Run as root from the project folder:
#   sudo ./deploy/install.sh
set -euo pipefail
SRC="$(cd "$(dirname "$0")/.." && pwd)"
PREFIX=/opt/vpsmon

[ "$(id -u)" = 0 ] || { echo "run as root"; exit 1; }

echo "== packages"
apt-get update -q
apt-get install -y -q python3 python3-venv git bubblewrap ca-certificates

echo "== sandbox check"
if ! bwrap --ro-bind / / --unshare-all --die-with-parent true 2>/dev/null; then
  echo "bubblewrap cannot create namespaces. Enable unprivileged user namespaces:"
  echo "  sysctl -w kernel.unprivileged_userns_clone=1   (and persist it in /etc/sysctl.d/)"
  exit 1
fi

echo "== dashboard files"
if [ ! -f "$SRC/vpsmon/static/index.html" ]; then
  if command -v npm >/dev/null && [ "$(node -p 'process.versions.node.split(".")[0]')" -ge 20 ]; then
    (cd "$SRC/frontend" && npm ci && npm run build)
  else
    echo "The dashboard is not built and Node.js 20+ is missing."
    echo "Build it on any machine with: cd frontend && npm ci && npm run build, then copy vpsmon/static here."
    exit 1
  fi
fi

echo "== user and folders"
id vpsmon >/dev/null 2>&1 || useradd --system --home-dir /var/lib/vpsmon --shell /usr/sbin/nologin vpsmon
install -d -m 0700 -o vpsmon -g vpsmon /etc/vpsmon /var/lib/vpsmon

echo "== python environment (hash-checked dependencies)"
python3 -m venv "$PREFIX/venv"
"$PREFIX/venv/bin/pip" install -q --upgrade pip
"$PREFIX/venv/bin/pip" install -q --require-hashes -r "$SRC/deploy/requirements.lock"
"$PREFIX/venv/bin/pip" install -q --no-deps "$SRC"
ln -sf "$PREFIX/venv/bin/vpsmon" /usr/local/bin/vpsmon

echo "== service"
install -m 0644 "$SRC/deploy/vpsmon.service" /etc/systemd/system/vpsmon.service
systemctl daemon-reload
systemctl enable --now vpsmon

cat <<MSG

Installed. The dashboard listens on 127.0.0.1:8080 until setup sets server.host.
Do the setup wizard through an SSH tunnel (nobody else can reach it first):
  ssh -L 8080:127.0.0.1:8080 root@<this server>   then open http://localhost:8080

Before setup:
  - the vpsmon user must be able to read the codebase folder, e.g.
      setfacl -R -m u:vpsmon:rX <codebase path>; setfacl -R -d -m u:vpsmon:rX <codebase path>
  - for remote access to the dashboard and MCP, put HTTPS in front (see README, Caddy example).
MSG

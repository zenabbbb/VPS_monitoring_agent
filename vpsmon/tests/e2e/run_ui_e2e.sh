#!/usr/bin/env bash
# Browser end-to-end test with a video. Run as root on a throwaway Debian/Ubuntu machine or container:
#   sudo tests/e2e/run_ui_e2e.sh [output.mp4]
# It creates: an SSH server on 127.0.0.1:2222 acting as the VPS (user 'monitor', passwordless sudo, a fake service
# config /etc/fakesvc/app.conf), a sample codebase, the mock LLM/Jev/Prometheus, a fresh vpsmon server, a virtual
# screen (Xvfb) recorded with ffmpeg, and runs tests/e2e/test_ui_selenium.py with a visible Chrome.
# Needs: openssh-server, bubblewrap, git, Xvfb, ffmpeg, google-chrome + chromedriver, the vpsmon venv with selenium,
# and the built frontend (cd frontend && npm ci && npm run build).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
OUT="${1:-$PWD/vpsmon-e2e.mp4}"
W="${E2E_WORK:-/tmp/vpsmon-e2e}"
PY="${PYTHON:-python3}"
DISPLAY_NUM=:99
rm -rf "$W"; mkdir -p "$W"
pids=()
cleanup() { for p in "${pids[@]}"; do kill "$p" 2>/dev/null || true; done; [ -f "$W/sshd.pid" ] && kill "$(cat "$W/sshd.pid")" 2>/dev/null || true; }
trap cleanup EXIT

# --- the fake VPS: sshd on :2222, user monitor with key login and passwordless sudo ---
id monitor >/dev/null 2>&1 || useradd -m -s /bin/bash monitor
usermod -p '*' monitor
echo 'monitor ALL=(ALL) NOPASSWD: ALL' > /etc/sudoers.d/vpsmon-e2e; chmod 440 /etc/sudoers.d/vpsmon-e2e
ssh-keygen -q -t ed25519 -N '' -f "$W/key"
install -d -o monitor -g monitor -m 700 /home/monitor/.ssh
install -o monitor -g monitor -m 600 "$W/key.pub" /home/monitor/.ssh/authorized_keys
mkdir -p /etc/fakesvc /var/log/fakesvc /run/sshd
rm -f /etc/fakesvc/app.conf.vpsmon-bak-*
printf 'listen = 8000\nlog_level = info\n' > /etc/fakesvc/app.conf
printf '10:01:58 INFO GET /orders 200 41ms\n10:02:03 ERROR QueuePool limit of size 5 overflow 0 reached, connection timed out\n10:02:03 ERROR GET /orders 500 30002ms\n' > /var/log/fakesvc/app.log
ssh-keygen -A >/dev/null
cat > "$W/sshd_config" <<EOF
Port 2222
ListenAddress 127.0.0.1
PasswordAuthentication no
PubkeyAuthentication yes
UsePAM no
PidFile $W/sshd.pid
EOF
/usr/sbin/sshd -f "$W/sshd_config" -E "$W/sshd.log"

# --- sample codebase (with junk and a secret file that must NOT be copied) ---
C="$W/code"; mkdir -p "$C/api" "$C/web/node_modules/x" "$C/.github/workflows"
printf 'def get_orders(user_id):\n    rows = db.query("SELECT * FROM orders WHERE user_id = %%s", user_id)\n    return rows\n\n\n@app.get("/orders")\ndef orders_route(user_id: int):\n    return get_orders(user_id)\n' > "$C/api/main.py"
printf 'DATABASE_URL=postgres://app:hunter2@db/app\n' > "$C/.env"
printf 'fetch("/orders")\n' > "$C/web/app.js"; echo junk > "$C/web/node_modules/x/i.js"
echo 'name: ci' > "$C/.github/workflows/ci.yml"

# --- mocks and the app ---
export VPSMON_ETC="$W/etc" VPSMON_DATA="$W/data"
"$PY" "$HERE/mocks.py" > "$W/mocks.log" 2>&1 & pids+=($!)
"$PY" -m vpsmon.cli serve > "$W/serve.log" 2>&1 & pids+=($!)
for _ in $(seq 60); do curl -sf http://127.0.0.1:8080/api/setup/status >/dev/null && break; sleep 0.5; done

# --- virtual screen + recording ---
Xvfb "$DISPLAY_NUM" -screen 0 1440x900x24 -nolisten tcp > "$W/xvfb.log" 2>&1 & pids+=($!)
sleep 1
export DISPLAY="$DISPLAY_NUM"
FF=""
if [ -z "${E2E_NO_VIDEO:-}" ]; then   # E2E_NO_VIDEO=1: run the tests without recording the screen
  ffmpeg -loglevel error -y -f x11grab -video_size 1440x900 -framerate 15 -i "$DISPLAY_NUM" \
    -c:v libx264 -preset veryfast -crf 26 -pix_fmt yuv420p "$W/raw.mp4" > "$W/ffmpeg.log" 2>&1 &
  FF=$!
fi
sleep 1

set +e
VPSMON_E2E_KEY="$W/key" VPSMON_E2E_CODE="$C" "$PY" -m pytest -v -x -p no:cacheprovider "$HERE/test_ui_selenium.py" \
  2>&1 | tee "$W/pytest.log"
RC=${PIPESTATUS[0]}
set -e

if [ -n "$FF" ]; then
  kill -INT "$FF"; wait "$FF" 2>/dev/null || true
  ffmpeg -loglevel error -y -i "$W/raw.mp4" -c:v libx264 -preset veryfast -crf 26 -movflags +faststart "$OUT"
  echo "video: $OUT"
fi
echo "logs: $W   pytest exit: $RC"
# the code copy must not contain junk or secrets
git -C "$W/data/repo" ls-files
exit "$RC"

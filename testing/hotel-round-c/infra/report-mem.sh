#!/usr/bin/env bash
# On vps2: peak RSS (VmHWM) of one report run with batch size $1, output to a scratch folder.
set -e
d=$(mktemp -d); chown hotel "$d"
sudo -u hotel env HOTEL_CONFIG=/etc/hotel/report.json REPORT_DIR="$d" REPORT_BATCH_SIZE="$1" \
  /opt/hotel/current/bin/report >/dev/null 2>&1 &
sleep 0.2
pid=$(pgrep -n -x report)
peak=0
while kill -0 "$pid" 2>/dev/null; do
  v=$(awk '/VmHWM/ {print $2}' /proc/$pid/status 2>/dev/null || echo 0)
  [ -n "$v" ] && [ "$v" -gt "$peak" ] && peak=$v
  sleep 0.2
done
echo "batch $1: peak RSS $((peak / 1024)) MB"
rm -rf "$d"

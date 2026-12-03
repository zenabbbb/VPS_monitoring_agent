#!/usr/bin/env bash
# This PC: build 2. The servers keep running the release they run now (d220b59); nothing is deployed.
# Removes old deploy traces, wipes vpsmon memory, Prometheus history and logs, builds memory from scratch,
# then runs the graded window (4 h, two customer questions). Waits for internet before any model work.
export PATH="/c/Program Files/Multipass/bin:$PATH" PYTHONIOENCODING=utf-8 MSYS_NO_PATHCONV=1
TK='C:/VPSMON/testkit'; TKU=/c/VPSMON/testkit; R=$TKU/results/B2; RW="$TK/results/B2"
mkdir -p "$R/invs" "$R/memory"; OUT=$R/run.log
log(){ l="$(date -u +%H:%M:%S) [b2] $*"; printf '%s\r\n' "$l" >> $TKU/results/timeline.log; printf '%s\r\n' "$l" >> $OUT; }
add(){ sed 's/^/   /; s/$/\r/' >> $OUT; }
O=(-i "$TEMP/mpkey" -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ConnectTimeout=20)
on(){ if [ "$1" = vps1 ]; then ssh "${O[@]}" ubuntu@10.97.0.126 "sudo bash -c $(printf %q "$2")" </dev/null 2>&1
      else multipass exec "$1" -- sudo bash -c "$2" </dev/null 2>&1; fi; }
vm(){ python "$TK/vm.py" "$@" 2>&1; }
cont(){ python -c "import sys; sys.path.insert(0, r'$TK'); import vm; vm.login(); print(vm.call('POST', '/api/runs/$1/continue', {'extra_tokens': $2}).get('status'))" 2>&1; }
net(){ [ "$(curl -s -o /dev/null -m 15 -w '%{http_code}' https://openrouter.ai/api/v1/models)" = 200 ]; }
wait_net(){ if ! net; then log "no internet; waiting"; until net; do sleep 30; done; log 'internet back'; fi; }
tokens(){ vm invs | awk '$5 ~ /^[0-9]+$/ {t+=$5} END {print t+0}'; }
AM='--alertmanager.url=http://localhost:9093'

log 'start: silence alerts for the setup and the build'
on mon "amtool silence add 'alertname=~.+' --duration=12h --comment='planned maintenance' --author=ops $AM" | add

log 'stopping vpsmon and wiping its memory'
on mon 'systemctl stop vpsmon; python3 - <<EOF
import sqlite3
c = sqlite3.connect("/var/lib/vpsmon/vpsmon.db")
t = ["nodes","edges","summaries","service_answers","log_suggestions","changes","runs","run_events",
     "investigations","alerts","inv_events","cheatsheet"]
for x in t:
    c.execute(f"DELETE FROM {x}")
c.execute("DELETE FROM kv WHERE key LIKE '"'"'graph.%'"'"' OR key LIKE '"'"'repo.%'"'"'")
c.commit(); c.execute("VACUUM")
print({x: c.execute(f"SELECT COUNT(*) FROM {x}").fetchone()[0] for x in t + ["users", "kv"]})
EOF
cd /var/lib/vpsmon; for d in repo memory patches; do m=$(stat -c %a $d); u=$(stat -c %U $d); g=$(stat -c %G $d); rm -rf $d; install -d -m $m -o $u -g $g $d; done; ls -la /var/lib/vpsmon' | add

log 'release folders: keep only the running one'
for v in vps1 vps2; do
  on $v 'find /opt/hotel -mindepth 1 -maxdepth 1 -type d ! -name d220b59 -exec rm -rf {} +; rm -rf /tmp/setup' | add
done
on vps3 'rm -f /tmp/hotel-src.tgz /tmp/ship-infra.sh' | add
on mon 'rm -rf /tmp/hotel-src.tgz /tmp/hotel-bin.tgz /tmp/build.sh /root/hotel-build' | add

# Date the release, config and code-copy files to the first install, change time included: the clock is set to that
# moment for about a second while the files are touched, then set back (kept exact with the uptime counter).
atclock(){ on $1 'T="'"$2"'"; F=$(( $(date -u -d "$T" +%s) + 1 )); U0=$(cut -d" " -f1 /proc/uptime); R0=$(date +%s.%N)
systemctl stop chrony 2>/dev/null; date -s "@$F" >/dev/null
'"$3"'
U1=$(cut -d" " -f1 /proc/uptime); date -s "@$(python3 -c "print($R0 + $U1 - $U0)")" >/dev/null
systemctl start chrony 2>/dev/null; chronyc -a makestep >/dev/null 2>&1; echo "$(hostname) clock back: $(date -u +%F_%T)"'; }
log 'setting the vps1 clock (it has no time source and had drifted)'
on vps1 "date -u -s @$(date -u +%s) >/dev/null; date -u +%F_%T" | add
log 'dating release, config and code-copy files to the first install'
for v in vps1 vps2; do
  atclock $v '2026-12-02 17:25:31' 'find /opt/hotel /etc/hotel -exec touch -h -d "$T" {} +
find /etc/systemd/system -maxdepth 1 -name "*hotel*" -exec touch -h -d "$T" {} +' | add
  on $v 'stat -c "%n m=%y c=%z" /opt/hotel/current /opt/hotel/d220b59/bin/frontend | cut -c1-90' | add
done
atclock vps3 '2026-12-02 17:49:03' 'find /etc/hotel-infra -exec touch -h -d "$T" {} +
touch -h -d "$T" /etc/systemd/system /etc/systemd/system/infra-sync.service /etc/systemd/system/infra-sync.timer /etc/systemd/system/db-maintenance.service /etc/systemd/system/db-maintenance.timer' | add
on vps3 'stat -c "%n m=%y c=%z" /etc/hotel-infra/README.md /etc/systemd/system/db-maintenance.timer | cut -c1-90' | add
atclock mon '2026-12-02 17:30:00' 'find /srv -exec touch -h -d "$T" {} +' | add
on mon 'stat -c "%n m=%y c=%z" /srv/hotel /srv/hotel/services/rate/server.go | cut -c1-90' | add
for v in vps1 vps2 vps3 mon; do
  n=$(on $v 'find /opt/hotel /etc/hotel /etc/hotel-infra /srv -newerct "2026-12-03 00:00" 2>/dev/null | wc -l')
  log "$v: files still changed today: $n"
done
sleep 20
for v in vps1 vps2; do on $v 'systemctl is-active consul nginx "hotel@*" 2>/dev/null | sort | uniq -c' | add; done
on vps3 'systemctl is-active "mongod@*" | sort | uniq -c' | add

log 'clearing Prometheus history and Jaeger traces'
on mon 'systemctl stop prometheus; ls /var/lib/prometheus; rm -rf /var/lib/prometheus/metrics2/*; systemctl start prometheus; systemctl restart jaeger; sleep 5; systemctl is-active prometheus jaeger' | add

log 'clearing logs on all servers'
for v in vps1 vps2 vps3 mon; do
  on $v 'journalctl --rotate >/dev/null 2>&1; journalctl --vacuum-time=1s >/dev/null 2>&1
for f in /var/log/syslog /var/log/auth.log /var/log/kern.log /var/log/wtmp /var/log/btmp /var/log/lastlog; do [ -f $f ] && truncate -s 0 $f; done
rm -f /var/log/syslog.* /var/log/auth.log.* /var/log/kern.log.* /var/log/sysstat/sa03 /var/log/sysstat/sar03
if [ -d /var/log/nginx ]; then truncate -s 0 /var/log/nginx/*.log; rm -f /var/log/nginx/*.gz /var/log/nginx/*.1; fi
if [ -d /var/log/mongodb ]; then for f in /var/log/mongodb/*.log; do truncate -s 0 $f; done; rm -f /var/log/mongodb/*.log.*; fi
echo "$(hostname) logs cleared"' | add
done

log 'starting vpsmon'
on mon 'systemctl start vpsmon; sleep 20; systemctl is-active vpsmon' | add
ok=0; for i in $(seq 1 20); do if vm runs >/dev/null 2>&1; then ok=1; break; fi; sleep 15; done
[ $ok = 1 ] || { log 'STOP: vpsmon API not answering'; exit 1; }
vm runs | add

wait_net
log 'starting the full memory build'
b=$(vm build); echo "$b" | add
rid=$(echo "$b" | grep -o '"id": *[0-9]*' | head -1 | grep -o '[0-9]*$')
[ -n "$rid" ] || { log 'STOP: memory build did not start'; exit 1; }
log "memory build run $rid started"
topups=0; retries=0
while true; do
  sleep 60
  line=$(vm runs | awk -v r=$rid '$1==r' | head -1); st=$(echo "$line" | awk '{print $3}')
  [ "$st" = done ] && break
  if [ "$st" = paused ]; then
    if echo "$line" | grep -q token_limit && [ $topups -lt 2 ]; then
      topups=$((topups+1)); cont $rid 500000 | add; log "memory build hit its token budget; topped up 500k ($topups of 2)"; continue
    fi
    if echo "$line" | grep -q -e llm_error -e restart && [ $retries -lt 30 ]; then
      retries=$((retries+1)); log "memory build paused ($(echo "$line" | awk '{print $9}')); continuing when internet is up"
      wait_net; sleep 30; cont $rid 1000 | add; continue
    fi
  fi
  case "$st" in failed|stopped|paused) log "STOP: memory build $st ($line)"; exit 2;; esac
done
vm save-run $rid "$RW/build-run.json" | add
log "memory build done: $line"
python "$TK/export_memory.py" "$RW/memory" > "$R/memory-export.log" 2>&1
vm invs | add

# ---- graded window: no deploy, nothing changes on the servers ----
until [ "$(multipass list --format csv | grep -c ',Suspended,')" = 0 ]; do sleep 30; done
wait_net
log 'graded run: starting (no deploy)'
on vps3 'systemctl start db-maintenance.service; systemctl is-failed db-maintenance.service' | add
sleep 60
ids=$(on mon "amtool silence query -o extended $AM" | grep 'planned maintenance' | awk '{print $1}')
n=0; for id in $ids; do on mon "amtool silence expire $id $AM" >/dev/null; n=$((n+1)); done
log "silences lifted: $n"
on mon "amtool silence query $AM" | add
t0=$(date +%s); asked60=0; asked90=0; lastN=0; netok=1
while [ $(( ($(date +%s) - t0) / 60 )) -lt 240 ]; do
  sleep 120
  m=$(( ($(date +%s) - t0) / 60 ))
  if net; then [ $netok = 0 ] && log 'internet back'; netok=1; else [ $netok = 1 ] && log 'internet lost during the graded run'; netok=0; fi
  if [ $m -ge 60 ] && [ $asked60 = 0 ] && [ $netok = 1 ]; then asked60=1; q="Customers say the 'cheapest hotels' recommendation shows expensive hotels."; vm ask "$q" | add; log "asked: $q"; fi
  if [ $m -ge 90 ] && [ $asked90 = 0 ] && [ $netok = 1 ]; then asked90=1; q="Some customers say they pick a hotel from the search results and then can't book it because it's already full."; vm ask "$q" | add; log "asked: $q"; fi
  inv=$(vm invs | grep -E '^[0-9]+ '); N=$(echo "$inv" | grep -c .)
  if [ "$N" != "$lastN" ]; then lastN=$N; log "investigations: $N"; echo "$inv" | add; fi
  tok=$(tokens)
  if [ "$tok" -gt 11000000 ]; then log "STOP: investigations used $tok tokens (near the 10 dollar limit); vpsmon left running"; break; fi
done
log 'saving investigations'
for id in $(vm invs | awk '$1 ~ /^[0-9]+$/ {print $1}'); do vm save-inv $id "$RW/invs/inv-$id.json" >/dev/null; done
vm invs | add
log "graded run window over ($(( ($(date +%s) - t0) / 60 )) min); tokens: $(tokens)"

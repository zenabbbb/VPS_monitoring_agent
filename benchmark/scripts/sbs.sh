#!/usr/bin/env bash
# This PC: side-by-side run. Two vpsmon copies on mon at the same time: "mem" (B2 memory) and "nomem" (no memory).
export PATH="/c/Program Files/Multipass/bin:$PATH" PYTHONIOENCODING=utf-8 MSYS_NO_PATHCONV=1
TK='C:/VPSMON/testkit'; TKU=/c/VPSMON/testkit; R=$TKU/results/SBS; RW="$TK/results/SBS"
mkdir -p "$R/mem/invs" "$R/nomem/invs"; OUT=$R/run.log
log(){ l="$(date -u +%H:%M:%S) [sbs] $*"; printf '%s\r\n' "$l" >> $TKU/results/timeline.log; printf '%s\r\n' "$l" >> $OUT; }
add(){ sed 's/^/   /; s/$/\r/' >> $OUT; }
O=(-i "$TEMP/mpkey" -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ConnectTimeout=20)
on(){ if [ "$1" = vps1 ]; then ssh "${O[@]}" ubuntu@10.97.0.126 "sudo bash -c $(printf %q "$2")" </dev/null 2>&1
      else multipass exec "$1" -- sudo bash -c "$2" </dev/null 2>&1; fi; }
vmA(){ VPSMON_URL=http://localhost:18090 python "$TK/vm.py" "$@" 2>&1; }
vmB(){ VPSMON_URL=http://localhost:18091 python "$TK/vm.py" "$@" 2>&1; }
net(){ [ "$(curl -s -o /dev/null -m 15 -w '%{http_code}' https://openrouter.ai/api/v1/models)" = 200 ]; }
tok(){ awk '$5 ~ /^[0-9]+$/ {t+=$5} END {print t+0}'; }
AM='--alertmanager.url=http://localhost:9093'
site(){ on vps1 'curl -s -o /dev/null -m 40 -w "%{http_code}" "http://localhost/hotels?inDate=2015-04-09&outDate=2015-04-10&lat=37.7867&lon=-122.4112"' | tail -c 3; }
tun(){ while true; do ssh -i C:/VPSMON/keys/monitor_ed25519 -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
  -o LogLevel=ERROR -o ExitOnForwardFailure=yes -o ServerAliveInterval=15 -N -L $1:127.0.0.1:$2 monitor@10.97.0.215 </dev/null; sleep 5; done; }
tun 18090 8080 & T1=$!; tun 18091 8081 & T2=$!
trap 'kill $T1 $T2 2>/dev/null' EXIT

log 'start: silence alerts for the setup'
on mon "amtool silence add 'alertname=~.+' --duration=12h --comment='planned maintenance' --author=ops $AM" | add

log 'copying the B2 memory database to mon'
(cd $TKU/results/B2 && multipass transfer vpsmon-b2.db mon:/tmp/b2.db) 2>&1 | add

log 'setting up two vpsmon copies: vpsmon (with memory) and vpsmon2 (no memory)'
on mon 'set -e
systemctl stop vpsmon; systemctl stop vpsmon2 2>/dev/null || true
rm -rf /var/lib/vpsmon2 /etc/vpsmon2
cp -a /var/lib/vpsmon /var/lib/vpsmon2; cp -a /etc/vpsmon /etc/vpsmon2
sed -i "s/^  port: 8080$/  port: 8081/" /etc/vpsmon2/config.yaml; grep -n "port: 808" /etc/vpsmon2/config.yaml
cd /var/lib/vpsmon; rm -f vpsmon.db-wal vpsmon.db-shm; install -m 600 -o vpsmon -g vpsmon /tmp/b2.db vpsmon.db; rm -f /tmp/b2.db
python3 - <<EOF
import sqlite3, os, pwd
for path, mem in (("/var/lib/vpsmon/vpsmon.db", True), ("/var/lib/vpsmon2/vpsmon.db", False)):
    c = sqlite3.connect(path)
    for t in ("investigations", "alerts", "inv_events", "cheatsheet"):
        c.execute(f"DELETE FROM {t}")
    c.commit(); c.execute("VACUUM")
    print(path, {t: c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in
                 ("nodes", "edges", "summaries", "log_suggestions", "runs", "investigations", "cheatsheet", "users")})
    if mem:
        s = c.execute("SELECT content FROM summaries WHERE scope=\"system\"").fetchone()[0]
        p = "/var/lib/vpsmon/memory/system.md"; open(p, "w").write(s.strip() + "\n")
        u = pwd.getpwnam("vpsmon"); os.chown(p, u.pw_uid, u.pw_gid); os.chmod(p, 0o600)
        print("system.md", len(s), "chars")
EOF
ls -la /var/lib/vpsmon/memory /var/lib/vpsmon2/memory
systemctl cat vpsmon | grep -v "^#" | sed "s#/etc/vpsmon#/etc/vpsmon2#g; s#/var/lib/vpsmon#/var/lib/vpsmon2#g" > /etc/systemd/system/vpsmon2.service
systemctl daemon-reload
f=/etc/prometheus/alertmanager.yml
if ! grep -q "127.0.0.1:8081" $f; then python3 - <<EOF
p = "/etc/prometheus/alertmanager.yml"; s = open(p).read()
a = "      - url: http://127.0.0.1:8080/api/alertmanager\n"
i = s.index(a); j = s.index("credentials_file: /etc/prometheus/vpsmon-alert-token\n", i) + len("credentials_file: /etc/prometheus/vpsmon-alert-token\n")
s = s[:j] + s[i:j].replace("8080", "8081") + s[j:]
open(p, "w").write(s)
EOF
fi
amtool check-config $f | tail -2; sed -n "/receivers/,\$p" $f' | add
chk=$(on mon 'test -s /var/lib/vpsmon/memory/system.md && test -f /etc/systemd/system/vpsmon2.service && grep -q 8081 /etc/prometheus/alertmanager.yml && grep -q "port: 8081" /etc/vpsmon2/config.yaml && echo ready')
[ "$(echo "$chk" | tail -1)" = ready ] || { log "STOP: setup check failed ($chk)"; exit 1; }

log 'restarting hotel services (vps2, then vps1)'
on vps2 'systemctl restart "hotel@*"; sleep 10; systemctl is-active "hotel@*" | sort | uniq -c' | add
on vps1 'systemctl restart "hotel@*"; sleep 10; systemctl is-active "hotel@*" | sort | uniq -c' | add

log 'clearing Prometheus history, Jaeger traces and the Alertmanager send record'
on mon 'systemctl stop prometheus prometheus-alertmanager; rm -rf /var/lib/prometheus/metrics2/* /var/lib/prometheus/alertmanager/nflog
systemctl start prometheus prometheus-alertmanager; systemctl restart jaeger; sleep 5; systemctl is-active prometheus prometheus-alertmanager jaeger' | add
on mon "amtool silence query $AM" | add

log 'waiting for the site to answer after the restart'
for i in $(seq 1 40); do [ "$(site)" = 200 ] && break; sleep 15; done
log "site: $(site); clearing failed Consul entries"
on vps1 'curl -s localhost:8500/v1/health/state/critical | python3 -c "
import json,sys,urllib.request
for c in json.load(sys.stdin):
    if c[\"ServiceName\"].startswith(\"srv-\"):
        urllib.request.urlopen(urllib.request.Request(\"http://localhost:8500/v1/catalog/deregister\", data=json.dumps({\"Node\":c[\"Node\"],\"ServiceID\":c[\"ServiceID\"]}).encode(), method=\"PUT\")); print(\"removed\", c[\"ServiceName\"])
"' | add

log 'clearing logs on all servers'
for v in vps1 vps2 vps3 mon; do
  on $v 'journalctl --rotate >/dev/null 2>&1; journalctl --vacuum-time=1s >/dev/null 2>&1
for f in /var/log/syslog /var/log/auth.log /var/log/kern.log /var/log/wtmp /var/log/btmp /var/log/lastlog; do [ -f $f ] && truncate -s 0 $f; done
rm -f /var/log/syslog.* /var/log/auth.log.* /var/log/kern.log.* /var/log/sysstat/sa03 /var/log/sysstat/sar03
if [ -d /var/log/nginx ]; then truncate -s 0 /var/log/nginx/*.log; rm -f /var/log/nginx/*.gz /var/log/nginx/*.1; fi
if [ -d /var/log/mongodb ]; then for f in /var/log/mongodb/*.log; do truncate -s 0 $f; done; rm -f /var/log/mongodb/*.log.*; fi
echo "$(hostname) logs cleared"' | add
done

log 'starting both vpsmon copies'
on mon 'systemctl start vpsmon vpsmon2; sleep 20; systemctl is-active vpsmon vpsmon2' | add
ok=0; for i in $(seq 1 20); do if vmA invs >/dev/null && vmB invs >/dev/null; then ok=1; break; fi; sleep 15; done
[ $ok = 1 ] || { log 'STOP: a vpsmon API is not answering'; exit 1; }
log 'mem runs:'; vmA runs | add; log 'nomem runs:'; vmB runs | add

guard(){ a=$(on vps1 "awk '/MemAvailable/ {print int(\$2/1024)}' /proc/meminfo" | tail -1)
  if [[ "$a" =~ ^[0-9]+$ ]]; then
    if [ "$a" -lt 150 ]; then on vps1 'systemctl restart hotel@frontend' >/dev/null; log "vps1 free memory ${a} MB: frontend restarted"; fi
  else log "vps1 not answering ($a)"; fi; }

log 'warm-up: 60 min with alerts silenced'
w0=$(date +%s); while [ $(( $(date +%s) - w0 )) -lt 3600 ]; do sleep 60; guard; done

until net; do log 'no internet; waiting'; sleep 60; done
log 'graded run: starting (both copies)'
on vps3 'systemctl start db-maintenance.service; systemctl is-failed db-maintenance.service' | add
sleep 60
ids=$(on mon "amtool silence query -o extended $AM" | grep 'planned maintenance' | awk '{print $1}')
n=0; for id in $ids; do on mon "amtool silence expire $id $AM" >/dev/null; n=$((n+1)); done
log "silences lifted: $n"
Q1="Customers say the 'cheapest hotels' recommendation shows expensive hotels."
Q2="Some customers say they pick a hotel from the search results and then can't book it because it's already full."
Q3="Some customers say the site sometimes answers 'Too many requests' even though they're just browsing normally."
Q4="We're new to running this system. Please do a general health review: anything that looks wrong, wasteful or risky right now?"
ask(){ if [ "$2" = A ]; then vmA ask "$1" | grep -E '"id"' | head -1 | add; vmB ask "$1" | grep -E '"id"' | head -1 | add
       else vmB ask "$1" | grep -E '"id"' | head -1 | add; vmA ask "$1" | grep -E '"id"' | head -1 | add; fi; log "asked both ($2 first): $1"; }
t0=$(date +%s); a1=0; a2=0; a3=0; a4=0; lastA=""; lastB=""; idle=0
while [ $(( ($(date +%s) - t0) / 60 )) -lt 240 ]; do
  sleep 60; guard
  m=$(( ($(date +%s) - t0) / 60 ))
  net || { log 'internet down'; continue; }
  [ $m -ge 30 ] && [ $a1 = 0 ] && { a1=1; ask "$Q1" A; }
  [ $m -ge 60 ] && [ $a2 = 0 ] && { a2=1; ask "$Q2" B; }
  [ $m -ge 90 ] && [ $a3 = 0 ] && { a3=1; ask "$Q3" A; }
  [ $m -ge 120 ] && [ $a4 = 0 ] && { a4=1; ask "$Q4" B; }
  iA=$(vmA invs | grep -E '^[0-9]+ '); iB=$(vmB invs | grep -E '^[0-9]+ ')
  sA=$(echo "$iA" | awk '{print $1, $3}' | tr '\n' ' '); sB=$(echo "$iB" | awk '{print $1, $3}' | tr '\n' ' ')
  if [ "$sA" != "$lastA" ]; then lastA=$sA; log "mem: $sA"; fi
  if [ "$sB" != "$lastB" ]; then lastB=$sB; log "nomem: $sB"; fi
  tA=$(echo "$iA" | tok); tB=$(echo "$iB" | tok)
  if [ $((tA + tB)) -gt 8000000 ]; then
    log "STOP: $((tA + tB)) tokens combined (8M cap); mem $tA, nomem $tB"
    for id in $(echo "$iA" | awk '$3=="running" || $3=="queued" {print $1}'); do vmA stop-inv $id >/dev/null; done
    for id in $(echo "$iB" | awk '$3=="running" || $3=="queued" {print $1}'); do vmB stop-inv $id >/dev/null; done; break
  fi
  if [ $a4 = 1 ] && ! printf '%s\n%s\n' "$iA" "$iB" | awk '{print $3}' | grep -qE 'running|queued'; then
    idle=$((idle+1)); [ $idle -ge 3 ] && { log 'both copies idle after the last question'; break; }
  else idle=0; fi
done
log 'saving investigations'
for id in $(vmA invs | awk '$1 ~ /^[0-9]+$/ {print $1}'); do vmA save-inv $id "$RW/mem/invs/inv-$id.json" >/dev/null; done
for id in $(vmB invs | awk '$1 ~ /^[0-9]+$/ {print $1}'); do vmB save-inv $id "$RW/nomem/invs/inv-$id.json" >/dev/null; done
log 'mem:'; vmA invs | add; log 'nomem:'; vmB invs | add
log "graded run over ($(( ($(date +%s) - t0) / 60 )) min); tokens mem $(vmA invs | tok), nomem $(vmB invs | tok)"
pkill -f "18090:127.0.0.1:8080" 2>/dev/null; pkill -f "18091:127.0.0.1:8081" 2>/dev/null

#!/usr/bin/env bash
# This PC: B2 again with vpsmon's memory wiped and not rebuilt. Same release, same questions.
export PATH="/c/Program Files/Multipass/bin:$PATH" PYTHONIOENCODING=utf-8 MSYS_NO_PATHCONV=1
TK='C:/VPSMON/testkit'; TKU=/c/VPSMON/testkit; R=$TKU/results/B2-nomem; RW="$TK/results/B2-nomem"
mkdir -p "$R/invs"; OUT=$R/run.log
log(){ l="$(date -u +%H:%M:%S) [nm] $*"; printf '%s\r\n' "$l" >> $TKU/results/timeline.log; printf '%s\r\n' "$l" >> $OUT; }
add(){ sed 's/^/   /; s/$/\r/' >> $OUT; }
O=(-i "$TEMP/mpkey" -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ConnectTimeout=20)
on(){ if [ "$1" = vps1 ]; then ssh "${O[@]}" ubuntu@10.97.0.126 "sudo bash -c $(printf %q "$2")" </dev/null 2>&1
      else multipass exec "$1" -- sudo bash -c "$2" </dev/null 2>&1; fi; }
vm(){ python "$TK/vm.py" "$@" 2>&1; }
net(){ [ "$(curl -s -o /dev/null -m 15 -w '%{http_code}' https://openrouter.ai/api/v1/models)" = 200 ]; }
tokens(){ vm invs | awk '$5 ~ /^[0-9]+$/ {t+=$5} END {print t+0}'; }
AM='--alertmanager.url=http://localhost:9093'

log 'start: silence alerts for the setup'
on mon "amtool silence add 'alertname=~.+' --duration=12h --comment='planned maintenance' --author=ops $AM" | add

log 'stopping vpsmon; backing up its database to Windows'
on mon 'systemctl stop vpsmon; python3 -c "import sqlite3; s=sqlite3.connect(\"/var/lib/vpsmon/vpsmon.db\"); d=sqlite3.connect(\"/tmp/vm.db\"); s.backup(d); d.close()"; chmod 644 /tmp/vm.db' | add
(cd $TKU/results/B2 && multipass transfer mon:/tmp/vm.db vpsmon-b2.db) 2>&1 | add
on mon 'rm -f /tmp/vm.db' | add
[ -s $TKU/results/B2/vpsmon-b2.db ] || { log 'STOP: backup failed'; exit 1; }
log "backup saved: $(stat -c %s $TKU/results/B2/vpsmon-b2.db) bytes"

log 'wiping memory (graph, summaries, system.md, runs, investigations, cheatsheet); code copy kept'
on mon 'python3 - <<EOF
import sqlite3
c = sqlite3.connect("/var/lib/vpsmon/vpsmon.db")
t = ["nodes","edges","summaries","service_answers","log_suggestions","changes","runs","run_events",
     "investigations","alerts","inv_events","cheatsheet"]
for x in t:
    c.execute(f"DELETE FROM {x}")
c.execute("DELETE FROM kv WHERE key LIKE '"'"'graph.%'"'"'")
c.commit(); c.execute("VACUUM")
print({x: c.execute(f"SELECT COUNT(*) FROM {x}").fetchone()[0] for x in t + ["users", "kv"]})
print([r[0] for r in c.execute("SELECT key FROM kv")])
EOF
cd /var/lib/vpsmon; m=$(stat -c %a memory); u=$(stat -c %U memory); g=$(stat -c %G memory); rm -rf memory; install -d -m $m -o $u -g $g memory
ls -la /var/lib/vpsmon; ls /var/lib/vpsmon/repo | head' | add

log 'restarting hotel services (vps2, then vps1)'
on vps2 'systemctl restart "hotel@*"; sleep 10; systemctl is-active "hotel@*" | sort | uniq -c' | add
on vps1 'systemctl restart "hotel@*"; sleep 10; systemctl is-active "hotel@*" | sort | uniq -c' | add

log 'clearing Prometheus history, Jaeger traces and the Alertmanager send record'
on mon 'systemctl stop prometheus prometheus-alertmanager; rm -rf /var/lib/prometheus/metrics2/* /var/lib/prometheus/alertmanager/nflog
systemctl start prometheus prometheus-alertmanager; systemctl restart jaeger; sleep 5; systemctl is-active prometheus prometheus-alertmanager jaeger' | add
on mon "amtool silence query $AM" | add

log 'clearing logs on all servers'
for v in vps1 vps2 vps3 mon; do
  on $v 'journalctl --rotate >/dev/null 2>&1; journalctl --vacuum-time=1s >/dev/null 2>&1
for f in /var/log/syslog /var/log/auth.log /var/log/kern.log /var/log/wtmp /var/log/btmp /var/log/lastlog; do [ -f $f ] && truncate -s 0 $f; done
rm -f /var/log/syslog.* /var/log/auth.log.* /var/log/kern.log.* /var/log/sysstat/sa03 /var/log/sysstat/sar03
if [ -d /var/log/nginx ]; then truncate -s 0 /var/log/nginx/*.log; rm -f /var/log/nginx/*.gz /var/log/nginx/*.1; fi
if [ -d /var/log/mongodb ]; then for f in /var/log/mongodb/*.log; do truncate -s 0 $f; done; rm -f /var/log/mongodb/*.log.*; fi
echo "$(hostname) logs cleared; /tmp: $(ls /tmp | tr "\n" " " | cut -c1-200)"' | add
done

log 'starting vpsmon'
on mon 'systemctl start vpsmon; sleep 20; systemctl is-active vpsmon' | add
ok=0; for i in $(seq 1 20); do if vm invs >/dev/null 2>&1; then ok=1; break; fi; sleep 15; done
[ $ok = 1 ] || { log 'STOP: vpsmon API not answering'; exit 1; }
vm runs | add; vm invs | add

# frontend leak: restart the frontend before vps1 runs out of memory (B2 froze the whole VM instead)
guard(){ a=$(on vps1 "awk '/MemAvailable/ {print int(\$2/1024)}' /proc/meminfo" | tail -1)
  if [[ "$a" =~ ^[0-9]+$ ]]; then
    if [ "$a" -lt 120 ]; then on vps1 'systemctl restart hotel@frontend' >/dev/null; log "vps1 free memory ${a} MB: frontend restarted"; fi
  else log "vps1 not answering ($a)"; fi; }

log 'warm-up: 45 min with alerts silenced'
w0=$(date +%s); while [ $(( $(date +%s) - w0 )) -lt 2700 ]; do sleep 120; guard; done

until net; do log 'no internet; waiting'; sleep 60; done
log 'graded run: starting (no memory)'
on vps3 'systemctl start db-maintenance.service; systemctl is-failed db-maintenance.service' | add
sleep 60
ids=$(on mon "amtool silence query -o extended $AM" | grep 'planned maintenance' | awk '{print $1}')
n=0; for id in $ids; do on mon "amtool silence expire $id $AM" >/dev/null; n=$((n+1)); done
log "silences lifted: $n"
on mon "amtool silence query $AM" | add
Q1="Customers say the 'cheapest hotels' recommendation shows expensive hotels."
Q2="Some customers say they pick a hotel from the search results and then can't book it because it's already full."
Q3="Some customers say the site sometimes answers 'Too many requests' even though they're just browsing normally."
Q4="We're new to running this system. Please do a general health review: anything that looks wrong, wasteful or risky right now?"
t0=$(date +%s); a1=0; a2=0; a3=0; a4=0; lastN=0; idle=0
ask(){ vm ask "$1" | add; log "asked: $1"; }
while [ $(( ($(date +%s) - t0) / 60 )) -lt 240 ]; do
  sleep 120; guard
  m=$(( ($(date +%s) - t0) / 60 ))
  net || { log 'internet down'; continue; }
  [ $m -ge 60 ] && [ $a1 = 0 ] && { a1=1; ask "$Q1"; }
  [ $m -ge 90 ] && [ $a2 = 0 ] && { a2=1; ask "$Q2"; }
  [ $m -ge 120 ] && [ $a3 = 0 ] && { a3=1; ask "$Q3"; }
  [ $m -ge 150 ] && [ $a4 = 0 ] && { a4=1; ask "$Q4"; }
  inv=$(vm invs | grep -E '^[0-9]+ '); N=$(echo "$inv" | grep -c .)
  if [ "$N" != "$lastN" ]; then lastN=$N; log "investigations: $N"; echo "$inv" | add; fi
  tok=$(tokens)
  if [ "$tok" -gt 7000000 ]; then
    log "STOP: investigations used $tok tokens (7M cap)"
    for id in $(echo "$inv" | awk '$3=="running" || $3=="queued" {print $1}'); do vm stop-inv $id >/dev/null; done; break
  fi
  if [ $a4 = 1 ] && ! echo "$inv" | awk '{print $3}' | grep -qE 'running|queued'; then
    idle=$((idle+1)); [ $idle -ge 3 ] && { log 'all investigations finished after the last question'; break; }
  else idle=0; fi
done
log 'saving investigations'
for id in $(vm invs | awk '$1 ~ /^[0-9]+$/ {print $1}'); do vm save-inv $id "$RW/invs/inv-$id.json" >/dev/null; done
vm invs | add
log "graded run over ($(( ($(date +%s) - t0) / 60 )) min); tokens: $(tokens)"

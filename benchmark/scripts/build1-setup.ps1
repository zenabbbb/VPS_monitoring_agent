# This PC: build 1 setup. Servers run clean code; the code copy holds the release branch; vpsmon memory starts empty.
# Steps: restore clean-c, disable openipmi, deploy clean code (servers only), wipe vpsmon memory, new prompt files,
# code copy, clean temp files and journals, start vpsmon, full memory build, snapshot b1. VMs stay up at the end.
$env:Path = "C:\Program Files\Multipass\bin;$env:Path"; $env:PYTHONIOENCODING = 'utf-8'
$TK = 'C:\vpsmon\testkit'; $INC = "$TK\incidents"; $INFRA = 'C:\vpsmon\infra'; $SRC = 'C:\VPSMON\vpsmon-src\vpsmon\monitor'
$out = "$TK\results\B1\setup.log"
New-Item -ItemType Directory -Force "$TK\results\B1" | Out-Null
function Log($m) { $l = "$((Get-Date).ToUniversalTime().ToString('HH:mm:ss')) [b1] $m"; [IO.File]::AppendAllText("$TK\results\timeline.log", "$l`r`n"); [IO.File]::AppendAllText($out, "$l`r`n") }
function Add($lines) { $lines | ForEach-Object { [IO.File]::AppendAllText($out, "   $_`r`n") } }
function Run($vm, $cmd) { $r = multipass exec $vm -- sudo bash -c $cmd 2>&1; Add $r; return $LASTEXITCODE }
function SnapCount($snap) { @(multipass list --snapshots --format csv | Select-String "^[^,]+,$([regex]::Escape($snap)),").Count }
. "$INC\common.ps1"

$CLEAN = 'main-renamed'; $RELEASE = 'r2026.12.3-renamed'
$relSha = (git -C C:\vpsmon\hotel rev-parse --short $RELEASE).Trim()

Log 'restoring clean-c'
try { Restore-Clean 'clean-c' } catch { Log "STOP: restore failed: $_"; exit 1 }
multipass exec mon -- amtool silence add 'alertname=~.+' --duration=4h --comment='planned maintenance' --author='ops' --alertmanager.url=http://localhost:9093 | Out-Null

Log 'disabling openipmi on all VMs'
foreach ($v in 'vps1', 'vps2', 'vps3', 'mon') { Run $v 'systemctl disable --now openipmi.service >/dev/null 2>&1; systemctl reset-failed openipmi.service 2>/dev/null; systemctl is-enabled openipmi.service 2>&1 | head -1' | Out-Null }

Log "deploying $CLEAN to the servers"
powershell -NoProfile -ExecutionPolicy Bypass -File "$INFRA\deploy.ps1" -Ref $CLEAN -NoCodeCopy *> "$TK\results\B1\deploy-clean.log"
if (-not ((Get-Content "$TK\results\B1\deploy-clean.log" -Raw) -match 'done: ')) { Log 'STOP: clean deploy failed (see deploy-clean.log)'; exit 1 }

Log 'stopping vpsmon and wiping its memory'
Run mon 'systemctl stop vpsmon' | Out-Null
$wipe = @'
import sqlite3
c = sqlite3.connect("/var/lib/vpsmon/vpsmon.db")
t = ["nodes","edges","summaries","service_answers","log_suggestions","changes","runs","run_events",
     "investigations","alerts","inv_events","cheatsheet"]
for x in t:
    c.execute(f"DELETE FROM {x}")
c.execute("DELETE FROM kv WHERE key LIKE 'graph.%' OR key LIKE 'repo.%'")
c.commit(); c.execute("VACUUM")
print({x: c.execute(f"SELECT COUNT(*) FROM {x}").fetchone()[0] for x in t + ["users", "kv"]})
'@
$wipe | Set-Content -Encoding ascii "$env:TEMP\b1wipe.py"
multipass transfer "$env:TEMP\b1wipe.py" mon:/tmp/b1wipe.py
Run mon 'python3 /tmp/b1wipe.py; rm -f /tmp/b1wipe.py; cd /var/lib/vpsmon; for d in repo memory patches; do m=$(stat -c %a $d); u=$(stat -c %U $d); g=$(stat -c %G $d); rm -rf $d; install -d -m $m -o $u -g $g $d; done; ls -la /var/lib/vpsmon' | Out-Null

Log 'installing the new monitor prompt files'
multipass exec mon -- mkdir -p /tmp/mp
multipass transfer "$SRC\prompts.py" "$SRC\tools.py" "$SRC\forums.py" mon:/tmp/mp/
Run mon 'for d in /opt/vpsmon/venv/lib/python3.12/site-packages/vpsmon/monitor /opt/vpsmon-src/vpsmon/monitor; do for f in prompts.py tools.py forums.py; do sed -i ''s/\r$//'' /tmp/mp/$f; install -m 0644 /tmp/mp/$f $d/$f; done; rm -rf $d/__pycache__; done; rm -rf /tmp/mp; md5sum /opt/vpsmon/venv/lib/python3.12/site-packages/vpsmon/monitor/prompts.py' | Out-Null

Log "code copy: $RELEASE ($relSha)"
git -C C:\vpsmon\hotel archive --format=tar.gz -o "$env:TEMP\code.tgz" $relSha
multipass transfer "$env:TEMP\code.tgz" mon:/tmp/code.tgz
if ((Run mon 'rm -rf /srv/hotel.new && install -d /srv/hotel.new && tar -xzf /tmp/code.tgz -C /srv/hotel.new && rsync -a --delete /srv/hotel.new/ /srv/hotel/ && rm -rf /srv/hotel.new /tmp/code.tgz && setfacl -R -m u:vpsmon:rX /srv/hotel && setfacl -R -d -m u:vpsmon:rX /srv/hotel && grep -c ''Server) best'' /srv/hotel/services/recommendation/server.go') -ne 0) { Log 'STOP: code copy failed'; exit 1 }
Remove-Item "$env:TEMP\code.tgz", "$env:TEMP\b1wipe.py" -ErrorAction SilentlyContinue

Log 'cleaning temp files and journals'
Run mon 'rm -rf /tmp/hotel-src.tgz /tmp/hotel-bin.tgz /tmp/build.sh /root/hotel-build' | Out-Null
foreach ($v in 'vps1', 'vps2') { Run $v 'rm -rf /tmp/setup' | Out-Null }
Run vps3 'rm -f /tmp/hotel-src.tgz /tmp/ship-infra.sh' | Out-Null
foreach ($v in 'vps1', 'vps2', 'vps3', 'mon') { Run $v 'journalctl --rotate >/dev/null 2>&1; journalctl --vacuum-time=1s >/dev/null 2>&1; echo ok' | Out-Null }

Log 'starting vpsmon'
Run mon 'systemctl start vpsmon; sleep 20; systemctl is-active vpsmon' | Out-Null
$ok = $false
for ($i = 0; $i -lt 20; $i++) {
  try { $st = python -c "import sys; sys.path.insert(0, r'$TK'); import vm; vm.login(); print(vm.call('GET', '/api/runs'))" 2>&1; if ($LASTEXITCODE -eq 0) { $ok = $true; break } } catch {}
  Start-Sleep 15
}
if (-not $ok) { Log "STOP: vpsmon API not answering ($st)"; exit 1 }
Add "runs after wipe: $st"

Log 'starting the full memory build'
$b = python "$TK\vm.py" build 2>&1 | Out-String; Add $b
$rid = ([regex]::Match($b, '"id":\s*(\d+)')).Groups[1].Value
if (-not $rid) { Log 'STOP: memory build did not start'; exit 1 }
Log "memory build run $rid started"

$topups = 0
while ($true) {
  Start-Sleep 60
  $line = python "$TK\vm.py" runs 2>$null | Where-Object { $_ -match "^$rid " } | Select-Object -First 1
  $st = ($line -split ' ')[2]
  if ($st -eq 'done') { break }
  if ($st -eq 'paused' -and $line -match 'token_limit' -and $topups -lt 2) {
    $topups++
    python -c "import sys; sys.path.insert(0, r'$TK'); import vm; vm.login(); print(vm.call('POST', '/api/runs/$rid/continue', {'extra_tokens': 500000}).get('status'))" | Out-Null
    Log "memory build hit its token budget; topped up 500k (top-up $topups of 2)"
    continue
  }
  if ($st -in 'failed', 'stopped', 'paused') { Log "STOP: memory build $st ($line)"; exit 2 }
}
python "$TK\vm.py" save-run $rid "$TK\results\B1\build-run.json" | Out-Null
Log "memory build done: $line"
Add (python "$TK\vm.py" invs)

Log 'snapshot b1'
Save-Snapshot 'b1'
if ((SnapCount 'b1') -lt 4) { Log 'STOP: snapshot b1 missing on some VMs'; exit 1 }
Log 'b1 saved; VMs started again'

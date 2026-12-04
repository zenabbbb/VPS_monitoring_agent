# This PC: build 1, second half: start vpsmon (memory already wiped), run the full memory build, snapshot b1.
$env:Path = "C:\Program Files\Multipass\bin;$env:Path"; $env:PYTHONIOENCODING = 'utf-8'
$TK = 'C:\vpsmon\testkit'; $INC = "$TK\incidents"; $INFRA = 'C:\vpsmon\infra'; $SRC = 'C:\VPSMON\vpsmon-src\vpsmon\monitor'
$out = "$TK\results\B1\setup.log"
New-Item -ItemType Directory -Force "$TK\results\B1" | Out-Null
function Log($m) { $l = "$((Get-Date).ToUniversalTime().ToString('HH:mm:ss')) [b1] $m"; [IO.File]::AppendAllText("$TK\results\timeline.log", "$l`r`n"); [IO.File]::AppendAllText($out, "$l`r`n") }
function Add($lines) { $lines | ForEach-Object { [IO.File]::AppendAllText($out, "   $_`r`n") } }
function Run($vm, $cmd) { $r = multipass exec $vm -- sudo bash -c $cmd 2>&1; Add $r; return $LASTEXITCODE }
function SnapCount($snap) { @(multipass list --snapshots --format csv | Select-String "^[^,]+,$([regex]::Escape($snap)),").Count }
. "$INC\common.ps1"


Log 'starting vpsmon'
Run mon 'systemctl start vpsmon; sleep 20; systemctl is-active vpsmon' | Out-Null
$ok = $false
for ($i = 0; $i -lt 20; $i++) {
  try { $st = python -c "import sys; sys.path.insert(0, r'$TK'); import vm; vm.login(); print(vm.call('GET', '/api/runs'))" 2>&1; if ($LASTEXITCODE -eq 0) { $ok = $true; break } } catch {}
  Start-Sleep 15
}
if (-not $ok) { Log "STOP: vpsmon API not answering ($st)"; exit 1 }
Add "runs after wipe: $st"
if ("$st" -match "kind") { Log "STOP: a run started by itself after the wipe ($st)"; Run mon 'systemctl stop vpsmon' | Out-Null; exit 1 }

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

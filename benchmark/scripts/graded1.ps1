# This PC: build 1 graded run. Waits for snapshot b1, then deploys the release to the servers only (the code copy
# already holds it, so no update run), lifts all silences and lets vpsmon investigate. Two customer questions later.
# Saves memory and every investigation at the end. VMs stay up.
param([switch]$FromB1, [switch]$NoRestore)
$env:Path = "C:\Program Files\Multipass\bin;$env:Path"; $env:PYTHONIOENCODING = 'utf-8'
$TK = 'C:\vpsmon\testkit'; $INC = "$TK\incidents"; $INFRA = 'C:\vpsmon\infra'; $R = "$TK\results\B1"
$out = "$R\graded.log"
function Log($m) { $l = "$((Get-Date).ToUniversalTime().ToString('HH:mm:ss')) [g1] $m"; [IO.File]::AppendAllText("$TK\results\timeline.log", "$l`r`n"); [IO.File]::AppendAllText($out, "$l`r`n") }
function Add($lines) { $lines | ForEach-Object { [IO.File]::AppendAllText($out, "   $_`r`n") } }
function Vm($a) { python "$TK\vm.py" @a 2>&1 }
function Tokens { $t = 0; foreach ($l in (Vm @('invs'))) { $p = "$l" -split ' '; if ($p.Count -gt 4 -and $p[4] -match '^\d+$') { $t += [int64]$p[4] } }; return $t }

if ($NoRestore) {
  Log "continuing the graded run on the restored b1 VMs (vps1 reached over SSH)"
} elseif ($FromB1) {
  . "$INC\common.ps1"
  Log 'restarting the graded run from snapshot b1 (laptop restarted during the first attempt)'
  try { Restore-Clean 'b1' } catch { Log "STOP: restore b1 failed: $_"; exit 1 }
  multipass exec mon -- amtool silence add 'alertname=~.+' --duration=40m --comment='planned maintenance' --author='ops' --alertmanager.url=http://localhost:9093 | Out-Null
  Log 'b1 restored'
} else {
# wait for the memory build script to finish
  while ($true) {
    $tail = Get-Content "$TK\results\timeline.log" -Tail 3
    if ($tail -match '\[b1\] b1 saved') { break }
    if (($tail -match '\[b1\] STOP') -and -not ($tail -match '00:04:58')) { Log 'STOP: memory build script stopped; graded run not started'; exit 1 }
    Start-Sleep 30
  }
  Log 'b1 is saved; starting the graded run'
  New-Item -ItemType Directory -Force "$R\memory" | Out-Null
  python "$TK\export_memory.py" "$R\memory" *> "$R\memory-export.log"
  Add (Vm @('runs'))
  
}
Add-Type -AssemblyName System.Windows.Forms
$waited = $false
while ($true) {
  $ps = [System.Windows.Forms.SystemInformation]::PowerStatus
  if ($ps.PowerLineStatus -eq 'Online' -and $ps.BatteryLifePercent -ge 0.3 -and ((multipass list --format csv) -notmatch ',Suspended,')) { break }
  if (-not $waited) { $waited = $true; Log 'waiting for mains power (and VMs running) before the graded run' }
  Start-Sleep 30
}
if ($waited) { Log 'mains power is back; starting the graded run' }
Start-Sleep 120   # let services settle after the snapshot restart
Log 'deploying r2026.12.3-renamed to the servers (no code copy change)'
powershell -NoProfile -ExecutionPolicy Bypass -File "$INFRA\deploy-ssh1.ps1" -Ref r2026.12.3-renamed -NoCodeCopy *> "$R\deploy-release.log"
if (-not ((Get-Content "$R\deploy-release.log" -Raw) -match 'done: ')) { Log 'STOP: deploy failed (see deploy-release.log)'; exit 1 }
$t0 = Get-Date
Log 'deployed'
multipass exec mon -- sudo bash -c 'rm -rf /tmp/hotel-src.tgz /tmp/hotel-bin.tgz /tmp/build.sh /root/hotel-build' | Out-Null
multipass exec vps2 -- sudo rm -rf /tmp/setup | Out-Null

Add (Vm @('runs'))
# the upkeep job fails when it fires at boot before MongoDB is up; run it once so it ends clean
multipass exec vps3 -- sudo systemctl start db-maintenance.service | Out-Null
Add (multipass exec vps3 -- systemctl is-failed db-maintenance.service)
Start-Sleep 60
# lift only our own maintenance silences; the team's long silences (backup NAS, partner feed) stay
$ids = @(multipass exec mon -- amtool silence query -o extended --alertmanager.url=http://localhost:9093 | Where-Object { $_ -match 'planned maintenance' } | ForEach-Object { ($_ -split '\s+')[0] })
foreach ($id in $ids) { multipass exec mon -- amtool silence expire $id --alertmanager.url=http://localhost:9093 | Out-Null }
Log "silences lifted: $($ids.Count)"
Add (multipass exec mon -- amtool silence query --alertmanager.url=http://localhost:9093)
Add ((python "$TK\calib1.py" 5m) | Select-String 'alerts firing' | ForEach-Object { "$_" })
Add (Vm @('runs'))

$asked = @{}
$questions = [ordered]@{
  60 = "Customers say the 'cheapest hotels' recommendation shows expensive hotels."
  90 = "Some customers say they pick a hotel from the search results and then can't book it because it's already full."
}
$lastN = 0
while (((Get-Date) - $t0).TotalMinutes -lt 240) {
  Start-Sleep 120
  $m = [int]((Get-Date) - $t0).TotalMinutes
  foreach ($k in $questions.Keys) {
    if ($m -ge $k -and -not $asked[$k]) { $asked[$k] = $true; Add (Vm @('ask', $questions[$k])); Log "asked: $($questions[$k])" }
  }
  $inv = @(Vm @('invs'))
  if ($inv.Count -ne $lastN) { $lastN = $inv.Count; Log "investigations: $lastN"; Add $inv }
  $tok = Tokens
  if ($tok -gt 15000000) { Log "STOP: investigations used $tok tokens (near the 10 dollar limit); vpsmon left running"; break }
}

Log 'saving investigations'
New-Item -ItemType Directory -Force "$R\invs" | Out-Null
foreach ($l in (Vm @('invs'))) { $id = ("$l" -split ' ')[0]; if ($id -match '^\d+$') { Vm @('save-inv', $id, "$R\invs\inv-$id.json") | Out-Null } }
Add (Vm @('invs'))
Log "graded run window over ($([int]((Get-Date) - $t0).TotalMinutes) min); tokens: $(Tokens)"

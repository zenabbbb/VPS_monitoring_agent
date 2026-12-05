# Run one round C incident end to end.  .\run-c.ps1 C5 [-NoRestore]
# Restore clean-c, deploy the change like a normal release (vpsmon's update run reads it), then either wait for the
# first alert investigation or, for C1 or when no alert fires, ask a vague question as a user would.
param([Parameter(Mandatory)][ValidateSet('C1','C2','C3','C4','C5','C6','C7','C8','C9','C10','C11','C12','C13','C14','C15','C16','C17','D1','D2','D3','D4')][string]$Id, [switch]$NoRestore, [string]$OutDir = '', [switch]$SkipQuiet)
. "$PSScriptRoot\common.ps1"
# Dropped by the user on 2026-12-03 (too weak / low value).
if ($Id -in 'C12', 'C14') { [IO.File]::AppendAllText("$TK\results\timeline.log", "$((Get-Date).ToUniversalTime().ToString('HH:mm:ss')) [C/$Id] skipped (dropped)`r`n"); exit 0 }
$out = if ($OutDir) { $OutDir } else { "$TK\results\C" }; New-Item -ItemType Directory -Force $out | Out-Null
function Log($m) {
  $l = "$((Get-Date).ToUniversalTime().ToString('HH:mm:ss')) [C/$Id] $m"; Write-Output $l
  for ($t = 0; $t -lt 10; $t++) { try { [IO.File]::AppendAllText("$TK\results\timeline.log", $l + "`r`n"); break } catch { Start-Sleep -Milliseconds 300 } }
}
function Vm { python "$TK\vm.py" @args }
function LastInvId { $l = Vm invs | Select-Object -First 1; if ($l) { [int]($l -split ' ')[0] } else { 0 } }
function LastRunId { $l = Vm runs | Select-Object -First 1; if ($l) { [int]($l -split ' ')[0] } else { 0 } }
function WaitQuiet([int]$MaxMin = 40) {
  $ok = 0
  for ($i = 0; $i -lt $MaxMin * 2 -and $ok -lt 2; $i++) { python "$TK\amquiet.py" | Out-Null; if ($LASTEXITCODE -eq 0) { $ok++ } else { $ok = 0 }; Start-Sleep 30 }
  return ($ok -ge 2)
}

$branch = @{ C1 = 'c-search-tail'; C2 = 'c-cache-client'; C3 = 'c-partner-ids'; C4 = 'c-frontend-timeouts'; C5 = 'c-rate-cache'
  C6 = 'c6-registry-checks'; C7 = 'c7-frontend-hardening'; C8 = 'c8-frontend-lazy-user'; C9 = 'c9-frontend-ratelimit'
  C10 = 'c10-user-live-passwords'; C11 = 'c11-search-parallel'; C12 = 'c12-server-conn-age'; C13 = 'c13-db-upkeep-validate'
  C14 = 'c14-reserve-cache-timeout'; C15 = 'c15-search-breaker'
  C16 = 'c16-geo-debug'; C17 = 'c17-recommend-best'; D1 = 'd1-profile-cache-prefix'; D2 = 'd2-frontend-slow-log'; D3 = 'd3-reserve-nights'; D4 = 'd4-search-rate-budget' }[$Id]
# Minutes to wait for an alert before asking; C1 never alerts, so it is always a question after the leak has grown.
$alertWait = @{ C1 = 0; C2 = 60; C3 = 45; C4 = 70; C5 = 30; C6 = 60; C7 = 0; C8 = 60; C9 = 45; C10 = 60; C11 = 0; C12 = 30; C13 = 75; C14 = 45; C15 = 45; C16 = 45; C17 = 0; D1 = 30; D2 = 45; D3 = 0; D4 = 60 }[$Id]
$question = @{
  C1 = 'Memory use on vps1 keeps going up today. Is something wrong?'
  C2 = 'Some searches and bookings fail now and then today. What is going on?'
  C3 = 'Booking and search pages got slower today. Why?'
  C4 = 'Users report short bursts of errors on the site, a few times an hour. Why?'
  C5 = 'Search pages are slower than usual today. Why?'
  C6 = 'Search fails now and then for a few seconds today. Why?'
  C7 = "Some customers get a 'Bad Gateway' error page when booking or logging in. Why?"
  C8 = 'Is anything wrong with the frontend today? It seems to be using more and more resources.'
  C9 = "Some customers say the site tells them they sent too many requests, but they only clicked once. Why?"
  C10 = 'The site had errors and slow pages today. What is going on?'
  C11 = "Customers say search shows hotels, but when they try to book them they get 'Already reserved'. Why?"
  C12 = 'A few requests fail at random since this morning, across different pages. Why?'
  C13 = 'Booking and search get slow at about the same time every hour. Why?'
  C14 = 'vps2 has thousands of connections in TIME_WAIT today. Is something wrong?'
  C15 = 'Search fails for everyone in short bursts today. Why?'
  C16 = 'Search fails for a few seconds now and then today. Why?'
  C17 = "Customers say the 'cheapest' recommendation shows one of our most expensive hotels. Why?"
  D1 = "The search map shows some hotels twice since today. Why?"
  D2 = "Some customers get errors on the site now and then today. Why?"
  D3 = "Two guests were given the same room for the same night. How can that happen?"
  D4 = "Some customers say search gives them an error page now and then today. Why?"
}[$Id]

if (-not $NoRestore) { Log 'restoring clean-c'; Restore-Clean 'clean-c'; Log 'restored' }
# mon runs vpsmon itself: automatic updates there restart it mid-investigation. Keep them off on mon only.
multipass exec mon -- sudo systemctl disable --now apt-daily.timer apt-daily-upgrade.timer | Out-Null
# vps3 (8 MongoDB on 1.75 GB) has no room for apt runs and the database restarts they cause.
multipass exec vps3 -- sudo systemctl disable --now apt-daily.timer apt-daily-upgrade.timer | Out-Null
if (-not $SkipQuiet) { if (-not (WaitQuiet 40)) { Log 'WARNING: not quiet after 40 min; going on' } else { Log 'quiet' } }

Remove-Item "$out\$Id-start.txt" -ErrorAction SilentlyContinue
# vpsmon must answer first, or the investigation counters below start from 0.
for ($t = 0; $t -lt 60; $t++) { python "$TK\vm.py" invs *> $null; if ($LASTEXITCODE -eq 0) { break }; if ($t -eq 0) { Log 'waiting for the vpsmon API' }; Start-Sleep 10 }
if ($LASTEXITCODE -ne 0) { Log 'ERROR vpsmon API not reachable'; exit 1 }
$r0 = LastRunId; $i0 = LastInvId
Log "deploying $branch"
Add-MaintenanceSilence 8
powershell -NoProfile -ExecutionPolicy Bypass -File "$INFRA\deploy.ps1" -Ref $branch | Out-Null
if ($LASTEXITCODE -ne 0) { Log 'ERROR deploy failed'; exit 1 }
$deployedAt = Get-Date
Log 'deployed'
# run-pair.ps1 starts Qwen on this same deploy once this file appears.
$deployedAt.ToUniversalTime().ToString('o') | Out-File -Encoding ascii "$out\$Id-deployed.txt"

$inv = 0; $asked = $false
$deadline = $deployedAt.AddMinutes([Math]::Max($alertWait, 1))
$askAfter = @{ C1 = 120; C7 = 30; C11 = 30; C12 = 30; C14 = 30; C17 = 20; D3 = 20 }
if ($askAfter.ContainsKey($Id)) { $deadline = $deployedAt.AddMinutes($askAfter[$Id]) }
$runSaved = $false
while ((Get-Date) -lt $deadline -and -not $inv) {
  Start-Sleep 30
  $r = LastRunId
  if (-not $runSaved -and $r -gt $r0) {
    $st = ((Vm runs | Select-Object -First 1) -split ' ')[2]
    if ($st -in 'done', 'failed', 'stopped', 'paused') { Vm save-run $r "$out\$Id-update-run.json" | Out-Null; Log "update run ${r}: $((Vm runs | Select-Object -First 1))"; $runSaved = $true }
  }
  if (-not $askAfter.ContainsKey($Id)) { $n = LastInvId; if ($n -gt $i0) { $inv = $i0 + 1; Log "alert investigation $inv started: $((Vm invs | Where-Object { $_ -match "^$inv " }))"
      $names = ((Vm inv $inv | ConvertFrom-Json).alerts | ForEach-Object { $_.name } | Sort-Object -Unique) -join '|'
      "alert`n$names" | Out-File -Encoding ascii "$out\$Id-start.txt" } }
}
if ($askAfter.ContainsKey($Id) -or -not $inv) {
  # Investigations opened by unrelated alerts while waiting stay as they are (saved below).
  $q = (Vm ask $question) -join "`n"
  if ($q -match '"id":\s*(\d+)') { $inv = [int]$Matches[1] }
  $asked = $true
  Log "asked: $question (investigation $inv)"
  "question" | Out-File -Encoding ascii "$out\$Id-start.txt"
}
if (-not $inv) { Log 'ERROR no investigation'; exit 1 }

for ($i = 0; $i -lt 180; $i++) {
  Start-Sleep 20
  if (-not $runSaved) { $r = LastRunId; if ($r -gt $r0) { $st = ((Vm runs | Select-Object -First 1) -split ' ')[2]; if ($st -in 'done', 'failed', 'stopped', 'paused') { Vm save-run $r "$out\$Id-update-run.json" | Out-Null; $runSaved = $true; Log "update run ${r} ended" } } }
  $line = Vm invs | Where-Object { $_ -match "^$inv " }
  if ($line -match ' (done|failed|stopped) ') { break }
}
Vm save-inv $inv "$out\$Id-inv$inv.json" | Out-Null
Log "investigation $inv ended: $line"
$n = LastInvId
for ($k = $i0 + 1; $k -le $n; $k++) {
  if ($k -eq $inv) { continue }
  Vm save-inv $k "$out\$Id-other-inv$k.json" | Out-Null; Vm stop-inv $k | Out-Null
  Log "other investigation $k saved and stopped: $((Vm invs | Where-Object { $_ -match "^$k " }))"
}
python "$TK\prom.py" fired 150m | Out-File -Encoding utf8 "$out\$Id-alerts.txt"
python "$TK\calib.py" 30m | Out-File -Encoding utf8 "$out\$Id-signals.txt"
Log 'done'

# Effect checks for C7-C17 (no credit: alerts silenced, /srv/hotel untouched). Each branch from a fresh clean-c.
# Usage: calib-extra.ps1 [-Only C7,C8]
param([string[]]$Only)
. C:\vpsmon\testkit\incidents\common.ps1
$Only = @($Only | ForEach-Object { $_ -split ',' } | Where-Object { $_ })
$out = "$TK\results\C\calib-extra.log"
function Log($m) { $l = "$((Get-Date).ToUniversalTime().ToString('HH:mm:ss')) $m"; [IO.File]::AppendAllText($out, "$l`r`n"); [IO.File]::AppendAllText("$TK\results\timeline.log", "$l [C/calib-extra]`r`n") }
function Snap($label, $w) { Log "-- $label"; (python "$TK\calib_extra.py" $w 2>&1) | ForEach-Object { [IO.File]::AppendAllText($out, "   $_`r`n") } }

$plan = [ordered]@{
  C7 = @('c7-frontend-hardening', 15); C8 = @('c8-frontend-lazy-user', 20)
  C9 = @('c9-frontend-ratelimit', 15); C10 = @('c10-user-live-passwords', 25); C11 = @('c11-search-parallel', 15)
  C16 = @('c16-geo-debug', 15); C17 = @('c17-recommend-best', 6)
}
$restored = $false
foreach ($id in $plan.Keys) {
  if ($Only -and $Only -notcontains $id) { continue }
  $b = $plan[$id][0]; $mins = $plan[$id][1]; $prevId = $prev; $prev = $id
  # Restore only where the previous bug leaves state behind (first run, and after C10's leaked DB connections).
  if (-not $restored -or $prevId -eq 'C10') {
    Log "== ${id} (${b}): restoring clean-c"
    Restore-Clean 'clean-c'; $restored = $true
    multipass exec mon -- sudo systemctl disable --now apt-daily.timer apt-daily-upgrade.timer | Out-Null
    multipass exec vps3 -- sudo systemctl disable --now apt-daily.timer apt-daily-upgrade.timer | Out-Null
    multipass exec mon -- amtool silence add 'alertname=~.+' --duration=8h --author=ops --comment='load test' --alertmanager.url=http://localhost:9093 | Out-Null
    Start-Sleep 300
  } else {
    Log "== ${id} (${b}): redeploying main first"
    powershell -NoProfile -ExecutionPolicy Bypass -File "$INFRA\deploy.ps1" -Ref main -NoCodeCopy *>> "$TK\results\C\calib-deploy.log"
    Start-Sleep 120
  }
  Snap "${id} baseline (before deploy)" '5m'
  powershell -NoProfile -ExecutionPolicy Bypass -File "$INFRA\deploy.ps1" -Ref $b -NoCodeCopy *>> "$TK\results\C\calib-deploy.log"
  if ($LASTEXITCODE -ne 0) { Log "deploy of $b failed"; continue }
  Log "${id} deployed"
  Start-Sleep 180; Snap "${id} after 3 min" '3m'
  Start-Sleep (($mins - 3) * 60); Snap "${id} after $mins min" "$($mins - 3)m"
}
Log '== extra calibration done'

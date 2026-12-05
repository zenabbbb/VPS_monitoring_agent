# Check that each round C bug has a visible effect, before any graded run. Alerts are silenced and /srv/hotel is not
# touched (-NoCodeCopy), so vpsmon spends nothing. Usage: calib-c.ps1 [-Only c-rate-cache,...]
param([string[]]$Only)
. C:\vpsmon\testkit\incidents\common.ps1
$out = "$TK\results\C\calib.log"
New-Item -ItemType Directory -Force "$TK\results\C" | Out-Null
function Log($m) { $l = "$((Get-Date).ToUniversalTime().ToString('HH:mm:ss')) $m"; [IO.File]::AppendAllText($out, "$l`r`n"); [IO.File]::AppendAllText("$TK\results\timeline.log", "$l [C/calib]`r`n") }

multipass exec mon -- amtool silence add 'alertname=~.+' --duration=4h --author=ops --comment='load test' --alertmanager.url=http://localhost:9093 | Out-Null
$plan = [ordered]@{ 'c-rate-cache' = 8; 'c-cache-client' = 15; 'c-frontend-timeouts' = 21; 'c-search-tail' = 15 }
foreach ($b in $plan.Keys) {
  if ($Only -and $Only -notcontains $b) { continue }
  Log "== ${b}: deploying (no code copy)"
  powershell -NoProfile -ExecutionPolicy Bypass -File "$INFRA\deploy.ps1" -Ref $b -NoCodeCopy *>> "$TK\results\C\calib-deploy.log"
  if ($LASTEXITCODE -ne 0) { Log "deploy of $b failed" ; continue }
  $mins = $plan[$b]
  Start-Sleep 120
  Log "-- $b after 2 min"; (python "$TK\calib.py" 2m) | ForEach-Object { [IO.File]::AppendAllText($out, "   $_`r`n") }
  Start-Sleep (($mins - 2) * 60)
  Log "-- $b after $mins min"; (python "$TK\calib.py" "$($mins - 2)m") | ForEach-Object { [IO.File]::AppendAllText($out, "   $_`r`n") }
}
Log '== calibration done; back to main'
powershell -NoProfile -ExecutionPolicy Bypass -File "$INFRA\deploy.ps1" -Ref main -NoCodeCopy *>> "$TK\results\C\calib-deploy.log"

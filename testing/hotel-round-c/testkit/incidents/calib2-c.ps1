# Second calibration pass: C2 with larger MEMC_TIMEOUT values. No code copy, alerts silenced.
. C:\vpsmon\testkit\incidents\common.ps1
$out = "$TK\results\C\calib.log"
function Log($m) { $l = "$((Get-Date).ToUniversalTime().ToString('HH:mm:ss')) $m"; [IO.File]::AppendAllText($out, "$l`r`n"); [IO.File]::AppendAllText("$TK\results\timeline.log", "$l [C/calib2]`r`n") }
function Snap($label, $w) { Log "-- $label"; (python "$TK\calib.py" $w) | Select-String 'C2 |C4 frontend 5xx|alerts' | ForEach-Object { [IO.File]::AppendAllText($out, "   $_`r`n") } }
function Set-MemcTimeout($v) {
  multipass exec vps2 -- sudo bash -c "sed -i 's/^MEMC_TIMEOUT=.*/MEMC_TIMEOUT=$v/' /etc/hotel/*.env; systemctl restart hotel@profile hotel@rate hotel@reservation hotel@review"
}

multipass exec mon -- amtool silence add 'alertname=~.+' --duration=2h --author=ops --comment='load test' --alertmanager.url=http://localhost:9093 | Out-Null
Log '== c-cache-client with larger MEMC_TIMEOUT'
powershell -NoProfile -ExecutionPolicy Bypass -File "$INFRA\deploy.ps1" -Ref c-cache-client -NoCodeCopy *>> "$TK\results\C\calib-deploy.log"
foreach ($v in 10, 25, 50) {
  Set-MemcTimeout $v
  Start-Sleep 420
  Snap "MEMC_TIMEOUT=$v (ms) after 7 min" '6m'
}
Set-MemcTimeout 2
Log '== calibration 2 done; back to main'
powershell -NoProfile -ExecutionPolicy Bypass -File "$INFRA\deploy.ps1" -Ref main -NoCodeCopy *>> "$TK\results\C\calib-deploy.log"

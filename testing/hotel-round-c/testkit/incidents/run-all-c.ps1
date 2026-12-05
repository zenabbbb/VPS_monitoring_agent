# Graded round C: one incident at a time, each from a fresh clean-c (run-c.ps1 restores it first).
param([string[]]$Ids = @('C5', 'C2', 'C4', 'C1'))
$TK = 'C:\vpsmon\testkit'
# -File passes "C4,C1" as one string; split it.
$Ids = @($Ids | ForEach-Object { $_ -split ',' } | Where-Object { $_ })
foreach ($id in $Ids) {
  [IO.File]::AppendAllText("$TK\results\timeline.log", "$((Get-Date).ToUniversalTime().ToString('HH:mm:ss')) [C] === $id starting`r`n")
  powershell -NoProfile -ExecutionPolicy Bypass -File "$TK\incidents\run-c.ps1" $id *> "$TK\results\C\$id-run.log"
  [IO.File]::AppendAllText("$TK\results\timeline.log", "$((Get-Date).ToUniversalTime().ToString('HH:mm:ss')) [C] === $id finished (exit $LASTEXITCODE)`r`n")
}
# Nothing should start more paid work after the last incident.
. "$TK\incidents\common.ps1"
multipass exec mon -- amtool silence add 'alertname=~.+' --duration=168h --author=ops --comment='round C finished' --alertmanager.url=http://localhost:9093 | Out-Null
[IO.File]::AppendAllText("$TK\results\timeline.log", "$((Get-Date).ToUniversalTime().ToString('HH:mm:ss')) [C] === all done; alerts silenced`r`n")

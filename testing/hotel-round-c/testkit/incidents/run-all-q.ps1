# Baseline (Qwen Code) runs, one incident at a time, each from a fresh clean-c.
param([string[]]$Ids = @('C16', 'C8', 'C10', 'C9', 'C17', 'C7', 'C11', 'C5'))
$TK = 'C:\vpsmon\testkit'
$Ids = @($Ids | ForEach-Object { $_ -split ',' } | Where-Object { $_ })
New-Item -ItemType Directory -Force "$TK\results\Q" | Out-Null
foreach ($id in $Ids) {
  [IO.File]::AppendAllText("$TK\results\timeline.log", "$((Get-Date).ToUniversalTime().ToString('HH:mm:ss')) [Q] === $id starting`r`n")
  powershell -NoProfile -ExecutionPolicy Bypass -File "$TK\incidents\run-q.ps1" $id *> "$TK\results\Q\$id-run.log"
  [IO.File]::AppendAllText("$TK\results\timeline.log", "$((Get-Date).ToUniversalTime().ToString('HH:mm:ss')) [Q] === $id finished (exit $LASTEXITCODE)`r`n")
}
. "$TK\incidents\common.ps1"
multipass exec mon -- sudo systemctl stop vpsmon | Out-Null
multipass exec mon -- amtool silence add 'alertname=~.+' --duration=168h --author=ops --comment='baseline finished' --alertmanager.url=http://localhost:9093 | Out-Null
[IO.File]::AppendAllText("$TK\results\timeline.log", "$((Get-Date).ToUniversalTime().ToString('HH:mm:ss')) [Q] === all done; vpsmon stopped; alerts silenced`r`n")

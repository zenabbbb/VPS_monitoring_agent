# Round D: each new bug once for vpsmon and once for plain Qwen, at the same time, from clean-d.
param([string[]]$Ids = @('D2', 'D4', 'D1', 'D3'))
. "$PSScriptRoot\common.ps1"
function Log($m) { [IO.File]::AppendAllText("$TK\results\timeline.log", "$((Get-Date).ToUniversalTime().ToString('HH:mm:ss')) [D] $m`r`n") }
if ($Ids.Count -eq 1 -and $Ids[0] -match ',') { $Ids = $Ids[0] -split ',' }
foreach ($id in $Ids) {
  Log "pair $id start"
  & "$PSScriptRoot\run-pair.ps1" -Id $id -OutC "$TK\results\D-vpsmon" -OutQ "$TK\results\D-qwen" -Snap 'clean-d' -Follow
  Log "pair $id end"
}
multipass exec mon -- sudo systemctl stop vpsmon | Out-Null
Log 'round D done; vpsmon stopped'

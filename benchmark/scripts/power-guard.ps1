# This PC: watch mains power. On battery at or below 50%, suspend all VMs (state saved to disk).
# When mains is back and the battery is at 30% or more, resume them. Logs to timeline.log as [power].
$env:Path = "C:\Program Files\Multipass\bin;$env:Path"
$TK = 'C:\vpsmon\testkit'
Add-Type -AssemblyName System.Windows.Forms
function Log($m) { $l = "$((Get-Date).ToUniversalTime().ToString('HH:mm:ss')) [power] $m"; [IO.File]::AppendAllText("$TK\results\timeline.log", "$l`r`n") }
$onBattery = $false; $frozen = $false
Log 'watching mains power'
while ($true) {
  $ps = [System.Windows.Forms.SystemInformation]::PowerStatus
  $pct = [int]($ps.BatteryLifePercent * 100)
  if ($ps.PowerLineStatus -eq 'Offline') {
    if (-not $onBattery) { $onBattery = $true; Log "mains lost, on battery ($pct%)" }
    if (-not $frozen -and $pct -le 50) {
      Log "battery at $pct%: freezing (suspending all VMs)"
      multipass suspend vps2 vps1 mon vps3 2>&1 | Out-Null
      $frozen = $true
      Log "frozen: $((multipass list --format csv | Select-Object -Skip 1 | ForEach-Object { ($_ -split ',')[0..1] -join '=' }) -join ' ')"
    }
  } else {
    if ($onBattery) { $onBattery = $false; Log "mains back ($pct%)" }
    if ($frozen -and $pct -ge 30) {
      Log 'resuming VMs'
      foreach ($v in 'vps3', 'vps1', 'mon', 'vps2') { multipass start $v 2>&1 | Out-Null }
      $frozen = $false
      Log "resumed: $((multipass list --format csv | Select-Object -Skip 1 | ForEach-Object { ($_ -split ',')[0..1] -join '=' }) -join ' ')"
    }
  }
  Start-Sleep 20
}

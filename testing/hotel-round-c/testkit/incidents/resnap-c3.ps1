# Turn automatic updates off for good on vps3 (8 MongoDB on 1.75 GB has no room for apt) and mon (they restart vpsmon),
# inside clean-c, so they cannot start in the first minutes after a restore. vps1/vps2 keep theirs (background noise).
. C:\vpsmon\testkit\incidents\common.ps1
function Log($m) { [IO.File]::AppendAllText("$TK\results\timeline.log", "$((Get-Date).ToUniversalTime().ToString('HH:mm:ss')) [C/resnap3] $m`r`n") }
Log 'restoring clean-c'
Stop-AllVms
foreach ($v in $VMS) { Invoke-OnStopped $v { multipass restore "$v.clean-c" --destructive } }
# Start vps3 and mon first and mask apt before it gets going.
foreach ($v in 'vps3', 'mon') {
  multipass start $v; Wait-Ssh $v
  multipass exec $v -- sudo systemctl mask apt-daily.timer apt-daily-upgrade.timer apt-daily.service apt-daily-upgrade.service | Out-Null
}
Start-Ordered
foreach ($v in 'vps3', 'mon') {
  for ($i = 0; $i -lt 60; $i++) {
    $busy = multipass exec $v -- bash -c "pgrep -f 'apt.systemd.daily|unattended-upgrade |dpkg ' | head -1"
    if (-not $busy) { break }; Start-Sleep 20
  }
  Log "$v apt idle; timers: $((multipass exec $v -- systemctl is-enabled apt-daily-upgrade.timer) -join ' ')"
}
Log 'saving clean-c'
Save-Snapshot 'clean-c'
Log 'clean-c saved'

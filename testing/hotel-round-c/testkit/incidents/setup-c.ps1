# Round C baseline: restore clean-r, add everyday mess (failing backup job, dead partner feed, log archive job),
# fix clock stepping, silence the two known alerts like a team would, then snapshot as clean-c.
. C:\vpsmon\testkit\incidents\common.ps1
function Log($m) { [IO.File]::AppendAllText("$TK\results\timeline.log", "$((Get-Date).ToUniversalTime().ToString('HH:mm:ss')) [C/setup] $m`r`n") }

Log 'restoring clean-r'
Restore-Clean 'clean-r'
Log 'restored; applying baseline'

# Known issues are silenced first, as a team would have done long ago.
$am = '--alertmanager.url=http://localhost:9093'
multipass exec mon -- amtool silence add alertname=ServiceDown name=hotel-backup.service --duration=720h --author=lina --comment='Backup NAS retired; new backup target pending (OPS-412)' $am | Out-Null
multipass exec mon -- amtool silence add alertname=ProbeFailed probe=partner-availability --duration=720h --author=karim --comment='Partner feed paused on their side (OPS-388)' $am | Out-Null
Add-MaintenanceSilence 20

foreach ($v in $VMS) {
  multipass exec $v -- sudo bash -c "sed -i 's/^makestep .*/makestep 1 -1/' /etc/chrony/chrony.conf; grep -q '^makestep' /etc/chrony/chrony.conf || echo 'makestep 1 -1' >> /etc/chrony/chrony.conf; systemctl restart chrony"
}

multipass transfer "$INFRA\vps3-backup.sh" vps3:/tmp/vps3-backup.sh
multipass exec vps3 -- sudo bash -c "sed -i 's/\r$//' /tmp/vps3-backup.sh && bash /tmp/vps3-backup.sh; rm -f /tmp/vps3-backup.sh"
multipass transfer "$INFRA\vps1-extras.sh" vps1:/tmp/vps1-extras.sh
multipass exec vps1 -- sudo bash -c "sed -i 's/\r$//' /tmp/vps1-extras.sh && bash /tmp/vps1-extras.sh; rm -f /tmp/vps1-extras.sh"
multipass transfer "$INFRA\mon-probe.sh" mon:/tmp/mon-probe.sh
multipass exec mon -- sudo bash -c "sed -i 's/\r$//' /tmp/mon-probe.sh && bash /tmp/mon-probe.sh; rm -f /tmp/mon-probe.sh"
Log 'baseline applied; letting it run 10 min'
Start-Sleep 600

$st = multipass exec vps3 -- systemctl is-failed hotel-backup.service
$pr = multipass exec mon -- bash -c "curl -s 'http://localhost:9090/api/v1/query?query=probe_success%7Bprobe%3D%22partner-availability%22%7D'"
Log "backup unit: $st; partner probe: $pr"
Log 'saving clean-c'
Save-Snapshot 'clean-c'
Log 'clean-c saved'

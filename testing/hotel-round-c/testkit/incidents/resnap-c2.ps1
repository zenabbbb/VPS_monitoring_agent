# Bake the mongodb_exporter memory cap into clean-c (vps3 ran out of memory ~25 min after each restore), re-save clean-c.
. C:\vpsmon\testkit\incidents\common.ps1
function Log($m) { [IO.File]::AppendAllText("$TK\results\timeline.log", "$((Get-Date).ToUniversalTime().ToString('HH:mm:ss')) [C/resnap2] $m`r`n") }
Log 'restoring clean-c'
Restore-Clean 'clean-c'
Add-MaintenanceSilence 15
multipass exec vps3 -- sudo bash -c "mkdir -p /etc/systemd/system/mongodb_exporter.service.d && printf '[Service]\nMemoryMax=150M\nRestart=always\nRestartSec=5\n' > /etc/systemd/system/mongodb_exporter.service.d/memory.conf && touch -d '2026-11-20 10:12:00' /etc/systemd/system/mongodb_exporter.service.d/memory.conf && systemctl daemon-reload && systemctl restart mongodb_exporter"
$mm = multipass exec vps3 -- systemctl show -p MemoryMax mongodb_exporter
Log "exporter $mm; saving clean-c"
Save-Snapshot 'clean-c'
Log 'clean-c saved'

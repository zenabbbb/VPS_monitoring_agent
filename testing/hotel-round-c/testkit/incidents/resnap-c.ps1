# Bake MEMC_TIMEOUT=10 into clean-c (an old ops setting, meant as seconds), with old file dates, and re-save clean-c.
. C:\vpsmon\testkit\incidents\common.ps1
function Log($m) { [IO.File]::AppendAllText("$TK\results\timeline.log", "$((Get-Date).ToUniversalTime().ToString('HH:mm:ss')) [C/resnap] $m`r`n") }
Log 'restoring clean-c'
Restore-Clean 'clean-c'
Add-MaintenanceSilence 10
foreach ($h in 'vps1', 'vps2') {
  multipass exec $h -- sudo bash -c "for f in /etc/hotel/*.env; do sed -i 's/^MEMC_TIMEOUT=.*/MEMC_TIMEOUT=10/' `$f; touch -d '2026-11-18 14:32:07' `$f; done; grep -h MEMC_TIMEOUT /etc/hotel/*.env | sort | uniq -c; systemctl restart 'hotel@*' --all"
}
Start-Sleep 60
Log 'MEMC_TIMEOUT=10 set; saving clean-c'
Save-Snapshot 'clean-c'
Log 'clean-c saved'

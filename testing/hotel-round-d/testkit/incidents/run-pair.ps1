# Run one bug for vpsmon and Qwen at the same time, on one deploy. Restore clean-c, stop sudo from logging command
# lines (so neither agent can read the other's commands in the journal), deploy once via run-c, then start Qwen on
# that same deploy. vpsmon keeps running; Qwen starts at the same minute after the deploy as in round 1.
param([Parameter(Mandatory)][string]$Id, [string]$OutC = 'C:\vpsmon\testkit\results\C-run2', [string]$OutQ = 'C:\vpsmon\testkit\results\Q-run2', [string]$Snap = 'clean-c', [switch]$Follow)
. "$PSScriptRoot\common.ps1"
function Log($m) { [IO.File]::AppendAllText("$TK\results\timeline.log", "$((Get-Date).ToUniversalTime().ToString('HH:mm:ss')) [P/$Id] $m`r`n") }
foreach ($d in $OutC, $OutQ) { New-Item -ItemType Directory -Force $d | Out-Null }

Log "restoring $Snap"; Restore-Clean $Snap; Log 'restored'
multipass exec mon -- sudo systemctl disable --now apt-daily.timer apt-daily-upgrade.timer | Out-Null
multipass exec vps3 -- sudo systemctl disable --now apt-daily.timer apt-daily-upgrade.timer | Out-Null
$quiet = "echo 'Defaults:monitor !syslog, !logfile' > /etc/sudoers.d/zz-quiet && chmod 440 /etc/sudoers.d/zz-quiet && visudo -cf /etc/sudoers.d/zz-quiet >/dev/null && echo ok"
foreach ($v in $VMS) {
  $r = multipass exec $v -- sudo sh -c $quiet
  if ($r -ne 'ok') { Log "ERROR sudo quiet failed on $v"; exit 1 }
}
# Check: a sudo command by monitor must leave no COMMAND= line in the journal.
$mark = "pairchk$(Get-Random)"
ssh -i C:\qwenlab\keys\monitor -o StrictHostKeyChecking=no -o BatchMode=yes monitor@10.97.0.126 "sudo -n ls /tmp/$mark 2>/dev/null; true" | Out-Null
Start-Sleep 2
$seen = multipass exec vps1 -- sudo journalctl --since '-2min' --no-pager -q -g "/tmp/${mark}`$"
if ($seen) { Log "ERROR sudo still logs commands on vps1"; exit 1 }
Log 'sudo command logging off on all VMs'

if (-not (& { $ok = 0; for ($i = 0; $i -lt 80 -and $ok -lt 2; $i++) { python "$TK\amquiet.py" | Out-Null; if ($LASTEXITCODE -eq 0) { $ok++ } else { $ok = 0 }; Start-Sleep 30 }; $ok -ge 2 })) { Log 'WARNING: not quiet after 40 min; going on' } else { Log 'quiet' }

Remove-Item "$OutC\$Id-deployed.txt" -ErrorAction SilentlyContinue
$pc = Start-Process powershell -PassThru -WindowStyle Hidden -RedirectStandardOutput "$OutC\$Id-run.log" -RedirectStandardError "$OutC\$Id-run.err" `
  -ArgumentList '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "$TK\incidents\run-c.ps1", $Id, '-NoRestore', '-SkipQuiet', '-OutDir', $OutC
for ($i = 0; $i -lt 360 -and -not (Test-Path "$OutC\$Id-deployed.txt"); $i++) { if ($pc.HasExited) { break }; Start-Sleep 5 }
if (-not (Test-Path "$OutC\$Id-deployed.txt")) { Log 'ERROR vpsmon run did not deploy'; exit 1 }
$at = (Get-Content "$OutC\$Id-deployed.txt" -Raw).Trim()
Log "deployed at $at; starting Qwen on the same deploy"
$qa = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "$TK\incidents\run-q.ps1", $Id, '-OutDir', $OutQ, '-AttachAt', $at)
if ($Follow) { $qa += @('-FollowFile', "$OutC\$Id-start.txt") }
$pq = Start-Process powershell -PassThru -WindowStyle Hidden -RedirectStandardOutput "$OutQ\$Id-run.log" -RedirectStandardError "$OutQ\$Id-run.err" -ArgumentList $qa
$pc.WaitForExit(); $pq.WaitForExit()
Log "both finished (vpsmon exit $($pc.ExitCode), qwen exit $($pq.ExitCode))"

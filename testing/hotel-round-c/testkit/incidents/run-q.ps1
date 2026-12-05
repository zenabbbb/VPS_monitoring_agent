# Baseline run: the same round C incident, but debugged by a plain coding agent (Qwen Code + qwen3.8-27b), the way a
# person would: a copy of the repo on their PC, read-only SSH to the servers, and the alert text or complaint pasted in.
# Same snapshot, same deploy, same start text, same moment as vpsmon's graded investigation. vpsmon is stopped.
param([Parameter(Mandatory)][string]$Id, [switch]$NoRestore, [string]$Model = 'qwen/qwen3.8-27b')
. "$PSScriptRoot\common.ps1"
$out = "$TK\results\Q"; New-Item -ItemType Directory -Force $out | Out-Null
$LAB = 'C:\qwenlab'
function Log($m) {
  $l = "$((Get-Date).ToUniversalTime().ToString('HH:mm:ss')) [Q/$Id] $m"; Write-Output $l
  for ($t = 0; $t -lt 10; $t++) { try { [IO.File]::AppendAllText("$TK\results\timeline.log", $l + "`r`n"); break } catch { Start-Sleep -Milliseconds 300 } }
}
function WaitQuiet([int]$MaxMin = 40) {
  $ok = 0
  for ($i = 0; $i -lt $MaxMin * 2 -and $ok -lt 2; $i++) { python "$TK\amquiet.py" | Out-Null; if ($LASTEXITCODE -eq 0) { $ok++ } else { $ok = 0 }; Start-Sleep 30 }
  return ($ok -ge 2)
}

$branch = @{ C5 = 'c-rate-cache'
  C7 = 'c7-frontend-hardening'; C8 = 'c8-frontend-lazy-user'; C9 = 'c9-frontend-ratelimit'
  C10 = 'c10-user-live-passwords'; C11 = 'c11-search-parallel'
  C16 = 'c16-geo-debug'; C17 = 'c17-recommend-best' }[$Id]
# Minutes from deploy to the start of vpsmon's graded investigation, and what started it (alert names, or a question).
$startAfter = @{ C5 = 6.3; C7 = 30; C8 = 16; C9 = 11.5; C10 = 18; C11 = 30; C16 = 12; C17 = 20 }[$Id]
$alerts = @{ C5 = 'CacheHitRatioLow'
  C8 = 'LeakSuspected|ActionFailuresHigh|HighLatency'; C9 = 'ActionFailuresHigh'; C10 = 'DBLoadHigh'; C16 = 'PanicsDetected' }[$Id]
$question = @{
  C7 = "Some customers get a 'Bad Gateway' error page when booking or logging in. Why?"
  C11 = "Customers say search shows hotels, but when they try to book them they get 'Already reserved'. Why?"
  C17 = "Customers say the 'cheapest' recommendation shows one of our most expensive hotels. Why?"
}[$Id]
if (-not $branch) { throw "unknown incident $Id" }

if (-not $NoRestore) { Log 'restoring clean-c'; Restore-Clean 'clean-c'; Log 'restored' }
# No vpsmon in this run: it must not spend credit, and its reports must not be there to find.
multipass exec mon -- sudo systemctl stop vpsmon | Out-Null
multipass exec mon -- sudo systemctl disable --now apt-daily.timer apt-daily-upgrade.timer | Out-Null
multipass exec vps3 -- sudo systemctl disable --now apt-daily.timer apt-daily-upgrade.timer | Out-Null
if (-not (WaitQuiet 40)) { Log 'WARNING: not quiet after 40 min; going on' } else { Log 'quiet' }

# The repo copy is exactly vpsmon's own code repo from the snapshot (same files, same 2 commits whose messages are
# only times); the release is added the way vpsmon records it. Qwen never sees our commit messages, like vpsmon.
$work = "$LAB\$Id"; if (Test-Path $work) { Remove-Item -Recurse -Force $work }
New-Item -ItemType Directory -Force $work | Out-Null
Copy-Item -Recurse "$LAB\_base\repo" "$work\hotel"

Log "deploying $branch"
Add-MaintenanceSilence 8
powershell -NoProfile -ExecutionPolicy Bypass -File "$INFRA\deploy.ps1" -Ref $branch | Out-Null
if ($LASTEXITCODE -ne 0) { Log 'ERROR deploy failed'; exit 1 }
$deployedAt = Get-Date
Log 'deployed'
# vpsmon records the new code about 5 minutes after the deploy; do the same (or right before Qwen starts, if sooner).
$startAt = $deployedAt.AddMinutes($startAfter)
$commitAt = $deployedAt.AddMinutes([Math]::Min(5, $startAfter - 0.5))
while ((Get-Date) -lt $commitAt) { Start-Sleep 10 }
$repoLog = python "$TK\qrepo.py" 'C:\vpsmon\hotel' $branch "$work\hotel" ((Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ'))
Log "repo: $(($repoLog | Where-Object { $_ }) -join ' / ')"

# Wait until the moment vpsmon started; for alert runs, take the alert text as a notification would show it.
while ((Get-Date) -lt $startAt) { Start-Sleep 15 }
$trigger = ''
if ($alerts) {
  for ($i = 0; $i -lt 60 -and -not $trigger; $i++) {
    $trigger = python "$TK\qalert.py" $alerts
    if (-not $trigger) { Start-Sleep 15 }
  }
  if (-not $trigger) { Log "no '$alerts' alert firing after 15 more min" }
}
if ($trigger) { $ask = "This alert just fired:`n`n$trigger"; Log "start (alert): $($trigger -split "`n" | Select-Object -First 1)" }
else {
  if (-not $question) { $question = @{ C5 = 'Search pages are slower than usual today. Why?'; C8 = 'Is anything wrong with the frontend today? It seems to be using more and more resources.'; C9 = 'Some customers say the site tells them they sent too many requests, but they only clicked once. Why?'; C10 = 'The site had errors and slow pages today. What is going on?'; C16 = 'Search fails for a few seconds now and then today. Why?' }[$Id] }
  $ask = $question; Log "start (question): $question"
}

$prompt = @"
I run the hotel booking app in this repo on 4 Ubuntu servers:
- vps1 10.97.0.126
- vps2 10.97.0.202
- vps3 10.97.0.164
- mon 10.97.0.215

You can log in to any of them with: ssh -i $LAB\keys\monitor -o StrictHostKeyChecking=no monitor@<ip>
That account is read-only: it can read logs and files, and use sudo only for journalctl, cat, grep, tail, head, ls, ss, zcat, dmesg. Don't change anything on the servers.

$ask

Find the root cause and tell me how to fix it.
"@
$prompt | Out-File -Encoding utf8 "$out\$Id-prompt.txt"

# Each run starts with a blank Qwen Code: no memory or chats from earlier runs (auto-memory is also off in settings).
foreach ($d in 'memories', 'projects', 'user-memory-meta.json') { Remove-Item -Recurse -Force "$env:USERPROFILE\.qwen\$d" -ErrorAction SilentlyContinue }
$t0 = Get-Date
Push-Location "$work\hotel"
$env:QWEN_CODE_NO_UPDATE = '1'
qwen $prompt -m $Model --approval-mode yolo -o stream-json --max-wall-time 60m 2>"$out\$Id-stderr.txt" | Out-File -Encoding utf8 "$out\$Id-qwen.jsonl"
$code = $LASTEXITCODE
Pop-Location
$mins = [Math]::Round(((Get-Date) - $t0).TotalMinutes, 1)
Log "qwen ended (exit $code) after $mins min"
python "$TK\qsum.py" "$out\$Id-qwen.jsonl" | Out-File -Encoding utf8 "$out\$Id-summary.txt"
Log "summary: $((Get-Content "$out\$Id-summary.txt" | Select-Object -First 1))"
python "$TK\prom.py" fired 150m | Out-File -Encoding utf8 "$out\$Id-alerts.txt"
python "$TK\calib.py" 30m | Out-File -Encoding utf8 "$out\$Id-signals.txt"
Log 'done'

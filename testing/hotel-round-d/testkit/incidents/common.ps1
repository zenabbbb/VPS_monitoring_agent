# Shared helpers for incidents. Dot-source:  . C:\vpsmon\testkit\incidents\common.ps1
$TK = 'C:\vpsmon\testkit'
$INFRA = 'C:\vpsmon\infra'
$VMS = 'vps1', 'vps2', 'vps3', 'mon'
$FIXED = @{ vps1 = '10.97.0.126'; vps2 = '10.97.0.202'; vps3 = '10.97.0.164'; mon = '10.97.0.215' }

# Run a mongosh expression as admin on vps3. Password and script travel as one short-lived file in RAM (/dev/shm).
function Invoke-MongoAdmin([int]$Port, [string]$Js) {
  $pw = (Get-Content "$INFRA\secrets.env" | Where-Object { $_ -like 'MONGO_PW_ADMIN=*' }) -replace '^MONGO_PW_ADMIN=', ''
  $tmp = Join-Path $env:TEMP ("q" + [guid]::NewGuid().ToString('N') + ".js")
  # mongosh can log in from inside the script, so the password never appears on a command line.
  $body = "db = connect('mongodb://admin:' + encodeURIComponent('$pw') + '@localhost:$Port/admin');`n$Js`n"
  [IO.File]::WriteAllText($tmp, $body)
  try { multipass transfer $tmp vps3:/dev/shm/.q.js } finally { Remove-Item $tmp -Force }
  multipass exec vps3 -- bash -c "mongosh --quiet --nodb --file /dev/shm/.q.js; rm -f /dev/shm/.q.js"
}

function Wait-Ssh([string]$Vm) {
  for ($i = 0; $i -lt 60; $i++) { multipass exec $Vm -- true 2>$null; if ($LASTEXITCODE -eq 0) { return }; Start-Sleep 3 }
  throw "$Vm did not come up"
}

# Silence every alert for N minutes (used while VMs restart).
function Add-MaintenanceSilence([int]$Minutes = 15) {
  multipass exec mon -- amtool silence add 'alertname=~.+' --duration="$($Minutes)m" --comment='planned restart' --author='ops' --alertmanager.url=http://localhost:9093 | Out-Null
}

# Re-register every hotel service exactly once with Consul.
function Reset-Registrations {
  multipass exec vps1 -- sudo bash -c "systemctl is-active -q consul || { systemctl reset-failed consul; systemctl restart consul; sleep 5; }"
  multipass transfer "$INFRA\consul-reset.sh" vps1:/home/ubuntu/consul-reset.sh
  multipass exec vps1 -- sudo bash -c "sed -i 's/\r$//' /home/ubuntu/consul-reset.sh; bash /home/ubuntu/consul-reset.sh" | Out-Null
  multipass exec vps2 -- sudo systemctl restart hotel@profile hotel@geo hotel@rate hotel@recommendation hotel@user hotel@reservation hotel@review hotel@attractions
  multipass exec vps1 -- sudo systemctl restart hotel@search
  Start-Sleep 2
  multipass exec vps1 -- sudo systemctl restart hotel@frontend
}

# True if a VM got (by DHCP) another VM's fixed address. The Hyper-V switch's DHCP does not know our fixed addresses.
function Test-AddressClash {
  foreach ($v in $VMS) {
    $addrs = (multipass exec $v -- ip -4 -o addr show eth0) -join ' '
    foreach ($o in $VMS) {
      if ($o -ne $v -and $addrs -match [regex]::Escape(" $($FIXED[$o])/")) { return "$v holds $o's address $($FIXED[$o])" }
    }
  }
  return ''
}

# A restored VM boots with the snapshot's clock; chrony would take hours to slew it. Step every VM to this PC's time.
function Sync-Clocks {
  foreach ($v in $VMS) {
    $epoch = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
    multipass exec $v -- sudo date -u -s "@$epoch" | Out-Null
  }
}

# Start the VMs in dependency order and make the system clean again.
function Start-Ordered([switch]$AllowClash) {
  multipass start vps3; Wait-Ssh vps3
  multipass start vps1; Wait-Ssh vps1
  multipass start mon; Wait-Ssh mon
  Add-MaintenanceSilence 8
  multipass start vps2; Wait-Ssh vps2
  powershell -NoProfile -ExecutionPolicy Bypass -File "$INFRA\hosts-sync.ps1" | Out-Null
  Sync-Clocks
  $clash = Test-AddressClash
  # The DHCP server sometimes hands a VM another VM's fixed address; a reboot of that VM gets it a new lease.
  for ($try = 0; $clash -and -not $AllowClash -and $try -lt 3; $try++) {
    $bad = $clash.Split(' ')[0]
    [IO.File]::AppendAllText("$TK\results\timeline.log", "$((Get-Date).ToUniversalTime().ToString('HH:mm:ss')) [restore] address clash ($clash); restarting $bad`r`n")
    multipass restart $bad; Wait-Ssh $bad
    powershell -NoProfile -ExecutionPolicy Bypass -File "$INFRA\hosts-sync.ps1" | Out-Null
    Sync-Clocks
    $clash = Test-AddressClash
  }
  if ($clash -and -not $AllowClash) {
    [IO.File]::AppendAllText("$TK\results\timeline.log", "$((Get-Date).ToUniversalTime().ToString('HH:mm:ss')) [restore] ERROR address clash: $clash`r`n")
    throw "address clash: $clash"
  }
  Reset-Registrations
}

# Stop all VMs, restore the named snapshot on each, start them in order.
function Stop-AllVms {
  multipass stop --all 2>$null
  # A VM stuck under memory pressure may not shut down cleanly; power it off.
  $left = (multipass list --format json | ConvertFrom-Json).list | Where-Object { $_.state -ne 'Stopped' }
  foreach ($v in $left) { multipass stop --force $v.name }
}

function VmState([string]$Vm) { ((multipass list --format json | ConvertFrom-Json).list | Where-Object name -eq $Vm).state }

# Run a snapshot operation on a stopped VM; if the VM is not stopped (or the step fails), power it off and retry.
function Invoke-OnStopped([string]$Vm, [scriptblock]$Op) {
  for ($try = 1; $try -le 4; $try++) {
    if ((VmState $Vm) -ne 'Stopped') { multipass stop --force $Vm 2>$null; Start-Sleep 3 }
    & $Op
    if ($LASTEXITCODE -eq 0) { return }
    Start-Sleep 5
  }
  throw "snapshot step on $Vm failed 4 times"
}

function Restore-Clean([string]$Snap = 'clean', [switch]$AllowClash) {
  Stop-AllVms
  foreach ($v in $VMS) { Invoke-OnStopped $v { multipass restore "$v.$Snap" --destructive } }
  Start-Ordered -AllowClash:$AllowClash
}

function Save-Snapshot([string]$Snap = 'clean') {
  Stop-AllVms
  foreach ($v in $VMS) {
    Invoke-OnStopped $v { multipass delete --purge "$v.$Snap" 2>$null; $global:LASTEXITCODE = 0 }
    Invoke-OnStopped $v { multipass snapshot $v --name $Snap }
  }
  Start-Ordered
}

# Send requests to the site from this PC (an outside client), detached in the background.
function Start-Requests([string]$Name, [string[]]$Urls, [string]$Method = 'GET', [double]$EverySec = 1, [int]$Minutes = 15) {
  $list = ($Urls | ForEach-Object { "http://$($FIXED.vps1)$_" }) -join '|'
  $py = Join-Path $TK 'incidents\sender.py'
  Start-Process -WindowStyle Hidden -FilePath python -ArgumentList @($py, $Method, $EverySec, $Minutes, $list) `
    -RedirectStandardOutput "$TK\results\$Name-sender.log" -RedirectStandardError "$TK\results\$Name-sender.err"
}

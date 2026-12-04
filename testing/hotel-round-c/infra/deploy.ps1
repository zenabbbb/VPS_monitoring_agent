# Build the committed hotel code on mon and roll it out to vps1/vps2, one unit at a time.
# Also refreshes /srv/hotel on mon (the codebase vpsmon reads), unless -NoCodeCopy.
#   .\deploy.ps1                 # HEAD
#   .\deploy.ps1 -Ref <commit>   # another commit
param([string]$Ref = 'HEAD', [switch]$NoCodeCopy)
$infra = 'C:\vpsmon\infra'
function Check($what) { if ($LASTEXITCODE -ne 0) { throw "$what failed" } }

$commit = (git -C C:\vpsmon\hotel rev-parse --short $Ref).Trim()
Write-Output "== building $commit"
git -C C:\vpsmon\hotel archive --format=tar.gz -o "$infra\hotel-src.tgz" $commit
multipass transfer "$infra\hotel-src.tgz" "$infra\build.sh" mon:/tmp/
multipass exec mon -- sudo bash -c "sed -i 's/\r$//' /tmp/build.sh && bash /tmp/build.sh $commit"; Check 'build'
Remove-Item "$infra\hotel-bin.tgz" -ErrorAction SilentlyContinue
# multipass warns that it cannot copy Linux permissions to Windows; the file still arrives.
multipass transfer mon:/tmp/hotel-bin.tgz "$infra\hotel-bin.tgz" 2>&1 | Out-Null
if (-not (Test-Path "$infra\hotel-bin.tgz")) { throw "binaries not copied" }

$units = [ordered]@{ vps2 = 'profile geo rate recommendation user reservation review attractions'; vps1 = 'search frontend' }
foreach ($h in $units.Keys) {
  Write-Output "== deploying $commit to $h"
  multipass exec $h -- mkdir -p /tmp/setup
  multipass transfer "$infra\hotel-bin.tgz" "$infra\hotel-common.sh" "$infra\secrets.env" "$infra\roll.sh" "${h}:/tmp/setup/"
  multipass exec $h -- sudo bash -c "sed -i 's/\r$//' /tmp/setup/roll.sh && bash /tmp/setup/roll.sh $($units[$h])"; Check "deploy to $h"
}

if (git -C C:\vpsmon\hotel ls-tree --name-only $commit deploy) {
  Write-Output "== shipping deploy/ to vps3"
  multipass transfer "$infra\hotel-src.tgz" "$infra\ship-infra.sh" vps3:/tmp/
  multipass exec vps3 -- sudo bash -c "sed -i 's/\r$//' /tmp/ship-infra.sh && bash /tmp/ship-infra.sh && rm -f /tmp/ship-infra.sh"; Check 'ship to vps3'
}

if (-not $NoCodeCopy) {
  Write-Output "== refreshing /srv/hotel on mon"
  multipass exec mon -- sudo bash -c "rm -rf /srv/hotel.new && install -d /srv/hotel.new && tar -xzf /tmp/hotel-src.tgz -C /srv/hotel.new && rsync -a --delete /srv/hotel.new/ /srv/hotel/ && rm -rf /srv/hotel.new && setfacl -R -m u:vpsmon:rX /srv/hotel && setfacl -R -d -m u:vpsmon:rX /srv/hotel"; Check 'code copy'
}
Write-Output "done: $commit"

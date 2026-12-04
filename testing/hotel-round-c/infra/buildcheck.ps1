# Compile a hotel commit on mon without deploying it.  .\buildcheck.ps1 <ref>
param([string]$Ref = 'HEAD')
$infra = 'C:\vpsmon\infra'
$commit = (git -C C:\vpsmon\hotel rev-parse --short $Ref).Trim()
git -C C:\vpsmon\hotel archive --format=tar.gz -o "$infra\hotel-src.tgz" $commit
multipass transfer "$infra\hotel-src.tgz" mon:/tmp/check-src.tgz
multipass exec mon -- sudo bash -c "rm -rf /root/hotel-check && mkdir -p /root/hotel-check && tar -xzf /tmp/check-src.tgz -C /root/hotel-check && cd /root/hotel-check && nice -n 19 env GOMAXPROCS=1 GOTOOLCHAIN=local GOFLAGS=-mod=vendor go vet ./cmd/... ./services/... ./tune/... 2>&1 | grep -v '^#' | head -30; nice -n 19 env GOMAXPROCS=1 GOTOOLCHAIN=local GOFLAGS=-mod=vendor go build -p 1 -o /dev/null ./cmd/... && echo BUILD_OK"

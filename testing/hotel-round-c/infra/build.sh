#!/usr/bin/env bash
# On mon: build /tmp/hotel-src.tgz into /tmp/hotel-bin.tgz, stamped with commit $1.
set -euo pipefail
commit=$1
rm -rf /root/hotel-build && mkdir -p /root/hotel-build
tar -xzf /tmp/hotel-src.tgz -C /root/hotel-build
cd /root/hotel-build && mkdir -p out/bin
GOTOOLCHAIN=local GOFLAGS=-mod=vendor go build -trimpath \
  -ldflags "-s -w -X github.com/delimitrou/DeathStarBench/tree/master/hotelReservation/obs.Commit=$commit" \
  -o out/bin/ ./cmd/...
echo "$commit" > out/COMMIT
tar -czf /tmp/hotel-bin.tgz -C out .
chmod 644 /tmp/hotel-bin.tgz

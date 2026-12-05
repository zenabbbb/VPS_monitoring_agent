#!/usr/bin/env bash
# On mon: compile /tmp/cc.tgz in a scratch folder, then remove it.
set -e
d=$(mktemp -d); tar -xzf /tmp/cc.tgz -C "$d"; cd "$d"
GOTOOLCHAIN=local GOFLAGS=-mod=vendor go build -o /dev/null ./cmd/... && echo COMPILES
cd /; rm -rf "$d" /tmp/cc.tgz
